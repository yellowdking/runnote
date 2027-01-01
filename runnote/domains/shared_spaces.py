"""Encrypted Shared Spaces (`runnote.space.v1`) management, consent invites, auto-sync & catch-up."""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from ..qr_codec import _MIME_TO_EXT, _map_sync_error, _secure_delete_dir
from .incremental_sync import stage_parcel_files_for_send_impl
from .note_lock_api import normalize_note_lock
from .sync_devices import get_local_device_id_on_engine, is_active_paired_device_on_engine
from .sync_relay import SYNCTOOL_SPACE_SCHEMA

SPACE_ID_PREFIX = "space_"
SPACE_ID_RE = re.compile(r"^space_[a-f0-9]{12,32}$")
MAX_SPACE_MANIFEST_ENTRIES = 500
_TRANSIENT_CODES = {"ERR_RELAY_UNREACHABLE", "ERR_PIPE_PEER_TIMEOUT", "ERR_STREAM_TRUNCATED"}
_COLOR_MAP_TO_KEY = {"#4b8b78": "jade", "#5b7c99": "slate", "#b87a56": "amber", "#9b6b7a": "rose", "#7c6fa0": "plum"}


def record_space_diag(code: str, detail: str, *, ok: bool = False) -> None:
    with contextlib.suppress(Exception):
        from .diag import diag_logger

        diag_logger.record("SYNC", code, detail[:240], ok=ok)


def is_valid_space_id(space_id: Any) -> bool:
    return bool(SPACE_ID_RE.match(str(space_id or "").strip().lower()))


def normalize_space_color(raw: Any) -> str:
    val = str(raw or "").strip()
    return _COLOR_MAP_TO_KEY.get(val.lower(), val[:24]) if val else "jade"


def ensure_space_notebook(vault: Any, space_id: str, name: str, color: str = "jade") -> None:
    """Ensure `space_id` is present in `vault` config notebooks so notes organize seamlessly."""
    if not getattr(vault, "is_unlocked", False) or not hasattr(vault, "get_public_config"):
        return
    notebooks = list(vault.get_public_config().get("notebooks") or [])
    clean_name = (name or "").strip()[:48] or "共享空间"
    clean_color = normalize_space_color(color)
    changed = False
    for nb in notebooks:
        if isinstance(nb, dict) and str(nb.get("id") or "") == space_id:
            if nb.get("name") != clean_name:
                nb["name"], changed = clean_name, True
            break
    else:
        notebooks.append({"id": space_id, "name": clean_name, "color": clean_color})
        changed = True
    if changed and hasattr(vault, "save_config"):
        vault.save_config({"notebooks": notebooks})


def load_spaces_state(engine: Any, *, allow_bg: bool = False) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    meta = engine._read_sync_meta(engine._ensure_hydrated(allow_bg=allow_bg))
    spaces = {
        str(sid).strip().lower(): rec
        for sid, rec in (meta.get("sharedSpaces") or {}).items()
        if is_valid_space_id(sid) and isinstance(rec, dict)
    } if isinstance(meta.get("sharedSpaces"), dict) else {}
    invites = {
        str(sid).strip().lower(): inv
        for sid, inv in (meta.get("incomingSpaceInvites") or {}).items()
        if is_valid_space_id(sid) and isinstance(inv, dict)
    } if isinstance(meta.get("incomingSpaceInvites"), dict) else {}
    return spaces, invites


def save_spaces_state(engine: Any, spaces: dict[str, dict[str, Any]], invites: dict[str, dict[str, Any]], *, allow_bg: bool = False) -> None:
    cfg_dir = engine._ensure_hydrated(allow_bg=allow_bg)
    engine._write_sync_meta(cfg_dir, {"sharedSpaces": spaces, "incomingSpaceInvites": invites})
    engine._persist_state(allow_bg=allow_bg)


