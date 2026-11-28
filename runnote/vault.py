"""Portable encrypted vault storage engine for 润记 (RunNote).

Directory layout strictly beside the executable / project root:
    RunNoteConfig/
    ├── vault.json                  # Manifest: version, vaultId, authMode, KDF params/salt, wrapped DEK
    ├── config.enc                  # AES-256-GCM: theme, idleLockMin, notebooks, tray/window/OCR prefs
    ├── index.enc                   # AES-256-GCM: note metadata + searchText + ocrText (RAM search)
    ├── sync_state.enc              # AES-256-GCM: encrypted synctool keystore/config archive
    ├── notes/<uuid>.rn             # Per-note AES-256-GCM encrypted envelope
    ├── history/<uuid>/<rev>.rnh    # Per-note encrypted version history snapshots (capped at 30)
    ├── assets/<sha256>.rna         # Content-addressed encrypted images & diagram snapshots
    └── backups/                    # Pre-password-change & pre-restore safety copies
"""

from __future__ import annotations

import base64
import copy
import hashlib
import html
import json
import os
import re
import secrets
import shutil
import sys
import time
import uuid
import zipfile
from datetime import datetime, timezone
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

KIND_HISTORY = 5
KIND_SYNC_STATE = 6

HISTORY_MIN_INTERVAL_SEC = 120.0
HISTORY_MAX_PER_NOTE = 30

