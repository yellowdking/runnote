"""Owner-authoritative Shared Space note publishing, unshare tombstones, local copying & cleanup."""

from __future__ import annotations

import contextlib
import copy
import time
from typing import Any

from .note_lock_api import normalize_note_lock
from .shared_spaces import (
    ensure_space_notebook,
    is_valid_space_id,
    load_spaces_state,
    push_space_note_on_engine,
    record_space_diag,
    save_spaces_state,
    send_space_frame,
)
from .sync_devices import get_local_device_id_on_engine, is_active_paired_device_on_engine

TOMBSTONE_TTL_SEC = 30 * 86400
MAX_SPACE_TOMBSTONES = 500


def prune_space_tombstones(raw: Any, *, now_sec: int | None = None) -> dict[str, int]:
    if not isinstance(raw, dict):
        return {}
    cutoff = (int(now_sec) if now_sec is not None else int(time.time())) - TOMBSTONE_TTL_SEC
    items: list[tuple[str, int]] = []
    for k, v in raw.items():
        nid = str(k or "").strip()
        try:
            ts = int(v)
        except (TypeError, ValueError):
            continue
        if nid and ts >= cutoff:
            items.append((nid, ts))
    items.sort(key=lambda x: x[1], reverse=True)
    return dict(items[:MAX_SPACE_TOMBSTONES])


def _default_local_notebook_id(vault: Any) -> str | None:
    if hasattr(vault, "get_public_config"):
        for nb in vault.get_public_config().get("notebooks") or []:
            if isinstance(nb, dict) and not str(nb.get("id") or "").strip().lower().startswith("space_"):
                return str(nb.get("id"))
    return None


def _remove_space_notebook_from_config(vault: Any, space_id: str) -> None:
    if not getattr(vault, "is_unlocked", False) or not hasattr(vault, "get_public_config"):
        return
    notebooks = list(vault.get_public_config().get("notebooks") or [])
    filtered = [nb for nb in notebooks if not (isinstance(nb, dict) and str(nb.get("id") or "").strip().lower() == space_id)]
    if len(filtered) != len(notebooks) and hasattr(vault, "save_config"):
        vault.save_config({"notebooks": filtered})


def share_note_to_space_on_engine(engine: Any, note_id: str, space_id: str) -> dict[str, Any]:
    """Copy-publish a local note into `space_id` owned by this device (updates existing published copy if any)."""
    nid = (note_id or "").strip()
    sid = (space_id or "").strip().lower()
    if not getattr(engine._vault, "is_unlocked", False):
        return {"ok": False, "error": "请先解锁润记"}
    if not nid or not is_valid_space_id(sid):
        return {"ok": False, "error": "无效的共享空间"}
    spaces, invites = load_spaces_state(engine)
    rec = spaces.get(sid)
    if rec is None:
        return {"ok": False, "error": "找不到该共享空间"}
    try:
        src = engine._vault.get_note(nid)
    except FileNotFoundError:
        return {"ok": False, "error": "找不到该笔记"}
    if src.get("trashed"):
        return {"ok": False, "error": "回收站笔记不可共享"}
    if normalize_note_lock(src.get("noteLock")) is not None:
        return {"ok": False, "code": "NOTE_LOCKED", "error": "隐私锁笔记不可共享"}
    if is_valid_space_id(src.get("notebookId")):
        return {"ok": False, "error": "该笔记已在共享空间中"}

    local_id = get_local_device_id_on_engine(engine)
    ensure_space_notebook(engine._vault, sid, str(rec.get("name") or "共享空间"), str(rec.get("color") or "jade"))

    existing_copy_id = ""
    for eid, entry in list((getattr(engine._vault, "_index", None) or {}).items()):
        if not isinstance(entry, dict) or entry.get("trashed"):
            continue
        if str(entry.get("notebookId") or "").strip().lower() != sid:
            continue
        if str(entry.get("spaceSourceNoteId") or "").strip() == nid:
            owner = str(entry.get("spaceOwnerId") or "").strip().lower()
            if not owner or not local_id or owner == local_id:
                existing_copy_id = str(entry.get("id") or eid)
                break

    src_ocr = str(((getattr(engine._vault, "_index", None) or {}).get(nid) or {}).get("ocrText") or "")
    updated_existing = False
    if existing_copy_id:
        existing_note = engine._vault.get_note(existing_copy_id)
        existing_note["title"] = src.get("title") or "未命名笔记"
        existing_note["tags"] = list(src.get("tags") or [])
        existing_note["content"] = copy.deepcopy(src.get("content"))
        existing_note["notebookId"] = sid
        existing_note["trashed"] = False
        existing_note["spaceOwnerId"] = local_id
        existing_note["spaceSourceNoteId"] = nid
        _, summary = engine._vault.save_note(existing_note, skip_auto_history=True)
        if src_ocr:
            with contextlib.suppress(Exception):
                engine._vault.update_note_ocr_text(existing_copy_id, src_ocr, append=False)
        space_note_id = existing_copy_id
        updated_existing = True
    else:
        created, summary = engine._vault.create_note({
            "type": src.get("type", "text"),
            "title": src.get("title") or "未命名笔记",
            "notebookId": sid,
            "tags": list(src.get("tags") or []),
            "content": copy.deepcopy(src.get("content")),
            "spaceOwnerId": local_id,
            "spaceSourceNoteId": nid,
            "ocrText": src_ocr,
        })
        space_note_id = str(created["id"])

    tombstones = prune_space_tombstones(rec.get("tombstones"))
    if space_note_id in tombstones:
        tombstones.pop(space_note_id, None)
        rec["tombstones"] = tombstones
        spaces[sid] = rec
        save_spaces_state(engine, spaces, invites)

    push_res = push_space_note_on_engine(engine, space_note_id)
    return {
        "ok": True,
        "spaceId": sid,
        "noteId": space_note_id,
        "updated": updated_existing,
        "pushedCount": int(push_res.get("pushedCount") or 0),
        "summary": summary,
    }


