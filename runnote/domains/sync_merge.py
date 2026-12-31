"""Canonical sync hashing, peer metadata summarization, and 3-way note merge."""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
import unicodedata
import uuid
from typing import Any

from ..crypto import KIND_NOTE, atomic_write_bytes, decrypt_json, encrypt_json
from ..sync_room_bridge import sanitize_text_note_embeds_and_body
from .markdown_codec import SAFE_ID_RE, markdown_to_html
from .note_lock_api import normalize_note_lock


def _nfc_normalize(obj: Any) -> Any:
    if isinstance(obj, bool):
        return obj
    if isinstance(obj, float):
        if math.isfinite(obj) and obj.is_integer():
            return int(obj)
        return obj
    if isinstance(obj, str):
        return unicodedata.normalize("NFC", obj)
    if isinstance(obj, dict):
        return {unicodedata.normalize("NFC", str(k)): _nfc_normalize(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_nfc_normalize(x) for x in obj]
    return obj


def canonical_json_str(obj: Any) -> str:
    """Serialize `obj` to canonical UTF-8 JSON (NFC normalized, sorted keys, unescaped `/`)."""
    return json.dumps(_nfc_normalize(obj), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def compute_note_content_hash(note: dict[str, Any]) -> str:
    """Compute canonical NFC SHA-256 content hash for causal 3-way sync & history deduplication."""
    payload: dict[str, Any] = {
        "type": str(note.get("type") or "text"),
        "title": (note.get("title") or "").strip(),
        "tags": sorted(unicodedata.normalize("NFC", str(t).strip()) for t in (note.get("tags") or []) if str(t).strip()),
        "content": note.get("content"),
    }
    if (norm_lock := normalize_note_lock(note.get("noteLock"))) is not None:
        payload["noteLock"] = norm_lock
    return hashlib.sha256(canonical_json_str(payload).encode("utf-8")).hexdigest()


def _content_fingerprint(note: dict[str, Any]) -> str:
    return compute_note_content_hash(note)


def default_sync_meta(note: dict[str, Any]) -> dict[str, Any]:
    chash = compute_note_content_hash(note)
    return {
        "rev": 1,
        "contentHash": chash,
        "baseHash": "",
        "lastModifiedBy": "",
        "ocrAssetIds": [],
        "ocrText": str(note.get("ocrText") or "")[:4000],
        "peers": {},
    }


def _normalize_sync_meta(raw_meta: Any, note: dict[str, Any]) -> dict[str, Any]:
    chash = compute_note_content_hash(note)
    if not isinstance(raw_meta, dict):
        return default_sync_meta(note)
    peers_in = raw_meta.get("peers") if isinstance(raw_meta.get("peers"), dict) else {}
    clean_peers: dict[str, dict[str, Any]] = {}
    for pid, pinfo in peers_in.items():
        if not pid or not isinstance(pinfo, dict):
            continue
        raw_saids = pinfo.get("syncedAssetIds") if isinstance(pinfo.get("syncedAssetIds"), list) else []
        clean_saids = list(dict.fromkeys(str(a).strip().lower() for a in raw_saids if re.match(r"^[a-f0-9]{64}$", str(a).strip().lower())))
        clean_peers[str(pid)] = {
            "label": str(pinfo.get("label") or "已配对设备"),
            "platform": str(pinfo.get("platform") or ""),
            "lastSyncedRev": int(pinfo.get("lastSyncedRev") or 0),
            "lastSyncedHash": str(pinfo.get("lastSyncedHash") or ""),
            "peerLastHash": str(pinfo.get("peerLastHash") or ""),
            "lastSyncedAt": str(pinfo.get("lastSyncedAt") or ""),
            "autoPush": bool(pinfo.get("autoPush", False)),
            "syncedAssetIds": clean_saids,
        }
    ocr_aids = [str(a).strip().lower() for a in (raw_meta.get("ocrAssetIds") or []) if re.match(r"^[a-f0-9]{64}$", str(a).strip().lower())]
    return {
        "rev": max(1, int(raw_meta.get("rev") or 1)),
        "contentHash": str(raw_meta.get("contentHash") or chash),
        "baseHash": str(raw_meta.get("baseHash") or ""),
        "lastModifiedBy": str(raw_meta.get("lastModifiedBy") or ""),
        "ocrAssetIds": list(dict.fromkeys(ocr_aids)),
        "ocrText": str(raw_meta.get("ocrText") or note.get("ocrText") or "")[:4000],
        "peers": clean_peers,
    }


def summarize_sync_meta(sync_meta: dict[str, Any]) -> tuple[str, list[dict[str, Any]], bool]:
    peers = sync_meta.get("peers") if isinstance(sync_meta.get("peers"), dict) else {}
    if not peers:
        return "none", [], False
    chash = str(sync_meta.get("contentHash") or "")
    peer_list: list[dict[str, Any]] = []
    all_synced = True
    any_autopush = False
    for pid, info in peers.items():
        if not isinstance(info, dict):
            continue
        p_hash = str(info.get("lastSyncedHash") or "")
        if not chash or p_hash != chash:
            all_synced = False
        ap = bool(info.get("autoPush", False))
        if ap:
            any_autopush = True
        peer_list.append({
            "deviceId": pid,
            "label": str(info.get("label") or "已配对设备"),
            "platform": str(info.get("platform") or ""),
            "lastSyncedRev": int(info.get("lastSyncedRev") or 0),
            "lastSyncedHash": p_hash,
            "peerLastHash": str(info.get("peerLastHash") or ""),
            "lastSyncedAt": str(info.get("lastSyncedAt") or ""),
            "autoPush": ap,
        })
    peer_list.sort(key=lambda x: x.get("lastSyncedAt") or "", reverse=True)
    return ("synced" if all_synced else "dirty"), peer_list, any_autopush


def mutate_peer_meta_in_vault(
    vault: Any,
    dek: bytes,
    peer_id: str,
    *,
    new_label: str | None = None,
    clear_autopush: bool = False,
    clear_synced_assets: bool = False,
) -> int:
    """Update peer display label or clear autoPush across all notes synced with `peer_id`."""
    from ..vault_codec import make_index_entry

    pid = str(peer_id or "").strip().lower()
    if not pid:
        return 0
    updated = 0
    for note_id, entry in list(vault._index.items()):
        peers_summary = entry.get("syncedPeers") or []
        if not any(str(p.get("deviceId") or "").lower() == pid for p in peers_summary if isinstance(p, dict)):
            continue
        npath = vault._note_path(note_id)
        if not npath.is_file():
            continue
        try:
            note = decrypt_json(npath.read_bytes(), dek, expected_kind=KIND_NOTE, file_id=note_id)
        except Exception:
            continue
        sync_meta = _normalize_sync_meta(note.get("syncMeta"), note)
        matched_key = next((k for k in sync_meta["peers"] if k.lower() == pid), None)
        if not matched_key:
            continue
        pinfo = sync_meta["peers"][matched_key]
        changed = False
        if new_label is not None and new_label.strip() and pinfo.get("label") != new_label.strip():
            pinfo["label"], changed = new_label.strip(), True
        if clear_autopush and pinfo.get("autoPush"):
            pinfo["autoPush"], changed = False, True
        if clear_synced_assets and pinfo.get("syncedAssetIds"):
            pinfo["syncedAssetIds"], changed = [], True
        if changed:
            note["syncMeta"] = sync_meta
            atomic_write_bytes(npath, encrypt_json(note, dek, kind=KIND_NOTE, file_id=note_id))
            vault._index[note_id] = make_index_entry(note, prev_ocr_text=str(entry.get("ocrText", "")))
            if hasattr(vault, "_fts"):
                vault._fts.upsert_note(vault._index[note_id], note=note, vault=vault)
            updated += 1
    return updated


def max_peer_sync_epoch_in_vault(vault: Any, peer_id: str) -> int:
    from ..vault_codec import parse_iso_to_epoch

    pid = str(peer_id or "").strip().lower()
    if not pid:
        return 0
    best = 0
    for entry in vault._index.values():
        for p in entry.get("syncedPeers") or []:
            if isinstance(p, dict) and str(p.get("deviceId") or "").lower() == pid:
                ts = parse_iso_to_epoch(p.get("lastSyncedAt"))
                if ts and ts > best:
                    best = ts
    return best


def _apply_note_lock_field(vault: Any, note_id: str, local_note: dict[str, Any], target_note: dict[str, Any], inc_lock: Any) -> None:
    if inc_lock is not None:
        if inc_lock != normalize_note_lock(local_note.get("noteLock")) and hasattr(vault, "_unlocked_note_ids"):
            vault._unlocked_note_ids.discard(note_id)
        target_note["noteLock"] = inc_lock
    else:
        target_note.pop("noteLock", None)
        if hasattr(vault, "_unlocked_note_ids"):
            vault._unlocked_note_ids.discard(note_id)


def apply_incoming_sync_note_in_vault(
    vault: Any,
    dek: bytes,
    incoming_note: dict[str, Any],
    *,
    sender_id: str = "",
    sender_label: str = "已配对设备",
    sender_platform: str = "",
    incoming_meta: dict[str, Any] | None = None,
    snapshot_cb: Any = None,
    record_peer: bool = True,
) -> dict[str, Any]:
    """Deterministic 3-way merge for cross-platform note sync."""
    from ..qr_codec import collect_note_asset_ids
    from ..vault_codec import VALID_NOTE_TYPES, _parse_iso_float, make_index_entry, public_summary, utc_now_iso

    meta = incoming_meta or {}
    inc = copy.deepcopy(incoming_note)
    ntype = inc.get("type", "text")
    inc["type"] = ntype if ntype in VALID_NOTE_TYPES else "text"

    if inc["type"] == "text":
        content = sanitize_text_note_embeds_and_body(inc.get("content") if isinstance(inc.get("content"), dict) else {}, markdown_to_html)
        if not content.get("html") and content.get("markdown"):
            content["html"] = markdown_to_html(str(content["markdown"]))
        content.setdefault("embeds", [])
        inc["content"] = content

    inc_norm_hash = compute_note_content_hash(inc)
    inc_hash = str(meta.get("localContentHash") or meta.get("contentHash") or "") or inc_norm_hash
    inc_base = str(meta.get("baseHash") or "")
    inc_rev = max(1, int(meta.get("rev") or (inc.get("syncMeta") or {}).get("rev") or 1))
    inc_ocr_text = str(meta.get("ocrText") or inc.get("ocrText") or "").strip()
    inc_ocr_aids = [
        str(a).strip().lower()
        for a in (meta.get("ocrAssetIds") or (inc.get("syncMeta") or {}).get("ocrAssetIds") or [])
        if re.match(r"^[a-f0-9]{64}$", str(a).strip().lower())
    ]

    peer_key = (sender_id or "").strip() or f"peer:{sender_label or 'unknown'}"
    note_id = str(inc.get("id") or "").strip()
    if not note_id or not SAFE_ID_RE.match(note_id):
        note_id = str(uuid.uuid4())
        inc["id"] = note_id

    if isinstance(meta.get("_presentAssetIds"), list):
        present_aids = list(dict.fromkeys(str(a).strip().lower() for a in meta["_presentAssetIds"] if re.match(r"^[a-f0-9]{64}$", str(a).strip().lower())))
    else:
        cand_aids = list(dict.fromkeys(str(a).strip().lower() for a in (meta.get("allAssetIds") or collect_note_asset_ids(inc)) if re.match(r"^[a-f0-9]{64}$", str(a).strip().lower())))
        present_aids = [aid for aid in cand_aids if (vault.has_asset(aid) if hasattr(vault, "has_asset") else False)]

    space_id = str(meta.get("spaceId") or "").strip().lower()
    space_owner = str(meta.get("ownerDeviceId") or meta.get("spaceOwnerId") or sender_id or "").strip().lower()
    if space_id.startswith("space_"):
        inc["notebookId"] = space_id
        if space_owner:
            inc["spaceOwnerId"] = space_owner
        inc["trashed"] = False
    elif "trashed" in meta:
        inc["trashed"] = bool(meta["trashed"])

    def _finish_peer_for(nid: str, shash: str, srev: int) -> dict[str, Any]:
        if not record_peer:
            return public_summary(vault._index[nid])
        return vault.record_note_synced(
            nid, peer_key, sender_label, sender_platform,
            synced_hash=shash, peer_last_hash=inc_hash, synced_rev=srev, synced_asset_ids=present_aids,
        )

    # Owner-authoritative fast path for Shared Space notes: single writer -> ZERO conflict copies!
    if space_id.startswith("space_") and vault._note_path(note_id).is_file():
        local_note = vault.get_note(note_id)
        local_owner = str(local_note.get("spaceOwnerId") or "").strip().lower()
        if local_owner and space_owner and local_owner != space_owner:
            return {"action": "unchanged", "note": local_note, "summary": public_summary(vault._index[note_id])}
        local_sync = _normalize_sync_meta(local_note.get("syncMeta"), local_note)
        merged_note = copy.deepcopy(local_note)
        merged_note["title"] = (inc.get("title") or "").strip() or local_note.get("title", "未命名笔记")
        merged_note["tags"] = [str(t).strip() for t in (inc.get("tags") or []) if str(t).strip()]
        merged_note["content"] = copy.deepcopy(inc.get("content"))
        merged_note["updatedAt"] = inc.get("updatedAt") or utc_now_iso()
        merged_note["notebookId"] = space_id
        merged_note["trashed"] = False
        merged_note.pop("trashedAt", None)
        if space_owner:
            merged_note["spaceOwnerId"] = space_owner
        saved_hash = compute_note_content_hash(merged_note)
        prev_ocr = str((vault._index.get(note_id) or {}).get("ocrText") or local_sync.get("ocrText") or "")
        eff_ocr = (inc_ocr_text or prev_ocr)[:4000]
        merged_note["syncMeta"] = {
            **copy.deepcopy(local_sync),
            "rev": max(local_sync["rev"], inc_rev),
            "contentHash": saved_hash,
            "baseHash": saved_hash,
            "lastModifiedBy": peer_key,
            "ocrAssetIds": list(dict.fromkeys([*local_sync["ocrAssetIds"], *inc_ocr_aids])),
            "ocrText": eff_ocr,
        }
        atomic_write_bytes(vault._note_path(note_id), encrypt_json(merged_note, dek, kind=KIND_NOTE, file_id=note_id))
        vault._index[note_id] = make_index_entry(merged_note, prev_ocr_text=eff_ocr)
        if hasattr(vault, "_fts"):
            vault._fts.upsert_note(vault._index[note_id], note=merged_note, vault=vault)
        vault._persist_index()
        return {"action": "updated", "note": vault.get_note(note_id), "summary": _finish_peer_for(note_id, saved_hash, merged_note["syncMeta"]["rev"])}

    if not vault._note_path(note_id).is_file():
        inc.pop("sortOrder", None)
        inc["ocrText"] = inc_ocr_text
        created = vault._create_note_internal(inc, persist_index=False)
        saved_hash = compute_note_content_hash(created)
        peer_record = {
            "label": sender_label or "已配对设备",
            "platform": sender_platform or "",
            "lastSyncedRev": inc_rev,
            "lastSyncedHash": saved_hash,
            "peerLastHash": inc_hash,
            "lastSyncedAt": utc_now_iso(),
            "autoPush": False,
            "syncedAssetIds": list(present_aids),
        }
        created["syncMeta"] = {
            "rev": inc_rev,
            "contentHash": saved_hash,
            "baseHash": saved_hash,
            "lastModifiedBy": peer_key if record_peer else "",
            "ocrAssetIds": list(dict.fromkeys(inc_ocr_aids)),
            "ocrText": inc_ocr_text[:4000],
            "peers": {peer_key: peer_record} if record_peer else {},
        }
        atomic_write_bytes(vault._note_path(note_id), encrypt_json(created, dek, kind=KIND_NOTE, file_id=note_id))
        vault._index[note_id] = make_index_entry(created, prev_ocr_text=inc_ocr_text)
        if hasattr(vault, "_fts"):
            vault._fts.upsert_note(vault._index[note_id], note=created, vault=vault)
        vault._persist_index()
        return {"action": "created", "note": created, "summary": public_summary(vault._index[created["id"]])}

    local_note = vault.get_note(note_id)
    local_sync = _normalize_sync_meta(local_note.get("syncMeta"), local_note)
    local_hash = compute_note_content_hash(local_note)
    prev_peer = local_sync["peers"].get(peer_key) or {}
    last_synced_hash = str(prev_peer.get("lastSyncedHash") or local_sync.get("baseHash") or "")
    peer_last_hash = str(prev_peer.get("peerLastHash") or "")

    def _finish_peer(shash: str, srev: int) -> dict[str, Any]:
        if not record_peer:
            return public_summary(vault._index[note_id])
        return vault.record_note_synced(
            note_id, peer_key, sender_label, sender_platform,
            synced_hash=shash, peer_last_hash=inc_hash, synced_rev=srev, synced_asset_ids=present_aids,
        )

    trashed_changed = ("trashed" in inc) and (bool(inc.get("trashed", False)) != bool(local_note.get("trashed", False)))
    nb_changed = bool(space_id.startswith("space_") and str(local_note.get("notebookId") or "").strip().lower() != space_id)

    if not trashed_changed and not nb_changed and (inc_hash == local_hash or inc_norm_hash == local_hash or (peer_last_hash and inc_hash == peer_last_hash and local_hash == last_synced_hash)):
        local_sync["ocrAssetIds"] = list(dict.fromkeys([*local_sync["ocrAssetIds"], *inc_ocr_aids]))
        local_note["syncMeta"] = local_sync
        atomic_write_bytes(vault._note_path(note_id), encrypt_json(local_note, dek, kind=KIND_NOTE, file_id=note_id))
        if inc_ocr_text:
            vault.update_note_ocr_text(note_id, inc_ocr_text, append=True)
        return {"action": "unchanged", "note": vault.get_note(note_id), "summary": _finish_peer(local_hash, max(local_sync["rev"], inc_rev))}

    local_clean = bool(last_synced_hash and local_hash == last_synced_hash)
    known_clean_bases = {h for h in (local_hash, last_synced_hash, peer_last_hash) if h}
    incoming_extends = bool(inc_base and (inc_base == local_hash or (local_clean and inc_base in known_clean_bases)))
    if incoming_extends or local_clean or (not inc_base and not last_synced_hash) or inc_hash == local_hash or inc_norm_hash == local_hash:
        snapshot_cb(note_id, label="同步前") if snapshot_cb is not None else vault._write_history_snapshot(local_note, label="同步前", auto=True)
        merged_note = copy.deepcopy(local_note)
        merged_note["title"] = (inc.get("title") or "").strip() or local_note.get("title", "未命名笔记")
        merged_note["tags"] = [str(t).strip() for t in (inc.get("tags") or []) if str(t).strip()]
        merged_note["content"] = copy.deepcopy(inc.get("content"))
        merged_note["updatedAt"] = inc.get("updatedAt") or utc_now_iso()
        if space_id.startswith("space_"):
            merged_note["notebookId"] = space_id
        _apply_note_lock_field(vault, note_id, local_note, merged_note, normalize_note_lock(inc.get("noteLock")))
        if "trashed" in inc:
            merged_note["trashed"] = bool(inc["trashed"])
        if merged_note.get("trashed"):
            merged_note["trashedAt"] = str(inc.get("trashedAt") or local_note.get("trashedAt") or utc_now_iso())
        else:
            merged_note.pop("trashedAt", None)
        saved_hash = compute_note_content_hash(merged_note)
        prev_ocr = str((vault._index.get(note_id) or {}).get("ocrText") or local_sync.get("ocrText") or "")
        eff_ocr = (inc_ocr_text or prev_ocr)[:4000]
        merged_sync = {
            **copy.deepcopy(local_sync),
            "rev": max(local_sync["rev"], inc_rev),
            "contentHash": saved_hash,
            "baseHash": saved_hash,
            "lastModifiedBy": peer_key,
            "ocrAssetIds": list(dict.fromkeys([*local_sync["ocrAssetIds"], *inc_ocr_aids])),
            "ocrText": eff_ocr,
        }
        merged_note["syncMeta"] = merged_sync
        atomic_write_bytes(vault._note_path(note_id), encrypt_json(merged_note, dek, kind=KIND_NOTE, file_id=note_id))
        vault._index[note_id] = make_index_entry(merged_note, prev_ocr_text=eff_ocr)
        if hasattr(vault, "_fts"):
            vault._fts.upsert_note(vault._index[note_id], note=merged_note, vault=vault)
        vault._persist_index()
        return {"action": "updated", "note": vault.get_note(note_id), "summary": _finish_peer(saved_hash, merged_sync["rev"])}

    def _local_conflict_nb() -> str | None:
        raw_nb = str(local_note.get("notebookId") or "").strip()
        if raw_nb and not raw_nb.lower().startswith("space_"):
            return raw_nb
        for nb in (vault.get_public_config().get("notebooks") or []) if hasattr(vault, "get_public_config") else []:
            if isinstance(nb, dict) and not str(nb.get("id") or "").lower().startswith("space_"):
                return str(nb.get("id"))
        return None

    def _has_dup_conflict(target_hash: str) -> bool:
        if not target_hash:
            return False
        for e in vault._index.values():
            if isinstance(e, dict) and not e.get("trashed") and str(e.get("conflictOf") or "") == note_id and str(e.get("contentHash") or "") == target_hash:
                return True
        return False

    snapshot_cb(note_id, label="冲突前") if snapshot_cb is not None else vault._write_history_snapshot(local_note, label="冲突前", auto=True)
    local_ts, inc_ts = str(local_note.get("updatedAt") or ""), str(inc.get("updatedAt") or "")
    inc_ep, loc_ep = _parse_iso_float(inc_ts), _parse_iso_float(local_ts)
    inc_wins = (inc_ep >= loc_ep) if (inc_ep is not None and loc_ep is not None) else (inc_ts >= local_ts)
    prev_ocr = str((vault._index.get(note_id) or {}).get("ocrText") or local_sync.get("ocrText") or "")
    if inc_wins:
        conflict_summary = None
        if not _has_dup_conflict(local_hash):
            _, conflict_summary = vault.create_note({
                "type": local_note["type"],
                "title": f"{local_note.get('title', '未命名笔记')}（冲突副本）",
                "notebookId": _local_conflict_nb(),
                "tags": list(local_note.get("tags") or []),
                "pinned": False,
                "sortOrder": float(local_note.get("sortOrder", 0.0)) + 1.0,
                "content": copy.deepcopy(local_note.get("content")),
                "conflictOf": note_id,
                "ocrText": prev_ocr,
            })
        main_note = copy.deepcopy(local_note)
        main_note["title"] = (inc.get("title") or "").strip() or local_note.get("title", "未命名笔记")
        main_note["tags"] = [str(t).strip() for t in (inc.get("tags") or []) if str(t).strip()]
        main_note["content"] = copy.deepcopy(inc.get("content"))
        main_note["updatedAt"] = inc_ts or utc_now_iso()
        _apply_note_lock_field(vault, note_id, local_note, main_note, normalize_note_lock(inc.get("noteLock")))
        saved_hash = compute_note_content_hash(main_note)
        main_sync = {
            **copy.deepcopy(local_sync),
            "rev": max(local_sync["rev"], inc_rev) + 1,
            "contentHash": saved_hash,
            "baseHash": saved_hash,
            "lastModifiedBy": peer_key,
            "ocrAssetIds": list(dict.fromkeys([*local_sync["ocrAssetIds"], *inc_ocr_aids])),
            "ocrText": (inc_ocr_text or prev_ocr)[:4000],
        }
        main_note["syncMeta"] = main_sync
        atomic_write_bytes(vault._note_path(note_id), encrypt_json(main_note, dek, kind=KIND_NOTE, file_id=note_id))
        vault._index[note_id] = make_index_entry(main_note, prev_ocr_text=inc_ocr_text or prev_ocr)
        if hasattr(vault, "_fts"):
            vault._fts.upsert_note(vault._index[note_id], note=main_note, vault=vault)
        vault._persist_index()
        return {"action": "conflict", "note": vault.get_note(note_id), "summary": _finish_peer(saved_hash, main_sync["rev"]), "conflictCopy": conflict_summary}

    conflict_summary = None
    if not _has_dup_conflict(inc_norm_hash):
        _, conflict_summary = vault.create_note({
            "type": inc["type"],
            "title": f"{(inc.get('title') or local_note.get('title', '未命名笔记')).strip()}（冲突副本）",
            "notebookId": _local_conflict_nb(),
            "tags": [str(t).strip() for t in (inc.get("tags") or []) if str(t).strip()],
            "pinned": False,
            "sortOrder": float(local_note.get("sortOrder", 0.0)) + 1.0,
            "content": copy.deepcopy(inc.get("content")),
            "conflictOf": note_id,
            "ocrText": inc_ocr_text,
        })
    return {"action": "conflict", "note": vault.get_note(note_id), "summary": _finish_peer(local_hash, max(local_sync["rev"], inc_rev)), "conflictCopy": conflict_summary}
