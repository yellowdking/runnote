"""Stateless Markdown/HTML conversion, note search ranking, and backup archive helpers for RunNote."""

from __future__ import annotations

import base64
import binascii
import copy
import hashlib
import contextlib
import html
import json
import os
import re
import secrets
import sys
import unicodedata
import urllib.parse
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .crypto import (
    KIND_ASSET,
    KIND_NOTE,
    VaultCorruptionError,
    atomic_write_bytes,
    decrypt_envelope,
    decrypt_json,
    encrypt_envelope,
    encrypt_json,
    replace_with_win_retry,
)
KIND_HISTORY = 5
KIND_SYNC_STATE = 6

DEFAULT_OCR_PORT = 0
SORT_STEP = 1000.0
SORT_REBALANCE_EPS = 1e-4

VALID_NOTE_TYPES = {"text", "sketch", "mindmap", "topology", "voice"}
TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,96}$")
ASSET_HEX_RE = re.compile(r"[a-f0-9]{64}")
_MD_INLINE_ASSET_RE = re.compile(r"!\[[^\]]*\]\((?:asset://[a-f0-9]{64}|voice://[A-Za-z0-9_-]{1,96}|doc://[A-Za-z0-9_-]{1,96}|video://[A-Za-z0-9_-]{1,96})\)", re.IGNORECASE)

from .domains.markdown_codec import (
    _html_table_to_md,
    _inline_html_to_md,
    _parse_gfm_delimiter,
    _split_gfm_row,
    _wikilink_anchors_to_md,
    format_image_alt_meta,
    html_to_markdown,
    markdown_to_html,
    parse_image_alt_meta,
    parse_image_alt_meta_full,
)
from .domains.note_lock_api import normalize_note_lock
from .domains.registry import note_type_registry
from .domains.sync_merge import (
    _content_fingerprint,
    _nfc_normalize,
    _normalize_sync_meta,
    apply_incoming_sync_note_in_vault,
    canonical_json_str,
    compute_note_content_hash,
    default_sync_meta,
    max_peer_sync_epoch_in_vault,
    mutate_peer_meta_in_vault,
    summarize_sync_meta,
)
from .sync_room_bridge import sanitize_text_note_embeds_and_body
from .templates import DEFAULT_NOTEBOOKS