def unshare_space_note_on_engine(engine: Any, note_id: str) -> dict[str, Any]:
    """Owner-only unshare: delete local space copy, record tombstone, and broadcast `space_unshare`."""
    nid = (note_id or "").strip()
    if not getattr(engine._vault, "is_unlocked", False):
        return {"ok": False, "error": "请先解锁润记"}
    try:
        note = engine._vault.get_note(nid)
    except FileNotFoundError:
        return {"ok": True, "removed": False}
    sid = str(note.get("notebookId") or "").strip().lower()
    if not is_valid_space_id(sid):
        return {"ok": False, "error": "该笔记不在共享空间中"}

    local_id = get_local_device_id_on_engine(engine)
    owner = str(note.get("spaceOwnerId") or "").strip().lower()
    if owner and local_id and owner != local_id:
        return {"ok": False, "code": "NOT_OWNER", "error": "仅共享发布方可取消共享"}

    now = int(time.time())
    spaces, invites = load_spaces_state(engine)
    rec = spaces.get(sid)
    if rec is not None:
        tombstones = prune_space_tombstones(rec.get("tombstones"), now_sec=now)
        tombstones[nid] = now
        rec["tombstones"] = tombstones
        spaces[sid] = rec
        save_spaces_state(engine, spaces, invites)

    engine._vault.delete_note(nid, permanent=True)

    notified = 0
    if rec is not None and engine.bin_path is not None:
        members = rec.get("members") if isinstance(rec.get("members"), dict) else {}
        payload = {
            "op": "space_unshare",
            "spaceId": sid,
            "noteId": nid,
            "ownerDeviceId": local_id or owner,
            "unsharedAt": now,
        }
        for pid, m in members.items():
            clean_pid = str(pid).strip().lower()
            if isinstance(m, dict) and m.get("status") == "active" and is_active_paired_device_on_engine(engine, clean_pid):
                ok, _ = send_space_frame(engine, clean_pid, payload)
                if ok:
                    notified += 1

    record_space_diag("SPACE-UNSHARE", f"space={sid[:12]} notified={notified}", ok=True)
    return {"ok": True, "spaceId": sid, "noteId": nid, "notifiedCount": notified}


