"""Portable vault storage engine for 润记 (RunNote)."""

from __future__ import annotations

import base64
import binascii
import copy
import functools
import hashlib
import json
import os
import re
import secrets
import shutil
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from . import __version__
from .crypto import (
    DEFAULT_KDF_PARAMS, FORMAT_VERSION, KIND_ASSET, KIND_CONFIG, KIND_INDEX, KIND_NOTE,
    VaultAuthError, VaultCorruptionError, atomic_write_bytes, atomic_write_json, b64d, b64e,
    decrypt_envelope, decrypt_json, derive_kek, derive_kek_from_params, encrypt_envelope,
    encrypt_json, generate_dek, generate_salt, unwrap_dek, wrap_dek, zero_bytearray,
)
from .domains.fts_search import DOC_TEXT_CACHE_FILENAME, FtsSearchIndex
from .domains.note_lock_api import normalize_note_lock
from .domains.registry import note_type_registry
from .templates import DEFAULT_NOTEBOOKS, default_content_for_type, get_seed_templates, get_template_by_id
from .vault_codec import (
    ASSET_HEX_RE, DEFAULT_OCR_PORT, KIND_HISTORY, KIND_SYNC_STATE, SAFE_ID_RE,
    SORT_REBALANCE_EPS, SORT_STEP, TAG_RE, VALID_NOTE_TYPES, WS_RE, _collect_asset_hashes,
    _content_fingerprint, _inline_html_to_md, _normalize_sync_meta, _parse_host_port_fallback,
    _strip_html, apply_incoming_sync_note_in_vault, canonical_json_str, compute_note_content_hash,
    default_config, default_sync_meta, empty_all_trash_in_vault, export_vault_archive, extract_search_and_excerpt, html_to_markdown,
    list_note_history_files, make_index_entry, markdown_to_html, max_peer_sync_epoch_in_vault,
    mutate_peer_meta_in_vault, normalize_ocr_endpoint, normalize_ocr_host_port, prune_orphan_asset_files, public_summary,
    purge_expired_trash_in_vault, rank_note_search_results, read_encrypted_asset_file,
    read_note_history_file, resolve_app_dir, resolve_data_dir, save_encrypted_asset_bytes, save_encrypted_asset_file,
    summarize_sync_meta, utc_now_iso, validate_and_stage_restore_archive, write_note_history_file,
)

HISTORY_MIN_INTERVAL_SEC = 120.0
HISTORY_MAX_PER_NOTE = 30


class VaultLockedError(Exception):
    """Raised when an operation requires an unlocked vault."""


def _synchronized(fn):
    """Serialize access to VaultManager state across UI, sync, and tray threads."""

    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return fn(self, *args, **kwargs)

    return wrapper