note_type_registry.bind_valid_types_set(VALID_NOTE_TYPES)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_iso_float(iso_str: Any) -> float | None:
    s = str(iso_str or "").strip()
    if not s:
        return None
    try:
        if s[-1] in ("Z", "z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except (ValueError, TypeError, OSError):
        return None


def parse_iso_to_epoch(iso_str: Any) -> int | None:
    val = _parse_iso_float(iso_str)
    return int(val) if val is not None else None


def resolve_app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def resolve_data_dir(custom_dir: str | Path | None = None) -> Path:
    if custom_dir:
        return Path(custom_dir).resolve()
    env_dir = os.environ.get("RUNNOTE_DATA_DIR")
    if env_dir:
        return Path(env_dir).resolve()
    if sys.platform == "darwin":
        return (Path.home() / "Library" / "Application Support" / "RunNote").resolve()
    return resolve_app_dir() / "RunNoteConfig"


def _parse_host_port_fallback(host_or_url: str, port: int | str | None = DEFAULT_OCR_PORT) -> tuple[str, int]:
    h, p, _ = normalize_ocr_endpoint(host_or_url, port)
    return h, p


def normalize_ocr_endpoint(
    host_or_url: str,
    port: int | str | None = None,
    default_scheme: str = "http",
) -> tuple[str, int, str]:
    raw = str(host_or_url or "").strip()
    def_sch = "https" if str(default_scheme or "").strip().lower() == "https" else "http"
    if not raw:
        parsed_port = 0
        if port not in (None, "", 0, "0"):
            try:
                parsed_port = int(port)
            except (TypeError, ValueError) as exc:
                raise ValueError("端口无效") from exc
            if not (1 <= parsed_port <= 65535):
                raise ValueError("端口无效")
        return "", parsed_port, def_sch
    eff_in = raw
    if "://" not in eff_in and def_sch == "https":
        fmt_h = f"[{eff_in}]" if (":" in eff_in and not eff_in.startswith("[")) else eff_in
        eff_in = f"https://{fmt_h}"
    candidate = eff_in if "://" in eff_in else f"http://{eff_in}"
    split = urllib.parse.urlsplit(candidate)
    hostname = (split.hostname or "").strip()
    if not hostname:
        raise ValueError("服务地址无效")
    sch = "https" if split.scheme.lower() == "https" else "http"
    try:
        url_port = split.port
    except ValueError as exc:
        raise ValueError("端口无效") from exc
    if url_port is not None:
        parsed_port = url_port
    elif port not in (None, "", 0, "0"):
        parsed_port = int(port)
    else:
        parsed_port = 443 if sch == "https" else 80
    if not (1 <= parsed_port <= 65535):
        raise ValueError("端口无效")
    return hostname, parsed_port, sch


def normalize_ocr_host_port(host_or_url: str, port: int | str | None = None) -> tuple[str, int]:
    h, p, _ = normalize_ocr_endpoint(host_or_url, port)
    return h, p


def _strip_html(markup: str) -> str:
    text = TAG_RE.sub(" ", markup or "")
    text = html.unescape(text)
    return WS_RE.sub(" ", text).strip()


def _collect_asset_hashes(obj: Any, known_ids: set[str], found: set[str]) -> None:
    if isinstance(obj, str):
        low = obj.lower()
        if len(low) == 64 and low in known_ids:
            found.add(low)
        elif len(low) >= 64:
            for m in ASSET_HEX_RE.findall(low):
                if m in known_ids:
                    found.add(m)
    elif isinstance(obj, dict):
        for v in obj.values():
            _collect_asset_hashes(v, known_ids, found)
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            _collect_asset_hashes(item, known_ids, found)


def extract_search_and_excerpt(note: dict[str, Any]) -> tuple[str, str]:
    return note_type_registry.extract_search_and_excerpt(note)


def make_index_entry(
    note: dict[str, Any],
    *,
    prev_ocr_text: str = "",
    fallback_sort_order: float | None = None,
) -> dict[str, Any]:
    from .domains.fts_search import extract_note_doc_refs, extract_note_pure_body_text, extract_note_voice_text

    search_text, excerpt = extract_search_and_excerpt(note)
    sync_meta = _normalize_sync_meta(note.get("syncMeta"), note)
    badge, peers_list, auto_push = summarize_sync_meta(sync_meta)
    sort_val = note.get("sortOrder")
    if sort_val is None:
        sort_val = fallback_sort_order if fallback_sort_order is not None else 0.0
    is_trashed = bool(note.get("trashed", False))
    trashed_at = str(note.get("trashedAt") or "").strip() or None if is_trashed else None
    content = note.get("content") if isinstance(note.get("content"), dict) else {}
    norm_lock = normalize_note_lock(note.get("noteLock"))
    note_locked = norm_lock is not None
    note_bio = bool(norm_lock.get("biometricAllowed", False)) if norm_lock is not None else False
    return {
        "id": note["id"],
        "type": note.get("type", "text"),
        "title": note.get("title", "未命名笔记"),
        "notebookId": note.get("notebookId"),
        "tags": list(note.get("tags") or []),
        "pinned": bool(note.get("pinned", False)),
        "favorite": bool(note.get("favorite", False)),
        "trashed": is_trashed,
        "trashedAt": trashed_at,
        "createdAt": note.get("createdAt") or utc_now_iso(),
        "updatedAt": note.get("updatedAt") or utc_now_iso(),
        "sortOrder": float(sort_val),
        "rev": int(sync_meta["rev"]),
        "contentHash": str(sync_meta.get("contentHash") or ""),
        "syncBadge": badge,
        "syncedPeers": peers_list,
        "autoPush": auto_push,
        "noteLocked": note_locked,
        "noteLockBiometric": note_bio,
        "spaceOwnerId": str(note.get("spaceOwnerId") or "").strip().lower(),
        "spaceSourceNoteId": str(note.get("spaceSourceNoteId") or "").strip(),
        "conflictOf": str(note.get("conflictOf") or "").strip(),
        "excerpt": "已加锁" if note_locked else excerpt,
        "searchText": search_text,
        "bodyText": extract_note_pure_body_text(note),
        "voiceText": extract_note_voice_text(note),
        "docAssets": extract_note_doc_refs(note),
        "hasVoice": str(note.get("type") or "") == "voice" or bool(content.get("voiceClips")),
        "ocrText": (prev_ocr_text or sync_meta.get("ocrText") or note.get("ocrText") or "")[:4000],
    }


def public_summary(entry: dict[str, Any]) -> dict[str, Any]:
    is_trashed = bool(entry.get("trashed", False))
    note_locked = bool(entry.get("noteLocked", False))
    out: dict[str, Any] = {
        "id": entry["id"],
        "type": entry["type"],
        "title": entry["title"],
        "notebookId": entry.get("notebookId"),
        "tags": list(entry.get("tags") or []),
        "pinned": bool(entry.get("pinned", False)),
        "favorite": bool(entry.get("favorite", False)),
        "trashed": is_trashed,
        "createdAt": entry.get("createdAt"),
        "updatedAt": entry.get("updatedAt"),
        "sortOrder": float(entry.get("sortOrder", 0.0)),
        "rev": int(entry.get("rev", 1)),
        "contentHash": str(entry.get("contentHash") or ""),
        "syncBadge": str(entry.get("syncBadge") or "none"),
        "syncedPeers": list(entry.get("syncedPeers") or []),
        "autoPush": bool(entry.get("autoPush", False)),
        "noteLocked": note_locked,
        "noteLockBiometric": bool(entry.get("noteLockBiometric", False)) if note_locked else False,
        "excerpt": "已加锁" if note_locked else entry.get("excerpt", ""),
    }
    if entry.get("spaceOwnerId"):
        out["spaceOwnerId"] = str(entry["spaceOwnerId"]).strip().lower()
    if entry.get("spaceSourceNoteId"):
        out["spaceSourceNoteId"] = str(entry["spaceSourceNoteId"]).strip()
    if is_trashed and entry.get("trashedAt"):
        out["trashedAt"] = str(entry["trashedAt"])
    return out


def default_config() -> dict[str, Any]:
    return {
        "theme": "light",
        "idleLockMin": 0,
        "lockOnMinimize": False,
        "sidebarCollapsed": False,
        "notebooks": copy.deepcopy(DEFAULT_NOTEBOOKS),
        "lastNoteId": None,
        "minimizeToTray": True,
        "trayDefaultMigrated": True,
        "quickCaptureHotkey": "Ctrl+Alt+N",
        "windowWidth": 1280,
        "windowHeight": 820,
        "ocr": {
            "mode": "offline",
            "autoIndex": True,
        },
        "voice": {
            "mode": "offline",
        },
    }


def rank_note_search_results(
    index_values: Any,
    sorted_active: list[dict[str, Any]],
    query: str,
) -> list[dict[str, Any]]:
    """Score and snippet-extract notes across title, tags, body, and OCR text."""
    q = (query or "").strip().lower()
    if not q:
        return [
            dict(public_summary(e), snippet=e.get("excerpt", ""), matchSource="content")
            for e in sorted_active[:20]
        ]

    terms = [t for t in q.split() if t]
    results: list[tuple[int, dict[str, Any]]] = []
    for entry in index_values:
        if entry.get("trashed"):
            continue
        is_locked = bool(entry.get("noteLocked", False))
        title = str(entry.get("title", ""))
        tags = " ".join(entry.get("tags") or [])
        body = "" if is_locked else str(entry.get("searchText", ""))
        ocr = "" if is_locked else str(entry.get("ocrText", ""))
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
        item["snippet"] = "已加锁" if is_locked else snippet
        item["matchSource"] = match_source
        results.append((score, item))

    results.sort(key=lambda pair: (pair[0], pair[1].get("updatedAt") or ""), reverse=True)
    return [item for _, item in results[:50]]


def export_vault_archive(data_dir: Path, history_dir: Path, dest_path: str | Path) -> int:
    """Package already-encrypted vault files into a .rnbak ZIP (zero plaintext)."""
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    tmp = dest.with_name(f".{dest.name}.{secrets.token_hex(6)}.tmp")
    try:
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_STORED) as zf:
            for rel in ("vault.json", "config.enc", "index.enc", "sync_state.enc"):
                p = data_dir / rel
                if p.is_file():
                    zf.write(p, arcname=rel)
                    count += 1
            for folder in ("notes", "assets"):
                d = data_dir / folder
                if d.is_dir():
                    for f in sorted(d.iterdir()):
                        if f.is_file() and f.suffix in (".rn", ".rna"):
                            zf.write(f, arcname=f"{folder}/{f.name}")
                            count += 1
            if history_dir.is_dir():
                for note_dir in sorted(history_dir.iterdir()):
                    if note_dir.is_dir() and SAFE_ID_RE.match(note_dir.name):
                        for f in sorted(note_dir.glob("*.rnh")):
                            zf.write(f, arcname=f"history/{note_dir.name}/{f.name}")
                            count += 1
        replace_with_win_retry(tmp, dest)
    except Exception:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        raise
    return count