def send_space_frame(
    engine: Any,
    target_device_id: str,
    inline_payload: dict[str, Any],
    *,
    extra_files: list[tuple[Path, str]] | None = None,
    allow_bg: bool = False,
) -> tuple[bool, dict[str, Any] | None]:
    stage_dir = Path(tempfile.mkdtemp(prefix=f"RunNote_space_{os.getpid()}_"))
    try:
        with contextlib.suppress(OSError):
            os.chmod(stage_dir, 0o700)
        meta_file = stage_dir / "space_meta.json"
        meta_file.write_text(json.dumps(inline_payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        args = ["send", "--to", target_device_id, "--mode", "spool", "--schema", SYNCTOOL_SPACE_SCHEMA, "--inline-json", str(meta_file)]
        for fpath, role in extra_files or []:
            args.extend(["--file", f"{fpath}:{role}"])
        last_err: dict[str, Any] | None = None
        for attempt in range(2):
            try:
                rc, _, _, err_obj = engine._run_cli(args, timeout=45.0, allow_bg=allow_bg)
                if rc == 0 and err_obj is None:
                    return True, None
                last_err = err_obj
                code = str(err_obj.get("code") or "") if isinstance(err_obj, dict) else ""
                if code == "ERR_UNAUTHORIZED_TOKEN":
                    engine.handle_peer_token_revoked(target_device_id, allow_bg=allow_bg)
                    return False, err_obj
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
            except Exception as exc:
                record_space_diag("SPACE-SEND-ERR", f"op={inline_payload.get('op')} err={type(exc).__name__}", ok=False)
                return False, {"code": "ERR_RELAY_UNREACHABLE"}
        return False, last_err or {"code": "ERR_RELAY_UNREACHABLE"}
    finally:
        _secure_delete_dir(stage_dir)


def _format_space_public(engine: Any, rec: dict[str, Any], local_id: str) -> dict[str, Any]:
    members_raw = rec.get("members") if isinstance(rec.get("members"), dict) else {}
    members: list[dict[str, Any]] = []
    for pid, m in members_raw.items():
        if not isinstance(m, dict):
            continue
        clean_pid = str(pid or m.get("deviceId") or "").strip().lower()
        if not clean_pid or not is_active_paired_device_on_engine(engine, clean_pid):
            continue
        ks_lbl, ks_plat = engine._lookup_device_meta(clean_pid)
        members.append({
            "deviceId": clean_pid,
            "label": ks_lbl or str(m.get("label") or "已配对设备"),
            "platform": ks_plat or str(m.get("platform") or ""),
            "status": "active" if str(m.get("status") or "") == "active" else "pending",
            "updatedAt": int(m.get("updatedAt") or 0),
        })
    members.sort(key=lambda x: (0 if x["status"] == "active" else 1, x["label"]))
    owner = str(rec.get("ownerDeviceId") or "").strip().lower()
    is_owner = bool(not owner or not local_id or owner == local_id)
    owner_lbl = ""
    if not is_owner and owner:
        ks_ol, _ = engine._lookup_device_meta(owner)
        owner_lbl = ks_ol or next((m["label"] for m in members if m["deviceId"] == owner), "已配对设备")
    return {
        "id": str(rec.get("id") or ""),
        "name": str(rec.get("name") or "共享空间"),
        "color": normalize_space_color(rec.get("color")),
        "ownerDeviceId": owner,
        "ownerLabel": owner_lbl,
        "isOwner": is_owner,
        "createdAt": int(rec.get("createdAt") or 0),
        "members": members,
    }


def list_spaces_on_engine(engine: Any) -> dict[str, Any]:
    if not getattr(engine._vault, "is_unlocked", False):
        return {"ok": False, "error": "请先解锁润记"}
    if engine.bin_path is None:
        return {"ok": True, "spaces": [], "invites": []}
    try:
        from .space_notes import sweep_orphan_spaces_on_engine

        sweep_orphan_spaces_on_engine(engine)
        spaces, invites = load_spaces_state(engine)
        local_id = get_local_device_id_on_engine(engine)
        pub_spaces: list[dict[str, Any]] = []
        for sid, rec in spaces.items():
            ensure_space_notebook(engine._vault, sid, str(rec.get("name") or "共享空间"), str(rec.get("color") or "jade"))
            pub_spaces.append(_format_space_public(engine, rec, local_id))
        pub_spaces.sort(key=lambda x: x["createdAt"], reverse=True)
        pub_invites: list[dict[str, Any]] = []
        for sid, inv in invites.items():
            from_id = str(inv.get("fromDeviceId") or "").strip().lower()
            if from_id and not is_active_paired_device_on_engine(engine, from_id):
                continue
            ks_lbl, ks_plat = engine._lookup_device_meta(from_id)
            pub_invites.append({
                "spaceId": sid,
                "name": str(inv.get("name") or "共享空间"),
                "color": normalize_space_color(inv.get("color")),
                "fromDeviceId": from_id,
                "fromLabel": ks_lbl or str(inv.get("fromLabel") or "已配对设备"),
                "fromPlatform": ks_plat or str(inv.get("fromPlatform") or ""),
                "receivedAt": int(inv.get("receivedAt") or 0),
            })
        pub_invites.sort(key=lambda x: x["receivedAt"], reverse=True)
        return {"ok": True, "spaces": pub_spaces, "invites": pub_invites, "localDeviceId": local_id}
    except Exception as exc:
        record_space_diag("SPACE-LIST-ERR", str(exc), ok=False)
        return {"ok": False, "error": "读取共享空间失败"}


def create_space_on_engine(engine: Any, name: str, *, color: str = "jade", device_ids: list[str] | None = None) -> dict[str, Any]:
    clean_name = (name or "").strip()[:48]
    if not clean_name:
        return {"ok": False, "error": "请输入空间名称"}
    if engine.bin_path is None:
        return {"ok": False, "error": "未检测到同步组件"}
    if not (init_res := engine._ensure_relay_initialized()).get("ok"):
        return init_res
    space_id, clean_color, now = f"{SPACE_ID_PREFIX}{secrets.token_hex(8)}", normalize_space_color(color), int(time.time())
    local_id = get_local_device_id_on_engine(engine)
    spaces, invites = load_spaces_state(engine)
    rec: dict[str, Any] = {"id": space_id, "name": clean_name, "color": clean_color, "ownerDeviceId": local_id, "createdAt": now, "members": {}}
    spaces[space_id] = rec
    ensure_space_notebook(engine._vault, space_id, clean_name, clean_color)
    save_spaces_state(engine, spaces, invites)
    invited = 0
    if device_ids:
        invited = int(invite_to_space_on_engine(engine, space_id, device_ids).get("invitedCount") or 0)
        spaces, _ = load_spaces_state(engine)
        rec = spaces.get(space_id, rec)
    return {"ok": True, "space": _format_space_public(engine, rec, local_id), "invitedCount": invited, "config": engine._vault.get_public_config()}


def invite_to_space_on_engine(engine: Any, space_id: str, device_ids: list[str]) -> dict[str, Any]:
    sid = (space_id or "").strip().lower()
    if not is_valid_space_id(sid):
        return {"ok": False, "error": "无效的共享空间"}
    if engine.bin_path is None:
        return {"ok": False, "error": "未检测到同步组件"}
    if not (init_res := engine._ensure_relay_initialized()).get("ok"):
        return init_res
    spaces, invites = load_spaces_state(engine)
    rec = spaces.get(sid)
    if rec is None:
        return {"ok": False, "error": "找不到该共享空间"}
    local_id = get_local_device_id_on_engine(engine)
    owner = str(rec.get("ownerDeviceId") or "").strip().lower()
    if owner and local_id and owner != local_id:
        return {"ok": False, "error": "仅空间创建方可邀请设备"}
    members, now, invited_count, last_err = dict(rec.get("members") or {}), int(time.time()), 0, ""
    for raw_did in list(dict.fromkeys(str(d).strip().lower() for d in (device_ids or []) if str(d).strip())):
        if not is_active_paired_device_on_engine(engine, raw_did):
            continue
        if isinstance(members.get(raw_did), dict) and members[raw_did].get("status") == "active":
            continue
        ok, err_obj = send_space_frame(
            engine, raw_did,
            {"op": "space_invite", "spaceId": sid, "ownerDeviceId": local_id or owner, "name": str(rec.get("name") or "共享空间"), "color": normalize_space_color(rec.get("color")), "sentAt": now},
        )
        if ok:
            ks_lbl, ks_plat = engine._lookup_device_meta(raw_did)
            members[raw_did] = {"deviceId": raw_did, "label": ks_lbl or "已配对设备", "platform": ks_plat or "", "status": "pending", "updatedAt": now}
            invited_count += 1
        else:
            last_err = _map_sync_error(err_obj, "发送邀请失败")
    rec["members"] = members
    spaces[sid] = rec
    save_spaces_state(engine, spaces, invites)
    if invited_count == 0 and last_err:
        return {"ok": False, "error": last_err}
    return {"ok": True, "invitedCount": invited_count, "space": _format_space_public(engine, rec, get_local_device_id_on_engine(engine))}


def respond_space_invite_on_engine(engine: Any, space_id: str, accept: bool) -> dict[str, Any]:
    sid = (space_id or "").strip().lower()
    if not is_valid_space_id(sid):
        return {"ok": False, "error": "无效的共享空间"}
    if engine.bin_path is None:
        return {"ok": False, "error": "未检测到同步组件"}
    if not (init_res := engine._ensure_relay_initialized()).get("ok"):
        return init_res
    spaces, invites = load_spaces_state(engine)
    inv = invites.pop(sid, None)
    if inv is None:
        return {"ok": False, "error": "邀请已失效"}
    from_id = str(inv.get("fromDeviceId") or "").strip().lower()
    if not from_id or not is_active_paired_device_on_engine(engine, from_id):
        save_spaces_state(engine, spaces, invites)
        return {"ok": False, "error": "对方设备未配对或已移除"}
    now = int(time.time())
    if not accept:
        send_space_frame(engine, from_id, {"op": "space_decline", "spaceId": sid, "sentAt": now})
        save_spaces_state(engine, spaces, invites)
        return {"ok": True, "accepted": False, "spaceId": sid}
    ok, err_obj = send_space_frame(engine, from_id, {"op": "space_accept", "spaceId": sid, "sentAt": now})
    if not ok:
        invites[sid] = inv
        save_spaces_state(engine, spaces, invites)
        return {"ok": False, "error": _map_sync_error(err_obj, "同意加入失败")}
    name, color = str(inv.get("name") or "共享空间")[:48], normalize_space_color(inv.get("color"))
    ks_lbl, ks_plat = engine._lookup_device_meta(from_id)
    rec = spaces.get(sid) or {"id": sid, "name": name, "color": color, "ownerDeviceId": from_id, "createdAt": now, "members": {}}
    members = dict(rec.get("members") or {})
    members[from_id] = {"deviceId": from_id, "label": ks_lbl or str(inv.get("fromLabel") or "已配对设备"), "platform": ks_plat or str(inv.get("fromPlatform") or ""), "status": "active", "updatedAt": now}
    rec["members"] = members
    spaces[sid] = rec
    ensure_space_notebook(engine._vault, sid, name, color)
    save_spaces_state(engine, spaces, invites)
    reconcile_spaces_on_engine(engine, space_id=sid)
    return {"ok": True, "accepted": True, "space": _format_space_public(engine, rec, get_local_device_id_on_engine(engine)), "config": engine._vault.get_public_config()}


def leave_space_on_engine(engine: Any, space_id: str, *, target_device_id: str = "") -> dict[str, Any]:
    sid = (space_id or "").strip().lower()
    if not is_valid_space_id(sid):
        return {"ok": False, "error": "无效的共享空间"}
    spaces, invites = load_spaces_state(engine)
    rec = spaces.get(sid)
    if rec is None:
        return {"ok": True, "spaceId": sid}
    from .space_notes import cleanup_space_notes_on_leave

    now, members, target = int(time.time()), dict(rec.get("members") or {}), (target_device_id or "").strip().lower()
    local_id = get_local_device_id_on_engine(engine)
    owner = str(rec.get("ownerDeviceId") or "").strip().lower()
    is_owner = bool(not owner or not local_id or owner == local_id)
    if target:
        if not is_owner:
            return {"ok": False, "error": "仅空间创建方可移除成员"}
        members.pop(target, None)
        rec["members"] = members
        spaces[sid] = rec
        save_spaces_state(engine, spaces, invites)
        cleanup_space_notes_on_leave(engine, sid, only_owner_id=target)
        if engine.bin_path is not None and is_active_paired_device_on_engine(engine, target):
            send_space_frame(engine, target, {"op": "space_leave", "spaceId": sid, "removed": True, "sentAt": now})
        return {"ok": True, "spaceId": sid, "space": _format_space_public(engine, rec, local_id)}
    leave_payload = {"op": "space_leave", "spaceId": sid, "removed": is_owner, "dissolved": is_owner, "sentAt": now}
    notify_targets = list(members.keys()) if is_owner else ([owner] if owner else list(members.keys()))
    for pid in list(dict.fromkeys(notify_targets)):
        if pid and engine.bin_path is not None and is_active_paired_device_on_engine(engine, pid):
            send_space_frame(engine, pid, leave_payload)
    spaces.pop(sid, None)
    save_spaces_state(engine, spaces, invites)
    cleanup_space_notes_on_leave(engine, sid)
    return {"ok": True, "spaceId": sid, "left": True, "dissolved": is_owner, "config": engine._vault.get_public_config()}


def remove_peer_from_all_spaces_on_engine(engine: Any, peer_id: str, *, allow_bg: bool = False) -> None:
    from .space_notes import handle_peer_unpaired_spaces_on_engine

    handle_peer_unpaired_spaces_on_engine(engine, peer_id, allow_bg=allow_bg)


def push_space_note_on_engine(
    engine: Any,
    note_id: str,
    *,
    target_peer_ids: list[str] | None = None,
    allow_bg: bool = False,
) -> dict[str, Any]:
    """Silently push a note inside a Shared Space to active member peers (privacy-locked notes rejected)."""
    nid = (note_id or "").strip()
    if not nid or not getattr(engine._vault, "is_unlocked", False) or engine.bin_path is None:
        return {"ok": True, "pushedCount": 0}
    try:
        note = engine._vault.get_note(nid)
    except FileNotFoundError:
        return {"ok": True, "pushedCount": 0}
    sid = str(note.get("notebookId") or "").strip().lower()
    if not is_valid_space_id(sid) or note.get("trashed"):
        return {"ok": True, "pushedCount": 0}
    if normalize_note_lock(note.get("noteLock")) is not None:
        return {"ok": False, "code": "NOTE_LOCKED", "error": "隐私锁笔记不可同步到共享空间"}
    local_id = get_local_device_id_on_engine(engine, allow_bg=allow_bg)
    note_owner = str(note.get("spaceOwnerId") or "").strip().lower()
    if note_owner and local_id and note_owner != local_id:
        return {"ok": True, "pushedCount": 0}
    spaces, _ = load_spaces_state(engine, allow_bg=allow_bg)
    rec = spaces.get(sid)
    if rec is None:
        return {"ok": True, "pushedCount": 0}
    members = rec.get("members") if isinstance(rec.get("members"), dict) else {}
    active_peers = [
        str(pid).strip().lower() for pid, m in members.items()
        if isinstance(m, dict) and m.get("status") == "active" and is_active_paired_device_on_engine(engine, str(pid), allow_bg=allow_bg)
    ]
    if target_peer_ids is not None:
        want = {str(p).strip().lower() for p in target_peer_ids}
        active_peers = [p for p in active_peers if p in want]
    if not active_peers:
        return {"ok": True, "pushedCount": 0}
    origin_platform = "macos" if sys.platform == "darwin" else "windows"
    pushed = 0
    for pid in active_peers:
        stage_dir: Path | None = None
        try:
            stage_dir, _, file_specs, inline_meta = stage_parcel_files_for_send_impl(
                engine._vault, nid, mime_to_ext=_MIME_TO_EXT, origin_device_id=local_id,
                origin_platform=origin_platform, known_asset_ids=engine._get_peer_known_assets(pid),
            )
            payload = {**inline_meta, "op": "space_note", "spaceId": sid, "ownerDeviceId": local_id or note_owner}
            ok, err_obj = send_space_frame(engine, pid, payload, extra_files=file_specs, allow_bg=allow_bg)
            if ok:
                pushed += 1
                if inline_meta.get("allAssetIds"):
                    engine._record_peer_known_assets(pid, inline_meta["allAssetIds"])
                ks_lbl, ks_plat = engine._lookup_device_meta(pid)
                with contextlib.suppress(Exception):
                    engine._vault.record_note_synced(
                        nid, pid, ks_lbl or "已配对设备", ks_plat or "",
                        synced_hash=inline_meta.get("localContentHash") or inline_meta.get("contentHash"),
                        peer_last_hash=inline_meta.get("contentHash"), synced_rev=inline_meta.get("rev"),
                        local_device_id=local_id, synced_asset_ids=inline_meta.get("allAssetIds") or [],
                    )
            else:
                record_space_diag("SPACE-PUSH-ERR", f"space={sid[:12]} peer={pid[:8]} err={err_obj}", ok=False)
        finally:
            if stage_dir is not None:
                _secure_delete_dir(stage_dir)
    if pushed > 0:
        engine._persist_state(allow_bg=allow_bg)
    return {"ok": True, "pushedCount": pushed, "spaceId": sid}


def build_space_manifest_entries(vault: Any, space_id: str, *, default_owner_id: str = "") -> list[dict[str, Any]]:
    idx = getattr(vault, "_index", None)
    if not isinstance(idx, dict):
        return []
    entries = [
        {
            "id": str(e.get("id") or nid),
            "contentHash": str(e.get("contentHash") or ""),
            "updatedAt": str(e.get("updatedAt") or ""),
            "ownerDeviceId": str(e.get("spaceOwnerId") or default_owner_id).strip().lower(),
        }
        for nid, e in idx.items()
        if isinstance(e, dict)
        and str(e.get("notebookId") or "").strip().lower() == space_id
        and not e.get("noteLocked")
        and not e.get("trashed")
    ]
    entries.sort(key=lambda x: x["updatedAt"], reverse=True)
    return entries[:MAX_SPACE_MANIFEST_ENTRIES]


def reconcile_spaces_on_engine(engine: Any, *, space_id: str | None = None, target_peer_ids: list[str] | None = None, reply: bool = False) -> dict[str, Any]:
    from .space_notes import prune_space_tombstones

    if not getattr(engine._vault, "is_unlocked", False) or engine.bin_path is None:
        return {"ok": True, "sentCount": 0}
    if not (init_res := engine._ensure_relay_initialized()).get("ok"):
        return init_res
    local_id = get_local_device_id_on_engine(engine)
    spaces, _ = load_spaces_state(engine)
    target_sids = [space_id.strip().lower()] if space_id else list(spaces.keys())
    sent = 0
    for sid in target_sids:
        rec = spaces.get(sid)
        if rec is None:
            continue
        members = rec.get("members") if isinstance(rec.get("members"), dict) else {}
        peers = [
            str(pid).strip().lower() for pid, m in members.items()
            if isinstance(m, dict) and m.get("status") == "active" and is_active_paired_device_on_engine(engine, str(pid))
        ]
        if target_peer_ids is not None:
            want = {str(p).strip().lower() for p in target_peer_ids}
            peers = [p for p in peers if p in want]
        if not peers:
            continue
        payload = {
            "op": "space_manifest",
            "spaceId": sid,
            "entries": build_space_manifest_entries(engine._vault, sid, default_owner_id=local_id),
            "tombstones": prune_space_tombstones(rec.get("tombstones")),
            "reply": bool(reply),
            "sentAt": int(time.time()),
        }
        for pid in peers:
            ok, _ = send_space_frame(engine, pid, payload)
            if ok:
                sent += 1
    return {"ok": True, "sentCount": sent}