def copy_space_note_to_local_on_engine(engine: Any, note_id: str, target_notebook_id: str = "") -> dict[str, Any]:
    """Copy a Shared Space note into a brand-new independent local note."""
    nid = (note_id or "").strip()
    if not getattr(engine._vault, "is_unlocked", False):
        return {"ok": False, "error": "请先解锁润记"}
    try:
        src = engine._vault.get_note(nid)
    except FileNotFoundError:
        return {"ok": False, "error": "找不到该笔记"}
    target_nb = (target_notebook_id or "").strip()
    if not target_nb or target_nb.lower().startswith("space_"):
        target_nb = _default_local_notebook_id(engine._vault) or ""
    src_ocr = str(((getattr(engine._vault, "_index", None) or {}).get(nid) or {}).get("ocrText") or "")
    created, summary = engine._vault.create_note({
        "type": src.get("type", "text"),
        "title": src.get("title") or "未命名笔记",
        "notebookId": target_nb or None,
        "tags": list(src.get("tags") or []),
        "content": copy.deepcopy(src.get("content")),
        "ocrText": src_ocr,
    })
    return {"ok": True, "note": created, "summary": summary}


def cleanup_space_notes_on_leave(engine: Any, space_id: str, *, only_owner_id: str = "") -> int:
    """Clean up space notes on leaving a space (keeps owner-authored notes without local source by moving to local)."""
    sid = (space_id or "").strip().lower()
    if not is_valid_space_id(sid) or not getattr(engine._vault, "is_unlocked", False):
        return 0
    local_id = get_local_device_id_on_engine(engine)
    target_owner = (only_owner_id or "").strip().lower()
    default_nb = _default_local_notebook_id(engine._vault)
    removed = 0
    for nid, entry in list((getattr(engine._vault, "_index", None) or {}).items()):
        if not isinstance(entry, dict) or str(entry.get("notebookId") or "").strip().lower() != sid:
            continue
        owner = str(entry.get("spaceOwnerId") or "").strip().lower()
        if target_owner:
            if owner != target_owner:
                continue
            with contextlib.suppress(Exception):
                engine._vault.delete_note(nid, permanent=True)
                removed += 1
            continue
        is_mine = not owner or (local_id and owner == local_id)
        src_id = str(entry.get("spaceSourceNoteId") or "").strip()
        src_entry = (getattr(engine._vault, "_index", None) or {}).get(src_id) if src_id else None
        has_live_local_source = bool(isinstance(src_entry, dict) and not src_entry.get("trashed"))
        if is_mine and not has_live_local_source:
            with contextlib.suppress(Exception):
                n = engine._vault.get_note(nid)
                n["notebookId"] = default_nb
                n.pop("spaceOwnerId", None)
                n.pop("spaceSourceNoteId", None)
                engine._vault.save_note(n, skip_auto_history=True)
                removed += 1
        else:
            with contextlib.suppress(Exception):
                engine._vault.delete_note(nid, permanent=True)
                removed += 1
    if not target_owner:
        _remove_space_notebook_from_config(engine._vault, sid)
    return removed


def handle_peer_unpaired_spaces_on_engine(engine: Any, peer_id: str, *, allow_bg: bool = False) -> None:
    """Owner-authoritative unpair cleanup: evict spaces owned by `peer_id`; drop `peer_id` from owned spaces."""
    clean_pid = (peer_id or "").strip().lower()
    if not clean_pid:
        return
    try:
        spaces, invites = load_spaces_state(engine, allow_bg=allow_bg)
        local_id = get_local_device_id_on_engine(engine, allow_bg=allow_bg)
        dirty = False
        evicted_sids: list[str] = []
        pruned_member_sids: list[str] = []
        for sid, rec in list(spaces.items()):
            owner = str(rec.get("ownerDeviceId") or "").strip().lower()
            if owner and owner == clean_pid and (not local_id or owner != local_id):
                spaces.pop(sid, None)
                evicted_sids.append(sid)
                dirty = True
                continue
            members = rec.get("members") if isinstance(rec.get("members"), dict) else {}
            if clean_pid in members:
                members.pop(clean_pid, None)
                rec["members"] = members
                spaces[sid] = rec
                pruned_member_sids.append(sid)
                dirty = True
        for sid in [k for k, v in invites.items() if str(v.get("fromDeviceId") or "").strip().lower() == clean_pid]:
            invites.pop(sid, None)
            dirty = True
        if dirty:
            save_spaces_state(engine, spaces, invites, allow_bg=allow_bg)
        for sid in evicted_sids:
            cleanup_space_notes_on_leave(engine, sid)
        for sid in pruned_member_sids:
            cleanup_space_notes_on_leave(engine, sid, only_owner_id=clean_pid)
        if evicted_sids or pruned_member_sids:
            engine._notify_space_event("member_left", (evicted_sids or pruned_member_sids)[0])
    except Exception:
        pass