def validate_and_stage_restore_archive(data_dir: Path, src_path: str | Path) -> list[tuple[Path, bytes]]:
    """Validate an encrypted .rnbak archive and stage `(target_path, bytes)` before touching live files."""
    src = Path(src_path)
    if not src.is_file():
        raise FileNotFoundError("找不到备份文件")

    staged_files: list[tuple[Path, bytes]] = []
    data_root = data_dir.resolve()
    try:
        with zipfile.ZipFile(src, "r") as zf:
            bad_member = zf.testzip()
            if bad_member is not None:
                raise VaultCorruptionError("备份文件已损坏")
            names = zf.namelist()
            if "vault.json" not in names:
                raise VaultCorruptionError("无效的备份包")
            for name in names:
                if "\\" in name or ":" in name:
                    raise VaultCorruptionError("备份包包含非法路径")
                norm = Path(name)
                if norm.is_absolute() or ".." in norm.parts:
                    raise VaultCorruptionError("备份包包含非法路径")
            try:
                manifest = json.loads(zf.read("vault.json").decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise VaultCorruptionError("备份包清单结构无效") from exc
            if not isinstance(manifest, dict) or "vaultId" not in manifest or "wrappedDek" not in manifest:
                raise VaultCorruptionError("备份包清单结构无效")

            for name in names:
                parts = Path(name).parts
                # Never restore sync_state.enc across backups (isolates per-device sync identity & format)
                allowed = (
                    name in ("vault.json", "config.enc", "index.enc")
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
                target = (data_dir / name).resolve()
                if data_root not in target.parents:
                    raise VaultCorruptionError("备份包包含越界路径")
                staged_files.append((target, zf.read(name)))
    except VaultCorruptionError:
        raise
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError) as exc:
        raise VaultCorruptionError("备份文件已损坏或格式无效") from exc

    return staged_files


def save_encrypted_asset_bytes(
    assets_dir: Path,
    dek: bytes,
    raw_bytes: bytes,
    mime: str = "image/png",
) -> tuple[str, str]:
    if not raw_bytes:
        raise ValueError("图片数据为空")
    clean_mime = (mime or "image/png").split(";")[0].strip() or "image/png"
    asset_id = hashlib.sha256(raw_bytes).hexdigest()
    asset_path = assets_dir / f"{asset_id}.rna"
    if not asset_path.is_file():
        assets_dir.mkdir(parents=True, exist_ok=True)
        meta_prefix = json.dumps({"mime": clean_mime}, separators=(",", ":")).encode("utf-8")
        payload = len(meta_prefix).to_bytes(4, "big") + meta_prefix + raw_bytes
        blob = encrypt_envelope(payload, dek, kind=KIND_ASSET, file_id=asset_id, compress=False)
        atomic_write_bytes(asset_path, blob)
    return asset_id, clean_mime


def save_encrypted_asset_file(
    assets_dir: Path,
    dek: bytes,
    data_url: str,
    mime: str = "image/png",
) -> tuple[str, str]:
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
    return save_encrypted_asset_bytes(assets_dir, dek, raw_bytes, mime=detected_mime)


def read_encrypted_asset_file(assets_dir: Path, dek: bytes, asset_id: str) -> tuple[bytes, str]:
    if not re.match(r"^[a-f0-9]{64}$", asset_id):
        raise ValueError("无效的资源 ID")
    asset_path = assets_dir / f"{asset_id}.rna"
    if not asset_path.is_file():
        raise FileNotFoundError("找不到图片资源")
    payload = decrypt_envelope(asset_path.read_bytes(), dek, expected_kind=KIND_ASSET, file_id=asset_id)
    if len(payload) < 4:
        raise VaultCorruptionError("资源数据已损坏")
    meta_len = int.from_bytes(payload[:4], "big")
    if meta_len <= 0 or 4 + meta_len > len(payload):
        raise VaultCorruptionError("资源数据已损坏")
    try:
        meta = json.loads(payload[4 : 4 + meta_len].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise VaultCorruptionError("资源数据已损坏") from exc
    if not isinstance(meta, dict):
        raise VaultCorruptionError("资源数据已损坏")
    raw_bytes = payload[4 + meta_len :]
    mime = str(meta.get("mime") or "image/png")
    return raw_bytes, mime


def prune_orphan_asset_files(
    assets_dir: Path,
    notes_dir: Path,
    history_dir: Path,
    dek: bytes,
    *,
    min_age_sec: float = 0.0,
    now_sec: float | None = None,
) -> int:
    if not assets_dir.is_dir():
        return 0
    asset_files: dict[str, Path] = {}
    for p in assets_dir.iterdir():
        if p.is_file() and p.suffix.lower() == ".rna":
            stem_low = p.stem.lower()
            if re.match(r"^[a-f0-9]{64}$", stem_low):
                asset_files[stem_low] = p
    if not asset_files:
        return 0

    known_ids = set(asset_files.keys())
    referenced: set[str] = set()

    if notes_dir.is_dir():
        for p in notes_dir.glob("*.rn"):
            try:
                note = decrypt_json(p.read_bytes(), dek, expected_kind=KIND_NOTE, file_id=p.stem)
            except VaultCorruptionError:
                return 0
            _collect_asset_hashes(note, known_ids, referenced)

    if history_dir.is_dir():
        for note_dir in history_dir.iterdir():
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

    import time as _time

    cur_ts = float(_time.time() if now_sec is None else now_sec)
    min_age = max(0.0, float(min_age_sec or 0.0))
    removed = 0
    for aid, path in asset_files.items():
        if aid not in referenced:
            try:
                if min_age > 0.0 and (cur_ts - path.stat().st_mtime) < min_age:
                    continue
                path.unlink(missing_ok=True)
                removed += 1
            except OSError:
                pass
    return removed


def write_note_history_file(
    hdir: Path,
    dek: bytes,
    note: dict[str, Any],
    *,
    label: str = "",
    auto: bool = True,
    max_per_note: int = 30,
) -> tuple[dict[str, Any], str]:
    hdir.mkdir(parents=True, exist_ok=True)
    note_id = note["id"]
    ts_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    version_id = f"{ts_ms}_{secrets.token_hex(4)}"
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
    atomic_write_bytes(hdir / f"{version_id}.rnh", blob)
    files = sorted(hdir.glob("*.rnh"), key=lambda p: p.name, reverse=True)
    for old in files[max_per_note:]:
        try:
            old.unlink()
        except OSError:
            pass
    summary = {
        "versionId": record["versionId"],
        "createdAt": record["createdAt"],
        "label": record["label"],
        "auto": record["auto"],
        "title": record["title"],
        "excerpt": record["excerpt"],
    }
    return summary, fp


def list_note_history_files(hdir: Path, dek: bytes, note_id: str) -> list[dict[str, Any]]:
    if not hdir.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for p in sorted(hdir.glob("*.rnh"), key=lambda f: f.name, reverse=True):
        vid = p.stem
        try:
            rec = decrypt_json(p.read_bytes(), dek, expected_kind=KIND_HISTORY, file_id=f"hist:{note_id}:{vid}")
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


def read_note_history_file(path: Path, dek: bytes, note_id: str, version_id: str) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError("找不到该历史版本")
    rec = decrypt_json(path.read_bytes(), dek, expected_kind=KIND_HISTORY, file_id=f"hist:{note_id}:{version_id}")
    return {
        "versionId": rec.get("versionId", version_id),
        "createdAt": rec.get("createdAt", ""),
        "label": rec.get("label", ""),
        "auto": bool(rec.get("auto", True)),
        "title": rec.get("title", ""),
        "excerpt": rec.get("excerpt", ""),
        "note": rec.get("note"),
    }


from .qr_codec import import_pulled_parcel_into_vault, stage_parcel_files_for_send


def purge_expired_trash_in_vault(
    vault: Any,
    dek: bytes,
    *,
    retention_days: int = 30,
    now_sec: float | None = None,
) -> tuple[int, bool]:
    import shutil
    import time as _time

    cur_sec = float(_time.time() if now_sec is None else now_sec)
    now_iso = datetime.fromtimestamp(cur_sec, tz=timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    cutoff_sec = max(1, int(retention_days)) * 86400
    purged = 0
    index_dirty = False

    for note_id, entry in list(vault._index.items()):
        if not bool(entry.get("trashed", False)):
            continue
        raw_ts = str(entry.get("trashedAt") or "").strip()
        parsed = parse_iso_to_epoch(raw_ts) if raw_ts else None
        if parsed is None:
            entry["trashedAt"] = now_iso
            index_dirty = True
            npath = vault._note_path(note_id)
            if npath.is_file():
                try:
                    note = decrypt_json(npath.read_bytes(), dek, expected_kind=KIND_NOTE, file_id=note_id)
                    note["trashed"] = True
                    note["trashedAt"] = now_iso
                    atomic_write_bytes(npath, encrypt_json(note, dek, kind=KIND_NOTE, file_id=note_id))
                except Exception:
                    pass
            continue
        elapsed = cur_sec - float(parsed)
        if elapsed <= 0:
            continue
        if elapsed >= cutoff_sec:
            vault._note_path(note_id).unlink(missing_ok=True)
            shutil.rmtree(vault._note_history_dir(note_id), ignore_errors=True)
            vault._last_snapshot_meta.pop(note_id, None)
            vault._index.pop(note_id, None)
            if hasattr(vault, "_unlocked_note_ids"):
                vault._unlocked_note_ids.discard(note_id)
            if hasattr(vault, "_fts"):
                vault._fts.remove_note(note_id)
            purged += 1
            index_dirty = True
    return purged, index_dirty


def empty_all_trash_in_vault(vault: Any) -> int:
    import shutil

    removed = 0
    for note_id, entry in list(vault._index.items()):
        if not bool(entry.get("trashed", False)):
            continue
        vault._note_path(note_id).unlink(missing_ok=True)
        shutil.rmtree(vault._note_history_dir(note_id), ignore_errors=True)
        vault._last_snapshot_meta.pop(note_id, None)
        vault._index.pop(note_id, None)
        if hasattr(vault, "_unlocked_note_ids"):
            vault._unlocked_note_ids.discard(note_id)
        if hasattr(vault, "_fts"):
            vault._fts.remove_note(note_id)
        removed += 1
    return removed

