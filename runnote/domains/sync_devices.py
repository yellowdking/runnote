"""Paired device lifecycle, mutual unpair notification, and strict pairing guards (`runnote/domains/sync_devices.py`)."""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any

from ..qr_codec import (
    SYNCTOOL_PROFILE_SCHEMA,
    _map_sync_error,
    _secure_delete_dir,
    _ts_to_iso,
)


def is_active_paired_device_on_engine(engine: Any, device_id: str, *, allow_bg: bool = False) -> bool:
    """Return True iff `device_id` exists in local `keystore.json` and is NOT revoked."""
    did = (device_id or "").strip().lower()
    if not did:
        return False
    try:
        cfg_dir = engine._ensure_hydrated(allow_bg=allow_bg)
        ks = engine._read_keystore_dict(cfg_dir)
        devices = ks.get("devices") if isinstance(ks.get("devices"), dict) else {}
        for k, card in devices.items():
            if str(k).strip().lower() == did and isinstance(card, dict) and not card.get("revoked", False):
                return True
    except Exception:
        pass
    return False


def get_local_device_id_on_engine(engine: Any, *, allow_bg: bool = False) -> str:
    try:
        cfg_dir = engine._ensure_hydrated(allow_bg=allow_bg)
        ks = engine._read_keystore_dict(cfg_dir)
        meta = engine._read_sync_meta(cfg_dir)
        return str(meta.get("deviceId") or ks.get("device_id") or "").strip().lower()
    except Exception:
        return ""


def send_device_unpair_frame_on_engine(
    engine: Any,
    target_device_id: str,
    *,
    allow_bg: bool = False,
) -> bool:
    """Best-effort send a signed `device_unpair` control frame BEFORE deleting local credentials."""
    dev_id = (target_device_id or "").strip()
    if not dev_id or engine.bin_path is None:
        return False
    if not is_active_paired_device_on_engine(engine, dev_id, allow_bg=allow_bg):
        return False
    local_id = get_local_device_id_on_engine(engine, allow_bg=allow_bg)
    stage_dir = Path(tempfile.mkdtemp(prefix=f"RunNote_prof_{os.getpid()}_"))
    try:
        with contextlib.suppress(OSError):
            os.chmod(stage_dir, 0o700)
        payload = {
            "op": "device_unpair",
            "deviceId": local_id,
            "updatedAt": int(time.time()),
        }
        meta_file = stage_dir / "unpair.json"
        meta_file.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        rc, _, _, err_obj = engine._run_cli(
            [
                "send",
                "--to",
                dev_id,
                "--mode",
                "spool",
                "--schema",
                SYNCTOOL_PROFILE_SCHEMA,
                "--inline-json",
                str(meta_file),
            ],
            timeout=10.0,
            allow_bg=allow_bg,
        )
        return rc == 0 and err_obj is None
    except Exception:
        return False
    finally:
        _secure_delete_dir(stage_dir)


def list_devices_on_engine(engine: Any) -> dict[str, Any]:
    if engine.bin_path is None:
        return {"ok": False, "error": "未检测到同步组件"}
    init_res = engine._ensure_relay_initialized()
    if not init_res.get("ok"):
        return init_res
    engine.prune_inactive_devices(force=True)
    try:
        rc, _, data, err_obj = engine._run_cli(["device", "list"], timeout=15.0)
        if rc != 0 or err_obj is not None:
            return {"ok": False, "error": _map_sync_error(err_obj, "获取设备列表失败")}
        devices: list[dict[str, Any]] = []
        for item in data or []:
            if not isinstance(item, dict):
                continue
            devices.append(
                {
                    "id": str(item.get("device_id") or ""),
                    "label": str(item.get("label") or "未命名设备"),
                    "platform": str(item.get("platform") or ""),
                    "createdAt": _ts_to_iso(item.get("paired_at")),
                }
            )
        return {"ok": True, "devices": devices}
    except PermissionError as exc:
        return {"ok": False, "error": str(exc)}
    except Exception:
        return {"ok": False, "error": "获取设备列表失败"}