VALID_NOTE_TYPES = {"text", "sketch", "mindmap", "topology"}
TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,96}$")
ASSET_HEX_RE = re.compile(r"[a-f0-9]{64}")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def resolve_app_dir() -> Path:
    """Return the portable program directory (beside exe when frozen, else project root)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def resolve_data_dir(custom_dir: str | Path | None = None) -> Path:
    """Resolve the sibling RunNoteConfig directory (never %AppData%)."""
    if custom_dir:
        return Path(custom_dir).resolve()
    env_dir = os.environ.get("RUNNOTE_DATA_DIR")
    if env_dir:
        return Path(env_dir).resolve()
    return resolve_app_dir() / "RunNoteConfig"


def mask_secret_key(key: str) -> str:
    clean = (key or "").strip()
    if not clean:
        return ""
    if len(clean) <= 10:
        return "••••"
    return f"{clean[:6]}…{clean[-4:]}"


def _secure_delete_file(path: Path) -> None:
    """Best-effort zero overwrite + fsync + unlink for sensitive bootstrap files."""
    if not path.is_file():
        return
    try:
        size = path.stat().st_size
        if size > 0:
            with open(path, "r+b") as f:
                f.write(b"\x00" * size)
                f.flush()
                os.fsync(f.fileno())
    except OSError:
        pass
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _strip_html(markup: str) -> str:
    text = TAG_RE.sub(" ", markup or "")
    text = html.unescape(text)
    return WS_RE.sub(" ", text).strip()


def _content_fingerprint(note: dict[str, Any]) -> str:
    payload = json.dumps(
        {"title": note.get("title", ""), "content": note.get("content")},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _collect_asset_hashes(obj: Any, known_ids: set[str], found: set[str]) -> None:
    if isinstance(obj, str):
        if len(obj) == 64 and obj in known_ids:
            found.add(obj)
        elif len(obj) >= 64:
            for m in ASSET_HEX_RE.findall(obj):
                if m in known_ids:
                    found.add(m)
    elif isinstance(obj, dict):
        for v in obj.values():
            _collect_asset_hashes(v, known_ids, found)
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            _collect_asset_hashes(item, known_ids, found)


def extract_search_and_excerpt(note: dict[str, Any]) -> tuple[str, str]:
    """Extract normalized plaintext for encrypted index search + concise card excerpt."""
    ntype = note.get("type", "text")
    content = note.get("content") or {}
    parts: list[str] = []
    excerpt = ""

    if ntype == "text":
        plain = _strip_html(content.get("html", ""))
        parts.append(plain)
        for emb in content.get("embeds") or []:
            if emb.get("title"):
                parts.append(str(emb["title"]))
        excerpt = plain[:96]
    elif ntype == "mindmap":
        nodes = content.get("nodes") or {}
        labels = [str(n.get("text", "")).strip() for n in nodes.values() if n.get("text")]
        parts.extend(labels)
        excerpt = " · ".join(labels[:5])[:96]
    elif ntype == "topology":
        groups = content.get("groups") or []
        nodes = content.get("nodes") or []
        links = content.get("links") or []
        for g in groups:
            for k in ("title", "subnet"):
                if g.get(k):
                    parts.append(str(g[k]))
        device_names: list[str] = []
        for n in nodes:
            name = str(n.get("name", "")).strip()
            if name:
                device_names.append(name)
            for k in ("name", "ip", "mac", "role", "notes", "deviceType"):
                if n.get(k):
                    parts.append(str(n[k]))
        for lnk in links:
            for k in ("label", "vlan", "bandwidth"):
                if lnk.get(k):
                    parts.append(str(lnk[k]))
        excerpt = (
            f"{len(nodes)} 台设备 · " + " / ".join(device_names[:4])
            if nodes
            else "空白网络拓扑"
        )[:96]
    elif ntype == "sketch":
        shapes = content.get("shapes") or []
        strokes = content.get("strokes") or []
        texts = [str(s.get("text", "")).strip() for s in shapes if s.get("kind") == "text" and s.get("text")]
        parts.extend(texts)
        if texts:
            excerpt = " · ".join(texts[:4])[:96]
        else:
            excerpt = f"{len(strokes)} 笔手绘 · {len(shapes)} 个图形" if (strokes or shapes) else "空白涂鸦画板"

    search_text = WS_RE.sub(" ", " ".join(p for p in parts if p)).strip()[:4000]
    return search_text, excerpt


def make_index_entry(note: dict[str, Any], *, prev_ocr_text: str = "") -> dict[str, Any]:
    search_text, excerpt = extract_search_and_excerpt(note)
    return {
        "id": note["id"],
        "type": note.get("type", "text"),
        "title": note.get("title", "未命名笔记"),
        "notebookId": note.get("notebookId"),
        "tags": list(note.get("tags") or []),
        "pinned": bool(note.get("pinned", False)),
        "favorite": bool(note.get("favorite", False)),
        "trashed": bool(note.get("trashed", False)),
        "createdAt": note.get("createdAt") or utc_now_iso(),
        "updatedAt": note.get("updatedAt") or utc_now_iso(),
        "excerpt": excerpt,
        "searchText": search_text,
        "ocrText": (prev_ocr_text or "")[:4000],
    }


def public_summary(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": entry["id"],
        "type": entry["type"],
        "title": entry["title"],
        "notebookId": entry.get("notebookId"),
        "tags": list(entry.get("tags") or []),
        "pinned": bool(entry.get("pinned", False)),
        "favorite": bool(entry.get("favorite", False)),
        "trashed": bool(entry.get("trashed", False)),
        "createdAt": entry.get("createdAt"),
        "updatedAt": entry.get("updatedAt"),
        "excerpt": entry.get("excerpt", ""),
    }


def default_config() -> dict[str, Any]:
    return {
        "theme": "light",
        "idleLockMin": 15,
        "sidebarCollapsed": False,
        "notebooks": copy.deepcopy(DEFAULT_NOTEBOOKS),
        "lastNoteId": None,
        "minimizeToTray": False,
        "quickCaptureHotkey": "Ctrl+Alt+N",
        "windowWidth": 1280,
        "windowHeight": 820,
        "ocr": {
            "endpoint": "",
            "apiKey": "",
            "autoIndex": True,
        },
    }


class VaultLockedError(Exception):
    """Raised when an operation requires an unlocked vault."""


class VaultManager:
    """Manages the portable encrypted RunNoteConfig folder."""

    def __init__(
        self,
        data_dir: str | Path | None = None,
        *,
        kdf_params: dict[str, Any] | None = None,
        history_min_interval_sec: float = HISTORY_MIN_INTERVAL_SEC,
        history_max_per_note: int = HISTORY_MAX_PER_NOTE,
    ):
        self.data_dir = resolve_data_dir(data_dir)
        self._migrate_legacy_data_dir()
        # Ensure sibling RunNoteConfig/ exists immediately upon app startup
        self.data_dir.mkdir(parents=True, exist_ok=True)

        self.notes_dir = self.data_dir / "notes"
        self.history_dir = self.data_dir / "history"
        self.assets_dir = self.data_dir / "assets"
        self.backups_dir = self.data_dir / "backups"
        self.manifest_path = self.data_dir / "vault.json"
        self.config_path = self.data_dir / "config.enc"
        self.index_path = self.data_dir / "index.enc"
        self.sync_state_path = self.data_dir / "sync_state.enc"
        self.ocr_bootstrap_path = self.data_dir / "ocr_bootstrap.json"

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
    #
    def is_unlocked(self) -> bool:
        return self._dek is not None

    @property
    def exists(self) -> bool:
        return self.manifest_path.is_file()

    def _read_manifest(self) -> dict[str, Any] | None:
        if not self.manifest_path.is_file():
            return None
        with open(self.manifest_path, "r", encoding="utf-8") as f:
            return json.load(f)

    def _require_unlocked(self) -> bytes:
        if self._dek is None:
            raise VaultLockedError("保险库尚未解锁")
        return bytes(self._dek)

    def _ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.notes_dir.mkdir(parents=True, exist_ok=True)
        self.history_dir.mkdir(parents=True, exist_ok=True)
        self.assets_dir.mkdir(parents=True, exist_ok=True)
        self.backups_dir.mkdir(parents=True, exist_ok=True)

    def _consume_ocr_bootstrap(self) -> bool:
        """Import optional RunNoteConfig/ocr_bootstrap.json into encrypted config.enc and wipe it."""
        if not self.ocr_bootstrap_path.is_file():
            return False
        imported = False
        try:
            raw = json.loads(self.ocr_bootstrap_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                endpoint = str(raw.get("endpoint") or "").strip()
                api_key = str(raw.get("apiKey") or raw.get("api_key") or "").strip()
                auto_index = bool(raw.get("autoIndex", True))
                if endpoint or api_key:
                    ocr_cfg = dict(self._config.get("ocr") or default_config()["ocr"])
                    if endpoint:
                        ocr_cfg["endpoint"] = endpoint
                    if api_key:
                        ocr_cfg["apiKey"] = api_key
                    ocr_cfg["autoIndex"] = auto_index
                    self._config["ocr"] = ocr_cfg
                    self._persist_config()
                    imported = True
        except Exception:
            pass
        finally:
            _secure_delete_file(self.ocr_bootstrap_path)
        return imported

    def status(self) -> dict[str, Any]:
        manifest = self._manifest or self._read_manifest()
        return {
            "exists": manifest is not None,
            "unlocked": self.is_unlocked,
            "authMode": manifest.get("authMode") if manifest else None,
            "dataDir": str(self.data_dir),
            "appVersion": __version__,
            "isPortable": True,
        }

    def init_vault(self, mode: str = "password", password: str = "") -> dict[str, Any]:
        if self.exists:
            raise ValueError("数据保险库已存在，请直接解锁")
        if mode not in ("password", "local"):
            raise ValueError("无效的认证模式")
        if mode == "password" and len(password) < 4:
            raise ValueError("访问密码至少需要 4 位字符")

        self._ensure_dirs()
        vault_id = str(uuid.uuid4())
        dek = generate_dek()

        if mode == "password":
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
        for tpl in get_seed_templates():
            created = self._create_note_internal(
                {
                    "type": tpl["type"],
                    "title": tpl["name"],
                    "notebookId": tpl.get("notebookId"),
                    "tags": tpl.get("tags", []),
                    "pinned": tpl.get("pinned", False),
                    "favorite": tpl.get("favorite", False),
                    "content": tpl["content"],
                },
                persist_index=False,
            )
            if first_note_id is None:
                first_note_id = created["id"]

        self._config["lastNoteId"] = first_note_id
        self._persist_config()
        self._persist_index()
        self._consume_ocr_bootstrap()
        return {
            "status": self.status(),
            "config": self.get_public_config(),
            "notes": self.list_notes(),
        }

    def unlock(self, password: str = "") -> dict[str, Any]:
        manifest = self._read_manifest()
        if manifest is None:
            raise FileNotFoundError("尚未初始化保险库")

        vault_id = manifest["vaultId"]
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

        dek = unwrap_dek(manifest["wrappedDek"], kek, vault_id=vault_id, auth_mode=auth_mode, version=version)

        self._ensure_dirs()
        self._manifest = manifest
        self._dek = bytearray(dek)
        self._last_snapshot_meta = {}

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
                    ocr_defaults = default_config()["ocr"]
                    if isinstance(loaded_ocr, dict):
                        ocr_defaults.update(loaded_ocr)
                    merged["ocr"] = ocr_defaults
                self._config = merged
            except VaultCorruptionError:
                self._config = default_config()
                self._persist_config()
        else:
            self._config = default_config()
            self._persist_config()

        self._consume_ocr_bootstrap()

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

        return {
            "status": self.status(),
            "config": self.get_public_config(),
            "notes": self.list_notes(),
        }

    def _rebuild_index_from_notes(self) -> None:
        dek = self._require_unlocked()
        rebuilt: dict[str, dict[str, Any]] = {}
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
                        rebuilt[note["id"]] = make_index_entry(note)
                except VaultCorruptionError:
                    continue
        self._index = rebuilt
        self._persist_index()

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

    def force_clear_memory(self) -> None:
        """Clear decrypted key and RAM cache unconditionally (used on shutdown/restore)."""
        zero_bytearray(self._dek)
        self._dek = None
        self._index = {}
        self._config = default_config()
        self._manifest = None
        self._last_snapshot_meta = {}

    def set_or_change_password(self, current_password: str, new_password: str) -> dict[str, Any]:
        dek = self._require_unlocked()
        if len(new_password) < 4:
            raise ValueError("新密码至少需要 4 位字符")
        manifest = self._manifest or self._read_manifest()
        if manifest is None:
            raise FileNotFoundError("保险库不存在")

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
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_manifest = self.backups_dir / f"vault_{ts}.json.bak"
        if self.manifest_path.is_file():
            shutil.copy2(self.manifest_path, backup_manifest)
            self._prune_manifest_backups(keep=5)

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
        blob = encrypt_json({"version": 1, "notes": self._index}, dek, kind=KIND_INDEX, file_id="index")
        atomic_write_bytes(self.index_path, blob)

    def get_config(self) -> dict[str, Any]:
        """Return full internal config (including secret OCR key; backend use only)."""
        self._require_unlocked()
        return copy.deepcopy(self._config)

    def get_public_config(self) -> dict[str, Any]:
        """Return config sanitized for JS bridge (never exposes raw OCR secret key)."""
        self._require_unlocked()
        cfg = copy.deepcopy(self._config)
        cfg["ocr"] = self.get_ocr_public_config()
        return cfg

    def get_ocr_credentials(self) -> dict[str, Any]:
        self._require_unlocked()
        ocr_cfg = self._config.get("ocr") or {}
        return {
            "endpoint": str(ocr_cfg.get("endpoint") or "").strip(),
            "apiKey": str(ocr_cfg.get("apiKey") or "").strip(),
            "autoIndex": bool(ocr_cfg.get("autoIndex", True)),
        }

    def get_ocr_public_config(self) -> dict[str, Any]:
        creds = self.get_ocr_credentials()
        has_key = bool(creds["apiKey"])
        return {
            "endpoint": creds["endpoint"],
            "hasKey": has_key,
            "maskedKey": mask_secret_key(creds["apiKey"]),
            "autoIndex": creds["autoIndex"],
            "configured": bool(creds["endpoint"]),
        }

    def save_ocr_config(
        self,
        endpoint: str = "",
        api_key: str | None = "",
        auto_index: bool = True,
    ) -> dict[str, Any]:
        self._require_unlocked()
        current = self.get_ocr_credentials()
        clean_ep = str(endpoint or "").strip().rstrip("/")
        if api_key == "__CLEAR__":
            new_key = ""
        elif api_key is None or str(api_key).strip() == "":
            new_key = current["apiKey"]
        else:
            new_key = str(api_key).strip()

        self._config["ocr"] = {
            "endpoint": clean_ep,
            "apiKey": new_key,
            "autoIndex": bool(auto_index),
        }
        self._persist_config()
        return self.get_ocr_public_config()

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
            self.save_ocr_config(
                endpoint=ocr_in.get("endpoint", self.get_ocr_credentials()["endpoint"]),
                api_key=ocr_in.get("apiKey", ""),
                auto_index=ocr_in.get("autoIndex", self.get_ocr_credentials()["autoIndex"]),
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
        items.sort(key=lambda x: 0 if x["pinned"] else 1)
        return items

    def get_note(self, note_id: str) -> dict[str, Any]:
        dek = self._require_unlocked()
        path = self._note_path(note_id)
        if not path.is_file():
            raise FileNotFoundError("找不到该笔记")
        return decrypt_json(path.read_bytes(), dek, expected_kind=KIND_NOTE, file_id=note_id)

    def _create_note_internal(self, payload: dict[str, Any], *, persist_index: bool = True) -> dict[str, Any]:
        dek = self._require_unlocked()
        ntype = payload.get("type", "text")
        if ntype not in VALID_NOTE_TYPES:
            raise ValueError(f"不支持的笔记类型: {ntype}")

        now = utc_now_iso()
        note_id = str(uuid.uuid4())
        default_titles = {
            "text": "未命名图文笔记",
            "sketch": "未命名涂鸦画板",
            "mindmap": "未命名思维导图",
            "topology": "未命名网络拓扑",
        }
        note = {
            "schemaVersion": 1,
            "id": note_id,
            "type": ntype,
            "title": (payload.get("title") or "").strip() or default_titles[ntype],
            "notebookId": payload.get("notebookId"),
            "tags": [str(t).strip() for t in (payload.get("tags") or []) if str(t).strip()],
            "pinned": bool(payload.get("pinned", False)),
            "favorite": bool(payload.get("favorite", False)),
            "trashed": False,
            "createdAt": now,
            "updatedAt": now,
            "content": copy.deepcopy(payload.get("content"))
            if payload.get("content") is not None
            else default_content_for_type(ntype),
        }

        blob = encrypt_json(note, dek, kind=KIND_NOTE, file_id=note_id)
        atomic_write_bytes(self._note_path(note_id), blob)
        self._index[note_id] = make_index_entry(note)
        if persist_index:
            self._persist_index()
        return note

    def create_note(self, payload: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        note = self._create_note_internal(payload, persist_index=True)
        return note, public_summary(self._index[note["id"]])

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

    def create_note_snapshot(self, note_id: str, label: str = "") -> dict[str, Any]:
        note = self.get_note(note_id)
        return self._write_history_snapshot(note, label=label or "手动版本", auto=False)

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

    def save_note(self, note: dict[str, Any], *, skip_auto_history: bool = False) -> tuple[str, dict[str, Any]]:
        dek = self._require_unlocked()
        if not isinstance(note, dict) or not note.get("id"):
            raise ValueError("笔记数据缺少有效 id")
        note_id = str(note["id"])
        ntype = note.get("type", "text")
        if ntype not in VALID_NOTE_TYPES:
            raise ValueError(f"不支持的笔记类型: {ntype}")

        existing_meta = self._index.get(note_id, {})
        now = utc_now_iso()
        clean_note = {
            "schemaVersion": 1,
            "id": note_id,
            "type": ntype,
            "title": (note.get("title") or "").strip() or "未命名笔记",
            "notebookId": note.get("notebookId", existing_meta.get("notebookId")),
            "tags": [str(t).strip() for t in (note.get("tags") or []) if str(t).strip()],
            "pinned": bool(note.get("pinned", existing_meta.get("pinned", False))),
            "favorite": bool(note.get("favorite", existing_meta.get("favorite", False))),
            "trashed": bool(note.get("trashed", existing_meta.get("trashed", False))),
            "createdAt": note.get("createdAt") or existing_meta.get("createdAt") or now,
            "updatedAt": now,
            "content": note.get("content") if note.get("content") is not None else default_content_for_type(ntype),
        }

        blob = encrypt_json(clean_note, dek, kind=KIND_NOTE, file_id=note_id)
        atomic_write_bytes(self._note_path(note_id), blob)
        prev_ocr = str(existing_meta.get("ocrText", ""))
        self._index[note_id] = make_index_entry(clean_note, prev_ocr_text=prev_ocr)
        self._persist_index()

        if not skip_auto_history and not clean_note["trashed"]:
            self._maybe_auto_snapshot(clean_note)

        return now, public_summary(self._index[note_id])

    def get_note_ocr_text(self, note_id: str) -> str:
        self._require_unlocked()
        entry = self._index.get(note_id)
        return str(entry.get("ocrText", "")) if entry else ""

    def update_note_ocr_text(self, note_id: str, ocr_text: str, append: bool = True) -> dict[str, Any]:
        """Persist OCR-extracted text inside encrypted index.enc for instant Ctrl+K search."""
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

    def search_notes(self, query: str) -> list[dict[str, Any]]:
        self._require_unlocked()
        q = (query or "").strip().lower()
        if not q:
            return [
                dict(public_summary(e), snippet=e.get("excerpt", ""), matchSource="content")
                for e in self._sorted_active_entries()[:20]
            ]

        terms = [t for t in q.split() if t]
        results: list[tuple[int, dict[str, Any]]] = []
        for entry in self._index.values():
            if entry.get("trashed"):
                continue
            title = str(entry.get("title", ""))
            tags = " ".join(entry.get("tags") or [])
            body = str(entry.get("searchText", ""))
            ocr = str(entry.get("ocrText", ""))
            title_l = title.lower()
            tags_l = tags.lower()
            body_l = body.lower()
            ocr_l = ocr.lower()

            haystack = f"{title_l}\n{tags_l}\n{body_l}\n{ocr_l}"
            if not all(term in haystack for term in terms):
                continue

            score = 0
            in_title = any(term in title_l for term in terms)
            in_tags = any(term in tags_l for term in terms)
            in_body = any(term in body_l for term in terms)
            in_ocr = any(term in ocr_l for term in terms)

            for term in terms:
                if term in title_l:
                    score += 10
                if term in tags_l:
                    score += 5
                if term in body_l:
                    score += 2
                if term in ocr_l:
                    score += 2

            first_term = terms[0]
            snippet = entry.get("excerpt", "")
            if in_ocr and not (in_title or in_tags or in_body):
                match_source = "ocr"
                pos = ocr_l.find(first_term)
                if pos >= 0:
                    start = max(0, pos - 20)
                    end = min(len(ocr), pos + len(first_term) + 60)
                    prefix = "…" if start > 0 else ""
                    suffix = "…" if end < len(ocr) else ""
                    snippet = f"{prefix}{ocr[start:end]}{suffix}"
            elif in_title:
                match_source = "title"
            elif in_tags:
                match_source = "tag"
            else:
                match_source = "content"
                pos = body_l.find(first_term)
                if pos >= 0:
                    start = max(0, pos - 24)
                    end = min(len(body), pos + len(first_term) + 64)
                    prefix = "…" if start > 0 else ""
                    suffix = "…" if end < len(body) else ""
                    snippet = f"{prefix}{body[start:end]}{suffix}"

            item = public_summary(entry)
            item["snippet"] = snippet
            item["matchSource"] = match_source
            results.append((score, item))

        results.sort(key=lambda pair: (pair[0], pair[1].get("updatedAt") or ""), reverse=True)
        return [item for _, item in results[:50]]

    def _sorted_active_entries(self) -> list[dict[str, Any]]:
        active = [e for e in self._index.values() if not e.get("trashed")]
        active.sort(key=lambda e: e.get("updatedAt") or "", reverse=True)
        active.sort(key=lambda e: 0 if e.get("pinned") else 1)
        return active

    # ---- Encrypted Sync State (synctool) ----

    def save_sync_state(self, blob: bytes) -> None:
        dek = self._require_unlocked()
        encrypted = encrypt_envelope(blob, dek, kind=KIND_SYNC_STATE, file_id="sync_state", compress=True)
        atomic_write_bytes(self.sync_state_path, encrypted)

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

    # ---- Encrypted Assets & Orphan GC ----

    def save_asset(self, data_url: str, mime: str = "image/png") -> tuple[str, str]:
        dek = self._require_unlocked()
        detected_mime = mime or "image/png"
        b64_part = data_url
        if data_url.startswith("data:"):
            header, _, b64_part = data_url.partition(",")
            if ";base64" in header:
                detected_mime = header[5:].split(";")[0] or detected_mime
        raw_bytes = base64.b64decode(b64_part)
        asset_id = hashlib.sha256(raw_bytes).hexdigest()
        asset_path = self.assets_dir / f"{asset_id}.rna"
        if not asset_path.is_file():
            meta_prefix = json.dumps({"mime": detected_mime}, separators=(",", ":")).encode("utf-8")
            payload = len(meta_prefix).to_bytes(4, "big") + meta_prefix + raw_bytes
            blob = encrypt_envelope(payload, dek, kind=KIND_ASSET, file_id=asset_id, compress=False)
            atomic_write_bytes(asset_path, blob)
        return asset_id, detected_mime

    def get_asset_bytes(self, asset_id: str) -> tuple[bytes, str]:
        dek = self._require_unlocked()
        if not re.match(r"^[a-f0-9]{64}$", asset_id):
            raise ValueError("无效的资源 ID")
        asset_path = self.assets_dir / f"{asset_id}.rna"
        if not asset_path.is_file():
            raise FileNotFoundError("找不到加密资源")
        payload = decrypt_envelope(asset_path.read_bytes(), dek, expected_kind=KIND_ASSET, file_id=asset_id)
        if len(payload) < 4:
            raise VaultCorruptionError("加密资源头损坏")
        meta_len = int.from_bytes(payload[:4], "big")
        meta = json.loads(payload[4 : 4 + meta_len].decode("utf-8"))
        raw_bytes = payload[4 + meta_len :]
        mime = meta.get("mime", "image/png")
        return raw_bytes, mime

    def get_asset(self, asset_id: str) -> tuple[str, str]:
        raw_bytes, mime = self.get_asset_bytes(asset_id)
        data_url = f"data:{mime};base64,{base64.b64encode(raw_bytes).decode('ascii')}"
        return data_url, mime

    def prune_orphan_assets(self) -> int:
        """Safely delete `.rna` assets unreferenced by ANY note (incl. trashed) or history snapshot."""
        dek = self._require_unlocked()
        if not self.assets_dir.is_dir():
            return 0

        asset_files = {
            p.stem: p
            for p in self.assets_dir.glob("*.rna")
            if re.match(r"^[a-f0-9]{64}$", p.stem)
        }
        if not asset_files:
            return 0

        known_ids = set(asset_files.keys())
        referenced: set[str] = set()

        # Scan every note on disk (active + trashed)
        if self.notes_dir.is_dir():
            for p in self.notes_dir.glob("*.rn"):
                try:
                    note = decrypt_json(p.read_bytes(), dek, expected_kind=KIND_NOTE, file_id=p.stem)
                except VaultCorruptionError:
                    # Abort GC rather than risk deleting an asset referenced by an unreadable file
                    return 0
                _collect_asset_hashes(note, known_ids, referenced)

        # Scan every history snapshot on disk
        if self.history_dir.is_dir():
            for note_dir in self.history_dir.iterdir():
                if not note_dir.is_dir() or not SAFE_ID_RE.match(note_dir.name):
                    continue
                for p in note_dir.glob("*.rnh"):
                    try:
                        rec = decrypt_json(
                            p.read_bytes(),
                            dek,
                            expected_kind=KIND_HISTORY,
                            file_id=f"hist:{note_dir.name}:{p.stem}",
                        )
                    except VaultCorruptionError:
                        return 0
                    _collect_asset_hashes(rec, known_ids, referenced)

        removed = 0
        for aid, path in asset_files.items():
            if aid not in referenced:
                try:
                    path.unlink(missing_ok=True)
                    removed += 1
                except OSError:
                    pass
        return removed

    def export_backup(self, dest_path: str | Path) -> int:
        """Package already-encrypted vault files into a .rnbak ZIP (zero plaintext)."""
        if not self.exists:
            raise FileNotFoundError("尚未初始化保险库")
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        count = 0
        tmp = dest.with_suffix(dest.suffix + ".tmp")
        try:
            with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_STORED) as zf:
                for rel in ("vault.json", "config.enc", "index.enc", "sync_state.enc"):
                    p = self.data_dir / rel
                    if p.is_file():
                        zf.write(p, arcname=rel)
                        count += 1
                for folder in ("notes", "assets"):
                    d = self.data_dir / folder
                    if d.is_dir():
                        for f in sorted(d.iterdir()):
                            if f.is_file() and f.suffix in (".rn", ".rna"):
                                zf.write(f, arcname=f"{folder}/{f.name}")
                                count += 1
                if self.history_dir.is_dir():
                    for note_dir in sorted(self.history_dir.iterdir()):
                        if note_dir.is_dir() and SAFE_ID_RE.match(note_dir.name):
                            for f in sorted(note_dir.glob("*.rnh")):
                                zf.write(f, arcname=f"history/{note_dir.name}/{f.name}")
                                count += 1
            os.replace(tmp, dest)
        except Exception:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
            raise
        return count

    def restore_backup(self, src_path: str | Path) -> dict[str, Any]:
        """Validate and restore an encrypted .rnbak archive safely."""
        src = Path(src_path)
        if not src.is_file():
            raise FileNotFoundError("找不到备份文件")

        with zipfile.ZipFile(src, "r") as zf:
            names = zf.namelist()
            if "vault.json" not in names:
                raise VaultCorruptionError("无效的润记备份包（缺少 vault.json）")
            for name in names:
                norm = Path(name)
                if norm.is_absolute() or ".." in norm.parts:
                    raise VaultCorruptionError("备份包包含非法路径")
            manifest = json.loads(zf.read("vault.json").decode("utf-8"))
            if "vaultId" not in manifest or "wrappedDek" not in manifest:
                raise VaultCorruptionError("备份包 vault.json 结构无效")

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

            for name in names:
                parts = Path(name).parts
                allowed = (
                    name in ("vault.json", "config.enc", "index.enc", "sync_state.enc")
                    or (len(parts) == 2 and parts[0] == "notes" and parts[1].endswith(".rn"))
                    or (len(parts) == 2 and parts[0] == "assets" and parts[1].endswith(".rna"))
                    or (
                        len(parts) == 3
                        and parts[0] == "history"
                        and SAFE_ID_RE.match(parts[1])
                        and parts[2].endswith(".rnh")
                    )
                )
                if allowed:
                    target = self.data_dir / name
                    atomic_write_bytes(target, zf.read(name))

        self.force_clear_memory()
        status = self.status()
        if status.get("authMode") == "local":
            self.unlock("")
            return {"status": self.status(), "needsUnlock": False}
        return {"status": status, "needsUnlock": True}
