"""Portable encrypted vault storage engine for 润记 (RunNote).

Directory layout strictly beside the executable / project root:
    RunNoteConfig/
    ├── vault.json                  # Manifest: version, vaultId, authMode, KDF params/salt, wrapped DEK
    ├── config.enc                  # AES-256-GCM: theme, idleLockMin, notebooks, tray/window/OCR prefs
    ├── index.enc                   # AES-256-GCM: note metadata + sortOrder + syncBadge + searchText + ocrText
    ├── sync_state.enc              # AES-256-GCM: encrypted synctool keystore/config archive
    ├── notes/<uuid>.rn             # Per-note AES-256-GCM encrypted envelope (with sortOrder & syncMeta)
    ├── history/<uuid>/<rev>.rnh    # Per-note encrypted version history snapshots (capped at 30)
    ├── assets/<sha256>.rna         # Content-addressed encrypted images & diagram snapshots
    └── backups/                    # Pre-password-change & pre-restore safety copies
"""

from __future__ import annotations

import base64
import binascii
import copy
import functools
import hashlib
import html
import json
import os
import re
import secrets
import shutil
import sys
import threading
import time
import urllib.parse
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

DEFAULT_OCR_PORT = 18620
HISTORY_MIN_INTERVAL_SEC = 120.0
HISTORY_MAX_PER_NOTE = 30
SORT_STEP = 1000.0
SORT_REBALANCE_EPS = 1e-4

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


def _parse_host_port_fallback(host_or_url: str, port: int | str | None = DEFAULT_OCR_PORT) -> tuple[str, int]:
    """Normalize host + port (also accepts 'ip:port' or 'http://ip:port/v1/ocr')."""
    raw = str(host_or_url or "").strip()
    parsed_port = DEFAULT_OCR_PORT
    if port not in (None, "", 0, "0"):
        try:
            parsed_port = int(port)
        except (TypeError, ValueError) as exc:
            raise ValueError("端口无效") from exc
        if not (1 <= parsed_port <= 65535):
            raise ValueError("端口无效")

    if not raw:
        return "", parsed_port

    candidate = raw if "://" in raw else f"http://{raw}"
    split = urllib.parse.urlsplit(candidate)
    hostname = (split.hostname or "").strip()
    if not hostname:
        raise ValueError("服务地址无效")
    try:
        url_port = split.port
    except ValueError as exc:
        raise ValueError("端口无效") from exc
    if url_port is not None:
        parsed_port = url_port
    elif split.scheme.lower() == "https" and port in (None, "", 0, "0"):
        parsed_port = 443
    return hostname, parsed_port


def normalize_ocr_host_port(host_or_url: str, port: int | str | None = DEFAULT_OCR_PORT) -> tuple[str, int]:
    """Delegate to runnote.ocr_client.parse_ocr_endpoint when available, else fallback."""
    raw = str(host_or_url or "").strip()
    if not raw:
        _, clean_port = _parse_host_port_fallback("", port)
        return "", clean_port
    try:
        from . import ocr_client

        if hasattr(ocr_client, "parse_ocr_endpoint"):
            parsed = ocr_client.parse_ocr_endpoint(raw, port if port not in (None, "", 0, "0") else DEFAULT_OCR_PORT)
            return str(parsed.host), int(parsed.port)
    except ValueError:
        raise
    except Exception:
        pass
    return _parse_host_port_fallback(raw, port)


def _strip_html(markup: str) -> str:
    text = TAG_RE.sub(" ", markup or "")
    text = html.unescape(text)
    return WS_RE.sub(" ", text).strip()


