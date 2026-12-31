"""Mutual encrypted note fetching (`runnote.pull.v1` + `note_batch`) and lock-safe background inbox watcher."""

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
from .peer_pull_batch import (
    enrich_catalog_notes,
    extract_catalog_from_recv_data,
    import_note_batch_into_vault,
    poll_wait_step,
    record_pull_diag,
    record_pull_timing,
    send_catalog_response,
    send_note_batch_response,
)
from .sync_devices import is_active_paired_device_on_engine
from .sync_relay import SYNCTOOL_APP_ID, SYNCTOOL_PULL_SCHEMA, _CREATE_NO_WINDOW

MAX_PULL_BATCH = 50
PULL_REQ_MAX_AGE_SEC = 300
_TRANSIENT_CODES = {"ERR_RELAY_UNREACHABLE", "ERR_PIPE_PEER_TIMEOUT", "ERR_STREAM_TRUNCATED"}


def is_pull_control_schema(schema: Any) -> bool:
    return str(schema or "").strip().lower() == SYNCTOOL_PULL_SCHEMA


def _burn_item_cli(engine: Any, item_id: str, out_dir: Path, *, allow_bg: bool = False) -> tuple[bool, dict[str, Any] | None]:
    rc, _, data, err_obj = engine._run_cli(
        ["recv", "--item", item_id, "--app", SYNCTOOL_APP_ID, "--out", str(out_dir)],
        timeout=60.0,
        allow_bg=allow_bg,
    )
    if rc == 0 and err_obj is None and isinstance(data, dict):
        return True, data
    code = str(err_obj.get("code") or "") if isinstance(err_obj, dict) else ""
    record_pull_diag("PULL-BURN-ERR", f"rc={rc} code={code or 'unknown'}", ok=False)
    return False, None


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

        last_err: dict[str, Any] | None = None
        for attempt in range(2):
            try:
                rc, _, _, err_obj = engine._run_cli(args, timeout=35.0, allow_bg=allow_bg)
                if rc == 0 and err_obj is None:
                    return True, None
                last_err = err_obj
                code = str(err_obj.get("code") or "") if isinstance(err_obj, dict) else ""
                if attempt == 0 and (code in _TRANSIENT_CODES or not code):
                    time.sleep(0.5)
                    continue
                return False, last_err
            except subprocess.TimeoutExpired:
                last_err = {"code": "ERR_RELAY_UNREACHABLE"}
                if attempt == 0:
                    time.sleep(0.5)
                    continue
                return False, last_err
            except Exception:
                return False, {"code": "ERR_RELAY_UNREACHABLE"}
        return False, last_err or {"code": "ERR_RELAY_UNREACHABLE"}
    finally:
        _secure_delete_dir(stage_dir)


def _is_fresh_req(inline: dict[str, Any]) -> bool:
    req_ts = int(inline.get("requestedAt") or 0)
    return req_ts <= 0 or (int(time.time()) - req_ts) <= PULL_REQ_MAX_AGE_SEC


def _handle_catalog_req(engine: Any, sender_id: str, inline: dict[str, Any], *, allow_bg: bool) -> None:
    req_id = str(inline.get("reqId") or "").strip()[:64]
    if req_id and _is_fresh_req(inline):
        send_catalog_response(engine, sender_id, req_id, allow_bg=allow_bg, send_frame_fn=_send_pull_frame)


