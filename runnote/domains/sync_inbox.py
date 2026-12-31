"""Sync inbox polling/pulling, session event handling, profile rename & inactive peer pruning."""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from ..qr_codec import (
    INACTIVE_DEVICE_TTL_SEC,
    INACTIVE_PRUNE_THROTTLE_SEC,
    MIN_VALID_CLOCK_SEC,
    SYNCTOOL_PROFILE_SCHEMA,
    _map_sync_error,
    _secure_delete_dir,
    _ts_to_iso,
    extract_manifest_peer_info,
    generate_qr_svg,
    redact_secrets,
)


def broadcast_device_rename_on_engine(
    engine: Any,
    new_label: str,
    peer_ids: list[str],
    local_id: str,
    epoch: int,
    *,
    app_id: str,
    platform_name: str,
) -> int:
    sent = 0
    stage_dir = Path(tempfile.mkdtemp(prefix=f"RunNote_prof_{os.getpid()}_"))
    try:
        with contextlib.suppress(OSError):
            os.chmod(stage_dir, 0o700)
        payload = {
            "op": "device_rename",
            "deviceId": local_id,
            "label": new_label,
            "platform": platform_name,
            "updatedAt": int(time.time()),
        }
        meta_file = stage_dir / "profile.json"
        meta_file.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        for pid in peer_ids:
            with engine._lock:
                if engine._closed_epoch != epoch or not getattr(engine._vault, "is_unlocked", False):
                    break
            try:
                rc, _, _, err_obj = engine._run_cli(
                    ["send", "--to", pid, "--mode", "spool", "--schema", SYNCTOOL_PROFILE_SCHEMA, "--inline-json", str(meta_file)],
                    timeout=20.0,
                )
                if rc == 0 and err_obj is None:
                    sent += 1
            except Exception:
                continue
    finally:
        _secure_delete_dir(stage_dir)
    return sent


def observe_verified_manifest_on_engine(
    engine: Any,
    manifest: Any,
    *,
    fallback_ts: Any = 0,
    is_note_transfer: bool = False,
    allow_bg: bool = False,
) -> dict[str, Any]:
    info = extract_manifest_peer_info(manifest, fallback_ts=fallback_ts)
    sender_id = info["senderId"]
    if not sender_id or not (engine._can_access_sync_state() if allow_bg else getattr(engine._vault, "is_unlocked", False)):
        return info
    try:
        cfg_dir = engine._ensure_hydrated(allow_bg=allow_bg)
        ks = engine._read_keystore_dict(cfg_dir)
        devices = ks.get("devices") if isinstance(ks.get("devices"), dict) else {}
        card_key = next(
            (str(k) for k, v in devices.items() if str(k).lower() == sender_id.lower() and isinstance(v, dict) and not v.get("revoked", False)),
            "",
        )
        if not card_key:
            return info
        card = devices[card_key]
        meta = engine._read_sync_meta(cfg_dir)
        lbl_map = dict(meta.get("deviceLabelUpdatedAt") or {})
        tx_map = dict(meta.get("deviceLastTransferAt") or {})
        meta_dirty = False

        cand_label = info["label"]
        msg_ts = int(info["msgTs"] or 0)
        prev_lbl_ts = int(lbl_map.get(card_key) or 0)
        if cand_label and msg_ts >= prev_lbl_ts:
            if cand_label != str(card.get("label") or "").strip():
                engine._rename_paired_device_in_keystore(cfg_dir, card_key, cand_label)
                if getattr(engine._vault, "is_unlocked", False) and hasattr(engine._vault, "update_peer_label"):
                    with contextlib.suppress(Exception):
                        engine._vault.update_peer_label(card_key, cand_label)
                meta_dirty = True
            info["effectiveLabel"] = cand_label
            if msg_ts > prev_lbl_ts or card_key not in lbl_map:
                lbl_map[card_key] = msg_ts
                meta_dirty = True
        else:
            info["effectiveLabel"] = str(card.get("label") or cand_label or "已配对设备")

        if is_note_transfer and not info["isProfile"]:
            tx_map[card_key] = max(int(tx_map.get(card_key) or 0), int(time.time()))
            meta_dirty = True

        if meta_dirty:
            engine._write_sync_meta(cfg_dir, {"deviceLabelUpdatedAt": lbl_map, "deviceLastTransferAt": tx_map})
            engine._persist_state(allow_bg=allow_bg)
    except Exception:
        pass
    return info