def compute_note_content_hash(note: dict[str, Any]) -> str:
    """Compute canonical SHA-256 content hash for causal 3-way sync & history deduplication."""
    payload = json.dumps(
        {
            "type": note.get("type", "text"),
            "title": (note.get("title") or "").strip(),
            "tags": sorted(str(t).strip() for t in (note.get("tags") or []) if str(t).strip()),
            "content": note.get("content"),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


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
        clean_peers[str(pid)] = {
            "label": str(pinfo.get("label") or "已配对设备"),
            "platform": str(pinfo.get("platform") or ""),
            "lastSyncedRev": int(pinfo.get("lastSyncedRev") or 0),
            "lastSyncedHash": str(pinfo.get("lastSyncedHash") or ""),
            "peerLastHash": str(pinfo.get("peerLastHash") or ""),
            "lastSyncedAt": str(pinfo.get("lastSyncedAt") or ""),
            "autoPush": bool(pinfo.get("autoPush", False)),
        }
    ocr_aids = [
        str(a).strip().lower()
        for a in (raw_meta.get("ocrAssetIds") or [])
        if re.match(r"^[a-f0-9]{64}$", str(a).strip().lower())
    ]
    # Deduplicate preserving order
    dedup_aids = list(dict.fromkeys(ocr_aids))
    return {
        "rev": max(1, int(raw_meta.get("rev") or 1)),
        "contentHash": str(raw_meta.get("contentHash") or chash),
        "baseHash": str(raw_meta.get("baseHash") or ""),
        "lastModifiedBy": str(raw_meta.get("lastModifiedBy") or ""),
        "ocrAssetIds": dedup_aids,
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
        peer_list.append(
            {
                "deviceId": pid,
                "label": str(info.get("label") or "已配对设备"),
                "platform": str(info.get("platform") or ""),
                "lastSyncedRev": int(info.get("lastSyncedRev") or 0),
                "lastSyncedHash": p_hash,
                "lastSyncedAt": str(info.get("lastSyncedAt") or ""),
                "autoPush": ap,
            }
        )
    peer_list.sort(key=lambda x: x.get("lastSyncedAt") or "", reverse=True)
    badge = "synced" if all_synced else "dirty"
    return badge, peer_list, any_autopush


def markdown_to_html(md_text: str) -> str:
    """Convert clean Markdown to sanitized RunNote text-editor HTML."""
    lines = (md_text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out: list[str] = []
    in_code = False
    code_lines: list[str] = []
    list_mode: str | None = None  # "ul" | "ol" | "checklist"

    def _close_list():
        nonlocal list_mode
        if list_mode == "ol":
            out.append("</ol>")
        elif list_mode in ("ul", "checklist"):
            out.append("</ul>")
        list_mode = None

    def _inline(text: str) -> str:
        esc = html.escape(text)
        esc = re.sub(r"`([^`]+)`", r"<code>\1</code>", esc)
        esc = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", esc)
        esc = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", esc)
        esc = re.sub(r"==([^=]+)==", r"<mark>\1</mark>", esc)
        return esc

    for raw_line in lines:
        stripped = raw_line.strip()
        if stripped.startswith("```"):
            _close_list()
            if in_code:
                out.append("<pre><code>" + html.escape("\n".join(code_lines)) + "</code></pre>")
                code_lines = []
                in_code = False
            else:
                in_code = True
            continue
        if in_code:
            code_lines.append(raw_line)
            continue
        if not stripped:
            _close_list()
            continue

        m_h = re.match(r"^(#{1,3})\s+(.*)$", stripped)
        if m_h:
            _close_list()
            lvl = len(m_h.group(1))
            out.append(f"<h{lvl}>{_inline(m_h.group(2).strip())}</h{lvl}>")
            continue

        m_chk = re.match(r"^[-*]\s+\[([ xX])\]\s*(.*)$", stripped)
        if m_chk:
            if list_mode != "checklist":
                _close_list()
                out.append('<ul class="checklist">')
                list_mode = "checklist"
            checked = "true" if m_chk.group(1).lower() == "x" else "false"
            out.append(f'<li data-checked="{checked}">{_inline(m_chk.group(2).strip())}</li>')
            continue

        m_ul = re.match(r"^[-*+]\s+(.*)$", stripped)
        if m_ul:
            if list_mode != "ul":
                _close_list()
                out.append("<ul>")
                list_mode = "ul"
            out.append(f"<li>{_inline(m_ul.group(1).strip())}</li>")
            continue

        m_ol = re.match(r"^\d+\.\s+(.*)$", stripped)
        if m_ol:
            if list_mode != "ol":
                _close_list()
                out.append("<ol>")
                list_mode = "ol"
            out.append(f"<li>{_inline(m_ol.group(1).strip())}</li>")
            continue

        m_img = re.match(r"^!\[([^\]]*)\]\(asset://([a-fA-F0-9]{64})\)$", stripped)
        if m_img:
            _close_list()
            alt_esc = html.escape(m_img.group(1), quote=True)
            aid = m_img.group(2).lower()
            out.append(
                f'<figure class="rn-image-block" contenteditable="false" data-asset-id="{aid}" data-width="100">'
                f'<img data-asset-id="{aid}" alt="{alt_esc}" /></figure>'
            )
            continue

        if stripped.startswith(">"):
            _close_list()
            out.append(f"<blockquote>{_inline(stripped.lstrip('>').strip())}</blockquote>")
            continue

        _close_list()
        out.append(f"<p>{_inline(stripped)}</p>")

    if in_code:
        out.append("<pre><code>" + html.escape("\n".join(code_lines)) + "</code></pre>")
    _close_list()
    return "".join(out) or "<p></p>"


def html_to_markdown(html_text: str) -> str:
    """Convert RunNote text-editor HTML into clean canonical Markdown for cross-platform sync."""
    if not html_text:
        return ""
    s = html_text.replace("\r\n", "\n")

    # Preserve fenced code blocks
    def _code_block(m: re.Match) -> str:
        inner = html.unescape(TAG_RE.sub("", m.group(1)))
        return f"\n```\n{inner}\n```\n"

    s = re.sub(r"<pre[^>]*><code[^>]*>(.*?)</code></pre>", _code_block, s, flags=re.IGNORECASE | re.DOTALL)
    # Headings
    for lvl in (1, 2, 3):
        prefix = "#" * lvl
        s = re.sub(
            rf"<h{lvl}[^>]*>(.*?)</h{lvl}>",
            lambda m, p=prefix: f"\n{p} {_strip_html(m.group(1))}\n",
            s,
            flags=re.IGNORECASE | re.DOTALL,
        )
    # Blockquotes
    s = re.sub(
        r"<blockquote[^>]*>(.*?)</blockquote>",
        lambda m: "\n> " + _strip_html(m.group(1)) + "\n",
        s,
        flags=re.IGNORECASE | re.DOTALL,
    )
    # Checklists & list items
    s = re.sub(
        r'<li[^>]*data-checked=["\']true["\'][^>]*>(.*?)</li>',
        lambda m: f"\n- [x] {_inline_html_to_md(m.group(1))}",
        s,
        flags=re.IGNORECASE | re.DOTALL,
    )
    s = re.sub(
        r'<li[^>]*data-checked=["\']false["\'][^>]*>(.*?)</li>',
        lambda m: f"\n- [ ] {_inline_html_to_md(m.group(1))}",
        s,
        flags=re.IGNORECASE | re.DOTALL,
    )
    s = re.sub(
        r"<li[^>]*>(.*?)</li>",
        lambda m: f"\n- {_inline_html_to_md(m.group(1))}",
        s,
        flags=re.IGNORECASE | re.DOTALL,
    )
    # Inline images carrying data-asset-id -> portable markdown placeholder
    s = re.sub(
        r'<figure[^>]*data-asset-id=["\']([a-f0-9]{64})["\'][^>]*>.*?</figure>',
        r"\n![image](asset://\1)\n",
        s,
        flags=re.IGNORECASE | re.DOTALL,
    )
    s = re.sub(
        r'<img[^>]*data-asset-id=["\']([a-f0-9]{64})["\'][^>]*/?>',
        r"\n![image](asset://\1)\n",
        s,
        flags=re.IGNORECASE,
    )
    # Paragraphs & breaks
    s = re.sub(
        r"<p[^>]*>(.*?)</p>",
        lambda m: "\n" + _inline_html_to_md(m.group(1)) + "\n",
        s,
        flags=re.IGNORECASE | re.DOTALL,
    )
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.IGNORECASE)
    s = TAG_RE.sub("", s)
    s = html.unescape(s)
    lines = [ln.rstrip() for ln in s.splitlines()]
    # Collapse >2 consecutive blank lines
    cleaned: list[str] = []
    blanks = 0
    for ln in lines:
        if not ln.strip():
            blanks += 1
            if blanks <= 1 and cleaned:
                cleaned.append("")
        else:
            blanks = 0
            cleaned.append(ln)
    return "\n".join(cleaned).strip()


def _inline_html_to_md(fragment: str) -> str:
    s = fragment
    s = re.sub(r"<(?:strong|b)[^>]*>(.*?)</(?:strong|b)>", r"**\1**", s, flags=re.IGNORECASE | re.DOTALL)
    s = re.sub(r"<(?:em|i)[^>]*>(.*?)</(?:em|i)>", r"*\1*", s, flags=re.IGNORECASE | re.DOTALL)
    s = re.sub(r"<code[^>]*>(.*?)</code>", r"`\1`", s, flags=re.IGNORECASE | re.DOTALL)
    s = re.sub(r"<mark[^>]*>(.*?)</mark>", r"==\1==", s, flags=re.IGNORECASE | re.DOTALL)
    return html.unescape(TAG_RE.sub("", s)).strip()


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
        plain = _strip_html(content.get("html", "")) or str(content.get("markdown") or "").strip()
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


def make_index_entry(
    note: dict[str, Any],
    *,
    prev_ocr_text: str = "",
    fallback_sort_order: float | None = None,
) -> dict[str, Any]:
    search_text, excerpt = extract_search_and_excerpt(note)
    sync_meta = _normalize_sync_meta(note.get("syncMeta"), note)
    badge, peers_list, auto_push = summarize_sync_meta(sync_meta)
    sort_val = note.get("sortOrder")
    if sort_val is None:
        sort_val = fallback_sort_order if fallback_sort_order is not None else 0.0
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
        "sortOrder": float(sort_val),
        "rev": int(sync_meta["rev"]),
        "syncBadge": badge,
        "syncedPeers": peers_list,
        "autoPush": auto_push,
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
        "sortOrder": float(entry.get("sortOrder", 0.0)),
        "rev": int(entry.get("rev", 1)),
        "syncBadge": str(entry.get("syncBadge") or "none"),
        "syncedPeers": list(entry.get("syncedPeers") or []),
        "autoPush": bool(entry.get("autoPush", False)),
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
            "host": "",
            "port": DEFAULT_OCR_PORT,
            "autoIndex": True,
        },
    }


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
    """Manages the portable encrypted RunNoteConfig folder."""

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
            raise VaultCorruptionError("保险库清单文件已损坏") from exc
        if not isinstance(data, dict):
            raise VaultCorruptionError("保险库清单文件格式无效")
        return data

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

    def _migrate_ocr_config_dict(self, loaded_ocr: Any) -> tuple[dict[str, Any], bool]:
        """Migrate legacy {endpoint, apiKey, autoIndex} -> {host, port, autoIndex}."""
        defaults = default_config()["ocr"]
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

        return {"host": host, "port": int(port), "autoIndex": auto_index}, changed

    def _ensure_index_sort_orders(self) -> bool:
        """Ensure every index entry has numeric sortOrder & v1.2 sync summary fields."""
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
            raise FileNotFoundError("尚未初始化保险库")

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
            raise VaultCorruptionError("保险库清单结构无效") from exc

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
        if auth_mode == "password":
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            backup_manifest = self.backups_dir / f"vault_{ts}.json.bak"
            if self.manifest_path.is_file():
                shutil.copy2(self.manifest_path, backup_manifest)
                self._prune_manifest_backups(keep=5)
        else:
            # Upgrading from local (passwordless) -> password: never back up plaintext localKey,
            # and scrub any historical manifest backups that still contain a plaintext localKey.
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
        return copy.deepcopy(self._config)

    @_synchronized
    def get_public_config(self) -> dict[str, Any]:
        self._require_unlocked()
        cfg = copy.deepcopy(self._config)
        cfg["ocr"] = self.get_ocr_public_config()
        return cfg

    @_synchronized
    def get_ocr_public_config(self) -> dict[str, Any]:
        self._require_unlocked()
        ocr_cfg = self._config.get("ocr") or {}
        host = str(ocr_cfg.get("host") or "").strip()
        port = int(ocr_cfg.get("port") or DEFAULT_OCR_PORT)
        return {
            "host": host,
            "port": port,
            "autoIndex": bool(ocr_cfg.get("autoIndex", True)),
            "configured": bool(host),
        }

    @_synchronized
    def save_ocr_config(
        self,
        host: str = "",
        port: int | str | None = DEFAULT_OCR_PORT,
        auto_index: bool = True,
    ) -> dict[str, Any]:
        self._require_unlocked()
        clean_host, clean_port = normalize_ocr_host_port(host, port)
        self._config["ocr"] = {
            "host": clean_host,
            "port": int(clean_port),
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

        # Stable sort: updatedAt desc -> sortOrder asc -> pinned first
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
        """Import a Markdown document into an encrypted RunNote text note at top sortOrder."""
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

        # Resolve neighbor entries only within the same pinned group (never cross pinned boundary)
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
            else:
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

        # Preserve & advance causal syncMeta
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

    # ---- Causal Sync Helpers (v1.2 Cross-Platform) ----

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

        # Ensure text notes coming from Android Markdown-only clients render cleanly on Windows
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

        # Case 1: New note from peer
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

        # Existing note -> 3-way causal check
        local_note = self.get_note(note_id)
        local_sync = _normalize_sync_meta(local_note.get("syncMeta"), local_note)
        local_hash = compute_note_content_hash(local_note)
        prev_peer = local_sync["peers"].get(peer_key) or {}
        last_synced_hash = str(prev_peer.get("lastSyncedHash") or local_sync.get("baseHash") or "")
        peer_last_hash = str(prev_peer.get("peerLastHash") or "")

        # Case 2: Identical content -> idempotent refresh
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

        # Determine if clean fast-forward vs true concurrent conflict
        local_clean_since_sync = bool(last_synced_hash and local_hash == last_synced_hash)
        known_clean_bases = {h for h in (local_hash, last_synced_hash, peer_last_hash) if h}
        incoming_extends_local = bool(
            inc_base and (inc_base == local_hash or (local_clean_since_sync and inc_base in known_clean_bases))
        )
        is_fast_forward = incoming_extends_local or local_clean_since_sync or (not inc_base and not last_synced_hash)

        if is_fast_forward:
            # Case 3: Clean fast-forward -> snapshot local to history first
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

        # Case 4: True concurrent conflict -> never lose data!
        # Snapshot local to history, keep newer on main note, save older as sibling conflict copy.
        if snapshot_cb is not None:
            snapshot_cb(note_id, label="冲突前")
        else:
            self._write_history_snapshot(local_note, label="冲突前", auto=True)
        local_ts = str(local_note.get("updatedAt") or "")
        inc_ts = str(inc.get("updatedAt") or "")
        incoming_wins_main = inc_ts >= local_ts

        if incoming_wins_main:
            # Save local version as sibling conflict copy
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

            # Apply incoming as main note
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

        # Local is newer -> keep local as main note, save incoming as sibling conflict copy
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
            synced_hash=inc_hash,  # leaves main note "dirty" since local_hash != inc_hash so user can push local back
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
        active.sort(key=self._sort_key)
        return active

    # ---- Encrypted Sync State (synctool) ----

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

    # ---- Encrypted Assets & Orphan GC ----

    @_synchronized
    def save_asset(self, data_url: str, mime: str = "image/png") -> tuple[str, str]:
        dek = self._require_unlocked()
        detected_mime = mime or "image/png"
        b64_part = (data_url or "").strip()
        if not b64_part:
            raise ValueError("图片数据为空")
        if b64_part.startswith("data:"):
            header, sep, b64_part = b64_part.partition(",")
            if not sep:
                raise ValueError("图片数据格式无效")
            if ";base64" in header:
                detected_mime = header[5:].split(";")[0] or detected_mime
        try:
            raw_bytes = base64.b64decode(b64_part, validate=False)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("图片数据格式无效") from exc
        if not raw_bytes:
            raise ValueError("图片数据为空")
        asset_id = hashlib.sha256(raw_bytes).hexdigest()
        asset_path = self.assets_dir / f"{asset_id}.rna"
        if not asset_path.is_file():
            meta_prefix = json.dumps({"mime": detected_mime}, separators=(",", ":")).encode("utf-8")
            payload = len(meta_prefix).to_bytes(4, "big") + meta_prefix + raw_bytes
            blob = encrypt_envelope(payload, dek, kind=KIND_ASSET, file_id=asset_id, compress=False)
            atomic_write_bytes(asset_path, blob)
        return asset_id, detected_mime

    @_synchronized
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
        if meta_len <= 0 or 4 + meta_len > len(payload):
            raise VaultCorruptionError("加密资源头损坏")
        try:
            meta = json.loads(payload[4 : 4 + meta_len].decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise VaultCorruptionError("加密资源头损坏") from exc
        if not isinstance(meta, dict):
            raise VaultCorruptionError("加密资源头损坏")
        raw_bytes = payload[4 + meta_len :]
        mime = str(meta.get("mime") or "image/png")
        return raw_bytes, mime

    def get_asset(self, asset_id: str) -> tuple[str, str]:
        raw_bytes, mime = self.get_asset_bytes(asset_id)
        data_url = f"data:{mime};base64,{base64.b64encode(raw_bytes).decode('ascii')}"
        return data_url, mime

    @_synchronized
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

        if self.notes_dir.is_dir():
            for p in self.notes_dir.glob("*.rn"):
                try:
                    note = decrypt_json(p.read_bytes(), dek, expected_kind=KIND_NOTE, file_id=p.stem)
                except VaultCorruptionError:
                    return 0
                _collect_asset_hashes(note, known_ids, referenced)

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

    @_synchronized
    def export_backup(self, dest_path: str | Path) -> int:
        """Package already-encrypted vault files into a .rnbak ZIP (zero plaintext)."""
        if not self.exists:
            raise FileNotFoundError("尚未初始化保险库")
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        count = 0
        tmp = dest.with_name(f".{dest.name}.{secrets.token_hex(6)}.tmp")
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

    @_synchronized
    def restore_backup(self, src_path: str | Path) -> dict[str, Any]:
        """Validate and restore an encrypted .rnbak archive safely (pre-validated before wiping)."""
        src = Path(src_path)
        if not src.is_file():
            raise FileNotFoundError("找不到备份文件")

        staged_files: list[tuple[Path, bytes]] = []
        data_root = self.data_dir.resolve()
        try:
            with zipfile.ZipFile(src, "r") as zf:
                bad_member = zf.testzip()
                if bad_member is not None:
                    raise VaultCorruptionError("备份文件已损坏（校验和异常）")
                names = zf.namelist()
                if "vault.json" not in names:
                    raise VaultCorruptionError("无效的润记备份包（缺少 vault.json）")
                for name in names:
                    if "\\" in name or ":" in name:
                        raise VaultCorruptionError("备份包包含非法路径")
                    norm = Path(name)
                    if norm.is_absolute() or ".." in norm.parts:
                        raise VaultCorruptionError("备份包包含非法路径")
                try:
                    manifest = json.loads(zf.read("vault.json").decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise VaultCorruptionError("备份包 vault.json 结构无效") from exc
                if not isinstance(manifest, dict) or "vaultId" not in manifest or "wrappedDek" not in manifest:
                    raise VaultCorruptionError("备份包 vault.json 结构无效")

                # Pre-read and validate every allowed entry BEFORE touching live vault files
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
                    if not allowed:
                        continue
                    target = (self.data_dir / name).resolve()
                    if data_root not in target.parents:
                        raise VaultCorruptionError("备份包包含越界路径")
                    staged_files.append((target, zf.read(name)))
        except VaultCorruptionError:
            raise
        except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError) as exc:
            raise VaultCorruptionError("备份文件已损坏或格式无效") from exc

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