def revoke_device_on_engine(
    engine: Any,
    device_id: str,
    *,
    notify_peer: bool = True,
    allow_bg: bool = False,
) -> dict[str, Any]:
    """Revoke paired device locally & on relay; optionally notify peer first for mutual unpair."""
    dev_id = (device_id or "").strip()
    if not dev_id:
        return {"ok": False, "error": "缺少设备标识"}
    if engine.bin_path is None:
        return {"ok": False, "error": "未检测到同步组件"}
    try:
        if notify_peer:
            with contextlib.suppress(Exception):
                send_device_unpair_frame_on_engine(engine, dev_id, allow_bg=allow_bg)
        rc, _, _, err_obj = engine._run_cli(["device", "revoke", dev_id], timeout=20.0, allow_bg=allow_bg)
        if rc != 0 or err_obj is not None:
            # If peer was already absent from keystore during a remote unpair, treat as idempotent success.
            if not notify_peer and isinstance(err_obj, dict) and str(err_obj.get("code") or "") == "ERR_DEVICE_UNTRUSTED":
                pass
            else:
                return {"ok": False, "error": _map_sync_error(err_obj, "移除设备失败")}
        with contextlib.suppress(Exception):
            cfg_dir = engine._ensure_hydrated(allow_bg=allow_bg)
            meta = engine._read_sync_meta(cfg_dir)
            tx_map = dict(meta.get("deviceLastTransferAt") or {})
            lbl_map = dict(meta.get("deviceLabelUpdatedAt") or {})
            known_map = dict(meta.get("peerKnownAssets") or {})
            for key in (dev_id, dev_id.lower()):
                tx_map.pop(key, None)
                lbl_map.pop(key, None)
                known_map.pop(key, None)
            engine._write_sync_meta(
                cfg_dir,
                {
                    "deviceLastTransferAt": tx_map,
                    "deviceLabelUpdatedAt": lbl_map,
                    "peerKnownAssets": known_map,
                },
            )
        if getattr(engine._vault, "is_unlocked", False) and hasattr(engine._vault, "clear_peer_autopush"):
            with contextlib.suppress(Exception):
                engine._vault.clear_peer_autopush(dev_id)
        engine._persist_state(allow_bg=allow_bg)
        # If UI is locked and no paired devices remain, tear down bg sync watcher & wipe bg key immediately!
        if not getattr(engine._vault, "is_unlocked", False) and not engine.has_bg_sync_targets():
            with contextlib.suppress(Exception):
                engine.stop_bg_watcher()
            with contextlib.suppress(Exception):
                engine.lock(keep_bg_watch=False)
            if hasattr(engine._vault, "clear_bg_sync_key"):
                with contextlib.suppress(Exception):
                    engine._vault.clear_bg_sync_key()
        return {"ok": True, "deviceId": dev_id}
    except PermissionError as exc:
        return {"ok": False, "error": str(exc)}
    except Exception:
        return {"ok": False, "error": "移除设备失败"}


def share_note_strict_on_engine(engine: Any, note_id: str, device_id: str = "", mode: str = "qr") -> dict[str, Any]:
    """Send note to an already-paired device OR initiate a one-shot transfer (NEVER implicitly pairs!)."""
    if not note_id:
        return {"ok": False, "error": "请选择要分享的笔记"}
    if engine.bin_path is None:
        return {"ok": False, "error": "未检测到同步组件"}
    init_res = engine._ensure_relay_initialized()
    if not init_res.get("ok"):
        return init_res
    try:
        engine._vault.get_note(note_id)
    except FileNotFoundError:
        return {"ok": False, "error": "找不到该笔记"}

    dev_id = (device_id or "").strip()
    if dev_id:
        ping_res = engine.ping()
        if not ping_res.get("ok"):
            return {"ok": False, "error": ping_res.get("error") or "无法连接中继服务"}
        ks_label, ks_platform = engine._lookup_device_meta(dev_id)
        send_res = engine.send_note(dev_id, note_id, peer_label=ks_label, peer_platform=ks_platform)
        if not send_res.get("ok"):
            return send_res
        return {
            "ok": True,
            "state": "completed",
            "phase": "sent",
            "noteId": note_id,
            "deviceId": dev_id,
            "peerLabel": send_res.get("peerLabel") or ks_label or "已配对设备",
            "latencyMs": int(ping_res.get("latencyMs") or 0),
            "uploadedAssetCount": int(send_res.get("uploadedAssetCount") or 0),
            "reusedAssetCount": int(send_res.get("reusedAssetCount") or 0),
            "incremental": bool(send_res.get("incremental", False)),
            "summary": send_res.get("summary"),
        }

    # Unpaired transfer: strictly one-shot, NEVER adds recipient to paired devices!
    return engine.send_oneshot(note_id, mode=(mode or "qr").strip().lower())


