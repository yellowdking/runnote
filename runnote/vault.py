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
    DEFAULT_KDF_PARAMS,
    FORMAT_VERSION,
    KIND_ASSET,
    KIND_CONFIG,
    KIND_INDEX,
    KIND_NOTE,
    VaultAuthError,
    VaultCorruptionError,
    atomic_write_bytes,
    atomic_write_json,
    b64d,
    b64e,
    decrypt_envelope,
    decrypt_json,
    derive_kek,
    encrypt_envelope,
    encrypt_json,
    generate_dek,
    generate_salt,
    unwrap_dek,
    wrap_dek,
    zero_bytearray,
)
from .templates import (
    DEFAULT_NOTEBOOKS,
    default_content_for_type,
    get_seed_templates,
    get_template_by_id,
)
from .vault_codec import (
    ASSET_HEX_RE,
    DEFAULT_OCR_PORT,
    KIND_HISTORY,
    KIND_SYNC_STATE,
    SAFE_ID_RE,
    SORT_REBALANCE_EPS,
    SORT_STEP,
    TAG_RE,
    VALID_NOTE_TYPES,
    WS_RE,
    _collect_asset_hashes,
    _content_fingerprint,
    _inline_html_to_md,
    _normalize_sync_meta,
    _parse_host_port_fallback,
    _strip_html,
    compute_note_content_hash,
    default_config,
    default_sync_meta,
    export_vault_archive,
    extract_search_and_excerpt,
    html_to_markdown,
    make_index_entry,
    markdown_to_html,
    normalize_ocr_host_port,
    prune_orphan_asset_files,
    public_summary,
    rank_note_search_results,
    read_encrypted_asset_file,
    resolve_app_dir,
    resolve_data_dir,
    save_encrypted_asset_file,
    summarize_sync_meta,
    utc_now_iso,
    validate_and_stage_restore_archive,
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

        self._kdf_params = dict(kdf_params or DEFAULT_KDF_PARAMS)
        self._history_min_interval_sec = float(history_min_interval_sec)
        self._history_max_per_note = max(1, int(history_max_per_note))
        self._dek: bytearray | None = None
        self._manifest: dict[str, Any] | None = None
        self._config: dict[str, Any] = default_config()
        self._index: dict[str, dict[str, Any]] = {}
        self._last_snapshot_meta: dict[str, tuple[float, str]] = {}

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

    def _require_unlocked(self) -> bytes:
        if self._dek is None:
            raise VaultLockedError("尚未解锁")
        return bytes(self._dek)

    def _ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.notes_dir.mkdir(parents=True, exist_ok=True)
        self.history_dir.mkdir(parents=True, exist_ok=True)
        self.assets_dir.mkdir(parents=True, exist_ok=True)
        self.backups_dir.mkdir(parents=True, exist_ok=True)

    def _migrate_ocr_config_dict(self, loaded_ocr: Any) -> tuple[dict[str, Any], bool]:
        """Migrate legacy OCR config to `{mode, host, port, autoIndex}` without leaking builtin IP."""
        defaults = copy.deepcopy(default_config()["ocr"])
        if not isinstance(loaded_ocr, dict):
            return defaults, False
        changed = False
        auto_index = bool(loaded_ocr.get("autoIndex", True))
        host = str(loaded_ocr.get("host") or "").strip()
        port = loaded_ocr.get("port", DEFAULT_OCR_PORT)

        if "apiKey" in loaded_ocr or "endpoint" in loaded_ocr:
            changed = True
        if not host and loaded_ocr.get("endpoint"):
            try:
                host, port = normalize_ocr_host_port(str(loaded_ocr["endpoint"]), port)
            except ValueError:
                host, port = "", DEFAULT_OCR_PORT
        else:
            try:
                host, port = normalize_ocr_host_port(host, port)
            except ValueError:
                host, port = "", DEFAULT_OCR_PORT

        from .ocr_client import is_builtin_ocr_host

        if host and is_builtin_ocr_host(host):
            host = ""
            changed = True

        raw_mode = str(loaded_ocr.get("mode") or "").strip().lower()
        if raw_mode not in ("builtin", "custom"):
            mode = "custom" if host else "builtin"
            changed = True
        else:
            mode = raw_mode

        return {"mode": mode, "host": host, "port": int(port), "autoIndex": auto_index}, changed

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
        out: dict[str, Any] = {
            "exists": manifest is not None or self.manifest_path.is_file(),
            "unlocked": self.is_unlocked,
            "authMode": manifest.get("authMode") if manifest else None,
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
        vault_id = str(uuid.uuid4())
        dek = generate_dek()

        if eff_mode == "password":
            salt = generate_salt(16)
            kek = derive_kek(
                password,
                salt,
                memory_cost=self._kdf_params["memory_cost"],
                iterations=self._kdf_params["iterations"],
                lanes=self._kdf_params["lanes"],
                key_len=self._kdf_params["key_len"],
            )
            wrapped = wrap_dek(dek, kek, vault_id=vault_id, auth_mode="password", version=FORMAT_VERSION)
            manifest = {
                "formatVersion": FORMAT_VERSION,
                "vaultId": vault_id,
                "authMode": "password",
                "createdAt": utc_now_iso(),
                "kdf": {**self._kdf_params, "salt": b64e(salt)},
                "wrappedDek": wrapped,
            }
        else:
            local_key = generate_dek()
            wrapped = wrap_dek(dek, local_key, vault_id=vault_id, auth_mode="local", version=FORMAT_VERSION)
            manifest = {
                "formatVersion": FORMAT_VERSION,
                "vaultId": vault_id,
                "authMode": "local",
                "createdAt": utc_now_iso(),
                "localKey": b64e(local_key),
                "wrappedDek": wrapped,
            }

        atomic_write_json(self.manifest_path, manifest)
        self._manifest = manifest
        self._dek = bytearray(dek)
        self._config = default_config()
        self._index = {}
        self._last_snapshot_meta = {}

        first_note_id = None
        for idx, tpl in enumerate(get_seed_templates()):
            created = self._create_note_internal(
                {
                    "type": tpl["type"],
                    "title": tpl["name"],
                    "notebookId": tpl.get("notebookId"),
                    "tags": tpl.get("tags", []),
                    "pinned": tpl.get("pinned", False),
                    "favorite": tpl.get("favorite", False),
                    "sortOrder": float(idx) * SORT_STEP,
                    "content": tpl["content"],
                },
                persist_index=False,
            )
            if first_note_id is None:
                first_note_id = created["id"]

        self._config["lastNoteId"] = first_note_id
        self._persist_config()
        self._persist_index()
        return {
            "status": self.status(),
            "config": self.get_public_config(),
            "notes": self.list_notes(),
        }

    @_synchronized
    def unlock(self, password: str = "") -> dict[str, Any]:
        manifest = self._read_manifest()
        if manifest is None:
            raise FileNotFoundError("尚未初始化数据目录")

        try:
            vault_id = str(manifest["vaultId"])
            auth_mode = manifest.get("authMode", "password")
            version = int(manifest.get("formatVersion", FORMAT_VERSION))

            if auth_mode == "password":
                kdf = manifest["kdf"]
                salt = b64d(kdf["salt"])
                kek = derive_kek(
                    password,
                    salt,
                    memory_cost=int(kdf["memory_cost"]),
                    iterations=int(kdf["iterations"]),
                    lanes=int(kdf["lanes"]),
                    key_len=int(kdf.get("key_len", 32)),
                )
            elif auth_mode == "local":
                kek = b64d(manifest["localKey"])
            else:
                raise VaultCorruptionError(f"未知的认证模式: {auth_mode}")
            wrapped_dek = manifest["wrappedDek"]
        except VaultCorruptionError:
            raise
        except (KeyError, TypeError, ValueError, binascii.Error) as exc:
            raise VaultCorruptionError("清单结构无效") from exc

        dek = unwrap_dek(wrapped_dek, kek, vault_id=vault_id, auth_mode=auth_mode, version=version)

        self._ensure_dirs()
        self._manifest = manifest
        self._dek = bytearray(dek)
        self._last_snapshot_meta = {}

        cfg_migrated = False
        if self.config_path.is_file():
            try:
                loaded_cfg = decrypt_json(
                    self.config_path.read_bytes(),
                    dek,
                    expected_kind=KIND_CONFIG,
                    file_id="config",
                )
                merged = default_config()
                if isinstance(loaded_cfg, dict):
                    loaded_ocr = loaded_cfg.get("ocr")
                    merged.update(loaded_cfg)
                    merged["ocr"], cfg_migrated = self._migrate_ocr_config_dict(loaded_ocr)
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
                loaded_index = decrypt_json(
                    self.index_path.read_bytes(),
                    dek,
                    expected_kind=KIND_INDEX,
                    file_id="index",
                )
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

        return {
            "status": self.status(),
            "config": self.get_public_config(),
            "notes": self.list_notes(),
        }

    def _rebuild_index_from_notes(self) -> None:
        dek = self._require_unlocked()
        rebuilt: dict[str, dict[str, Any]] = {}
        loaded_notes: list[dict[str, Any]] = []
        if self.notes_dir.is_dir():
            for p in sorted(self.notes_dir.glob("*.rn")):
                note_id = p.stem
                try:
                    note = decrypt_json(
                        p.read_bytes(),
                        dek,
                        expected_kind=KIND_NOTE,
                        file_id=note_id,
                    )
                    if isinstance(note, dict) and note.get("id"):
                        loaded_notes.append(note)
                except VaultCorruptionError:
                    continue
        loaded_notes.sort(key=lambda n: n.get("updatedAt") or "", reverse=True)
        for idx, note in enumerate(loaded_notes):
            rebuilt[note["id"]] = make_index_entry(note, fallback_sort_order=float(idx) * SORT_STEP)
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
        self._config = default_config()
        self._last_snapshot_meta = {}
        return self.status()

    @_synchronized
    def force_clear_memory(self) -> None:
        """Clear decrypted key and RAM cache unconditionally (used on shutdown/restore)."""
        zero_bytearray(self._dek)
        self._dek = None
        self._index = {}
        self._config = default_config()
        self._manifest = None
        self._last_snapshot_meta = {}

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

        if auth_mode == "password":
            kdf = manifest["kdf"]
            cur_kek = derive_kek(
                current_password,
                b64d(kdf["salt"]),
                memory_cost=int(kdf["memory_cost"]),
                iterations=int(kdf["iterations"]),
                lanes=int(kdf["lanes"]),
                key_len=int(kdf.get("key_len", 32)),
            )
            unwrap_dek(manifest["wrappedDek"], cur_kek, vault_id=vault_id, auth_mode="password", version=version)

        self._ensure_dirs()
        if auth_mode == "password":
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            backup_manifest = self.backups_dir / f"vault_{ts}.json.bak"
            if self.manifest_path.is_file():
                shutil.copy2(self.manifest_path, backup_manifest)
                self._prune_manifest_backups(keep=5)
        else:
            for bak in self.backups_dir.glob("vault_*.json.bak"):
                try:
                    if '"localKey"' in bak.read_text(encoding="utf-8", errors="ignore"):
                        bak.unlink(missing_ok=True)
                except OSError:
                    pass
        new_salt = generate_salt(16)
        new_kek = derive_kek(
            new_password,
            new_salt,
            memory_cost=self._kdf_params["memory_cost"],
            iterations=self._kdf_params["iterations"],
            lanes=self._kdf_params["lanes"],
            key_len=self._kdf_params["key_len"],
        )
        new_wrapped = wrap_dek(dek, new_kek, vault_id=vault_id, auth_mode="password", version=FORMAT_VERSION)
        new_manifest = {
            "formatVersion": FORMAT_VERSION,
            "vaultId": vault_id,
            "authMode": "password",
            "createdAt": manifest.get("createdAt", utc_now_iso()),
            "updatedAt": utc_now_iso(),
            "kdf": {**self._kdf_params, "salt": b64e(new_salt)},
            "wrappedDek": new_wrapped,
        }
        atomic_write_json(self.manifest_path, new_manifest)
        self._manifest = new_manifest
        return self.status()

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
        kdf = manifest["kdf"]
        cur_kek = derive_kek(
            current_password,
            b64d(kdf["salt"]),
            memory_cost=int(kdf["memory_cost"]),
            iterations=int(kdf["iterations"]),
            lanes=int(kdf["lanes"]),
            key_len=int(kdf.get("key_len", 32)),
        )
        unwrap_dek(manifest["wrappedDek"], cur_kek, vault_id=vault_id, auth_mode="password", version=version)

        local_key = generate_dek()
        new_wrapped = wrap_dek(dek, local_key, vault_id=vault_id, auth_mode="local", version=FORMAT_VERSION)
        new_manifest = {
            "formatVersion": FORMAT_VERSION,
            "vaultId": vault_id,
            "authMode": "local",
            "createdAt": manifest.get("createdAt", utc_now_iso()),
            "updatedAt": utc_now_iso(),
            "localKey": b64e(local_key),
            "wrappedDek": new_wrapped,
        }
        atomic_write_json(self.manifest_path, new_manifest)
        self._manifest = new_manifest

        self._config["idleLockMin"] = 0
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
        ocr_cfg = cfg.get("ocr")
        if isinstance(ocr_cfg, dict):
            from .ocr_client import is_builtin_ocr_host

            h = str(ocr_cfg.get("host") or "").strip()
            if h and is_builtin_ocr_host(h):
                ocr_cfg["host"] = ""
        return cfg

    @_synchronized
    def get_public_config(self) -> dict[str, Any]:
        self._require_unlocked()
        cfg = copy.deepcopy(self._config)
        cfg["ocr"] = self.get_ocr_public_config()
        return cfg

    @_synchronized
    def get_ocr_public_config(self) -> dict[str, Any]:
        self._require_unlocked()
        from .ocr_client import has_builtin_ocr, is_builtin_ocr_host

        ocr_cfg = self._config.get("ocr") or {}
        host = str(ocr_cfg.get("host") or "").strip()
        if host and is_builtin_ocr_host(host):
            host = ""
        port = int(ocr_cfg.get("port") or DEFAULT_OCR_PORT)
        auto_index = bool(ocr_cfg.get("autoIndex", True))
        raw_mode = str(ocr_cfg.get("mode") or "").strip().lower()
        mode = raw_mode if raw_mode in ("builtin", "custom") else ("custom" if host else "builtin")
        has_builtin = has_builtin_ocr()
        if mode == "builtin":
            configured = bool(has_builtin)
            status_text = "官方中继"
        else:
            configured = bool(host)
            status_text = "自定义中继" if host else "未配置自定义中继"
        return {
            "mode": mode,
            "hasBuiltinOcr": has_builtin,
            "host": host,
            "port": port,
            "autoIndex": auto_index,
            "configured": configured,
            "statusText": status_text,
        }

    @_synchronized
    def save_ocr_config(
        self,
        host: str = "",
        port: int | str | None = DEFAULT_OCR_PORT,
        auto_index: bool = True,
        mode: str = "",
    ) -> dict[str, Any]:
        self._require_unlocked()
        from .ocr_client import is_builtin_ocr_host

        cur_ocr = self._config.get("ocr") if isinstance(self._config.get("ocr"), dict) else {}
        cur_host = str(cur_ocr.get("host") or "").strip()
        if cur_host and is_builtin_ocr_host(cur_host):
            cur_host = ""
        cur_port = int(cur_ocr.get("port") or DEFAULT_OCR_PORT)

        raw_host = str(host or "").strip()
        raw_mode = str(mode or "").strip().lower()
        if raw_mode == "":
            eff_mode = "custom" if raw_host else "builtin"
        elif raw_mode in ("builtin", "custom"):
            eff_mode = raw_mode
        else:
            raise ValueError("无效的中继模式")

        if eff_mode == "builtin":
            if raw_host:
                try:
                    cand_host, cand_port = normalize_ocr_host_port(raw_host, port)
                    if is_builtin_ocr_host(cand_host):
                        cand_host = ""
                    saved_host, saved_port = cand_host, int(cand_port)
                except ValueError:
                    saved_host, saved_port = cur_host, cur_port
            elif raw_mode == "builtin":
                saved_host = cur_host
                try:
                    _, p_val = _parse_host_port_fallback("", port)
                    saved_port = int(p_val)
                except ValueError:
                    saved_port = cur_port
            else:
                saved_host = ""
                _, p_val = _parse_host_port_fallback("", port)
                saved_port = int(p_val)
        else:
            if not raw_host:
                raise ValueError("请输入服务地址")
            clean_host, clean_port = normalize_ocr_host_port(raw_host, port)
            if is_builtin_ocr_host(clean_host):
                saved_host = ""
                saved_port = int(clean_port)
                eff_mode = "builtin"
            else:
                saved_host = clean_host
                saved_port = int(clean_port)

        self._config["ocr"] = {
            "mode": eff_mode,
            "host": saved_host,
            "port": int(saved_port),
            "autoIndex": bool(auto_index),
        }
        self._persist_config()
        return self.get_ocr_public_config()

    @_synchronized
    def save_config(self, cfg: dict[str, Any]) -> dict[str, Any]:
        self._require_unlocked()
        if not isinstance(cfg, dict):
            raise ValueError("配置格式无效")
        allowed_keys = {
            "theme",
            "idleLockMin",
            "sidebarCollapsed",
            "notebooks",
            "lastNoteId",
            "minimizeToTray",
            "quickCaptureHotkey",
            "windowWidth",
            "windowHeight",
        }
        for k, v in cfg.items():
            if k in allowed_keys:
                self._config[k] = v
        if isinstance(cfg.get("ocr"), dict):
            ocr_in = cfg["ocr"]
            cur = self.get_ocr_public_config()
            self.save_ocr_config(
                host=ocr_in.get("host", ocr_in.get("endpoint", cur["host"])),
                port=ocr_in.get("port", cur["port"]),
                auto_index=ocr_in.get("autoIndex", cur["autoIndex"]),
                mode=ocr_in.get("mode", ""),
            )
        else:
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
        default_titles = {
            "text": "未命名图文笔记",
            "sketch": "未命名涂鸦画板",
            "mindmap": "未命名思维导图",
            "topology": "未命名网络拓扑",
        }
        sort_order = payload.get("sortOrder")
        if sort_order is None:
            sort_order = self._next_top_sort_order(pinned=pinned)

        note: dict[str, Any] = {
            "schemaVersion": 2,
            "id": note_id,
            "type": ntype,
            "title": (payload.get("title") or "").strip() or default_titles[ntype],
            "notebookId": payload.get("notebookId"),
            "tags": [str(t).strip() for t in (payload.get("tags") or []) if str(t).strip()],
            "pinned": pinned,
            "favorite": bool(payload.get("favorite", False)),
            "trashed": False,
            "createdAt": payload.get("createdAt") or now,
            "updatedAt": payload.get("updatedAt") or now,
            "sortOrder": float(sort_order),
            "content": copy.deepcopy(payload.get("content"))
            if payload.get("content") is not None
            else default_content_for_type(ntype),
        }
        if payload.get("conflictOf"):
            note["conflictOf"] = str(payload["conflictOf"])
        note["syncMeta"] = _normalize_sync_meta(payload.get("syncMeta"), note)

        blob = encrypt_json(note, dek, kind=KIND_NOTE, file_id=note_id)
        atomic_write_bytes(self._note_path(note_id), blob)
        self._index[note_id] = make_index_entry(note, prev_ocr_text=str(payload.get("ocrText") or ""))
        if persist_index:
            self._persist_index()
        return note

    @_synchronized
    def create_note(self, payload: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        note = self._create_note_internal(payload, persist_index=True)
        return note, public_summary(self._index[note["id"]])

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
            {
                "type": "text",
                "title": clean_title,
                "notebookId": default_nb,
                "tags": [],
                "content": {"html": rendered_html, "markdown": md, "embeds": []},
            }
        )

    def create_from_template(self, template_id: str, notebook_id: str | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
        tpl = get_template_by_id(template_id)
        if tpl is None:
            raise FileNotFoundError("找不到指定的模板")
        return self.create_note(
            {
                "type": tpl["type"],
                "title": tpl["name"],
                "notebookId": notebook_id if notebook_id is not None else tpl.get("notebookId"),
                "tags": tpl.get("tags", []),
                "content": tpl["content"],
            }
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
        hdir = self._note_history_dir(note_id)
        hdir.mkdir(parents=True, exist_ok=True)

        ts_ms = int(time.time() * 1000)
        rev_id = secrets.token_hex(4)
        version_id = f"{ts_ms}_{rev_id}"
        _, excerpt = extract_search_and_excerpt(note)
        fp = _content_fingerprint(note)
        record = {
            "versionId": version_id,
            "noteId": note_id,
            "createdAt": utc_now_iso(),
            "label": (label or "").strip()[:60],
            "auto": bool(auto),
            "title": note.get("title", "未命名笔记"),
            "excerpt": excerpt,
            "fingerprint": fp,
            "note": copy.deepcopy(note),
        }
        blob = encrypt_json(record, dek, kind=KIND_HISTORY, file_id=f"hist:{note_id}:{version_id}")
        atomic_write_bytes(self._version_path(note_id, version_id), blob)
        self._last_snapshot_meta[note_id] = (time.monotonic(), fp)
        self._prune_note_history(note_id)
        return {
            "versionId": record["versionId"],
            "createdAt": record["createdAt"],
            "label": record["label"],
            "auto": record["auto"],
            "title": record["title"],
            "excerpt": record["excerpt"],
        }

    def _prune_note_history(self, note_id: str) -> None:
        hdir = self._note_history_dir(note_id)
        if not hdir.is_dir():
            return
        files = sorted(hdir.glob("*.rnh"), key=lambda p: p.name, reverse=True)
        for old in files[self._history_max_per_note :]:
            try:
                old.unlink()
            except OSError:
                pass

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
        hdir = self._note_history_dir(note_id)
        if not hdir.is_dir():
            return []
        items: list[dict[str, Any]] = []
        for p in sorted(hdir.glob("*.rnh"), key=lambda f: f.name, reverse=True):
            vid = p.stem
            try:
                rec = decrypt_json(
                    p.read_bytes(),
                    dek,
                    expected_kind=KIND_HISTORY,
                    file_id=f"hist:{note_id}:{vid}",
                )
                items.append(
                    {
                        "versionId": rec.get("versionId", vid),
                        "createdAt": rec.get("createdAt", ""),
                        "label": rec.get("label", ""),
                        "auto": bool(rec.get("auto", True)),
                        "title": rec.get("title", ""),
                        "excerpt": rec.get("excerpt", ""),
                    }
                )
            except VaultCorruptionError:
                continue
        return items

    @_synchronized
    def get_note_version(self, note_id: str, version_id: str) -> dict[str, Any]:
        dek = self._require_unlocked()
        path = self._version_path(note_id, version_id)
        if not path.is_file():
            raise FileNotFoundError("找不到该历史版本")
        rec = decrypt_json(
            path.read_bytes(),
            dek,
            expected_kind=KIND_HISTORY,
            file_id=f"hist:{note_id}:{version_id}",
        )
        return {
            "versionId": rec.get("versionId", version_id),
            "createdAt": rec.get("createdAt", ""),
            "label": rec.get("label", ""),
            "auto": bool(rec.get("auto", True)),
            "title": rec.get("title", ""),
            "excerpt": rec.get("excerpt", ""),
            "note": rec.get("note"),
        }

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
    def save_note(self, note: dict[str, Any], *, skip_auto_history: bool = False) -> tuple[str, dict[str, Any]]:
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

        clean_note: dict[str, Any] = {
            "schemaVersion": 2,
            "id": note_id,
            "type": ntype,
            "title": (note.get("title") or "").strip() or "未命名笔记",
            "notebookId": note.get("notebookId", existing_meta.get("notebookId")),
            "tags": [str(t).strip() for t in (note.get("tags") or []) if str(t).strip()],
            "pinned": new_pinned,
            "favorite": bool(note.get("favorite", existing_meta.get("favorite", False))),
            "trashed": bool(note.get("trashed", existing_meta.get("trashed", False))),
            "createdAt": note.get("createdAt") or existing_meta.get("createdAt") or now,
            "updatedAt": now,
            "sortOrder": float(sort_order),
            "content": note.get("content") if note.get("content") is not None else default_content_for_type(ntype),
        }
        if note.get("conflictOf") or (existing_disk and existing_disk.get("conflictOf")):
            clean_note["conflictOf"] = str(note.get("conflictOf") or existing_disk.get("conflictOf"))

        prev_sync = _normalize_sync_meta(
            note.get("syncMeta") if isinstance(note.get("syncMeta"), dict) else (existing_disk or {}).get("syncMeta"),
            existing_disk or clean_note,
        )
        new_hash = compute_note_content_hash(clean_note)
        if existing_disk is not None and new_hash != prev_sync["contentHash"]:
            prev_sync["rev"] = int(prev_sync.get("rev", 1)) + 1
            prev_sync["contentHash"] = new_hash
        else:
            prev_sync["contentHash"] = new_hash
        clean_note["syncMeta"] = prev_sync

        blob = encrypt_json(clean_note, dek, kind=KIND_NOTE, file_id=note_id)
        atomic_write_bytes(note_path, blob)
        prev_ocr = str(existing_meta.get("ocrText", ""))
        self._index[note_id] = make_index_entry(clean_note, prev_ocr_text=prev_ocr)
        self._persist_index()

        if not skip_auto_history and not clean_note["trashed"]:
            self._maybe_auto_snapshot(clean_note)

        return now, public_summary(self._index[note_id])

    # ---- Causal Sync Helpers ----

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
        sync_meta["peers"][peer_id] = {
            "label": (peer_label or prev_peer.get("label") or "已配对设备").strip(),
            "platform": (peer_platform or prev_peer.get("platform") or "").strip(),
            "lastSyncedRev": cur_rev,
            "lastSyncedHash": cur_hash,
            "peerLastHash": eff_peer_hash,
            "lastSyncedAt": utc_now_iso(),
            "autoPush": bool(prev_peer.get("autoPush", False)) if auto_push is None else bool(auto_push),
        }
        note["syncMeta"] = sync_meta
        atomic_write_bytes(self._note_path(note_id), encrypt_json(note, dek, kind=KIND_NOTE, file_id=note_id))
        prev_ocr = str((self._index.get(note_id) or {}).get("ocrText", ""))
        self._index[note_id] = make_index_entry(note, prev_ocr_text=prev_ocr)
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
        """Deterministic 3-way merge for cross-platform Windows <-> Android note sync."""
        dek = self._require_unlocked()
        meta = incoming_meta or {}
        inc = copy.deepcopy(incoming_note)
        ntype = inc.get("type", "text")
        if ntype not in VALID_NOTE_TYPES:
            ntype = "text"
        inc["type"] = ntype

        if ntype == "text":
            content = inc.get("content") if isinstance(inc.get("content"), dict) else {}
            if not content.get("html") and content.get("markdown"):
                content["html"] = markdown_to_html(str(content["markdown"]))
            if "embeds" not in content:
                content["embeds"] = []
            inc["content"] = content

        inc_norm_hash = compute_note_content_hash(inc)
        inc_hash = str(meta.get("contentHash") or "") or inc_norm_hash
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

        exists_locally = self._note_path(note_id).is_file()

        if not exists_locally:
            inc["ocrText"] = inc_ocr_text
            created = self._create_note_internal(inc, persist_index=False)
            saved_hash = compute_note_content_hash(created)
            peer_record = {
                "label": sender_label or "已配对设备",
                "platform": sender_platform or "",
                "lastSyncedRev": inc_rev,
                "lastSyncedHash": saved_hash,
                "peerLastHash": inc_hash,
                "lastSyncedAt": utc_now_iso(),
                "autoPush": False,
            }
            created["syncMeta"] = {
                "rev": inc_rev,
                "contentHash": saved_hash,
                "baseHash": saved_hash,
                "lastModifiedBy": peer_key,
                "ocrAssetIds": list(dict.fromkeys(inc_ocr_aids)),
                "peers": {peer_key: peer_record},
            }
            atomic_write_bytes(self._note_path(note_id), encrypt_json(created, dek, kind=KIND_NOTE, file_id=note_id))
            self._index[note_id] = make_index_entry(created, prev_ocr_text=inc_ocr_text)
            self._persist_index()
            return {
                "action": "created",
                "note": created,
                "summary": public_summary(self._index[created["id"]]),
            }

        local_note = self.get_note(note_id)
        local_sync = _normalize_sync_meta(local_note.get("syncMeta"), local_note)
        local_hash = compute_note_content_hash(local_note)
        prev_peer = local_sync["peers"].get(peer_key) or {}
        last_synced_hash = str(prev_peer.get("lastSyncedHash") or local_sync.get("baseHash") or "")
        peer_last_hash = str(prev_peer.get("peerLastHash") or "")

        if (
            inc_hash == local_hash
            or inc_norm_hash == local_hash
            or (peer_last_hash and inc_hash == peer_last_hash and local_hash == last_synced_hash)
        ):
            merged_aids = list(dict.fromkeys([*local_sync["ocrAssetIds"], *inc_ocr_aids]))
            local_sync["ocrAssetIds"] = merged_aids
            local_note["syncMeta"] = local_sync
            atomic_write_bytes(self._note_path(note_id), encrypt_json(local_note, dek, kind=KIND_NOTE, file_id=note_id))
            if inc_ocr_text:
                self.update_note_ocr_text(note_id, inc_ocr_text, append=True)
            summary = self.record_note_synced(
                note_id,
                peer_key,
                sender_label,
                sender_platform,
                synced_hash=local_hash,
                peer_last_hash=inc_hash,
                synced_rev=max(local_sync["rev"], inc_rev),
            )
            return {"action": "unchanged", "note": self.get_note(note_id), "summary": summary}

        local_clean_since_sync = bool(last_synced_hash and local_hash == last_synced_hash)
        known_clean_bases = {h for h in (local_hash, last_synced_hash, peer_last_hash) if h}
        incoming_extends_local = bool(
            inc_base and (inc_base == local_hash or (local_clean_since_sync and inc_base in known_clean_bases))
        )
        is_fast_forward = incoming_extends_local or local_clean_since_sync or (not inc_base and not last_synced_hash)

        if is_fast_forward:
            if snapshot_cb is not None:
                snapshot_cb(note_id, label="同步前")
            else:
                self._write_history_snapshot(local_note, label="同步前", auto=True)
            merged_note = copy.deepcopy(local_note)
            merged_note["title"] = (inc.get("title") or "").strip() or local_note.get("title", "未命名笔记")
            merged_note["tags"] = [str(t).strip() for t in (inc.get("tags") or []) if str(t).strip()]
            merged_note["content"] = copy.deepcopy(inc.get("content"))
            merged_note["updatedAt"] = inc.get("updatedAt") or utc_now_iso()
            saved_hash = compute_note_content_hash(merged_note)
            merged_sync = copy.deepcopy(local_sync)
            merged_sync["rev"] = max(local_sync["rev"], inc_rev)
            merged_sync["contentHash"] = saved_hash
            merged_sync["baseHash"] = saved_hash
            merged_sync["lastModifiedBy"] = peer_key
            merged_sync["ocrAssetIds"] = list(dict.fromkeys([*local_sync["ocrAssetIds"], *inc_ocr_aids]))
            merged_note["syncMeta"] = merged_sync

            atomic_write_bytes(self._note_path(note_id), encrypt_json(merged_note, dek, kind=KIND_NOTE, file_id=note_id))
            prev_ocr = str((self._index.get(note_id) or {}).get("ocrText", ""))
            self._index[note_id] = make_index_entry(merged_note, prev_ocr_text=inc_ocr_text or prev_ocr)
            self._persist_index()
            summary = self.record_note_synced(
                note_id,
                peer_key,
                sender_label,
                sender_platform,
                synced_hash=saved_hash,
                peer_last_hash=inc_hash,
                synced_rev=merged_sync["rev"],
            )
            return {"action": "updated", "note": self.get_note(note_id), "summary": summary}

        if snapshot_cb is not None:
            snapshot_cb(note_id, label="冲突前")
        else:
            self._write_history_snapshot(local_note, label="冲突前", auto=True)
        local_ts = str(local_note.get("updatedAt") or "")
        inc_ts = str(inc.get("updatedAt") or "")
        incoming_wins_main = inc_ts >= local_ts

        if incoming_wins_main:
            copy_payload = {
                "type": local_note["type"],
                "title": f"{local_note.get('title', '未命名笔记')}（冲突副本）",
                "notebookId": local_note.get("notebookId"),
                "tags": list(local_note.get("tags") or []),
                "pinned": False,
                "sortOrder": float(local_note.get("sortOrder", 0.0)) + 1.0,
                "content": copy.deepcopy(local_note.get("content")),
                "conflictOf": note_id,
                "ocrText": str((self._index.get(note_id) or {}).get("ocrText", "")),
            }
            _, conflict_summary = self.create_note(copy_payload)

            main_note = copy.deepcopy(local_note)
            main_note["title"] = (inc.get("title") or "").strip() or local_note.get("title", "未命名笔记")
            main_note["tags"] = [str(t).strip() for t in (inc.get("tags") or []) if str(t).strip()]
            main_note["content"] = copy.deepcopy(inc.get("content"))
            main_note["updatedAt"] = inc_ts or utc_now_iso()
            saved_hash = compute_note_content_hash(main_note)
            main_sync = copy.deepcopy(local_sync)
            main_sync["rev"] = max(local_sync["rev"], inc_rev) + 1
            main_sync["contentHash"] = saved_hash
            main_sync["baseHash"] = saved_hash
            main_sync["lastModifiedBy"] = peer_key
            main_sync["ocrAssetIds"] = list(dict.fromkeys([*local_sync["ocrAssetIds"], *inc_ocr_aids]))
            main_note["syncMeta"] = main_sync

            atomic_write_bytes(self._note_path(note_id), encrypt_json(main_note, dek, kind=KIND_NOTE, file_id=note_id))
            self._index[note_id] = make_index_entry(main_note, prev_ocr_text=inc_ocr_text)
            self._persist_index()
            main_summary = self.record_note_synced(
                note_id,
                peer_key,
                sender_label,
                sender_platform,
                synced_hash=saved_hash,
                peer_last_hash=inc_hash,
                synced_rev=main_sync["rev"],
            )
            return {
                "action": "conflict",
                "note": self.get_note(note_id),
                "summary": main_summary,
                "conflictCopy": conflict_summary,
            }

        copy_payload = {
            "type": inc["type"],
            "title": f"{(inc.get('title') or local_note.get('title', '未命名笔记')).strip()}（冲突副本）",
            "notebookId": local_note.get("notebookId"),
            "tags": [str(t).strip() for t in (inc.get("tags") or []) if str(t).strip()],
            "pinned": False,
            "sortOrder": float(local_note.get("sortOrder", 0.0)) + 1.0,
            "content": copy.deepcopy(inc.get("content")),
            "conflictOf": note_id,
            "ocrText": inc_ocr_text,
        }
        _, conflict_summary = self.create_note(copy_payload)
        main_summary = self.record_note_synced(
            note_id,
            peer_key,
            sender_label,
            sender_platform,
            synced_hash=inc_hash,
            peer_last_hash=inc_hash,
            synced_rev=inc_rev,
        )
        return {
            "action": "conflict",
            "note": self.get_note(note_id),
            "summary": main_summary,
            "conflictCopy": conflict_summary,
        }

    def get_note_ocr_text(self, note_id: str) -> str:
        self._require_unlocked()
        entry = self._index.get(note_id)
        return str(entry.get("ocrText", "")) if entry else ""

    @_synchronized
    def update_note_ocr_text(self, note_id: str, ocr_text: str, append: bool = True) -> dict[str, Any]:
        """Persist OCR-extracted text inside index.enc for instant Ctrl+K search."""
        self._require_unlocked()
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
        updated = merged != entry.get("ocrText", "")
        if updated:
            entry["ocrText"] = merged
            self._persist_index()
        return {
            "updated": updated,
            "ocrText": merged,
            "summary": public_summary(entry),
        }

    def update_note_ocr(self, note_id: str, text: str, *, append: bool = False) -> bool:
        """Backward-compatible wrapper around update_note_ocr_text."""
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
            self._persist_index()
        else:
            note = self.get_note(note_id)
            note["trashed"] = True
            note["pinned"] = False
            self.save_note(note, skip_auto_history=True)

    @_synchronized
    def restore_note(self, note_id: str) -> dict[str, Any]:
        self._require_unlocked()
        note = self.get_note(note_id)
        note["trashed"] = False
        _, summary = self.save_note(note, skip_auto_history=True)
        return summary

    def duplicate_note(self, note_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
        src = self.get_note(note_id)
        return self.create_note(
            {
                "type": src["type"],
                "title": f"{src.get('title', '未命名笔记')} (副本)",
                "notebookId": src.get("notebookId"),
                "tags": list(src.get("tags") or []),
                "content": copy.deepcopy(src.get("content")),
            }
        )

    @_synchronized
    def search_notes(self, query: str) -> list[dict[str, Any]]:
        self._require_unlocked()
        return rank_note_search_results(self._index.values(), self._sorted_active_entries(), query)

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
        return decrypt_envelope(
            self.sync_state_path.read_bytes(),
            dek,
            expected_kind=KIND_SYNC_STATE,
            file_id="sync_state",
        )

    # ---- Assets & Orphan GC ----

    @_synchronized
    def save_asset(self, data_url: str, mime: str = "image/png") -> tuple[str, str]:
        dek = self._require_unlocked()
        return save_encrypted_asset_file(self.assets_dir, dek, data_url, mime=mime)

    @_synchronized
    def get_asset_bytes(self, asset_id: str) -> tuple[bytes, str]:
        dek = self._require_unlocked()
        return read_encrypted_asset_file(self.assets_dir, dek, asset_id)

    def get_asset(self, asset_id: str) -> tuple[str, str]:
        raw_bytes, mime = self.get_asset_bytes(asset_id)
        data_url = f"data:{mime};base64,{base64.b64encode(raw_bytes).decode('ascii')}"
        return data_url, mime

    @_synchronized
    def prune_orphan_assets(self) -> int:
        dek = self._require_unlocked()
        return prune_orphan_asset_files(self.assets_dir, self.notes_dir, self.history_dir, dek)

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
        for p in (self.config_path, self.index_path, self.manifest_path, self.sync_state_path):
            if p.is_file():
                p.unlink()

        for target, blob in staged_files:
            atomic_write_bytes(target, blob)

        self.force_clear_memory()
        status = self.status()
        if status.get("authMode") == "local":
            self.unlock("")
            return {"status": self.status(), "needsUnlock": False}
        return {"status": status, "needsUnlock": True}