class VaultManager:
    """Manages the portable RunNoteConfig folder."""

    def __init__(
        self,
        data_dir: str | Path | None = None,
        *,
        kdf_params: dict[str, Any] | None = None,
        history_min_interval_sec: float = HISTORY_MIN_INTERVAL_SEC,
        history_max_per_note: int = HISTORY_MAX_PER_NOTE,
    ):
        self._lock = threading.RLock()
        self.data_dir = resolve_data_dir(data_dir)
        self._migrate_legacy_data_dir()
        self.data_dir.mkdir(parents=True, exist_ok=True)

        self.notes_dir = self.data_dir / "notes"
        self.history_dir = self.data_dir / "history"
        self.assets_dir = self.data_dir / "assets"
        self.backups_dir = self.data_dir / "backups"
        self.manifest_path = self.data_dir / "vault.json"
        self.config_path = self.data_dir / "config.enc"
        self.index_path = self.data_dir / "index.enc"
        self.sync_state_path = self.data_dir / "sync_state.enc"
        self.doc_text_cache_path = self.data_dir / DOC_TEXT_CACHE_FILENAME
        self._tighten_posix_perms()

        self._kdf_params = dict(kdf_params or DEFAULT_KDF_PARAMS)
        self._history_min_interval_sec = float(history_min_interval_sec)
        self._history_max_per_note = max(1, int(history_max_per_note))
        self._dek: bytearray | None = None
        self._manifest: dict[str, Any] | None = None
        self._config: dict[str, Any] = default_config()
        self._index: dict[str, dict[str, Any]] = {}
        self._fts = FtsSearchIndex()
        self._unlocked_note_ids: set[str] = set()
        self._last_snapshot_meta: dict[str, tuple[float, str]] = {}
        self._last_trash_purge_mono: float = 0.0

    def _migrate_legacy_data_dir(self) -> None:
        """Seamlessly migrate legacy sibling RunNoteData -> RunNoteConfig on upgrade."""
        if self.data_dir.name != "RunNoteConfig":
            return
        if (self.data_dir / "vault.json").is_file():
            return
        legacy_dir = self.data_dir.parent / "RunNoteData"
        if not (legacy_dir / "vault.json").is_file():
            return
        try:
            if not self.data_dir.exists():
                shutil.move(str(legacy_dir), str(self.data_dir))
                return
            self.data_dir.mkdir(parents=True, exist_ok=True)
            for item in list(legacy_dir.iterdir()):
                dest = self.data_dir / item.name
                if not dest.exists():
                    shutil.move(str(item), str(dest))
            if not any(legacy_dir.iterdir()):
                legacy_dir.rmdir()
        except OSError:
            pass

    @property
    def is_unlocked(self) -> bool:
        return self._dek is not None

    @property
    def exists(self) -> bool:
        return self.manifest_path.is_file()

    def _read_manifest(self) -> dict[str, Any] | None:
        if not self.manifest_path.is_file():
            return None
        try:
            with open(self.manifest_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
            raise VaultCorruptionError("清单文件已损坏") from exc
        if not isinstance(data, dict):
            raise VaultCorruptionError("清单文件格式无效")
        return data

    def _require_unlocked(self) -> bytearray:
        if self._dek is None:
            raise VaultLockedError("尚未解锁")
        return self._dek

    def _tighten_posix_perms(self) -> None:
        if os.name == "nt":
            return
        for d in (self.data_dir, self.notes_dir, self.history_dir, self.assets_dir, self.backups_dir):
            if d.is_dir():
                try:
                    os.chmod(d, 0o700)
                except OSError:
                    pass
        if self.manifest_path.is_file():
            try:
                os.chmod(self.manifest_path, 0o600)
            except OSError:
                pass

    def _sweep_orphan_tmp_files(self) -> int:
        removed = 0
        dirs = [self.data_dir, self.notes_dir, self.assets_dir, self.backups_dir]
        if self.history_dir.is_dir():
            dirs.append(self.history_dir)
            try:
                dirs.extend(p for p in self.history_dir.iterdir() if p.is_dir())
            except OSError:
                pass
        for d in dirs:
            if not d.is_dir():
                continue
            try:
                entries = list(d.iterdir())
            except OSError:
                continue
            for item in entries:
                if item.name.startswith(".") and item.name.endswith(".tmp") and item.is_file():
                    try:
                        item.unlink(missing_ok=True)
                        removed += 1
                    except OSError:
                        pass
        return removed

    def _ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.notes_dir.mkdir(parents=True, exist_ok=True)
        self.history_dir.mkdir(parents=True, exist_ok=True)
        self.assets_dir.mkdir(parents=True, exist_ok=True)
        self.backups_dir.mkdir(parents=True, exist_ok=True)
        self._tighten_posix_perms()

    def _migrate_ocr_config_dict(self, loaded_ocr: Any) -> tuple[dict[str, Any], bool]:
        from .ocr_client import migrate_ocr_config_dict

        return migrate_ocr_config_dict(loaded_ocr)

    def _migrate_voice_config_dict(self, loaded_voice: Any) -> tuple[dict[str, Any], bool]:
        from .voice_client import migrate_voice_config_dict

        return migrate_voice_config_dict(loaded_voice)

    def _ensure_index_sort_orders(self) -> bool:
        """Ensure every index entry has numeric sortOrder & sync summary fields."""
        changed = False
        missing = [e for e in self._index.values() if e.get("sortOrder") is None]
        if missing:
            missing.sort(key=lambda e: e.get("updatedAt") or "", reverse=True)
            base = max((float(e["sortOrder"]) for e in self._index.values() if e.get("sortOrder") is not None), default=0.0)
            for idx, entry in enumerate(missing):
                entry["sortOrder"] = base + (idx + 1) * SORT_STEP
            changed = True
        for entry in self._index.values():
            if "rev" not in entry:
                entry["rev"] = 1
                changed = True
            if "syncBadge" not in entry:
                entry["syncBadge"] = "none"
                changed = True
            if "syncedPeers" not in entry:
                entry["syncedPeers"] = []
                changed = True
            if "autoPush" not in entry:
                entry["autoPush"] = False
                changed = True
            if "noteLocked" not in entry:
                entry["noteLocked"] = False
                entry["noteLockBiometric"] = False
                changed = True
        return changed

    def _next_top_sort_order(self, pinned: bool = False) -> float:
        orders = [
            float(e["sortOrder"])
            for e in self._index.values()
            if not e.get("trashed") and bool(e.get("pinned", False)) == bool(pinned) and e.get("sortOrder") is not None
        ]
        if not orders:
            return 0.0
        return min(orders) - SORT_STEP

    @_synchronized
    def status(self) -> dict[str, Any]:
        corrupt = False
        try:
            manifest = self._manifest or self._read_manifest()
        except VaultCorruptionError:
            manifest = None
            corrupt = True
        auth_mode = manifest.get("authMode") if manifest else None
        out: dict[str, Any] = {
            "exists": manifest is not None or self.manifest_path.is_file(),
            "unlocked": self.is_unlocked,
            "authMode": auth_mode,
            "hasPassword": auth_mode == "password",
            "dataDir": str(self.data_dir),
            "appVersion": __version__,
            "isPortable": True,
        }
        if corrupt:
            out["corrupt"] = True
        return out

    @_synchronized
    def init_vault(self, mode: str = "local", password: str = "") -> dict[str, Any]:
        if self.exists:
            raise ValueError("数据目录已存在，请直接打开")
        eff_mode = (mode or "local").strip() or "local"
        if eff_mode not in ("password", "local"):
            raise ValueError("无效的认证模式")
        if eff_mode == "password" and len(password) < 4:
            raise ValueError("密码至少需要 4 位字符")

        self._ensure_dirs()
        self._sweep_orphan_tmp_files()
        vault_id = str(uuid.uuid4())
        dek_buf = bytearray(generate_dek())
        kek_buf: bytearray | None = None
        try:
            if eff_mode == "password":
                salt = generate_salt(16)
                kdf_entry = {**self._kdf_params, "salt": b64e(salt)}
                kek_buf = bytearray(derive_kek_from_params(password, kdf_entry))
                wrapped = wrap_dek(dek_buf, kek_buf, vault_id=vault_id, auth_mode="password", version=FORMAT_VERSION)
                manifest = {
                    "formatVersion": FORMAT_VERSION,
                    "vaultId": vault_id,
                    "authMode": "password",
                    "createdAt": utc_now_iso(),
                    "kdf": kdf_entry,
                    "wrappedDek": wrapped,
                }
            else:
                kek_buf = bytearray(generate_dek())
                wrapped = wrap_dek(dek_buf, kek_buf, vault_id=vault_id, auth_mode="local", version=FORMAT_VERSION)
                manifest = {
                    "formatVersion": FORMAT_VERSION,
                    "vaultId": vault_id,
                    "authMode": "local",
                    "createdAt": utc_now_iso(),
                    "localKey": b64e(bytes(kek_buf)),
                    "wrappedDek": wrapped,
                }

            atomic_write_json(self.manifest_path, manifest, mode=0o600)
            self._manifest = manifest
            self._dek = bytearray(dek_buf)
        finally:
            zero_bytearray(dek_buf)
            zero_bytearray(kek_buf)
        self._config = default_config()
        self._index = {}
        self._fts.clear()
        self._unlocked_note_ids.clear()
        self._last_snapshot_meta = {}

        first_note_id = None
        for idx, tpl in enumerate(get_seed_templates()):
            created = self._create_note_internal(
                {"type": tpl["type"], "title": tpl["name"], "notebookId": tpl.get("notebookId"), "tags": tpl.get("tags", []), "pinned": tpl.get("pinned", False), "favorite": tpl.get("favorite", False), "sortOrder": float(idx) * SORT_STEP, "content": tpl["content"]},
                persist_index=False,
            )
            if first_note_id is None:
                first_note_id = created["id"]

        self._config["lastNoteId"] = first_note_id
        self._persist_config()
        self._persist_index()
        return {"status": self.status(), "config": self.get_public_config(), "notes": self.list_notes()}

    @_synchronized
    def unlock(self, password: str = "") -> dict[str, Any]:
        manifest = self._read_manifest()
        if manifest is None:
            raise FileNotFoundError("尚未初始化数据目录")

        kek_buf: bytearray | None = None
        dek_buf: bytearray | None = None
        try:
            try:
                vault_id = str(manifest["vaultId"])
                auth_mode = manifest.get("authMode", "password")
                version = int(manifest.get("formatVersion", FORMAT_VERSION))

                if auth_mode == "password":
                    kek_buf = bytearray(derive_kek_from_params(password, manifest["kdf"]))
                elif auth_mode == "local":
                    kek_buf = bytearray(b64d(manifest["localKey"]))
                else:
                    raise VaultCorruptionError(f"未知的认证模式: {auth_mode}")
                wrapped_dek = manifest["wrappedDek"]
            except VaultCorruptionError:
                raise
            except (KeyError, TypeError, ValueError, binascii.Error) as exc:
                raise VaultCorruptionError("清单结构无效") from exc

            dek_buf = bytearray(unwrap_dek(wrapped_dek, kek_buf, vault_id=vault_id, auth_mode=auth_mode, version=version))
            self._ensure_dirs()
            self._sweep_orphan_tmp_files()
            zero_bytearray(self._dek)
            self._manifest = manifest
            self._dek = bytearray(dek_buf)
        finally:
            zero_bytearray(kek_buf)
            zero_bytearray(dek_buf)
        self._last_snapshot_meta = {}
        self._unlocked_note_ids.clear()
        dek = self._dek

        cfg_migrated = False
        if self.config_path.is_file():
            try:
                loaded_cfg = decrypt_json(self.config_path.read_bytes(), dek, expected_kind=KIND_CONFIG, file_id="config")
                merged = default_config()
                if isinstance(loaded_cfg, dict):
                    loaded_ocr = loaded_cfg.get("ocr")
                    loaded_voice = loaded_cfg.get("voice")
                    merged.update(loaded_cfg)
                    merged["ocr"], ocr_mig = self._migrate_ocr_config_dict(loaded_ocr)
                    merged["voice"], voice_mig = self._migrate_voice_config_dict(loaded_voice)
                    tray_mig = False
                    if not bool(loaded_cfg.get("trayDefaultMigrated")):
                        merged["minimizeToTray"] = True
                        merged["trayDefaultMigrated"] = True
                        tray_mig = True
                    cfg_migrated = ocr_mig or voice_mig or tray_mig
                self._config = merged
            except VaultCorruptionError:
                self._config = default_config()
                cfg_migrated = True
        else:
            self._config = default_config()
            cfg_migrated = True

        if cfg_migrated:
            self._persist_config()

        self._index = {}
        rebuilt = False
        if self.index_path.is_file():
            try:
                loaded_index = decrypt_json(self.index_path.read_bytes(), dek, expected_kind=KIND_INDEX, file_id="index")
                if isinstance(loaded_index, dict) and isinstance(loaded_index.get("notes"), dict):
                    self._index = loaded_index["notes"]
                else:
                    rebuilt = True
            except VaultCorruptionError:
                rebuilt = True
        else:
            rebuilt = True

        if rebuilt:
            self._rebuild_index_from_notes()
        elif self._ensure_index_sort_orders():
            self._persist_index()
        self.purge_expired_trash(30)
        self._fts.clear()
        self._fts.load_doc_cache(self.data_dir, dek)
        self._fts.rebuild(self, self._index)

        return {"status": self.status(), "config": self.get_public_config(), "notes": self.list_notes()}

    def _rebuild_index_from_notes(self) -> None:
        dek = self._require_unlocked()
        rebuilt: dict[str, dict[str, Any]] = {}
        loaded_notes: list[dict[str, Any]] = []
        if self.notes_dir.is_dir():
            for p in sorted(self.notes_dir.glob("*.rn")):
                note_id = p.stem
                try:
                    note = decrypt_json(p.read_bytes(), dek, expected_kind=KIND_NOTE, file_id=note_id)
                    if isinstance(note, dict) and note.get("id"):
                        loaded_notes.append(note)
                except VaultCorruptionError:
                    continue
        loaded_notes.sort(key=lambda n: n.get("updatedAt") or "", reverse=True)
        for idx, note in enumerate(loaded_notes):
            ocr_txt = str((note.get("syncMeta") or {}).get("ocrText") or note.get("ocrText") or "")
            rebuilt[note["id"]] = make_index_entry(note, prev_ocr_text=ocr_txt, fallback_sort_order=float(idx) * SORT_STEP)
        self._index = rebuilt
        self._persist_index()

    @_synchronized
    def lock(self) -> dict[str, Any]:
        manifest = self._manifest or self._read_manifest()
        if manifest and manifest.get("authMode") == "local":
            raise PermissionError("尚未设置密码")
        zero_bytearray(self._dek)
        self._dek = None
        self._index = {}
        self._fts.clear()
        self._unlocked_note_ids.clear()
        self._config = default_config()
        self._last_snapshot_meta = {}
        self._last_trash_purge_mono = 0.0
        return self.status()

    @_synchronized
    def force_clear_memory(self) -> None:
        """Clear decrypted key and RAM cache unconditionally (used on shutdown/restore)."""
        zero_bytearray(self._dek)
        self._dek = None
        self._index = {}
        self._fts.clear()
        self._unlocked_note_ids.clear()
        self._config = default_config()
        self._manifest = None
        self._last_snapshot_meta = {}
        self._last_trash_purge_mono = 0.0

    @_synchronized
    def set_or_change_password(self, current_password: str, new_password: str) -> dict[str, Any]:
        dek = self._require_unlocked()
        if len(new_password) < 4:
            raise ValueError("新密码至少需要 4 位字符")
        manifest = self._manifest or self._read_manifest()
        if manifest is None:
            raise FileNotFoundError("数据目录不存在")

        auth_mode = manifest.get("authMode", "password")
        vault_id = manifest["vaultId"]
        version = int(manifest.get("formatVersion", FORMAT_VERSION))

        cur_kek_buf: bytearray | None = None
        new_kek_buf: bytearray | None = None
        chk_dek_buf: bytearray | None = None
        try:
            if auth_mode == "password":
                cur_kek_buf = bytearray(derive_kek_from_params(current_password, manifest["kdf"]))
                chk_dek_buf = bytearray(
                    unwrap_dek(manifest["wrappedDek"], cur_kek_buf, vault_id=vault_id, auth_mode="password", version=version)
                )

            self._ensure_dirs()
            if auth_mode == "password":
                ts = datetime.now().strftime("%Y%m%d_%H%M%S")
                backup_manifest = self.backups_dir / f"vault_{ts}.json.bak"
                if self.manifest_path.is_file():
                    shutil.copy2(self.manifest_path, backup_manifest)
                    if os.name != "nt":
                        try:
                            os.chmod(backup_manifest, 0o600)
                        except OSError:
                            pass
                    self._prune_manifest_backups(keep=5)
            else:
                for bak in self.backups_dir.glob("vault_*.json.bak"):
                    try:
                        if '"localKey"' in bak.read_text(encoding="utf-8", errors="ignore"):
                            bak.unlink(missing_ok=True)
                    except OSError:
                        pass
                import zipfile as _zf

                for rnbak in self.backups_dir.glob("*.rnbak"):
                    try:
                        with _zf.ZipFile(rnbak, "r") as zf:
                            if "vault.json" in zf.namelist() and b'"localKey"' in zf.read("vault.json"):
                                rnbak.unlink(missing_ok=True)
                    except Exception:
                        pass
            new_salt = generate_salt(16)
            new_kdf = {**self._kdf_params, "salt": b64e(new_salt)}
            new_kek_buf = bytearray(derive_kek_from_params(new_password, new_kdf))
            new_wrapped = wrap_dek(dek, new_kek_buf, vault_id=vault_id, auth_mode="password", version=FORMAT_VERSION)
            new_manifest = {
                "formatVersion": FORMAT_VERSION,
                "vaultId": vault_id,
                "authMode": "password",
                "createdAt": manifest.get("createdAt", utc_now_iso()),
                "updatedAt": utc_now_iso(),
                "kdf": new_kdf,
                "wrappedDek": new_wrapped,
            }
            atomic_write_json(self.manifest_path, new_manifest, mode=0o600)
            self._manifest = new_manifest
            return self.status()
        finally:
            zero_bytearray(cur_kek_buf)
            zero_bytearray(new_kek_buf)
            zero_bytearray(chk_dek_buf)

    @_synchronized
    def remove_password(self, current_password: str = "") -> dict[str, Any]:
        """Verify `current_password`, switch back to `local` passwordless mode, and reset `idleLockMin = 0`."""
        dek = self._require_unlocked()
        manifest = self._manifest or self._read_manifest()
        if manifest is None:
            raise FileNotFoundError("数据目录不存在")

        auth_mode = manifest.get("authMode", "password")
        if auth_mode != "password":
            raise PermissionError("尚未设置密码")
        if not current_password:
            raise VaultAuthError("请输入当前密码")

        vault_id = str(manifest["vaultId"])
        version = int(manifest.get("formatVersion", FORMAT_VERSION))
        cur_kek_buf: bytearray | None = None
        local_key_buf: bytearray | None = None
        chk_dek_buf: bytearray | None = None
        try:
            cur_kek_buf = bytearray(derive_kek_from_params(current_password, manifest["kdf"]))
            chk_dek_buf = bytearray(
                unwrap_dek(manifest["wrappedDek"], cur_kek_buf, vault_id=vault_id, auth_mode="password", version=version)
            )

            local_key_buf = bytearray(generate_dek())
            new_wrapped = wrap_dek(dek, local_key_buf, vault_id=vault_id, auth_mode="local", version=FORMAT_VERSION)
            new_manifest = {
                "formatVersion": FORMAT_VERSION,
                "vaultId": vault_id,
                "authMode": "local",
                "createdAt": manifest.get("createdAt", utc_now_iso()),
                "updatedAt": utc_now_iso(),
                "localKey": b64e(bytes(local_key_buf)),
                "wrappedDek": new_wrapped,
            }
            atomic_write_json(self.manifest_path, new_manifest, mode=0o600)
            self._manifest = new_manifest
        finally:
            zero_bytearray(cur_kek_buf)
            zero_bytearray(local_key_buf)
            zero_bytearray(chk_dek_buf)

        self._config["idleLockMin"] = 0
        self._config["lockOnMinimize"] = False
        self._persist_config()

        if self.backups_dir.is_dir():
            for bak in self.backups_dir.glob("vault_*.json.bak"):
                try:
                    bak.unlink(missing_ok=True)
                except OSError:
                    pass

        return {
            "status": self.status(),
            "config": self.get_public_config(),
        }

    def _prune_manifest_backups(self, keep: int = 5) -> None:
        baks = sorted(self.backups_dir.glob("vault_*.json.bak"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in baks[keep:]:
            try:
                old.unlink()
            except OSError:
                pass

    def _persist_config(self) -> None:
        dek = self._require_unlocked()
        blob = encrypt_json(self._config, dek, kind=KIND_CONFIG, file_id="config")
        atomic_write_bytes(self.config_path, blob)

    def _persist_index(self) -> None:
        dek = self._require_unlocked()
        blob = encrypt_json({"version": 2, "notes": self._index}, dek, kind=KIND_INDEX, file_id="index")
        atomic_write_bytes(self.index_path, blob)

    @_synchronized
    def get_config(self) -> dict[str, Any]:
        self._require_unlocked()
        cfg = copy.deepcopy(self._config)
        ocr_cfg = cfg.get("ocr") if isinstance(cfg.get("ocr"), dict) else {}
        cfg["ocr"] = {"mode": "offline", "autoIndex": bool(ocr_cfg.get("autoIndex", True))}
        cfg["voice"] = {"mode": "offline"}
        return cfg

    @_synchronized
    def get_public_config(self) -> dict[str, Any]:
        self._require_unlocked()
        cfg = copy.deepcopy(self._config)
        cfg["ocr"] = self.get_ocr_public_config()
        cfg["voice"] = self.get_voice_public_config()
        return cfg

    @_synchronized
    def get_voice_public_config(self) -> dict[str, Any]:
        self._require_unlocked()
        from .voice_client import get_voice_public_config

        return get_voice_public_config(self._config.get("voice"))

    @_synchronized
    def save_voice_config(
        self,
        host: str = "",
        port: int | str | None = None,
        mode: str = "",
        scheme: str = "",
    ) -> dict[str, Any]:
        self._require_unlocked()
        from .voice_client import normalize_voice_config_for_save

        self._config["voice"] = normalize_voice_config_for_save(
            self._config.get("voice"), host=host, port=port, mode=mode, scheme=scheme
        )
        self._persist_config()
        return self.get_voice_public_config()

    @_synchronized
    def get_ocr_public_config(self) -> dict[str, Any]:
        self._require_unlocked()
        from .ocr_client import get_ocr_public_config_dict

        return get_ocr_public_config_dict(self._config.get("ocr"))

    @_synchronized
    def save_ocr_config(
        self,
        host: Any = "",
        port: int | str | None = None,
        auto_index: bool | None = None,
        mode: str = "",
        scheme: str = "",
    ) -> dict[str, Any]:
        self._require_unlocked()
        from .ocr_client import normalize_ocr_config_for_save

        eff_auto = auto_index
        if eff_auto is None:
            if isinstance(host, dict) and "autoIndex" in host:
                eff_auto = bool(host.get("autoIndex"))
            elif isinstance(host, bool):
                eff_auto = host

        self._config["ocr"] = normalize_ocr_config_for_save(
            self._config.get("ocr"),
            host=host if isinstance(host, str) else "",
            port=port,
            auto_index=eff_auto,
            mode=mode,
            scheme=scheme,
        )
        self._persist_config()
        return self.get_ocr_public_config()

    @_synchronized
    def save_config(self, cfg: dict[str, Any]) -> dict[str, Any]:
        self._require_unlocked()
        if not isinstance(cfg, dict):
            raise ValueError("配置格式无效")
        allowed_keys = {"theme", "idleLockMin", "lockOnMinimize", "sidebarCollapsed", "notebooks", "lastNoteId", "minimizeToTray", "trayDefaultMigrated", "quickCaptureHotkey", "windowWidth", "windowHeight"}
        for k, v in cfg.items():
            if k in allowed_keys:
                self._config[k] = bool(v) if k == "lockOnMinimize" else v
        if "minimizeToTray" in cfg:
            self._config["trayDefaultMigrated"] = True
        persisted = False
        if isinstance(cfg.get("ocr"), dict):
            ocr_in = cfg["ocr"]
            cur = self.get_ocr_public_config()
            self.save_ocr_config(auto_index=ocr_in.get("autoIndex", cur["autoIndex"]))
            persisted = True
        if isinstance(cfg.get("voice"), dict):
            self.save_voice_config()
            persisted = True
        if not persisted:
            self._persist_config()
        return self.get_public_config()

    def _note_path(self, note_id: str) -> Path:
        if not SAFE_ID_RE.match(note_id):
            raise ValueError("无效的笔记 ID")
        return self.notes_dir / f"{note_id}.rn"

    def _note_history_dir(self, note_id: str) -> Path:
        if not SAFE_ID_RE.match(note_id):
            raise ValueError("无效的笔记 ID")
        return self.history_dir / note_id

    def _version_path(self, note_id: str, version_id: str) -> Path:
        if not SAFE_ID_RE.match(version_id):
            raise ValueError("无效的版本 ID")
        return self._note_history_dir(note_id) / f"{version_id}.rnh"

    def _sort_key(self, item: dict[str, Any]) -> tuple[int, float]:
        return (0 if item.get("pinned") else 1, float(item.get("sortOrder", 0.0)))

    @_synchronized
    def list_notes(self, filters: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        self._require_unlocked()
        flt = filters or {}
        want_trashed = bool(flt.get("trashed", False))
        if want_trashed or (time.monotonic() - self._last_trash_purge_mono) >= 21600.0:
            self.purge_expired_trash(30)
        want_type = flt.get("type")
        want_notebook = flt.get("notebookId")
        want_tag = flt.get("tag")
        want_favorite = flt.get("favorite")

        items = []
        for entry in self._index.values():
            if bool(entry.get("trashed", False)) != want_trashed:
                continue
            if want_type and entry.get("type") != want_type:
                continue
            if want_notebook and entry.get("notebookId") != want_notebook:
                continue
            if want_tag and want_tag not in (entry.get("tags") or []):
                continue
            if want_favorite is True and not entry.get("favorite", False):
                continue
            items.append(public_summary(entry))

        items.sort(key=lambda x: x.get("updatedAt") or "", reverse=True)
        items.sort(key=self._sort_key)
        return items

    @_synchronized
    def get_note(self, note_id: str) -> dict[str, Any]:
        dek = self._require_unlocked()
        path = self._note_path(note_id)
        if not path.is_file():
            raise FileNotFoundError("找不到该笔记")
        note = decrypt_json(path.read_bytes(), dek, expected_kind=KIND_NOTE, file_id=note_id)
        if "sortOrder" not in note:
            note["sortOrder"] = float((self._index.get(note_id) or {}).get("sortOrder", 0.0))
        note["syncMeta"] = _normalize_sync_meta(note.get("syncMeta"), note)
        return note

    def _create_note_internal(self, payload: dict[str, Any], *, persist_index: bool = True) -> dict[str, Any]:
        dek = self._require_unlocked()
        ntype = payload.get("type", "text")
        if ntype not in VALID_NOTE_TYPES:
            raise ValueError(f"不支持的笔记类型: {ntype}")

        now = utc_now_iso()
        note_id = str(payload.get("id") or uuid.uuid4())
        if not SAFE_ID_RE.match(note_id):
            note_id = str(uuid.uuid4())
        pinned = bool(payload.get("pinned", False))
        sort_order = payload.get("sortOrder")
        if sort_order is None:
            sort_order = self._next_top_sort_order(pinned=pinned)

        is_trashed = bool(payload.get("trashed", False))
        note: dict[str, Any] = {
            "schemaVersion": 2,
            "id": note_id,
            "type": ntype,
            "title": (payload.get("title") or "").strip() or note_type_registry.default_title(ntype),
            "notebookId": payload.get("notebookId"),
            "tags": [str(t).strip() for t in (payload.get("tags") or []) if str(t).strip()],
            "pinned": pinned,
            "favorite": bool(payload.get("favorite", False)),
            "trashed": is_trashed,
            "createdAt": payload.get("createdAt") or now,
            "updatedAt": payload.get("updatedAt") or now,
            "sortOrder": float(sort_order),
            "content": copy.deepcopy(payload.get("content"))
            if payload.get("content") is not None
            else note_type_registry.default_content(ntype),
        }
        if is_trashed:
            note["trashedAt"] = str(payload.get("trashedAt") or now)
        if payload.get("conflictOf"):
            note["conflictOf"] = str(payload["conflictOf"])
        if (norm_lock := normalize_note_lock(payload.get("noteLock"))) is not None:
            note["noteLock"] = norm_lock
        note["syncMeta"] = _normalize_sync_meta(payload.get("syncMeta"), note)

        blob = encrypt_json(note, dek, kind=KIND_NOTE, file_id=note_id)
        atomic_write_bytes(self._note_path(note_id), blob)
        base_ocr = str(payload.get("ocrText") or "")
        self._index[note_id] = make_index_entry(note, prev_ocr_text=base_ocr)
        self._fts.upsert_note(self._index[note_id], note=note, vault=self, persist_cache=persist_index)
        if persist_index:
            self._persist_index()
        return note

    @_synchronized
    def create_note(self, payload: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        note = self._create_note_internal(payload, persist_index=True)
        return note, public_summary(self._index[note["id"]])

    @_synchronized
    def has_note(self, note_id: str) -> bool:
        return bool(self._dek is not None and str(note_id or "") in self._index)

    @_synchronized
    def is_note_locked_effective(self, note_id: str) -> bool:
        if self._dek is None:
            return True
        nid = str(note_id or "")
        entry = self._index.get(nid)
        if entry is None:
            return False
        return bool(entry.get("noteLocked", False)) and nid not in self._unlocked_note_ids

    @_synchronized
    def get_note_summary(self, note_id: str) -> dict[str, Any]:
        self._require_unlocked()
        entry = self._index.get(str(note_id or ""))
        if entry is None:
            raise FileNotFoundError("找不到该笔记")
        return public_summary(entry)

    @_synchronized
    def mark_note_session_unlocked(self, note_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
        self._require_unlocked()
        nid = str(note_id or "")
        note = self.get_note(nid)
        self._unlocked_note_ids.add(nid)
        entry = self._index.get(nid)
        if entry is not None:
            self._fts.upsert_note(entry, note=note, vault=self)
            return note, public_summary(entry)
        return note, {}

    @_synchronized
    def relock_note_session(self, note_id: str) -> dict[str, Any]:
        self._require_unlocked()
        nid = str(note_id or "")
        entry = self._index.get(nid)
        if entry is None:
            raise FileNotFoundError("找不到该笔记")
        self._unlocked_note_ids.discard(nid)
        self._fts.upsert_note(entry, vault=self)
        return public_summary(entry)

    @_synchronized
    def get_note_type(self, note_id: str, default: str = "text") -> str:
        if self._dek is None:
            return default
        entry = self._index.get(str(note_id or ""))
        return str(entry.get("type") or default) if entry else default

    @_synchronized
    def list_trashed_note_ids(self) -> list[str]:
        self._require_unlocked()
        return [nid for nid, entry in self._index.items() if entry.get("trashed")]

    @_synchronized
    def import_markdown_note(
        self,
        title: str = "",
        markdown_text: str = "",
        notebook_id: str | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Import a Markdown document into a RunNote text note at top sortOrder."""
        self._require_unlocked()
        md = (markdown_text or "").replace("\r\n", "\n").strip()
        clean_title = (title or "").strip()
        if not clean_title:
            for ln in md.splitlines():
                s = ln.strip()
                if s.startswith("#"):
                    clean_title = s.lstrip("#").strip()[:60]
                    break
                if s:
                    clean_title = s[:40]
                    break
        if not clean_title:
            clean_title = "导入的笔记"
        rendered_html = markdown_to_html(md)
        default_nb = notebook_id
        if default_nb is None:
            nbs = self._config.get("notebooks") or []
            default_nb = nbs[0]["id"] if nbs else None
        return self.create_note(
            {"type": "text", "title": clean_title, "notebookId": default_nb, "tags": [], "content": {"html": rendered_html, "markdown": md, "embeds": []}}
        )

    @_synchronized
    def create_from_template(self, template_id: str, notebook_id: str | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
        tpl = get_template_by_id(template_id)
        if tpl is None:
            raise FileNotFoundError("找不到指定的模板")
        return self.create_note(
            {"type": tpl["type"], "title": tpl["name"], "notebookId": notebook_id if notebook_id is not None else tpl.get("notebookId"), "tags": tpl.get("tags", []), "content": tpl["content"]}
        )

    def _rebalance_group_orders(self, pinned_flag: bool) -> None:
        dek = self._require_unlocked()
        group_entries = [
            e for e in self._index.values() if not e.get("trashed") and bool(e.get("pinned", False)) == bool(pinned_flag)
        ]
        group_entries.sort(key=lambda e: e.get("updatedAt") or "", reverse=True)
        group_entries.sort(key=lambda e: float(e.get("sortOrder", 0.0)))
        for idx, entry in enumerate(group_entries):
            new_order = float(idx) * SORT_STEP
            entry["sortOrder"] = new_order
            path = self._note_path(entry["id"])
            if path.is_file():
                try:
                    note = decrypt_json(path.read_bytes(), dek, expected_kind=KIND_NOTE, file_id=entry["id"])
                    note["sortOrder"] = new_order
                    atomic_write_bytes(path, encrypt_json(note, dek, kind=KIND_NOTE, file_id=entry["id"]))
                except VaultCorruptionError:
                    continue

    @_synchronized
    def reorder_note(
        self,
        note_id: str,
        before_id: str | None = None,
        after_id: str | None = None,
    ) -> tuple[float, list[dict[str, Any]]]:
        """Reposition note_id relative to neighbors in its pinned/unpinned group via midpoint sortOrder."""
        dek = self._require_unlocked()
        entry = self._index.get(note_id)
        if entry is None or entry.get("trashed"):
            raise FileNotFoundError("找不到该笔记")

        pinned_flag = bool(entry.get("pinned", False))

        before_entry = None
        if before_id and before_id != note_id:
            cand = self._index.get(before_id)
            if cand and not cand.get("trashed") and bool(cand.get("pinned", False)) == pinned_flag:
                before_entry = cand

        after_entry = None
        if after_id and after_id != note_id:
            cand = self._index.get(after_id)
            if cand and not cand.get("trashed") and bool(cand.get("pinned", False)) == pinned_flag:
                after_entry = cand

        need_rebalance = False
        if before_entry is not None and after_entry is not None:
            lo = float(before_entry.get("sortOrder", 0.0))
            hi = float(after_entry.get("sortOrder", 0.0))
            if abs(hi - lo) < SORT_REBALANCE_EPS:
                need_rebalance = True
            new_order = (lo + hi) / 2.0
        elif after_entry is not None:
            new_order = float(after_entry.get("sortOrder", 0.0)) - SORT_STEP
        elif before_entry is not None:
            new_order = float(before_entry.get("sortOrder", 0.0)) + SORT_STEP
        else:
            return float(entry.get("sortOrder", 0.0)), self.list_notes()

        note = self.get_note(note_id)
        note["sortOrder"] = float(new_order)
        atomic_write_bytes(self._note_path(note_id), encrypt_json(note, dek, kind=KIND_NOTE, file_id=note_id))
        entry["sortOrder"] = float(new_order)

        if need_rebalance:
            self._rebalance_group_orders(pinned_flag)
            new_order = float(self._index[note_id]["sortOrder"])

        self._persist_index()
        return float(new_order), self.list_notes()

    def _write_history_snapshot(self, note: dict[str, Any], *, label: str = "", auto: bool = True) -> dict[str, Any]:
        dek = self._require_unlocked()
        note_id = note["id"]
        summary, fp = write_note_history_file(
            self._note_history_dir(note_id),
            dek,
            note,
            label=label,
            auto=auto,
            max_per_note=self._history_max_per_note,
        )
        self._last_snapshot_meta[note_id] = (time.monotonic(), fp)
        return summary

    def _maybe_auto_snapshot(self, note: dict[str, Any]) -> None:
        note_id = note["id"]
        fp = _content_fingerprint(note)
        now_mono = time.monotonic()
        last = self._last_snapshot_meta.get(note_id)
        if last is None:
            hdir = self._note_history_dir(note_id)
            existing = sorted(hdir.glob("*.rnh"), key=lambda p: p.name, reverse=True) if hdir.is_dir() else []
            if existing:
                try:
                    dek = self._require_unlocked()
                    latest = decrypt_json(
                        existing[0].read_bytes(),
                        dek,
                        expected_kind=KIND_HISTORY,
                        file_id=f"hist:{note_id}:{existing[0].stem}",
                    )
                    if latest.get("fingerprint") == fp:
                        self._last_snapshot_meta[note_id] = (now_mono, fp)
                        return
                except VaultCorruptionError:
                    pass
            self._write_history_snapshot(note, label="", auto=True)
            return

        last_ts, last_fp = last
        if fp != last_fp and (now_mono - last_ts) >= self._history_min_interval_sec:
            self._write_history_snapshot(note, label="", auto=True)

    @_synchronized
    def list_note_history(self, note_id: str) -> list[dict[str, Any]]:
        dek = self._require_unlocked()
        return list_note_history_files(self._note_history_dir(note_id), dek, note_id)

    @_synchronized
    def get_note_version(self, note_id: str, version_id: str) -> dict[str, Any]:
        dek = self._require_unlocked()
        return read_note_history_file(self._version_path(note_id, version_id), dek, note_id, version_id)

    @_synchronized
    def create_note_snapshot(self, note_id: str, label: str = "") -> dict[str, Any]:
        note = self.get_note(note_id)
        return self._write_history_snapshot(note, label=label or "手动版本", auto=False)

    @_synchronized
    def restore_note_version(self, note_id: str, version_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
        current = self.get_note(note_id)
        target_ver = self.get_note_version(note_id, version_id)
        target_note = target_ver.get("note")
        if not isinstance(target_note, dict):
            raise VaultCorruptionError("历史版本内容损坏")

        self._write_history_snapshot(current, label="恢复前", auto=True)

        restored = copy.deepcopy(current)
        restored["title"] = target_note.get("title", current.get("title"))
        restored["content"] = copy.deepcopy(target_note.get("content"))
        if "tags" in target_note:
            restored["tags"] = list(target_note.get("tags") or [])
        _, summary = self.save_note(restored, skip_auto_history=True)
        return self.get_note(note_id), summary

    @_synchronized
    def save_note_full(
        self,
        note: dict[str, Any],
        *,
        skip_auto_history: bool = False,
    ) -> tuple[str, dict[str, Any], dict[str, Any]]:
        dek = self._require_unlocked()
        if not isinstance(note, dict) or not note.get("id"):
            raise ValueError("笔记数据缺少有效 id")
        note_id = str(note["id"])
        ntype = note.get("type", "text")
        if ntype not in VALID_NOTE_TYPES:
            raise ValueError(f"不支持的笔记类型: {ntype}")

        existing_meta = self._index.get(note_id, {})
        existing_disk: dict[str, Any] | None = None
        note_path = self._note_path(note_id)
        if note_path.is_file():
            try:
                existing_disk = decrypt_json(note_path.read_bytes(), dek, expected_kind=KIND_NOTE, file_id=note_id)
            except VaultCorruptionError:
                existing_disk = None

        now = utc_now_iso()
        new_pinned = bool(note.get("pinned", existing_meta.get("pinned", False)))
        prev_pinned = bool(existing_meta.get("pinned", False))
        sort_order = note.get("sortOrder")
        if sort_order is None:
            if existing_meta and new_pinned != prev_pinned:
                sort_order = self._next_top_sort_order(pinned=new_pinned)
            else:
                sort_order = existing_meta.get("sortOrder")
        if sort_order is None:
            sort_order = self._next_top_sort_order(pinned=new_pinned)

        is_trashed = bool(note.get("trashed", existing_meta.get("trashed", False)))
        clean_note: dict[str, Any] = {
            "schemaVersion": 2,
            "id": note_id,
            "type": ntype,
            "title": (note.get("title") or "").strip() or "未命名笔记",
            "notebookId": note.get("notebookId", existing_meta.get("notebookId")),
            "tags": [str(t).strip() for t in (note.get("tags") or []) if str(t).strip()],
            "pinned": new_pinned,
            "favorite": bool(note.get("favorite", existing_meta.get("favorite", False))),
            "trashed": is_trashed,
            "createdAt": note.get("createdAt") or existing_meta.get("createdAt") or now,
            "updatedAt": now,
            "sortOrder": float(sort_order),
            "content": note.get("content") if note.get("content") is not None else note_type_registry.default_content(ntype),
        }
        if is_trashed:
            clean_note["trashedAt"] = str(
                note.get("trashedAt") or (existing_disk or {}).get("trashedAt") or existing_meta.get("trashedAt") or now
            )
        if note.get("conflictOf") or (existing_disk and existing_disk.get("conflictOf")):
            clean_note["conflictOf"] = str(note.get("conflictOf") or existing_disk.get("conflictOf"))
        raw_nl = note["noteLock"] if "noteLock" in note else (existing_disk or {}).get("noteLock")
        if (norm_nl := normalize_note_lock(raw_nl)) is not None:
            clean_note["noteLock"] = norm_nl

        prev_ocr = str(existing_meta.get("ocrText") or "")
        if existing_disk is not None:
            disk_sync = _normalize_sync_meta(existing_disk.get("syncMeta"), existing_disk)
            if isinstance(note.get("syncMeta"), dict):
                client_sync = _normalize_sync_meta(note.get("syncMeta"), existing_disk)
                disk_sync["ocrAssetIds"] = list(dict.fromkeys([*disk_sync["ocrAssetIds"], *client_sync["ocrAssetIds"]]))
                if client_sync["rev"] > disk_sync["rev"]:
                    disk_sync["rev"] = client_sync["rev"]
                if not disk_sync.get("ocrText") and client_sync.get("ocrText"):
                    disk_sync["ocrText"] = client_sync["ocrText"]
            prev_sync = disk_sync
        else:
            prev_sync = _normalize_sync_meta(
                note.get("syncMeta") if isinstance(note.get("syncMeta"), dict) else None,
                clean_note,
            )
        eff_ocr = str(prev_sync.get("ocrText") or prev_ocr)[:4000]
        prev_sync["ocrText"] = eff_ocr
        new_hash = compute_note_content_hash(clean_note)
        if existing_disk is not None and new_hash != prev_sync["contentHash"]:
            prev_sync["rev"] = int(prev_sync.get("rev", 1)) + 1
            prev_sync["contentHash"] = new_hash
        else:
            prev_sync["contentHash"] = new_hash
        clean_note["syncMeta"] = prev_sync

        blob = encrypt_json(clean_note, dek, kind=KIND_NOTE, file_id=note_id)
        atomic_write_bytes(note_path, blob)
        self._index[note_id] = make_index_entry(clean_note, prev_ocr_text=eff_ocr)
        self._fts.upsert_note(self._index[note_id], note=clean_note, vault=self)
        self._persist_index()

        if not skip_auto_history and not clean_note["trashed"]:
            self._maybe_auto_snapshot(clean_note)

        return now, public_summary(self._index[note_id]), copy.deepcopy(prev_sync)

    @_synchronized
    def save_note(self, note: dict[str, Any], *, skip_auto_history: bool = False) -> tuple[str, dict[str, Any]]:
        now, summary, _ = self.save_note_full(note, skip_auto_history=skip_auto_history)
        return now, summary

    # ---- Causal Sync Helpers ----

    @_synchronized
    def get_peer_synced_asset_ids(self, note_id: str, peer_id: str) -> set[str]:
        self._require_unlocked()
        pid = str(peer_id or "").strip().lower()
        if not pid or not note_id or not self._note_path(note_id).is_file():
            return set()
        note = self.get_note(note_id)
        peers = (note.get("syncMeta") or {}).get("peers") or {}
        out: set[str] = set()
        for k, pinfo in peers.items():
            if str(k).strip().lower() == pid and isinstance(pinfo, dict):
                for raw_a in pinfo.get("syncedAssetIds") or []:
                    sa = str(raw_a).strip().lower()
                    if re.match(r"^[a-f0-9]{64}$", sa):
                        out.add(sa)
        return out

    @_synchronized
    def has_asset(self, asset_id: str) -> bool:
        self._require_unlocked()
        aid = str(asset_id or "").strip().lower()
        if not re.match(r"^[a-f0-9]{64}$", aid):
            return False
        return (self.assets_dir / f"{aid}.rna").is_file()

    @_synchronized
    def record_note_synced(
        self,
        note_id: str,
        peer_id: str,
        peer_label: str = "",
        peer_platform: str = "",
        *,
        synced_hash: str | None = None,
        peer_last_hash: str | None = None,
        synced_rev: int | None = None,
        local_device_id: str = "",
        auto_push: bool | None = None,
        synced_asset_ids: list[str] | set[str] | None = None,
    ) -> dict[str, Any]:
        dek = self._require_unlocked()
        note = self.get_note(note_id)
        sync_meta = _normalize_sync_meta(note.get("syncMeta"), note)
        local_hash = compute_note_content_hash(note)
        cur_hash = synced_hash or local_hash
        cur_rev = int(synced_rev or sync_meta["rev"])
        sync_meta["contentHash"] = local_hash
        sync_meta["baseHash"] = cur_hash
        if local_device_id:
            sync_meta["lastModifiedBy"] = local_device_id

        prev_peer = sync_meta["peers"].get(peer_id) or {}
        eff_peer_hash = (peer_last_hash or "").strip() or str(prev_peer.get("peerLastHash") or "") or cur_hash
        merged_aids = list(
            dict.fromkeys(
                str(a).strip().lower()
                for a in [*(prev_peer.get("syncedAssetIds") or []), *(synced_asset_ids or [])]
                if re.match(r"^[a-f0-9]{64}$", str(a).strip().lower())
            )
        )[-500:]
        sync_meta["peers"][peer_id] = {
            "label": (peer_label or prev_peer.get("label") or "已配对设备").strip(),
            "platform": (peer_platform or prev_peer.get("platform") or "").strip(),
            "lastSyncedRev": cur_rev,
            "lastSyncedHash": cur_hash,
            "peerLastHash": eff_peer_hash,
            "lastSyncedAt": utc_now_iso(),
            "autoPush": bool(prev_peer.get("autoPush", False)) if auto_push is None else bool(auto_push),
            "syncedAssetIds": merged_aids,
        }
        note["syncMeta"] = sync_meta
        atomic_write_bytes(self._note_path(note_id), encrypt_json(note, dek, kind=KIND_NOTE, file_id=note_id))
        prev_ocr = str((self._index.get(note_id) or {}).get("ocrText", ""))
        self._index[note_id] = make_index_entry(note, prev_ocr_text=prev_ocr)
        self._fts.upsert_note(self._index[note_id], note=note, vault=self)
        self._persist_index()
        return public_summary(self._index[note_id])

    @_synchronized
    def set_note_autopush(self, note_id: str, enabled: bool) -> dict[str, Any]:
        dek = self._require_unlocked()
        note = self.get_note(note_id)
        sync_meta = _normalize_sync_meta(note.get("syncMeta"), note)
        flag = bool(enabled)
        for pinfo in sync_meta["peers"].values():
            pinfo["autoPush"] = flag
        note["syncMeta"] = sync_meta
        atomic_write_bytes(self._note_path(note_id), encrypt_json(note, dek, kind=KIND_NOTE, file_id=note_id))
        prev_ocr = str((self._index.get(note_id) or {}).get("ocrText", ""))
        self._index[note_id] = make_index_entry(note, prev_ocr_text=prev_ocr)
        self._fts.upsert_note(self._index[note_id], note=note, vault=self)
        self._persist_index()
        return {"autoPush": flag, "summary": public_summary(self._index[note_id])}

    @_synchronized
    def record_note_ocr_asset(self, note_id: str, asset_id: str) -> None:
        dek = self._require_unlocked()
        aid = str(asset_id or "").strip().lower()
        if not re.match(r"^[a-f0-9]{64}$", aid):
            return
        if note_id not in self._index:
            return
        note = self.get_note(note_id)
        sync_meta = _normalize_sync_meta(note.get("syncMeta"), note)
        if aid not in sync_meta["ocrAssetIds"]:
            sync_meta["ocrAssetIds"].append(aid)
            note["syncMeta"] = sync_meta
            atomic_write_bytes(self._note_path(note_id), encrypt_json(note, dek, kind=KIND_NOTE, file_id=note_id))

    @_synchronized
    def apply_incoming_sync_note(
        self,
        incoming_note: dict[str, Any],
        *,
        sender_id: str = "",
        sender_label: str = "已配对设备",
        sender_platform: str = "",
        incoming_meta: dict[str, Any] | None = None,
        snapshot_cb: Any = None,
    ) -> dict[str, Any]:
        """Deterministic 3-way merge for cross-platform note sync."""
        dek = self._require_unlocked()
        return apply_incoming_sync_note_in_vault(
            self,
            dek,
            incoming_note,
            sender_id=sender_id,
            sender_label=sender_label,
            sender_platform=sender_platform,
            incoming_meta=incoming_meta,
            snapshot_cb=snapshot_cb,
        )

    @_synchronized
    def get_note_ocr_text(self, note_id: str) -> str:
        self._require_unlocked()
        entry = self._index.get(note_id)
        return str(entry.get("ocrText", "")) if entry else ""

    @_synchronized
    def update_note_ocr_text(self, note_id: str, ocr_text: str, append: bool = True) -> dict[str, Any]:
        dek = self._require_unlocked()
        entry = self._index.get(note_id)
        if entry is None:
            raise FileNotFoundError("找不到该笔记")
        cleaned = WS_RE.sub(" ", (ocr_text or "")).strip()
        if append and entry.get("ocrText"):
            if cleaned and cleaned not in entry["ocrText"]:
                merged = f"{entry['ocrText']} {cleaned}".strip()
            else:
                merged = entry["ocrText"]
        else:
            merged = cleaned
        merged = merged[:4000]
        npath = self._note_path(note_id)
        if npath.is_file():
            try:
                note = decrypt_json(npath.read_bytes(), dek, expected_kind=KIND_NOTE, file_id=note_id)
                smeta = _normalize_sync_meta(note.get("syncMeta"), note)
                if smeta.get("ocrText", "") != merged:
                    smeta["ocrText"] = merged
                    note["syncMeta"] = smeta
                    atomic_write_bytes(npath, encrypt_json(note, dek, kind=KIND_NOTE, file_id=note_id))
            except VaultCorruptionError:
                pass
        updated = merged != entry.get("ocrText", "")
        if updated:
            entry["ocrText"] = merged
            self._fts.upsert_note(entry, vault=self)
            self._persist_index()
        return {
            "updated": updated,
            "ocrText": merged,
            "summary": public_summary(entry),
        }

    @_synchronized
    def update_note_ocr(self, note_id: str, text: str, *, append: bool = False) -> bool:
        self._require_unlocked()
        if note_id not in self._index:
            return False
        return bool(self.update_note_ocr_text(note_id, text, append=append)["updated"])

    @_synchronized
    def delete_note(self, note_id: str, permanent: bool = False) -> None:
        self._require_unlocked()
        path = self._note_path(note_id)
        if permanent:
            if path.is_file():
                path.unlink()
            hdir = self._note_history_dir(note_id)
            if hdir.is_dir():
                shutil.rmtree(hdir, ignore_errors=True)
            self._last_snapshot_meta.pop(note_id, None)
            self._index.pop(note_id, None)
            self._unlocked_note_ids.discard(note_id)
            self._fts.remove_note(note_id)
            self._persist_index()
            self.prune_orphan_assets(min_age_sec=300.0)
        else:
            note = self.get_note(note_id)
            note["trashed"] = True
            note["trashedAt"] = utc_now_iso()
            note["pinned"] = False
            self.save_note(note, skip_auto_history=True)

    @_synchronized
    def restore_note(self, note_id: str) -> dict[str, Any]:
        self._require_unlocked()
        note = self.get_note(note_id)
        note["trashed"] = False
        note.pop("trashedAt", None)
        _, summary = self.save_note(note, skip_auto_history=True)
        return summary

    @_synchronized
    def purge_expired_trash(self, retention_days: int = 30, *, now_sec: float | None = None) -> int:
        dek = self._require_unlocked()
        purged, index_dirty = purge_expired_trash_in_vault(self, dek, retention_days=retention_days, now_sec=now_sec)
        self._last_trash_purge_mono = time.monotonic()
        if index_dirty:
            self._persist_index()
        if purged > 0:
            self.prune_orphan_assets(min_age_sec=300.0, now_sec=now_sec)
        return purged

    @_synchronized
    def empty_trash(self) -> int:
        self._require_unlocked()
        removed = empty_all_trash_in_vault(self)
        if removed > 0:
            self._persist_index()
            self.prune_orphan_assets(min_age_sec=300.0)
        return removed

    @_synchronized
    def update_peer_label(self, peer_id: str, new_label: str) -> int:
        dek = self._require_unlocked()
        n = mutate_peer_meta_in_vault(self, dek, peer_id, new_label=new_label)
        if n > 0:
            self._persist_index()
        return n

    @_synchronized
    def clear_peer_autopush(self, peer_id: str) -> int:
        dek = self._require_unlocked()
        n = mutate_peer_meta_in_vault(self, dek, peer_id, clear_autopush=True, clear_synced_assets=True)
        if n > 0:
            self._persist_index()
        return n

    @_synchronized
    def max_peer_sync_ts(self, peer_id: str) -> int:
        self._require_unlocked()
        return max_peer_sync_epoch_in_vault(self, peer_id)

    @_synchronized
    def duplicate_note(self, note_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
        src = self.get_note(note_id)
        return self.create_note(
            {"type": src["type"], "title": f"{src.get('title', '未命名笔记')} (副本)", "notebookId": src.get("notebookId"), "tags": list(src.get("tags") or []), "content": copy.deepcopy(src.get("content"))}
        )

    @_synchronized
    def search_notes(self, query: str = "", scope: str = "all") -> list[dict[str, Any]]:
        self._require_unlocked()
        return self._fts.search(query, scope=scope, sorted_active=self._sorted_active_entries())

    def _sorted_active_entries(self) -> list[dict[str, Any]]:
        active = [e for e in self._index.values() if not e.get("trashed")]
        active.sort(key=lambda e: e.get("updatedAt") or "", reverse=True)
        active.sort(key=self._sort_key)
        return active

    # ---- Sync State ----

    @_synchronized
    def save_sync_state(self, blob: bytes) -> None:
        dek = self._require_unlocked()
        encrypted = encrypt_envelope(blob, dek, kind=KIND_SYNC_STATE, file_id="sync_state", compress=True)
        atomic_write_bytes(self.sync_state_path, encrypted)

    @_synchronized
    def load_sync_state(self) -> bytes | None:
        dek = self._require_unlocked()
        if not self.sync_state_path.is_file():
            return None
        try:
            return decrypt_envelope(self.sync_state_path.read_bytes(), dek, expected_kind=KIND_SYNC_STATE, file_id="sync_state")
        except VaultCorruptionError:
            return None

    # ---- Assets & Orphan GC ----

    @_synchronized
    def save_asset_bytes(self, raw_bytes: bytes, mime: str = "application/octet-stream") -> tuple[str, str]:
        dek = self._require_unlocked()
        return save_encrypted_asset_bytes(self.assets_dir, dek, raw_bytes, mime=mime)

    @_synchronized
    def save_asset(self, data_url: str, mime: str = "image/png") -> tuple[str, str]:
        dek = self._require_unlocked()
        return save_encrypted_asset_file(self.assets_dir, dek, data_url, mime=mime)

    @_synchronized
    def replace_note_asset(
        self, note_id: str, old_asset_id: str, data_url: str, mime: str = "image/jpeg", *, mark_ocr_indexed: bool = True
    ) -> dict[str, Any]:
        """Save rectified image as a new immutable SHA-256 asset and atomically update `note_id`."""
        dek = self._require_unlocked()
        old_aid = str(old_asset_id or "").strip().lower()
        new_aid, detected_mime = save_encrypted_asset_file(self.assets_dir, dek, data_url, mime=mime or "image/jpeg")
        note = self.get_note(note_id)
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
            self._write_history_snapshot(pre_snapshot_note, label="替换原图前", auto=False)
            _, summary = self.save_note(note, skip_auto_history=True)
        else:
            prev_entry = self._index.get(note_id)
            summary = public_summary(prev_entry) if prev_entry else {}
        if mark_ocr_indexed:
            self.record_note_ocr_asset(note_id, new_aid)
        return {"newAssetId": new_aid, "oldAssetId": old_aid, "mime": detected_mime, "note": self.get_note(note_id), "summary": summary}

    @_synchronized
    def get_asset_bytes(self, asset_id: str) -> tuple[bytes, str]:
        dek = self._require_unlocked()
        return read_encrypted_asset_file(self.assets_dir, dek, asset_id)

    def get_asset(self, asset_id: str) -> tuple[str, str]:
        raw_bytes, mime = self.get_asset_bytes(asset_id)
        data_url = f"data:{mime};base64,{base64.b64encode(raw_bytes).decode('ascii')}"
        return data_url, mime

    @_synchronized
    def prune_orphan_assets(self, min_age_sec: float = 0.0, *, now_sec: float | None = None) -> int:
        dek = self._require_unlocked()
        return prune_orphan_asset_files(
            self.assets_dir, self.notes_dir, self.history_dir, dek, min_age_sec=min_age_sec, now_sec=now_sec
        )

    @_synchronized
    def export_backup(self, dest_path: str | Path) -> int:
        if not self.exists:
            raise FileNotFoundError("尚未初始化数据目录")
        return export_vault_archive(self.data_dir, self.history_dir, dest_path)

    @_synchronized
    def restore_backup(self, src_path: str | Path) -> dict[str, Any]:
        staged_files = validate_and_stage_restore_archive(self.data_dir, src_path)

        self._ensure_dirs()
        if self.exists:
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            self.export_backup(self.backups_dir / f"pre_restore_{ts}.rnbak")

        for d in (self.notes_dir, self.assets_dir, self.history_dir):
            if d.is_dir():
                for item in d.iterdir():
                    if item.is_dir():
                        shutil.rmtree(item, ignore_errors=True)
                    elif item.is_file():
                        item.unlink()
        for p in (self.config_path, self.index_path, self.manifest_path, self.sync_state_path, self.doc_text_cache_path):
            if p.is_file():
                p.unlink()

        manifest_resolved = self.manifest_path.resolve()
        manifest_items: list[tuple[Path, bytes]] = []
        body_items: list[tuple[Path, bytes]] = []
        for target, blob in staged_files:
            if target.resolve() == manifest_resolved:
                manifest_items.append((target, blob))
            else:
                body_items.append((target, blob))

        for target, blob in body_items:
            atomic_write_bytes(target, blob)
        for target, blob in manifest_items:
            atomic_write_bytes(target, blob, mode=0o600)
        self._tighten_posix_perms()

        self.force_clear_memory()
        status = self.status()
        if status.get("authMode") == "local":
            self.unlock("")
            return {"status": self.status(), "needsUnlock": False}
        return {"status": status, "needsUnlock": True}