def _handle_note_req(engine: Any, sender_id: str, inline: dict[str, Any], *, allow_bg: bool) -> None:
    req_id, raw_ids = str(inline.get("reqId") or "").strip()[:64], inline.get("noteIds")
    if not req_id or not isinstance(raw_ids, list) or not _is_fresh_req(inline):
        return
    note_ids = list(dict.fromkeys(str(nid).strip() for nid in raw_ids if str(nid).strip()))[:MAX_PULL_BATCH]
    if note_ids:
        send_note_batch_response(engine, sender_id, req_id, note_ids, allow_bg=allow_bg, send_frame_fn=_send_pull_frame, is_paired_fn=is_active_paired_device_on_engine)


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
            cat_doc = extract_catalog_from_recv_data(recv_data or {})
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
        elif op == "note_batch":
            req_id = str(inline.get("reqId") or "").strip()
            with engine._pull_lock:
                expected_dev = engine._active_note_pulls.get(req_id, "") if isinstance(engine._active_note_pulls, dict) else ""
                is_active = bool(req_id and getattr(engine._vault, "is_unlocked", False) and expected_dev and expected_dev == sender_id)
            if not is_active:
                record_pull_diag("PULL-BATCH-DROP", f"req={req_id[:8]} active={bool(expected_dev)} unlocked={bool(getattr(engine._vault, 'is_unlocked', False))}", ok=False)
                return
            mf = (recv_data or {}).get("manifest") or {"sender": sender}
            engine._observe_verified_manifest(mf, is_note_transfer=True)
            imp = import_note_batch_into_vault(engine, sender_id, sender, recv_data or {})
            is_final = bool(inline.get("isFinal"))
            record_pull_diag("PULL-BATCH-OK", f"req={req_id[:8]} got={len(imp)} final={is_final}", ok=True)
            with engine._pull_lock:
                engine._pull_imported.setdefault(req_id, []).extend(imp)
                if is_final:
                    engine._pull_done_meta[req_id] = {
                        "senderId": sender_id,
                        "sentCount": int(inline.get("sentCount") or len(engine._pull_imported.get(req_id) or [])),
                        "skippedCount": int(inline.get("skippedCount") or 0),
                        "isFinalBatch": True,
                    }
                if (ev := engine._pull_done_events.get(req_id)) is not None:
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
                            "error": str(inline.get("error") or "").strip(),
                        }
                        if (ev := engine._pull_done_events.get(req_id)) is not None:
                            ev.set()
    except Exception as exc:
        record_pull_diag("PULL-DISPATCH-ERR", f"op={str(inline.get('op') or '')} err={type(exc).__name__}:{exc}", ok=False)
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
    """Process `device_unpair`, `device_rename`, `runnote.pull.v1`, and `pullReqId` parcels (never leaking pull parcels into user inbox)."""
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

        # Any parcel tagged with `pullReqId` is a peer-pull response and MUST NEVER enter user-facing "待接收"!
        pull_req_id = str(inline.get("pullReqId") or "").strip()
        if pull_req_id:
            if not iid:
                continue
            with engine._lock:
                if iid in engine._processing_pull_items:
                    continue
                engine._processing_pull_items.add(iid)
            out_dir = Path(tempfile.mkdtemp(prefix=f"RunNote_pull_{os.getpid()}_"))
            try:
                ok_burn, recv_data = _burn_item_cli(engine, iid, out_dir, allow_bg=allow_bg)
                if ok_burn and recv_data and getattr(engine._vault, "is_unlocked", False):
                    with engine._pull_lock:
                        expected_dev = engine._active_note_pulls.get(pull_req_id, "") if isinstance(engine._active_note_pulls, dict) else ""
                        is_active = bool(expected_dev) and (not sender_id or expected_dev == sender_id)
                    if is_active:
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
    raw_entries = data or []
    user_items, profile_iids = process_inbox_entries_on_engine(engine, raw_entries, allow_bg=allow_bg)
    if raw_entries:
        engine._persist_state(allow_bg=allow_bg)
    if profile_iids:
        with engine._lock:
            ep = engine._closed_epoch
        engine._burn_profile_items(profile_iids, ep)
    return user_items


def _bg_watcher_alive(engine: Any) -> bool:
    t = getattr(engine, "_bg_watch_thread", None)
    return bool(t is not None and t.is_alive() and getattr(engine, "_bg_watch_proc", None) is not None)


def _is_pull_finished(engine: Any, req_id: str) -> bool:
    with engine._pull_lock:
        done = engine._pull_done_meta.get(req_id)
        return bool(done is not None and (done.get("isFinalBatch") or done.get("error") or len(engine._pull_imported.get(req_id) or []) >= int(done.get("sentCount") or 0)))


