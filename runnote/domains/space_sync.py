"""Inbox dispatch, Shared Space frame handling (`runnote.space.v1`) & real-time SSE inbox watcher."""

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

from ..qr_codec import SYNCTOOL_PROFILE_SCHEMA, _EXT_TO_MIME, _secure_delete_dir, _ts_to_iso, import_pulled_parcel_into_vault
from .shared_spaces import (
    build_space_manifest_entries,
    ensure_space_notebook,
    is_valid_space_id,
    load_spaces_state,
    normalize_space_color,
    push_space_note_on_engine,
    reconcile_spaces_on_engine,
    record_space_diag,
    save_spaces_state,
    send_space_frame,
)
from .space_notes import cleanup_space_notes_on_leave, handle_space_unshare_on_engine, prune_space_tombstones
from .sync_devices import get_local_device_id_on_engine, is_active_paired_device_on_engine
from .sync_relay import SYNCTOOL_APP_ID, SYNCTOOL_SPACE_SCHEMA, _CREATE_NO_WINDOW

_LEGACY_PULL_SCHEMA = "runnote.pull.v1"


def is_space_schema(schema: Any) -> bool:
    return str(schema or "").strip().lower() == SYNCTOOL_SPACE_SCHEMA


def is_legacy_pull_schema(schema: Any) -> bool:
    return str(schema or "").strip().lower() == _LEGACY_PULL_SCHEMA


def _burn_item_cli(engine: Any, item_id: str, out_dir: Path, *, allow_bg: bool = False) -> tuple[bool, dict[str, Any] | None]:
    rc, _, data, err_obj = engine._run_cli(
        ["recv", "--item", item_id, "--app", SYNCTOOL_APP_ID, "--out", str(out_dir)],
        timeout=60.0,
        allow_bg=allow_bg,
    )
    if rc == 0 and err_obj is None and isinstance(data, dict):
        return True, data
    code = str(err_obj.get("code") or "") if isinstance(err_obj, dict) else ""
    record_space_diag("SPACE-BURN-ERR", f"rc={rc} code={code or 'unknown'}", ok=False)
    return False, None


def _handle_space_invite(engine: Any, sender_id: str, sender: dict[str, Any], inline: dict[str, Any]) -> None:
    sid = str(inline.get("spaceId") or "").strip().lower()
    if not is_valid_space_id(sid):
        return
    local_id = get_local_device_id_on_engine(engine)
    claimed_owner = str(inline.get("ownerDeviceId") or sender_id).strip().lower()
    if claimed_owner != sender_id or (local_id and claimed_owner == local_id):
        return
    name = str(inline.get("name") or "共享空间").strip()[:48] or "共享空间"
    color = normalize_space_color(inline.get("color"))
    now = int(time.time())
    spaces, invites = load_spaces_state(engine)
    if sid in spaces:
        rec = spaces[sid]
        if str(rec.get("ownerDeviceId") or "").strip().lower() != sender_id:
            return
        members = dict(rec.get("members") or {})
        members[sender_id] = {
            "deviceId": sender_id,
            "label": str(sender.get("label") or "已配对设备"),
            "platform": str(sender.get("platform") or ""),
            "status": "active",
            "updatedAt": now,
        }
        rec["members"] = members
        spaces[sid] = rec
        save_spaces_state(engine, spaces, invites)
        send_space_frame(engine, sender_id, {"op": "space_accept", "spaceId": sid, "sentAt": now})
        engine._notify_space_event("member_joined", sid)
        return

    invites[sid] = {
        "spaceId": sid,
        "name": name,
        "color": color,
        "fromDeviceId": sender_id,
        "fromLabel": str(sender.get("label") or "已配对设备"),
        "fromPlatform": str(sender.get("platform") or ""),
        "receivedAt": now,
    }
    save_spaces_state(engine, spaces, invites)
    record_space_diag("SPACE-INVITE-RECV", f"space={sid[:12]} from={sender_id[:8]}", ok=True)
    engine._notify_space_event("invite", sid)


