"""Mutual encrypted note fetching (`runnote.pull.v1`) and lock-safe background inbox watcher."""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from ..qr_codec import SYNCTOOL_PROFILE_SCHEMA, _map_sync_error, _secure_delete_dir, _ts_to_iso
from .sync_devices import is_active_paired_device_on_engine
from .sync_relay import SYNCTOOL_APP_ID, SYNCTOOL_PULL_SCHEMA, _CREATE_NO_WINDOW

MAX_PULL_BATCH = 50
PULL_REQ_MAX_AGE_SEC = 300


def is_pull_control_schema(schema: Any) -> bool:
    return str(schema or "").strip().lower() == SYNCTOOL_PULL_SCHEMA


def _burn_item_cli(engine: Any, item_id: str, out_dir: Path, *, allow_bg: bool = False) -> tuple[bool, dict[str, Any] | None]:
    rc, _, data, err_obj = engine._run_cli(
        ["recv", "--item", item_id, "--app", SYNCTOOL_APP_ID, "--out", str(out_dir)],
        timeout=30.0,
        allow_bg=allow_bg,
    )
    return (True, data) if (rc == 0 and err_obj is None and isinstance(data, dict)) else (False, None)


def _send_pull_frame(
    engine: Any,
    target_device_id: str,
    inline_payload: dict[str, Any],
    *,
    extra_files: list[tuple[Path, str]] | None = None,
    allow_bg: bool = False,
) -> tuple[bool, dict[str, Any] | None]:
    stage_dir = Path(tempfile.mkdtemp(prefix=f"RunNote_pull_{os.getpid()}_"))
    try:
        with contextlib.suppress(OSError):
            os.chmod(stage_dir, 0o700)
        meta_file = stage_dir / "pull_meta.json"
        meta_file.write_text(json.dumps(inline_payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        args = ["send", "--to", target_device_id, "--mode", "spool", "--schema", SYNCTOOL_PULL_SCHEMA, "--inline-json", str(meta_file)]
        for fpath, role in extra_files or []:
            args.extend(["--file", f"{fpath}:{role}"])
        rc, _, _, err_obj = engine._run_cli(args, timeout=30.0, allow_bg=allow_bg)
        return (True, None) if (rc == 0 and err_obj is None) else (False, err_obj)
    except Exception:
        return False, {"code": "ERR_RELAY_UNREACHABLE"}
    finally:
        _secure_delete_dir(stage_dir)


def _is_fresh_req(inline: dict[str, Any]) -> bool:
    req_ts = int(inline.get("requestedAt") or 0)
    return req_ts <= 0 or (int(time.time()) - req_ts) <= PULL_REQ_MAX_AGE_SEC


def _handle_catalog_req(engine: Any, sender_id: str, inline: dict[str, Any], *, allow_bg: bool) -> None:
    req_id = str(inline.get("reqId") or "").strip()[:64]
    if not req_id or not _is_fresh_req(inline) or not hasattr(engine._vault, "bg_list_pullable_catalog"):
        return
    try:
        notes = engine._vault.bg_list_pullable_catalog()
    except Exception:
        return
    cfg_dir = engine._ensure_hydrated(allow_bg=allow_bg)
    ks, meta = engine._read_keystore_dict(cfg_dir), engine._read_sync_meta(cfg_dir)
    local_id = str(meta.get("deviceId") or ks.get("device_id") or "").strip().lower()
    local_label = str(ks.get("local_label") or meta.get("deviceLabel") or "润记桌面端").strip()
    blob_dir = Path(tempfile.mkdtemp(prefix=f"RunNote_pull_{os.getpid()}_"))
    try:
        with contextlib.suppress(OSError):
            os.chmod(blob_dir, 0o700)
        cat_file = blob_dir / "catalog.json"
        cat_doc = {"version": 1, "reqId": req_id, "deviceId": local_id, "deviceLabel": local_label, "notes": notes}
        cat_file.write_text(json.dumps(cat_doc, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        ok, err_obj = _send_pull_frame(
            engine,
            sender_id,
            {"op": "catalog_resp", "reqId": req_id, "respondedAt": int(time.time()), "noteCount": len(notes)},
            extra_files=[(cat_file, "catalog")],
            allow_bg=allow_bg,
        )
        if not ok and isinstance(err_obj, dict) and str(err_obj.get("code") or "") == "ERR_UNAUTHORIZED_TOKEN":
            engine.handle_peer_token_revoked(sender_id, allow_bg=allow_bg)
    finally:
        _secure_delete_dir(blob_dir)


def _handle_note_req(engine: Any, sender_id: str, inline: dict[str, Any], *, allow_bg: bool) -> None:
    req_id = str(inline.get("reqId") or "").strip()[:64]
    raw_ids = inline.get("noteIds")
    if not req_id or not isinstance(raw_ids, list) or not _is_fresh_req(inline):
        return
    note_ids = [str(nid).strip() for nid in raw_ids if str(nid).strip()][:MAX_PULL_BATCH]
    if not note_ids:
        return
    sent_count = skipped_count = 0
    bg_mode = not getattr(engine._vault, "is_unlocked", False)
    for nid in note_ids:
        if not is_active_paired_device_on_engine(engine, sender_id, allow_bg=allow_bg):
            break
        try:
            if hasattr(engine._vault, "bg_get_pullable_note"):
                engine._vault.bg_get_pullable_note(nid)
        except Exception:
            skipped_count += 1
            continue
        res = engine.send_note(sender_id, nid, pull_req_id=req_id, bg_read_mode=bg_mode)
        if res.get("ok"):
            sent_count += 1
        elif res.get("code") == "PEER_UNPAIRED":
            return
        else:
            skipped_count += 1
    _send_pull_frame(
        engine,
        sender_id,
        {"op": "pull_done", "reqId": req_id, "sentCount": sent_count, "skippedCount": skipped_count, "respondedAt": int(time.time())},
        allow_bg=allow_bg,
    )


def _extract_catalog_from_recv_data(data: dict[str, Any]) -> dict[str, Any] | None:
    for fstr in (data.get("files") if isinstance(data.get("files"), list) else []):
        fpath = Path(fstr)
        if fpath.is_file() and fpath.name.endswith(".json"):
            with contextlib.suppress(Exception):
                parsed = json.loads(fpath.read_text(encoding="utf-8"))
                if isinstance(parsed, dict) and isinstance(parsed.get("notes"), list):
                    return parsed
    return None


def _dispatch_pull_frame(engine: Any, iid: str, sender_id: str, sender: dict[str, Any], inline: dict[str, Any], *, allow_bg: bool) -> None:
    with engine._lock:
        if iid in engine._processing_pull_items:
            return
        engine._processing_pull_items.add(iid)
    out_dir = Path(tempfile.mkdtemp(prefix=f"RunNote_pull_{os.getpid()}_"))
    try:
        with contextlib.suppress(OSError):
            os.chmod(out_dir, 0o700)
        ok_burn, recv_data = _burn_item_cli(engine, iid, out_dir, allow_bg=allow_bg)
        if not ok_burn or not sender_id or not is_active_paired_device_on_engine(engine, sender_id, allow_bg=allow_bg):
            return
        op = str(inline.get("op") or "").strip()
        if op == "catalog_req":
            _handle_catalog_req(engine, sender_id, inline, allow_bg=allow_bg)
        elif op == "note_req":
            _handle_note_req(engine, sender_id, inline, allow_bg=allow_bg)
        elif op == "catalog_resp":
            req_id = str(inline.get("reqId") or "").strip()
            cat_doc = _extract_catalog_from_recv_data(recv_data or {})
            if req_id and cat_doc is not None:
                with engine._pull_lock:
                    expected_dev = engine._pull_catalog_targets.get(req_id, "")
                    if not expected_dev or expected_dev == sender_id:
                        engine._pull_catalogs[req_id] = {
                            "senderId": sender_id,
                            "deviceLabel": str(cat_doc.get("deviceLabel") or sender.get("label") or "已配对设备"),
                            "notes": cat_doc.get("notes") or [],
                        }
                        if (ev := engine._pull_catalog_events.get(req_id)) is not None:
                            ev.set()
        elif op == "pull_done":
            req_id = str(inline.get("reqId") or "").strip()
            if req_id:
                with engine._pull_lock:
                    expected_dev = engine._active_note_pulls.get(req_id, "") if isinstance(engine._active_note_pulls, dict) else ""
                    if not expected_dev or expected_dev == sender_id:
                        engine._pull_done_meta[req_id] = {
                            "senderId": sender_id,
                            "sentCount": int(inline.get("sentCount") or 0),
                            "skippedCount": int(inline.get("skippedCount") or 0),
                        }
                        if (ev := engine._pull_done_events.get(req_id)) is not None:
                            ev.set()
    finally:
        with engine._lock:
            engine._processing_pull_items.discard(iid)
        _secure_delete_dir(out_dir)


def process_inbox_entries_on_engine(
    engine: Any,
    raw_entries: list[dict[str, Any]],
    *,
    allow_bg: bool = False,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Process `device_unpair`, `device_rename`, `runnote.pull.v1`, and active `pullReqId` notes."""
    user_items: list[dict[str, Any]] = []
    profile_burn_ids: list[str] = []
    for entry in raw_entries or []:
        if not isinstance(entry, dict):
            continue
        iid = str(entry.get("item_id") or "").strip()
        manifest = entry.get("manifest") if isinstance(entry.get("manifest"), dict) else {}
        schema = str(manifest.get("schema") or "").strip()
        sender = manifest.get("sender") if isinstance(manifest.get("sender"), dict) else {}
        sender_id = str(sender.get("device_id") or "").strip().lower()
        inline = manifest.get("inline_payload") if isinstance(manifest.get("inline_payload"), dict) else {}

        if schema == SYNCTOOL_PROFILE_SCHEMA:
            if str(inline.get("op") or "").strip() == "device_unpair":
                claimed_id = str(inline.get("deviceId") or "").strip().lower()
                if sender_id and (not claimed_id or claimed_id == sender_id):
                    if iid:
                        out_dir = Path(tempfile.mkdtemp(prefix=f"RunNote_burn_{os.getpid()}_"))
                        try:
                            _burn_item_cli(engine, iid, out_dir, allow_bg=allow_bg)
                        finally:
                            _secure_delete_dir(out_dir)
                    engine.revoke_device(sender_id, notify_peer=False, allow_bg=allow_bg)
                continue
            engine._observe_verified_manifest(manifest, fallback_ts=entry.get("created_at"), is_note_transfer=False, allow_bg=allow_bg)
            if iid:
                with engine._lock:
                    if iid not in engine._burning_items:
                        engine._burning_items.add(iid)
                        profile_burn_ids.append(iid)
            continue

        if is_pull_control_schema(schema):
            if iid:
                _dispatch_pull_frame(engine, iid, sender_id, sender, inline, allow_bg=allow_bg)
            continue

        pull_req_id = str(inline.get("pullReqId") or "").strip()
        if pull_req_id and getattr(engine._vault, "is_unlocked", False):
            with engine._pull_lock:
                if isinstance(engine._active_note_pulls, dict):
                    expected_dev = engine._active_note_pulls.get(pull_req_id, "")
                    is_active_pull = bool(expected_dev) and (not sender_id or expected_dev == sender_id)
                else:
                    is_active_pull = pull_req_id in engine._active_note_pulls
            if is_active_pull and iid:
                with engine._lock:
                    if iid in engine._processing_pull_items:
                        continue
                    engine._processing_pull_items.add(iid)
                out_dir = Path(tempfile.mkdtemp(prefix=f"RunNote_pull_{os.getpid()}_"))
                try:
                    ok_burn, recv_data = _burn_item_cli(engine, iid, out_dir, allow_bg=False)
                    if ok_burn and recv_data:
                        mf = recv_data.get("manifest") or manifest
                        engine._observe_verified_manifest(mf, is_note_transfer=True)
                        imp = engine._import_pulled_parcel(mf, recv_data.get("files") or [])
                        with engine._pull_lock:
                            engine._pull_imported.setdefault(pull_req_id, []).extend(imp)
                            if (ev := engine._pull_done_events.get(pull_req_id)) is not None and pull_req_id in engine._pull_done_meta:
                                ev.set()
                finally:
                    with engine._lock:
                        engine._processing_pull_items.discard(iid)
                    _secure_delete_dir(out_dir)
                continue

        minfo = engine._observe_verified_manifest(manifest, fallback_ts=entry.get("created_at"), is_note_transfer=False, allow_bg=allow_bg)
        user_items.append({
            "itemId": iid,
            "title": str(inline.get("title") or "未命名笔记"),
            "noteType": str(inline.get("noteType") or "text"),
            "senderDeviceId": str(sender.get("device_id") or ""),
            "senderLabel": str(minfo.get("effectiveLabel") or sender.get("label") or "已配对设备"),
            "createdAt": _ts_to_iso(entry.get("created_at") or manifest.get("created_at")),
            "size": int(entry.get("total_bytes") or 0),
        })
    return user_items, profile_burn_ids


def poll_inbox_controls_on_engine(engine: Any, *, allow_bg: bool = False) -> list[dict[str, Any]]:
    if engine.bin_path is None or not engine._ensure_relay_initialized(allow_bg=allow_bg).get("ok"):
        return []
    rc, _, data, err_obj = engine._run_cli(["inbox", "list", "--app", SYNCTOOL_APP_ID], timeout=25.0, allow_bg=allow_bg)
    if rc != 0 or err_obj is not None:
        return []
    engine._persist_state(allow_bg=allow_bg)
    user_items, profile_iids = process_inbox_entries_on_engine(engine, data or [], allow_bg=allow_bg)
    if profile_iids:
        with engine._lock:
            ep = engine._closed_epoch
        engine._burn_profile_items(profile_iids, ep)
    return user_items


def fetch_peer_catalog_on_engine(engine: Any, device_id: str, *, timeout_sec: float = 18.0) -> dict[str, Any]:
    dev_id = (device_id or "").strip().lower()
    if not dev_id:
        return {"ok": False, "error": "请选择已配对设备"}
    if engine.bin_path is None:
        return {"ok": False, "error": "未检测到同步组件"}
    init_res = engine._ensure_relay_initialized()
    if not init_res.get("ok"):
        return init_res
    if not is_active_paired_device_on_engine(engine, dev_id):
        return {"ok": False, "code": "DEVICE_UNTRUSTED", "error": "设备未配对或已被移除"}

    req_id = uuid.uuid4().hex[:24]
    ev = threading.Event()
    with engine._pull_lock:
        engine._pull_catalog_events[req_id] = ev
        engine._pull_catalog_targets[req_id] = dev_id
        engine._pull_catalogs.pop(req_id, None)
    try:
        ok, err_obj = _send_pull_frame(engine, dev_id, {"op": "catalog_req", "reqId": req_id, "requestedAt": int(time.time())})
        if not ok:
            if isinstance(err_obj, dict) and str(err_obj.get("code") or "") == "ERR_UNAUTHORIZED_TOKEN":
                engine.handle_peer_token_revoked(dev_id)
                return {"ok": False, "code": "PEER_UNPAIRED", "error": "对方已解除配对，请重新配对"}
            return {"ok": False, "error": _map_sync_error(err_obj, "请求对方目录失败")}

        deadline = time.monotonic() + max(2.0, float(timeout_sec))
        while time.monotonic() < deadline:
            if ev.wait(timeout=1.1):
                break
            if not getattr(engine._vault, "is_unlocked", False):
                return {"ok": False, "error": "请先解锁润记"}
            poll_inbox_controls_on_engine(engine, allow_bg=False)
            with engine._pull_lock:
                if req_id in engine._pull_catalogs:
                    break

        with engine._pull_lock:
            resp = engine._pull_catalogs.pop(req_id, None)
        if resp is None:
            return {"ok": False, "code": "PEER_OFFLINE", "error": "对方未在线或未启动润记"}

        local_by_id = {str(e.get("id") or ""): e for e in engine._vault.list_notes() if e.get("id")}
        enriched: list[dict[str, Any]] = []
        for item in resp.get("notes") or []:
            if not isinstance(item, dict) or not str(item.get("id") or "").strip():
                continue
            nid, r_hash = str(item["id"]).strip(), str(item.get("contentHash") or "")
            r_upd, r_rev = str(item.get("updatedAt") or ""), int(item.get("rev") or 1)
            loc = local_by_id.get(nid)
            if loc is None:
                sync_state = "new"
            elif (
                (r_hash and str(loc.get("contentHash") or "") == r_hash)
                or (
                    r_hash
                    and any(
                        str(p.get("lastSyncedHash") or "") == r_hash or str(p.get("peerLastHash") or "") == r_hash
                        for p in (loc.get("syncedPeers") or [])
                        if isinstance(p, dict)
                    )
                )
                or (r_upd and str(loc.get("updatedAt") or "") == r_upd and int(loc.get("rev") or 1) == r_rev)
            ):
                sync_state = "synced"
            else:
                sync_state = "updated"
            enriched.append({
                "id": nid, "title": str(item.get("title") or "无标题"), "type": str(item.get("type") or "text"),
                "updatedAt": r_upd, "rev": r_rev, "contentHash": r_hash,
                "tags": item.get("tags") if isinstance(item.get("tags"), list) else [], "syncState": sync_state,
            })
        return {"ok": True, "deviceId": dev_id, "deviceLabel": str(resp.get("deviceLabel") or "已配对设备"), "notes": enriched}
    finally:
        with engine._pull_lock:
            engine._pull_catalog_events.pop(req_id, None)
            engine._pull_catalog_targets.pop(req_id, None)
            engine._pull_catalogs.pop(req_id, None)


def pull_peer_notes_on_engine(engine: Any, device_id: str, note_ids: list[str], *, timeout_sec: float = 45.0) -> dict[str, Any]:
    dev_id = (device_id or "").strip().lower()
    clean_ids = list(dict.fromkeys(str(n).strip() for n in (note_ids or []) if str(n).strip()))[:MAX_PULL_BATCH]
    if not dev_id:
        return {"ok": False, "error": "请选择已配对设备"}
    if not clean_ids:
        return {"ok": False, "error": "请选择要获取的笔记"}
    if engine.bin_path is None:
        return {"ok": False, "error": "未检测到同步组件"}
    init_res = engine._ensure_relay_initialized()
    if not init_res.get("ok"):
        return init_res
    if not is_active_paired_device_on_engine(engine, dev_id):
        return {"ok": False, "code": "DEVICE_UNTRUSTED", "error": "设备未配对或已被移除"}

    req_id = uuid.uuid4().hex[:24]
    ev = threading.Event()
    with engine._pull_lock:
        engine._active_note_pulls[req_id] = dev_id
        engine._pull_done_events[req_id] = ev
        engine._pull_done_meta.pop(req_id, None)
        engine._pull_imported[req_id] = []
    try:
        ok, err_obj = _send_pull_frame(engine, dev_id, {"op": "note_req", "reqId": req_id, "noteIds": clean_ids, "requestedAt": int(time.time())})
        if not ok:
            if isinstance(err_obj, dict) and str(err_obj.get("code") or "") == "ERR_UNAUTHORIZED_TOKEN":
                engine.handle_peer_token_revoked(dev_id)
                return {"ok": False, "code": "PEER_UNPAIRED", "error": "对方已解除配对，请重新配对"}
            return {"ok": False, "error": _map_sync_error(err_obj, "获取笔记失败")}

        deadline = time.monotonic() + max(5.0, float(timeout_sec))
        while time.monotonic() < deadline:
            ev.wait(timeout=1.2)
            ev.clear()
            if not getattr(engine._vault, "is_unlocked", False):
                return {"ok": False, "error": "请先解锁润记"}
            poll_inbox_controls_on_engine(engine, allow_bg=False)
            with engine._pull_lock:
                done = engine._pull_done_meta.get(req_id)
                if done is not None and len(engine._pull_imported.get(req_id) or []) >= int(done.get("sentCount") or 0):
                    break

        with engine._pull_lock:
            imported = list(engine._pull_imported.pop(req_id, []))
            done = engine._pull_done_meta.pop(req_id, None)
        if done is None and not imported:
            return {"ok": False, "code": "PEER_OFFLINE", "error": "获取超时，对方可能已离线"}
        return {"ok": True, "imported": imported, "count": len(imported), "skippedCount": int((done or {}).get("skippedCount") or 0)}
    finally:
        with engine._pull_lock:
            engine._active_note_pulls.pop(req_id, None)
            engine._pull_done_events.pop(req_id, None)
            engine._pull_done_meta.pop(req_id, None)
            engine._pull_imported.pop(req_id, None)


def run_bg_inbox_watcher_loop(engine: Any, stop_event: threading.Event, watch_epoch: int) -> None:
    """Background SSE `synctool inbox watch` daemon (stays active across UI lock when paired)."""
    backoff = 2.0
    while not stop_event.is_set():
        with engine._lock:
            if engine._bg_watch_epoch != watch_epoch:
                return
        if not engine._can_access_sync_state() or not engine.has_bg_sync_targets() or engine.bin_path is None:
            return
        with contextlib.suppress(Exception):
            items = poll_inbox_controls_on_engine(engine, allow_bg=True)
            engine._notify_inbox_badge(len(items))

        proc: subprocess.Popen[str] | None = None
        try:
            cfg_dir = engine._ensure_hydrated(allow_bg=True)
            cmd = engine._build_cmd(engine.bin_path, cfg_dir, ["inbox", "watch", "--app", SYNCTOOL_APP_ID])
            proc = subprocess.Popen(
                cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
                env=engine._build_env(cfg_dir), creationflags=_CREATE_NO_WINDOW,
            )
            with engine._lock:
                if stop_event.is_set() or engine._bg_watch_epoch != watch_epoch:
                    with contextlib.suppress(Exception):
                        proc.terminate()
                    return
                engine._bg_watch_proc = proc
            backoff = 2.0
            if proc.stdout is not None:
                for raw_line in proc.stdout:
                    if stop_event.is_set():
                        break
                    with contextlib.suppress(json.JSONDecodeError):
                        msg = json.loads(raw_line.strip())
                        if isinstance(msg, dict) and msg.get("type") == "event" and msg.get("event") == "new_item":
                            with contextlib.suppress(Exception):
                                items = poll_inbox_controls_on_engine(engine, allow_bg=True)
                                engine._notify_inbox_badge(len(items))
            with contextlib.suppress(Exception):
                proc.wait(timeout=2.0)
        except Exception:
            pass
        finally:
            if proc is not None:
                with engine._lock:
                    if engine._bg_watch_proc is proc:
                        engine._bg_watch_proc = None
                with contextlib.suppress(Exception):
                    if proc.poll() is None:
                        proc.terminate()
                        proc.wait(timeout=1.5)
                engine._close_proc_pipes(proc)

        if stop_event.wait(timeout=backoff):
            return
        backoff = min(30.0, backoff * 1.8)