def burn_profile_items_on_engine(engine: Any, item_ids: list[str], epoch: int, app_id: str) -> None:
    out_dir = Path(tempfile.mkdtemp(prefix=f"RunNote_burn_{os.getpid()}_"))
    try:
        with contextlib.suppress(OSError):
            os.chmod(out_dir, 0o700)
        for iid in item_ids:
            with engine._lock:
                if engine._closed_epoch != epoch or not getattr(engine._vault, "is_unlocked", False):
                    break
            try:
                engine._run_cli(["recv", "--item", iid, "--app", app_id, "--out", str(out_dir)], timeout=15.0)
            except Exception:
                pass
            finally:
                with engine._lock:
                    engine._burning_items.discard(iid)
        with engine._lock:
            if engine._closed_epoch == epoch and getattr(engine._vault, "is_unlocked", False):
                engine._persist_state()
    finally:
        with engine._lock:
            for iid in item_ids:
                engine._burning_items.discard(iid)
        _secure_delete_dir(out_dir)


def prune_inactive_devices_on_engine(
    engine: Any,
    *,
    app_id: str,
    force: bool = False,
    now_sec: int | None = None,
    pending_inbox_senders: set[str] | None = None,
) -> list[str]:
    if not getattr(engine._vault, "is_unlocked", False) or engine.bin_path is None:
        return []
    now_mono = time.monotonic()
    if not force and engine._last_device_prune_mono > 0.0 and (now_mono - engine._last_device_prune_mono) < INACTIVE_PRUNE_THROTTLE_SEC:
        return []
    engine._last_device_prune_mono = now_mono

    cur_sec = int(time.time() if now_sec is None else now_sec)
    if cur_sec < MIN_VALID_CLOCK_SEC or engine._has_active_session():
        return []

    try:
        cfg_dir = engine._ensure_hydrated()
        ks = engine._read_keystore_dict(cfg_dir)
        devices = ks.get("devices") if isinstance(ks.get("devices"), dict) else {}
        active_cards = {str(did): card for did, card in devices.items() if did and isinstance(card, dict) and not card.get("revoked", False)}
        if not active_cards:
            return []
        meta = engine._read_sync_meta(cfg_dir)
        if engine._resolve_relay_mode(ks, meta) == "builtin":
            return []
        last_map: dict[str, int] = {}
        for k, v in (meta.get("deviceLastTransferAt") or {}).items():
            with contextlib.suppress(TypeError, ValueError):
                last_map[str(k)] = int(v)

        meta_dirty = False
        candidates: list[str] = []
        for did, card in active_cards.items():
            if did not in last_map:
                paired_at = int(card.get("paired_at") or 0)
                max_note_ts = int(engine._vault.max_peer_sync_ts(did)) if hasattr(engine._vault, "max_peer_sync_ts") else 0
                last_map[did] = max(paired_at, max_note_ts, cur_sec)
                meta_dirty = True
                continue
            anchor_ts = int(last_map[did])
            if cur_sec > anchor_ts and (cur_sec - anchor_ts) >= INACTIVE_DEVICE_TTL_SEC:
                candidates.append(did)

        if meta_dirty:
            engine._write_sync_meta(cfg_dir, {"deviceLastTransferAt": last_map})
            engine._persist_state()
        if not candidates:
            return []

        if pending_inbox_senders is not None:
            blocked = {str(s).lower() for s in pending_inbox_senders if s}
        else:
            rc, _, inbox_data, err_obj = engine._run_cli(["inbox", "list", "--app", app_id], timeout=15.0)
            if rc != 0 or err_obj is not None:
                return []
            blocked = set()
            for entry in inbox_data or []:
                if isinstance(entry, dict):
                    minfo = extract_manifest_peer_info(entry.get("manifest"), fallback_ts=entry.get("created_at"))
                    if not minfo["isProfile"] and minfo["senderId"]:
                        blocked.add(minfo["senderId"].lower())

        pruned: list[str] = []
        for did in candidates:
            if did.lower() in blocked or engine._has_active_session():
                continue
            if engine.revoke_device(did).get("ok"):
                pruned.append(did)
        return pruned
    except Exception:
        return []