def sweep_orphan_spaces_on_engine(engine: Any, *, allow_bg: bool = False) -> int:
    """Self-healing sweep: evict member spaces whose owner is no longer paired and prune unpaired members."""
    if engine.bin_path is None:
        return 0
    try:
        spaces, invites = load_spaces_state(engine, allow_bg=allow_bg)
        local_id = get_local_device_id_on_engine(engine, allow_bg=allow_bg)
        dirty = False
        evicted_sids: list[str] = []
        pruned_pairs: list[tuple[str, str]] = []
        for sid, rec in list(spaces.items()):
            owner = str(rec.get("ownerDeviceId") or "").strip().lower()
            if owner and local_id and owner != local_id and not is_active_paired_device_on_engine(engine, owner, allow_bg=allow_bg):
                spaces.pop(sid, None)
                evicted_sids.append(sid)
                dirty = True
                continue
            members = rec.get("members") if isinstance(rec.get("members"), dict) else {}
            for pid in list(members.keys()):
                clean_pid = str(pid).strip().lower()
                if not clean_pid or not is_active_paired_device_on_engine(engine, clean_pid, allow_bg=allow_bg):
                    members.pop(pid, None)
                    if clean_pid:
                        pruned_pairs.append((sid, clean_pid))
                    dirty = True
            rec["members"] = members
        for sid in [
            k for k, v in invites.items()
            if str(v.get("fromDeviceId") or "").strip().lower()
            and not is_active_paired_device_on_engine(engine, str(v.get("fromDeviceId") or "").strip().lower(), allow_bg=allow_bg)
        ]:
            invites.pop(sid, None)
            dirty = True
        if dirty:
            save_spaces_state(engine, spaces, invites, allow_bg=allow_bg)
        for sid in evicted_sids:
            cleanup_space_notes_on_leave(engine, sid)
        for sid, pid in pruned_pairs:
            cleanup_space_notes_on_leave(engine, sid, only_owner_id=pid)
        return len(evicted_sids) + len(pruned_pairs)
    except Exception:
        return 0


def handle_space_unshare_on_engine(engine: Any, sender_id: str, inline: dict[str, Any]) -> None:
    sid = str(inline.get("spaceId") or "").strip().lower()
    nid = str(inline.get("noteId") or "").strip()
    if not is_valid_space_id(sid) or not nid or not getattr(engine._vault, "is_unlocked", False):
        return
    spaces, invites = load_spaces_state(engine)
    rec = spaces.get(sid)
    members = rec.get("members") if isinstance(rec, dict) and isinstance(rec.get("members"), dict) else {}
    if not isinstance(members.get(sender_id), dict) or members[sender_id].get("status") != "active":
        return
    claimed_owner = str(inline.get("ownerDeviceId") or sender_id).strip().lower()
    if claimed_owner != sender_id:
        return
    now = int(time.time())
    unshared_at = int(inline.get("unsharedAt") or now)
    tombstones = prune_space_tombstones(rec.get("tombstones"), now_sec=now)
    tombstones[nid] = max(tombstones.get(nid, 0), unshared_at)
    rec["tombstones"] = tombstones
    spaces[sid] = rec
    save_spaces_state(engine, spaces, invites)

    entry = (getattr(engine._vault, "_index", None) or {}).get(nid)
    if isinstance(entry, dict) and str(entry.get("notebookId") or "").strip().lower() == sid:
        note_owner = str(entry.get("spaceOwnerId") or "").strip().lower()
        if not note_owner or note_owner == sender_id:
            with contextlib.suppress(Exception):
                engine._vault.delete_note(nid, permanent=True)
                record_space_diag("SPACE-UNSHARE-RECV", f"space={sid[:12]}", ok=True)
                engine._notify_space_event("note_unshared", sid)