def _check_pull_ready(engine: Any, dev_id: str) -> dict[str, Any] | None:
    if engine.bin_path is None:
        return {"ok": False, "error": "未检测到同步组件"}
    init_res = engine._ensure_relay_initialized()
    if not init_res.get("ok"):
        return init_res
    if not is_active_paired_device_on_engine(engine, dev_id):
        return {"ok": False, "code": "DEVICE_UNTRUSTED", "error": "设备未配对或已被移除"}
    return None


def fetch_peer_catalog_on_engine(engine: Any, device_id: str, *, timeout_sec: float = 25.0) -> dict[str, Any]:
    dev_id = (device_id or "").strip().lower()
    if not dev_id:
        return {"ok": False, "error": "请选择已配对设备"}
    if (err := _check_pull_ready(engine, dev_id)) is not None:
        return err

    req_id = uuid.uuid4().hex[:24]
    ev = threading.Event()
    with engine._pull_lock:
        engine._pull_catalog_events[req_id] = ev
        engine._pull_catalog_targets[req_id] = dev_id
        engine._pull_catalogs.pop(req_id, None)
    t0 = time.monotonic()
    try:
        ok, err_obj = _send_pull_frame(engine, dev_id, {"op": "catalog_req", "reqId": req_id, "requestedAt": int(time.time())})
        send_ms = (time.monotonic() - t0) * 1000.0
        if not ok:
            record_pull_timing("PULL-CATALOG", ok=False, send_ms=send_ms, total_ms=send_ms, polls=0)
            if isinstance(err_obj, dict) and str(err_obj.get("code") or "") == "ERR_UNAUTHORIZED_TOKEN":
                engine.handle_peer_token_revoked(dev_id)
                return {"ok": False, "code": "PEER_UNPAIRED", "error": "对方已解除配对，请重新配对"}
            return {"ok": False, "error": _map_sync_error(err_obj, "请求对方目录失败")}

        deadline, attempt = time.monotonic() + max(2.0, float(timeout_sec)), 0
        while time.monotonic() < deadline:
            if ev.wait(timeout=poll_wait_step(attempt, _bg_watcher_alive(engine))):
                break
            attempt += 1
            if not getattr(engine._vault, "is_unlocked", False):
                return {"ok": False, "error": "请先解锁润记"}
            poll_inbox_controls_on_engine(engine, allow_bg=False)
            with engine._pull_lock:
                if req_id in engine._pull_catalogs:
                    break

        with engine._pull_lock:
            resp = engine._pull_catalogs.pop(req_id, None)
        total_ms = (time.monotonic() - t0) * 1000.0
        if resp is None:
            record_pull_timing("PULL-CATALOG", ok=False, send_ms=send_ms, total_ms=total_ms, polls=attempt)
            return {"ok": False, "code": "PEER_OFFLINE", "error": "对方未在线或未启动润记"}

        enriched = enrich_catalog_notes(engine._vault, resp.get("notes") or [])
        record_pull_timing("PULL-CATALOG", ok=True, send_ms=send_ms, total_ms=total_ms, polls=attempt, count=len(enriched))
        return {"ok": True, "deviceId": dev_id, "deviceLabel": str(resp.get("deviceLabel") or "已配对设备"), "notes": enriched}
    finally:
        with engine._pull_lock:
            engine._pull_catalog_events.pop(req_id, None)
            engine._pull_catalog_targets.pop(req_id, None)
            engine._pull_catalogs.pop(req_id, None)