def bg_load_sync_state_from_vault(vault: Any, dek: bytes) -> bytes | None:
    from ..crypto import VaultCorruptionError, decrypt_envelope
    from ..vault_codec import KIND_SYNC_STATE

    if not vault.sync_state_path.is_file():
        return None
    try:
        return decrypt_envelope(vault.sync_state_path.read_bytes(), dek, expected_kind=KIND_SYNC_STATE, file_id="sync_state")
    except VaultCorruptionError:
        return None


def bg_save_sync_state_in_vault(vault: Any, dek: bytes, blob: bytes) -> None:
    from ..crypto import atomic_write_bytes, encrypt_envelope
    from ..vault_codec import KIND_SYNC_STATE

    atomic_write_bytes(vault.sync_state_path, encrypt_envelope(blob, dek, kind=KIND_SYNC_STATE, file_id="sync_state", compress=True))


def replace_note_asset_in_vault(
    vault: Any, dek: bytes, note_id: str, old_asset_id: str, data_url: str, mime: str = "image/jpeg", *, mark_ocr_indexed: bool = True
) -> dict[str, Any]:
    import copy
    from ..vault_codec import public_summary, save_encrypted_asset_file

    old_aid = str(old_asset_id or "").strip().lower()
    new_aid, detected_mime = save_encrypted_asset_file(vault.assets_dir, dek, data_url, mime=mime or "image/jpeg")
    note = vault.get_note(note_id)
    pre_snapshot_note = copy.deepcopy(note)
    content = note.get("content") if isinstance(note.get("content"), dict) else {}
    changed = False
    if old_aid and new_aid != old_aid:
        for str_key in ("html", "markdown", "body", "bodyHtml"):
            val = content.get(str_key)
            if isinstance(val, str) and old_aid in val:
                content[str_key], changed = val.replace(old_aid, new_aid), True
        for emb in (content.get("embeds") if isinstance(content.get("embeds"), list) else []):
            if isinstance(emb, dict):
                for ekey in ("snapshotAssetId", "assetId"):
                    if str(emb.get(ekey) or "").lower() == old_aid:
                        emb[ekey], changed = new_aid, True
    note["content"] = content
    if changed:
        vault._write_history_snapshot(pre_snapshot_note, label="替换原图前", auto=False)
        _, summary = vault.save_note(note, skip_auto_history=True)
    else:
        prev_entry = vault._index.get(note_id)
        summary = public_summary(prev_entry) if prev_entry else {}
    if mark_ocr_indexed:
        vault.record_note_ocr_asset(note_id, new_aid)
    return {"newAssetId": new_aid, "oldAssetId": old_aid, "mime": detected_mime, "note": vault.get_note(note_id), "summary": summary}