def build_source_shared_spaces_map(vault: Any, local_device_id: str = "") -> dict[str, list[dict[str, str]]]:
    """Map local sourceNoteId -> [{spaceId, spaceNoteId}] for live owned space copies."""
    me = (local_device_id or "").strip().lower()
    out: dict[str, list[dict[str, str]]] = {}
    for eid, entry in list((getattr(vault, "_index", None) or {}).items()):
        if not isinstance(entry, dict) or entry.get("trashed"):
            continue
        sid = str(entry.get("notebookId") or "").strip().lower()
        src_id = str(entry.get("spaceSourceNoteId") or "").strip()
        if not src_id or not is_valid_space_id(sid):
            continue
        owner = str(entry.get("spaceOwnerId") or "").strip().lower()
        if owner and me and owner != me:
            continue
        out.setdefault(src_id, []).append({"spaceId": sid, "spaceNoteId": str(entry.get("id") or eid)})
    return out


def attach_shared_spaces(vault: Any, items: list[dict[str, Any]], local_device_id: str = "") -> list[dict[str, Any]]:
    """Attach `sharedSpaces` metadata to non-space note summaries/notes in-place."""
    smap = build_source_shared_spaces_map(vault, local_device_id=local_device_id)
    for item in items:
        if not isinstance(item, dict) or str(item.get("notebookId") or "").lower().startswith("space_"):
            continue
        linked = smap.get(str(item.get("id") or ""))
        if linked:
            item["sharedSpaces"] = linked
    return items


def sync_linked_space_copies_on_vault(vault: Any, saved_note_id: str, local_device_id: str = "") -> list[dict[str, Any]]:
    """Keep local source note and its owned space copies content-synced after either side is edited."""
    nid = (saved_note_id or "").strip()
    if not nid or not getattr(vault, "is_unlocked", False):
        return []
    try:
        saved = vault.get_note(nid)
    except FileNotFoundError:
        return []
    if saved.get("trashed") or normalize_note_lock(saved.get("noteLock")) is not None:
        return []
    me = (local_device_id or "").strip().lower()
    saved_sid = str(saved.get("notebookId") or "").strip().lower()
    saved_ocr = str(((getattr(vault, "_index", None) or {}).get(nid) or {}).get("ocrText") or "")
    saved_hash = str((saved.get("syncMeta") or {}).get("contentHash") or "")
    pushed_summaries: list[dict[str, Any]] = []

    if is_valid_space_id(saved_sid):
        owner = str(saved.get("spaceOwnerId") or "").strip().lower()
        src_id = str(saved.get("spaceSourceNoteId") or "").strip()
        if not src_id or (owner and me and owner != me):
            return []
        src_entry = (getattr(vault, "_index", None) or {}).get(src_id)
        if not isinstance(src_entry, dict) or src_entry.get("trashed") or src_entry.get("noteLocked"):
            return []
        with contextlib.suppress(Exception):
            src_note = vault.get_note(src_id)
            if str((src_note.get("syncMeta") or {}).get("contentHash") or "") != saved_hash:
                src_note["title"] = saved.get("title") or "未命名笔记"
                src_note["tags"] = list(saved.get("tags") or [])
                src_note["content"] = copy.deepcopy(saved.get("content"))
                vault.save_note(src_note, skip_auto_history=True)
                if saved_ocr:
                    with contextlib.suppress(Exception):
                        vault.update_note_ocr_text(src_id, saved_ocr, append=False)
        return []

    linked = build_source_shared_spaces_map(vault, local_device_id=me).get(nid, [])
    for item in linked:
        copy_id = item["spaceNoteId"]
        with contextlib.suppress(Exception):
            copy_note = vault.get_note(copy_id)
            if copy_note.get("trashed"):
                continue
            if str((copy_note.get("syncMeta") or {}).get("contentHash") or "") == saved_hash:
                continue
            copy_note["title"] = saved.get("title") or "未命名笔记"
            copy_note["tags"] = list(saved.get("tags") or [])
            copy_note["content"] = copy.deepcopy(saved.get("content"))
            _, copy_summary = vault.save_note(copy_note, skip_auto_history=True)
            if saved_ocr:
                with contextlib.suppress(Exception):
                    vault.update_note_ocr_text(copy_id, saved_ocr, append=False)
            pushed_summaries.append(copy_summary)
    return pushed_summaries