def pull_peer_notes_on_engine(engine: Any, device_id: str, note_ids: list[str], *, timeout_sec: float = 60.0) -> dict[str, Any]:
    dev_id = (device_id or "").strip().lower()
    clean_ids = list(dict.fromkeys(str(n).strip() for n in (note_ids or []) if str(n).strip()))[:MAX_PULL_BATCH]
    if not dev_id:
        return {"ok": False, "error": "请选择已配对设备"}
    if not clean_ids:
        return {"ok": False, "error": "请选择要获取的笔记"}
    if (err := _check_pull_ready(engine, dev_id)) is not None:
        return err

    req_id = uuid.uuid4().hex[:24]
    ev = threading.Event()
    with engine._pull_lock:
        engine._active_note_pulls[req_id] = dev_id
        engine._pull_done_events[req_id] = ev
        engine._pull_done_meta.pop(req_id, None)
        engine._pull_imported[req_id] = []
    t0 = time.monotonic()
    try:
        ok, err_obj = _send_pull_frame(engine, dev_id, {"op": "note_req", "reqId": req_id, "noteIds": clean_ids, "requestedAt": int(time.time())})
        send_ms = (time.monotonic() - t0) * 1000.0
        if not ok:
            record_pull_timing("PULL-NOTES", ok=False, send_ms=send_ms, total_ms=send_ms, polls=0)
            if isinstance(err_obj, dict) and str(err_obj.get("code") or "") == "ERR_UNAUTHORIZED_TOKEN":
                engine.handle_peer_token_revoked(dev_id)
                return {"ok": False, "code": "PEER_UNPAIRED", "error": "对方已解除配对，请重新配对"}
            return {"ok": False, "error": _map_sync_error(err_obj, "获取笔记失败")}

        deadline, attempt = time.monotonic() + max(5.0, float(timeout_sec)), 0
        while time.monotonic() < deadline:
            signaled = ev.wait(timeout=poll_wait_step(attempt, _bg_watcher_alive(engine)))
            ev.clear()
            if not getattr(engine._vault, "is_unlocked", False):
                return {"ok": False, "error": "请先解锁润记"}
            if _is_pull_finished(engine, req_id):
                break
            if not signaled:
                attempt += 1
                poll_inbox_controls_on_engine(engine, allow_bg=False)
                if _is_pull_finished(engine, req_id):
                    break

        with engine._pull_lock:
            imported = list(engine._pull_imported.pop(req_id, []))
            done = engine._pull_done_meta.pop(req_id, None)
        total_ms = (time.monotonic() - t0) * 1000.0
        if done and done.get("error") and not imported:
            record_pull_timing("PULL-NOTES", ok=False, send_ms=send_ms, total_ms=total_ms, polls=attempt)
            return {"ok": False, "code": "PEER_SEND_FAILED", "error": str(done["error"])}
        if done is None and not imported:
            record_pull_timing("PULL-NOTES", ok=False, send_ms=send_ms, total_ms=total_ms, polls=attempt)
            return {"ok": False, "code": "PEER_OFFLINE", "error": "获取超时，对方可能已离线"}
        record_pull_timing("PULL-NOTES", ok=True, send_ms=send_ms, total_ms=total_ms, polls=attempt, count=len(imported))
        return {"ok": True, "imported": imported, "count": len(imported), "skippedCount": int((done or {}).get("skippedCount") or 0)}
    finally:
        with engine._pull_lock:
            engine._active_note_pulls.pop(req_id, None)
            engine._pull_done_events.pop(req_id, None)
            engine._pull_done_meta.pop(req_id, None)
            engine._pull_imported.pop(req_id, None)


def _poll_bg_once(engine: Any, tag: str) -> None:
    try:
        items = poll_inbox_controls_on_engine(engine, allow_bg=True)
        engine._notify_inbox_badge(len(items))
    except Exception as exc:
        record_pull_diag("PULL-BG-ERR", f"{tag} err={type(exc).__name__}:{exc}", ok=False)


def run_bg_inbox_watcher_loop(engine: Any, stop_event: threading.Event, watch_epoch: int) -> None:
    """Background SSE `synctool inbox watch` daemon (stays active across UI lock when paired)."""
    backoff = 2.0
    while not stop_event.is_set():
        with engine._lock:
            if engine._bg_watch_epoch != watch_epoch:
                return
        if not engine._can_access_sync_state() or not engine.has_bg_sync_targets() or engine.bin_path is None:
            return
        _poll_bg_once(engine, "poll")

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
                            _poll_bg_once(engine, "sse_poll")
            with contextlib.suppress(Exception):
                proc.wait(timeout=2.0)
        except Exception as exc:
            record_pull_diag("PULL-BG-ERR", f"watch err={type(exc).__name__}:{exc}", ok=False)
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