def _handle_space_accept(engine: Any, sender_id: str, sender: dict[str, Any], inline: dict[str, Any]) -> None:
    sid = str(inline.get("spaceId") or "").strip().lower()
    if not is_valid_space_id(sid):
        return
    spaces, invites = load_spaces_state(engine)
    rec = spaces.get(sid)
    if rec is None:
        return
    now = int(time.time())
    members = dict(rec.get("members") or {})
    members[sender_id] = {
        "deviceId": sender_id,
        "label": str(sender.get("label") or members.get(sender_id, {}).get("label") or "已配对设备"),
        "platform": str(sender.get("platform") or members.get(sender_id, {}).get("platform") or ""),
        "status": "active",
        "updatedAt": now,
    }
    rec["members"] = members
    spaces[sid] = rec
    save_spaces_state(engine, spaces, invites)
    record_space_diag("SPACE-ACCEPT-RECV", f"space={sid[:12]} peer={sender_id[:8]}", ok=True)
    engine._notify_space_event("member_joined", sid)

    # Initial sync: push all existing non-locked, non-trashed notes in this space to newly accepted peer
    if getattr(engine._vault, "is_unlocked", False):
        local_id = get_local_device_id_on_engine(engine)
        for entry in build_space_manifest_entries(engine._vault, sid, default_owner_id=local_id):
            owner = str(entry.get("ownerDeviceId") or "").strip().lower()
            if not owner or not local_id or owner == local_id:
                push_space_note_on_engine(engine, entry["id"], target_peer_ids=[sender_id])
        reconcile_spaces_on_engine(engine, space_id=sid, target_peer_ids=[sender_id], reply=True)


def _handle_space_decline(engine: Any, sender_id: str, inline: dict[str, Any]) -> None:
    sid = str(inline.get("spaceId") or "").strip().lower()
    if not is_valid_space_id(sid):
        return
    spaces, invites = load_spaces_state(engine)
    rec = spaces.get(sid)
    if rec and isinstance(rec.get("members"), dict) and sender_id in rec["members"]:
        rec["members"].pop(sender_id, None)
        save_spaces_state(engine, spaces, invites)
        engine._notify_space_event("member_declined", sid)


def _handle_space_leave(engine: Any, sender_id: str, inline: dict[str, Any]) -> None:
    sid = str(inline.get("spaceId") or "").strip().lower()
    if not is_valid_space_id(sid):
        return
    spaces, invites = load_spaces_state(engine)
    dirty = False
    if sid in invites and str(invites[sid].get("fromDeviceId") or "").strip().lower() == sender_id:
        invites.pop(sid, None)
        dirty = True
    rec = spaces.get(sid)
    if rec is not None:
        owner = str(rec.get("ownerDeviceId") or "").strip().lower()
        removed_by_owner = owner == sender_id and (bool(inline.get("removed")) or bool(inline.get("dissolved")))
        if removed_by_owner:
            spaces.pop(sid, None)
            dirty = True
            cleanup_space_notes_on_leave(engine, sid)
        elif isinstance(rec.get("members"), dict) and sender_id in rec["members"]:
            rec["members"].pop(sender_id, None)
            dirty = True
            cleanup_space_notes_on_leave(engine, sid, only_owner_id=sender_id)
    if dirty:
        save_spaces_state(engine, spaces, invites)
        engine._notify_space_event("member_left", sid)


def _handle_space_note(engine: Any, sender_id: str, recv_data: dict[str, Any], inline: dict[str, Any]) -> None:
    from ..vault_codec import parse_iso_to_epoch

    sid = str(inline.get("spaceId") or "").strip().lower()
    if not is_valid_space_id(sid) or not getattr(engine._vault, "is_unlocked", False):
        return
    spaces, _ = load_spaces_state(engine)
    rec = spaces.get(sid)
    members = rec.get("members") if isinstance(rec, dict) and isinstance(rec.get("members"), dict) else {}
    if not isinstance(members.get(sender_id), dict) or members[sender_id].get("status") != "active":
        local_id = get_local_device_id_on_engine(engine)
        is_owner = bool(rec and (not rec.get("ownerDeviceId") or str(rec.get("ownerDeviceId")).lower() == local_id))
        send_space_frame(engine, sender_id, {"op": "space_leave", "spaceId": sid, "removed": is_owner, "dissolved": rec is None, "sentAt": int(time.time())})
        record_space_diag("SPACE-NOTE-DROP", f"space={sid[:12]} peer={sender_id[:8]} not_active", ok=False)
        return
    owner_id = str(inline.get("ownerDeviceId") or sender_id).strip().lower()
    if owner_id != sender_id:
        record_space_diag("SPACE-NOTE-DROP", f"space={sid[:12]} owner_mismatch", ok=False)
        return
    nid = str(inline.get("noteId") or "").strip()
    tombstones = prune_space_tombstones(rec.get("tombstones"))
    if nid and nid in tombstones:
        upd_ep = parse_iso_to_epoch(inline.get("updatedAt")) or 0
        if upd_ep <= tombstones[nid]:
            return
    ensure_space_notebook(engine._vault, sid, str(rec.get("name") or "共享空间"), str(rec.get("color") or "jade"))
    mf = recv_data.get("manifest") if isinstance(recv_data.get("manifest"), dict) else {"inline_payload": dict(inline)}
    if isinstance(mf.get("inline_payload"), dict):
        mf["inline_payload"] = {**mf["inline_payload"], "ownerDeviceId": owner_id}
    engine._observe_verified_manifest(mf, is_note_transfer=True)
    imported = import_pulled_parcel_into_vault(
        engine._vault,
        mf,
        recv_data.get("files") or [],
        ext_to_mime=_EXT_TO_MIME,
        record_peer=True,
    )
    if imported:
        present: list[str] = []
        for it in imported:
            present.extend(it.get("presentAssetIds") or [])
        if present:
            engine._record_peer_known_assets(sender_id, present)
            engine._persist_state()
        record_space_diag("SPACE-NOTE-RECV", f"space={sid[:12]} count={len(imported)}", ok=True)
        engine._notify_space_event("note_synced", sid)