def restore_backup_in_vault(vault: Any, src_path: str | Path, *, atomic_write_fn: Any = None) -> dict[str, Any]:
    import shutil
    from datetime import datetime
    from ..crypto import atomic_write_bytes
    from ..vault_codec import validate_and_stage_restore_archive

    aw = atomic_write_fn or atomic_write_bytes
    staged_files = validate_and_stage_restore_archive(vault.data_dir, src_path)
    vault._ensure_dirs()
    if vault.exists:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        vault.export_backup(vault.backups_dir / f"pre_restore_{ts}.rnbak")
    for d in (vault.notes_dir, vault.assets_dir, vault.history_dir):
        if d.is_dir():
            for item in d.iterdir():
                shutil.rmtree(item, ignore_errors=True) if item.is_dir() else item.unlink()
    for p in (vault.config_path, vault.index_path, vault.manifest_path, vault.sync_state_path, vault.doc_text_cache_path):
        if p.is_file():
            p.unlink()
    manifest_resolved = vault.manifest_path.resolve()
    manifest_items = [(t, b) for t, b in staged_files if t.resolve() == manifest_resolved]
    body_items = [(t, b) for t, b in staged_files if t.resolve() != manifest_resolved]
    for target, blob in body_items:
        aw(target, blob)
    for target, blob in manifest_items:
        aw(target, blob, mode=0o600)
    vault._tighten_posix_perms()
    vault.force_clear_memory()
    status = vault.status()
    if status.get("authMode") == "local":
        vault.unlock("")
        return {"status": vault.status(), "needsUnlock": False}
    return {"status": status, "needsUnlock": True}


def bg_list_pullable_catalog_from_vault(vault: Any, dek: bytes) -> list[dict[str, Any]]:
    """Read-only catalog of pullable notes (strictly excludes trashed & privacy-locked notes)."""
    from ..crypto import KIND_INDEX, VaultCorruptionError, decrypt_json
    from ..vault_codec import SAFE_ID_RE

    if vault._dek is not None and vault._index:
        entries_map = vault._index
    elif vault.index_path.is_file():
        try:
            loaded = decrypt_json(vault.index_path.read_bytes(), dek, expected_kind=KIND_INDEX, file_id="index")
            raw_notes = loaded.get("notes") if isinstance(loaded, dict) else {}
            entries_map = raw_notes if isinstance(raw_notes, dict) else {}
        except VaultCorruptionError:
            entries_map = {}
    else:
        entries_map = {}

    catalog: list[dict[str, Any]] = []
    for nid, entry in entries_map.items():
        if not isinstance(entry, dict) or entry.get("trashed") or entry.get("noteLocked"):
            continue
        clean_id = str(entry.get("id") or nid or "").strip()
        if not clean_id or not SAFE_ID_RE.match(clean_id):
            continue
        catalog.append(
            {
                "id": clean_id,
                "title": str(entry.get("title") or "无标题")[:120],
                "type": str(entry.get("type") or "text"),
                "updatedAt": str(entry.get("updatedAt") or ""),
                "rev": int(entry.get("rev") or 1),
                "contentHash": str(entry.get("contentHash") or ""),
                "tags": [str(t).strip() for t in (entry.get("tags") or []) if str(t).strip()][:16],
            }
        )
    catalog.sort(key=lambda item: item.get("updatedAt") or "", reverse=True)
    return catalog


def bg_get_pullable_note_from_vault(vault: Any, dek: bytes, note_id: str) -> tuple[dict[str, Any], str]:
    """Read-only single note decrypt; hard-rejects trashed or privacy-locked notes."""
    from ..crypto import KIND_NOTE, decrypt_json
    from ..domains.note_lock_api import normalize_note_lock
    from ..vault_codec import SAFE_ID_RE

    nid = str(note_id or "").strip()
    if not nid or not SAFE_ID_RE.match(nid):
        raise FileNotFoundError("找不到该笔记")
    npath = vault._note_path(nid)
    if not npath.is_file():
        raise FileNotFoundError("找不到该笔记")
    note = decrypt_json(npath.read_bytes(), dek, expected_kind=KIND_NOTE, file_id=nid)
    if not isinstance(note, dict) or note.get("trashed") or normalize_note_lock(note.get("noteLock")) is not None:
        raise PermissionError("该笔记受隐私锁保护或不可获取")
    ocr_text = str((vault._index.get(nid) or {}).get("ocrText") or "") if (vault._dek is not None and nid in vault._index) else ""
    if not ocr_text:
        smeta = note.get("syncMeta") if isinstance(note.get("syncMeta"), dict) else {}
        ocr_text = str(smeta.get("ocrText") or note.get("ocrText") or "")
    return note, ocr_text[:4000]