def push_note_on_engine(engine: Any, note_id: str, device_id: str = "") -> dict[str, Any]:
    if not note_id:
        return {"ok": False, "error": "请选择笔记"}
    if engine.bin_path is None:
        return {"ok": False, "error": "未检测到同步组件"}
    try:
        note = engine._vault.get_note(note_id)
    except FileNotFoundError:
        return {"ok": False, "error": "找不到该笔记"}

    dev_id = (device_id or "").strip()
    sync_meta = note.get("syncMeta") if isinstance(note.get("syncMeta"), dict) else {}
    peers = sync_meta.get("peers") if isinstance(sync_meta.get("peers"), dict) else {}
    targets: list[tuple[str, str, str]] = []
    if dev_id:
        pinfo = peers.get(dev_id) or {}
        targets.append((dev_id, str(pinfo.get("label") or ""), str(pinfo.get("platform") or "")))
    else:
        for pid, pinfo in peers.items():
            if pid and not pid.startswith("peer:") and isinstance(pinfo, dict):
                targets.append((pid, str(pinfo.get("label") or ""), str(pinfo.get("platform") or "")))
    if not targets:
        return {"ok": False, "error": "该笔记尚未关联设备"}

    pushed = uploaded_total = reused_total = 0
    last_err = ""
    latest_summary = None
    for pid, plabel, pplat in targets:
        res = engine.send_note(pid, note_id, peer_label=plabel, peer_platform=pplat)
        if res.get("ok"):
            pushed += 1
            uploaded_total += int(res.get("uploadedAssetCount") or 0)
            reused_total += int(res.get("reusedAssetCount") or 0)
            if res.get("summary"):
                latest_summary = res["summary"]
        else:
            last_err = str(res.get("error") or "发送失败")
    if pushed == 0:
        return {"ok": False, "error": last_err or "同步失败"}
    return {"ok": True, "pushedCount": pushed, "uploadedAssetCount": uploaded_total, "reusedAssetCount": reused_total, "summary": latest_summary}


def list_inbox_on_engine(engine: Any, app_id: str) -> dict[str, Any]:
    from .space_sync import process_inbox_entries_on_engine

    if engine.bin_path is None:
        return {"ok": False, "error": "未检测到同步组件"}
    init_res = engine._ensure_relay_initialized()
    if not init_res.get("ok"):
        return init_res
    try:
        rc, _, data, err_obj = engine._run_cli(["inbox", "list", "--app", app_id], timeout=25.0)
        if rc != 0 or err_obj is not None:
            return {"ok": False, "error": _map_sync_error(err_obj, "获取收件箱失败")}
        engine._persist_state()
        items, profile_iids = process_inbox_entries_on_engine(engine, data or [], allow_bg=False)
        if profile_iids:
            with engine._lock:
                ep = engine._closed_epoch
            t = threading.Thread(target=engine._burn_profile_items, args=(profile_iids, ep), daemon=True)
            t.start()
            t.join(timeout=1.5)
        return {"ok": True, "items": items}
    except PermissionError as exc:
        return {"ok": False, "error": str(exc)}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "刷新收件箱超时"}
    except Exception:
        return {"ok": False, "error": "获取收件箱失败"}