def _handle_space_manifest(engine: Any, sender_id: str, inline: dict[str, Any]) -> None:
    sid = str(inline.get("spaceId") or "").strip().lower()
    if not is_valid_space_id(sid) or not getattr(engine._vault, "is_unlocked", False):
        return
    spaces, invites = load_spaces_state(engine)
    rec = spaces.get(sid)
    members = rec.get("members") if isinstance(rec, dict) and isinstance(rec.get("members"), dict) else {}
    if not isinstance(members.get(sender_id), dict) or members[sender_id].get("status") != "active":
        local_id = get_local_device_id_on_engine(engine)
        is_owner = bool(rec and (not rec.get("ownerDeviceId") or str(rec.get("ownerDeviceId")).lower() == local_id))
        send_space_frame(engine, sender_id, {"op": "space_leave", "spaceId": sid, "removed": is_owner, "dissolved": rec is None, "sentAt": int(time.time())})
        return

    now = int(time.time())
    tombstones = prune_space_tombstones(rec.get("tombstones"), now_sec=now)
    rem_tombs = prune_space_tombstones(inline.get("tombstones"), now_sec=now)
    tomb_dirty, deleted_any = False, False
    idx = getattr(engine._vault, "_index", None) or {}
    for tid, tts in rem_tombs.items():
        if tts > tombstones.get(tid, 0):
            tombstones[tid] = tts
            tomb_dirty = True
        entry = idx.get(tid)
        if isinstance(entry, dict) and str(entry.get("notebookId") or "").strip().lower() == sid:
            note_owner = str(entry.get("spaceOwnerId") or "").strip().lower()
            if not note_owner or note_owner == sender_id:
                with contextlib.suppress(Exception):
                    engine._vault.delete_note(tid, permanent=True)
                    deleted_any = True
    if tomb_dirty:
        rec["tombstones"] = tombstones
        spaces[sid] = rec
        save_spaces_state(engine, spaces, invites)
    if deleted_any:
        engine._notify_space_event("note_unshared", sid)

    local_id = get_local_device_id_on_engine(engine)
    raw_entries = inline.get("entries") if isinstance(inline.get("entries"), list) else []
    remote_by_id = {str(e.get("id") or ""): e for e in raw_entries if isinstance(e, dict) and e.get("id")}
    local_entries = build_space_manifest_entries(engine._vault, sid, default_owner_id=local_id)
    local_by_id = {e["id"]: e for e in local_entries}

    # Owner-authoritative: ONLY push my own published notes!
    for loc in local_entries:
        nid = loc["id"]
        if nid in tombstones:
            continue
        loc_owner = str(loc.get("ownerDeviceId") or "").strip().lower()
        if loc_owner and local_id and loc_owner != local_id:
            continue
        rem = remote_by_id.get(nid)
        if rem is None:
            push_space_note_on_engine(engine, nid, target_peer_ids=[sender_id])
            continue
        same_hash = bool(loc["contentHash"] and loc["contentHash"] == str(rem.get("contentHash") or ""))
        if not same_hash and str(loc.get("updatedAt") or "") > str(rem.get("updatedAt") or ""):
            push_space_note_on_engine(engine, nid, target_peer_ids=[sender_id])

    # Ask peer to push their own notes if missing or newer locally
    need_remote_reply = False
    for rem_id, rem in remote_by_id.items():
        if rem_id in tombstones:
            continue
        rem_owner = str(rem.get("ownerDeviceId") or sender_id).strip().lower()
        if rem_owner != sender_id:
            continue
        loc = local_by_id.get(rem_id)
        if loc is None:
            need_remote_reply = True
            break
        same_hash = bool(loc["contentHash"] and loc["contentHash"] == str(rem.get("contentHash") or ""))
        if not same_hash and str(rem.get("updatedAt") or "") > str(loc.get("updatedAt") or ""):
            need_remote_reply = True
            break

    if need_remote_reply and not bool(inline.get("reply")):
        reconcile_spaces_on_engine(engine, space_id=sid, target_peer_ids=[sender_id], reply=True)