def pull_inbox_on_engine(engine: Any, app_id: str, item_id: str | None = None) -> dict[str, Any]:
    from .space_sync import is_legacy_pull_schema, is_space_schema

    if engine.bin_path is None:
        return {"ok": False, "error": "未检测到同步组件"}
    init_res = engine._ensure_relay_initialized()
    if not init_res.get("ok"):
        return init_res
    out_dir = Path(tempfile.mkdtemp(prefix=f"RunNote_pull_{os.getpid()}_"))
    with contextlib.suppress(OSError):
        os.chmod(out_dir, 0o700)
    try:
        engine._ensure_hydrated()
        args = ["inbox", "pull", "--app", app_id, "--out", str(out_dir)]
        args.extend(["--item", str(item_id).strip()] if (item_id and str(item_id).strip()) else ["--all"])
        rc, _, data, err_obj = engine._run_cli(args, timeout=120.0)
        if rc != 0 or err_obj is not None:
            return {"ok": False, "error": _map_sync_error(err_obj, "接收笔记失败")}
        imported: list[dict[str, Any]] = []
        for item in data or []:
            if not isinstance(item, dict):
                continue
            manifest = item.get("manifest") if isinstance(item.get("manifest"), dict) else {}
            schema = str(manifest.get("schema") or "").strip()
            if is_space_schema(schema) or is_legacy_pull_schema(schema):
                continue
            minfo = engine._observe_verified_manifest(
                manifest, is_note_transfer=not bool(extract_manifest_peer_info(manifest)["isProfile"])
            )
            if minfo["isProfile"]:
                inline = manifest.get("inline_payload") if isinstance(manifest.get("inline_payload"), dict) else {}
                if str(inline.get("op") or "").strip() == "device_unpair" and minfo["senderId"]:
                    claimed = str(inline.get("deviceId") or "").strip().lower()
                    if not claimed or claimed == minfo["senderId"].lower():
                        engine.revoke_device(minfo["senderId"], notify_peer=False)
                continue
            imported.extend(engine._import_pulled_parcel(manifest, item.get("files") or []))
        engine._persist_state()
        return {"ok": True, "imported": imported, "count": len(imported)}
    except PermissionError as exc:
        return {"ok": False, "error": str(exc)}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "接收笔记超时"}
    except Exception:
        return {"ok": False, "error": "接收笔记失败"}
    finally:
        _secure_delete_dir(out_dir)


def handle_session_message_on_engine(engine: Any, sess: Any, msg: dict[str, Any]) -> None:
    mtype = msg.get("type")
    if mtype == "event":
        ev_name = str(msg.get("event") or "")
        if ev_name == "offer_ready":
            pair_uri, display_code = str(msg.get("pair_uri") or ""), str(msg.get("display_code") or "")
            qr_target = pair_uri or display_code
            qr_svg = ""
            if qr_target:
                with contextlib.suppress(Exception):
                    qr_svg = generate_qr_svg(qr_target)
            with sess.lock:
                sess.uri, sess.code, sess.qr_svg = pair_uri, display_code, qr_svg
                sess.expires_at, sess.state = int(msg.get("expires_at") or 0), "waiting"
                sess.ready_event.set()
        elif ev_name == "sas_ready":
            with sess.lock:
                sess.sas = str(msg.get("sas") or "")
                sess.role = sess.role or "responder"
                sess.state = "awaiting_sas"
                sess.ready_event.set()
        elif ev_name == "awaiting_sas":
            role = str(msg.get("role") or "")
            auto_ack = False
            with sess.lock:
                if msg.get("sas"):
                    sess.sas = str(msg.get("sas") or "")
                if role:
                    sess.role = role
                eff_role = sess.role
                sess.state = "awaiting_sas"
                if eff_role == "responder" and not sess.responder_acked:
                    sess.responder_acked = auto_ack = True
                elif eff_role == "initiator":
                    sess.sas_attempts += 1
                sess.ready_event.set()
            if auto_ack and sess.proc is not None and sess.proc.poll() is None and sess.proc.stdin is not None and not sess.proc.stdin.closed:
                with contextlib.suppress(OSError):
                    sess.proc.stdin.write("y\n")
                    sess.proc.stdin.flush()
        elif ev_name == "transfer_progress":
            with sess.lock:
                sess.transfer_stage = str(msg.get("stage") or "transferring")
                sess.bytes_done = int(msg.get("bytes_done") or 0)
                sess.bytes_total = int(msg.get("bytes_total") or 0)
                if sess.kind == "recv" and sess.state in ("waiting", "awaiting_sas"):
                    sess.state = "receiving"
                elif sess.kind == "oneshot" and sess.state in ("waiting", "awaiting_sas"):
                    sess.state = "sending"
    elif mtype == "result":
        data = msg.get("data")
        imported: list[dict[str, Any]] = []
        if sess.kind == "recv" and isinstance(data, dict):
            manifest = data.get("manifest")
            minfo = engine._observe_verified_manifest(manifest, is_note_transfer=not bool(extract_manifest_peer_info(manifest)["isProfile"]))
            if not minfo["isProfile"]:
                try:
                    imported = engine._import_pulled_parcel(manifest, data.get("files") or [])
                except Exception as exc:
                    with sess.lock:
                        sess.state = "failed"
                        sess.error = redact_secrets(str(exc)) or "导入笔记失败"
                        sess.ready_event.set()
                    return
        elif sess.kind in ("pair_offer", "pair_accept") and isinstance(data, dict) and data.get("device_id"):
            pts = int(data.get("paired_at") or int(time.time()))
            engine._record_peer_activity(str(data["device_id"]), transfer_ts=pts, label_ts=pts)
        with sess.lock:
            sess.result = data
            if sess.kind in ("pair_offer", "pair_accept"):
                if isinstance(data, dict):
                    sess.device = {
                        "id": str(data.get("device_id") or ""),
                        "label": str(data.get("label") or ""),
                        "platform": str(data.get("platform") or ""),
                        "createdAt": _ts_to_iso(data.get("paired_at")),
                    }
                if sess.kind == "pair_offer" and sess.pending_note_id:
                    sess.state = sess.phase = "sending"
                else:
                    sess.state = "paired"
            elif sess.kind == "oneshot":
                sess.state = "sent"
            elif sess.kind == "recv":
                sess.state, sess.imported = "received", imported
            sess.ready_event.set()
    elif mtype == "error":
        err_obj = msg.get("error") if isinstance(msg.get("error"), dict) else None
        with sess.lock:
            if sess.state != "cancelled":
                sess.state = "failed"
                sess.error = _map_sync_error(err_obj, "操作失败")
            sess.ready_event.set()


def serialize_session_dict(sess: Any) -> dict[str, Any]:
    with sess.lock:
        payload: dict[str, Any] = {
            "ok": sess.state != "failed", "sessionId": sess.session_id, "kind": sess.kind, "mode": sess.mode,
            "state": sess.state, "phase": sess.phase, "noteId": sess.pending_note_id, "uri": sess.uri,
            "code": sess.code, "qrSvg": sess.qr_svg, "expiresAt": sess.expires_at, "sas": sess.sas,
            "role": sess.role, "sasAttempts": sess.sas_attempts, "transferStage": sess.transfer_stage,
            "bytesDone": sess.bytes_done, "bytesTotal": sess.bytes_total,
            "peerLabel": str((sess.device or {}).get("label") or ""), "device": sess.device,
            "imported": list(sess.imported), "count": len(sess.imported),
        }
        if sess.sent_summary is not None:
            payload["summary"] = sess.sent_summary
        if sess.result is not None and sess.kind == "oneshot":
            payload["result"] = sess.result
        if sess.error:
            payload["error"] = sess.error
        return payload