def _dispatch_space_frame(
    engine: Any,
    iid: str,
    sender_id: str,
    sender: dict[str, Any],
    inline: dict[str, Any],
    *,
    allow_bg: bool = False,
) -> None:
    if not getattr(engine._vault, "is_unlocked", False):
        return
    with engine._lock:
        if iid in engine._processing_space_items:
            return
        engine._processing_space_items.add(iid)
    out_dir = Path(tempfile.mkdtemp(prefix=f"RunNote_space_{os.getpid()}_"))
    try:
        with contextlib.suppress(OSError):
            os.chmod(out_dir, 0o700)
        ok_burn, recv_data = _burn_item_cli(engine, iid, out_dir, allow_bg=allow_bg)
        if not ok_burn or not sender_id or not is_active_paired_device_on_engine(engine, sender_id, allow_bg=allow_bg):
            return
        op = str(inline.get("op") or "").strip()
        if op == "space_invite":
            _handle_space_invite(engine, sender_id, sender, inline)
        elif op == "space_accept":
            _handle_space_accept(engine, sender_id, sender, inline)
        elif op == "space_decline":
            _handle_space_decline(engine, sender_id, inline)
        elif op == "space_leave":
            _handle_space_leave(engine, sender_id, inline)
        elif op == "space_note":
            _handle_space_note(engine, sender_id, recv_data or {}, inline)
        elif op == "space_unshare":
            handle_space_unshare_on_engine(engine, sender_id, inline)
        elif op == "space_manifest":
            _handle_space_manifest(engine, sender_id, inline)
    except Exception as exc:
        record_space_diag("SPACE-DISPATCH-ERR", f"op={str(inline.get('op') or '')} err={type(exc).__name__}:{exc}", ok=False)
    finally:
        with engine._lock:
            engine._processing_space_items.discard(iid)
        _secure_delete_dir(out_dir)


def _burn_legacy_item(engine: Any, iid: str, *, allow_bg: bool = False) -> None:
    out_dir = Path(tempfile.mkdtemp(prefix=f"RunNote_burn_{os.getpid()}_"))
    try:
        with contextlib.suppress(OSError):
            os.chmod(out_dir, 0o700)
        _burn_item_cli(engine, iid, out_dir, allow_bg=allow_bg)
    finally:
        _secure_delete_dir(out_dir)


def process_inbox_entries_on_engine(
    engine: Any,
    raw_entries: list[dict[str, Any]],
    *,
    allow_bg: bool = False,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Process profile frames, `runnote.space.v1` space frames, and filter legacy pull items out of user inbox."""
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
                        _burn_legacy_item(engine, iid, allow_bg=allow_bg)
                    engine.revoke_device(sender_id, notify_peer=False, allow_bg=allow_bg)
                continue
            engine._observe_verified_manifest(manifest, fallback_ts=entry.get("created_at"), is_note_transfer=False, allow_bg=allow_bg)
            if iid:
                with engine._lock:
                    if iid not in engine._burning_items:
                        engine._burning_items.add(iid)
                        profile_burn_ids.append(iid)
            continue

        if is_space_schema(schema):
            if iid:
                _dispatch_space_frame(engine, iid, sender_id, sender, inline, allow_bg=allow_bg)
            continue

        # Silently burn any stale legacy pull parcels so they never leak into user inbox
        if is_legacy_pull_schema(schema) or str(inline.get("pullReqId") or "").strip():
            if iid:
                _burn_legacy_item(engine, iid, allow_bg=allow_bg)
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


def _poll_bg_once(engine: Any, tag: str) -> None:
    try:
        items = poll_inbox_controls_on_engine(engine, allow_bg=True)
        engine._notify_inbox_badge(len(items))
    except Exception as exc:
        record_space_diag("SPACE-BG-ERR", f"{tag} err={type(exc).__name__}:{exc}", ok=False)


def run_bg_inbox_watcher_loop(engine: Any, stop_event: threading.Event, watch_epoch: int) -> None:
    """Background SSE `synctool inbox watch` daemon for instant Shared Space & inbox delivery."""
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
            record_space_diag("SPACE-BG-ERR", f"watch err={type(exc).__name__}:{exc}", ok=False)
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
