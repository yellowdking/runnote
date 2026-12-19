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
from .domains.note_lock_api import normalize_note_lock
from .domains.registry import note_type_registry
from .sync_room_bridge import sanitize_text_note_embeds_and_body
from .templates import DEFAULT_NOTEBOOKS

KIND_HISTORY = 5
KIND_SYNC_STATE = 6

DEFAULT_OCR_PORT = 0
SORT_STEP = 1000.0
SORT_REBALANCE_EPS = 1e-4

VALID_NOTE_TYPES = {"text", "sketch", "mindmap", "topology", "voice"}
note_type_registry.bind_valid_types_set(VALID_NOTE_TYPES)
TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,96}$")
ASSET_HEX_RE = re.compile(r"[a-f0-9]{64}")
_MD_INLINE_ASSET_RE = re.compile(r"!\[[^\]]*\]\((?:asset://[a-f0-9]{64}|voice://[A-Za-z0-9_-]{1,96}|doc://[A-Za-z0-9_-]{1,96}|video://[A-Za-z0-9_-]{1,96})\)", re.IGNORECASE)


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


def _nfc_normalize(obj: Any) -> Any:
    if isinstance(obj, str):
        return unicodedata.normalize("NFC", obj)
    if isinstance(obj, dict):
        return {unicodedata.normalize("NFC", str(k)): _nfc_normalize(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_nfc_normalize(x) for x in obj]
    return obj


def canonical_json_str(obj: Any) -> str:
    """Serialize `obj` to canonical UTF-8 JSON (NFC normalized, sorted keys, unescaped `/`)."""
    return json.dumps(
        _nfc_normalize(obj),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def compute_note_content_hash(note: dict[str, Any]) -> str:
    """Compute canonical NFC SHA-256 content hash for causal 3-way sync & history deduplication."""
    payload: dict[str, Any] = {
        "type": str(note.get("type") or "text"),
        "title": (note.get("title") or "").strip(),
        "tags": sorted(
            unicodedata.normalize("NFC", str(t).strip())
            for t in (note.get("tags") or [])
            if str(t).strip()
        ),
        "content": note.get("content"),
    }
    if (norm_lock := normalize_note_lock(note.get("noteLock"))) is not None:
        payload["noteLock"] = norm_lock
    raw = canonical_json_str(payload)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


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
        clean_saids = list(
            dict.fromkeys(
                str(a).strip().lower()
                for a in raw_saids
                if re.match(r"^[a-f0-9]{64}$", str(a).strip().lower())
            )
        )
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
    ocr_aids = [
        str(a).strip().lower()
        for a in (raw_meta.get("ocrAssetIds") or [])
        if re.match(r"^[a-f0-9]{64}$", str(a).strip().lower())
    ]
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


def _split_gfm_row(raw_line: str) -> list[str] | None:
    s = raw_line.strip()
    if "|" not in s:
        return None
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        bs = 0
        k = len(s) - 2
        while k >= 0 and s[k] == "\\":
            bs += 1
            k -= 1
        if bs % 2 == 0:
            s = s[:-1]
    cells: list[str] = []
    buf: list[str] = []
    in_wiki = 0
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "\\" and i + 1 < n and s[i + 1] == "|":
            buf.append("|")
            i += 2
            continue
        if ch == "[" and i + 1 < n and s[i + 1] == "[":
            in_wiki += 1
            buf.append("[[")
            i += 2
            continue
        if ch == "]" and i + 1 < n and s[i + 1] == "]" and in_wiki > 0:
            in_wiki -= 1
            buf.append("]]")
            i += 2
            continue
        if ch == "|" and in_wiki == 0:
            cells.append("".join(buf).strip())
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    cells.append("".join(buf).strip())
    return cells


def _parse_gfm_delimiter(raw_line: str) -> list[str | None] | None:
    s = raw_line.strip()
    if "|" not in s or "-" not in s or r"\|" in s:
        return None
    parts = _split_gfm_row(s)
    if not parts:
        return None
    aligns: list[str | None] = []
    for part in parts:
        c = part.strip()
        if not re.match(r"^:?-+:?$", c):
            return None
        l_col, r_col = c.startswith(":"), c.endswith(":")
        aligns.append("center" if (l_col and r_col) else ("left" if l_col else ("right" if r_col else None)))
    return aligns


def parse_image_alt_meta_full(raw_alt: str) -> tuple[str, int, str, float | None, int | None]:
    s = (raw_alt or "").strip()
    if "|" not in s:
        return (s or "图片"), 100, "none", None, None
    base, meta = s.rsplit("|", 1)
    w_val, wrap_val, x_val, y_val, matched = None, "none", None, None, False
    for token in meta.split(","):
        tok = token.strip().lower()
        if tok.startswith("w=") and tok[2:].isdigit():
            w_val, matched = max(20, min(100, int(tok[2:]))), True
        elif tok.startswith("wrap=") and tok[5:] in ("none", "left", "right", "around"):
            wv = tok[5:]
            wrap_val, matched = ("left" if wv == "around" else wv), True
            if wv == "around" and x_val is None:
                x_val = 27.5
        elif tok.startswith("x="):
            with contextlib.suppress(ValueError):
                if 0.0 <= (xv := float(tok[2:])) <= 85.0:
                    x_val, matched = round(xv, 1), True
        elif tok.startswith("y="):
            with contextlib.suppress(ValueError):
                if 0.0 <= (yv := float(tok[2:])) <= 50000.0:
                    y_val, matched = int(round(yv)), True
    if not matched:
        return (s or "图片"), 100, "none", None, None
    eff_w = w_val if w_val is not None else (45 if wrap_val in ("left", "right") else 100)
    if wrap_val == "none":
        x_val, y_val = None, None
    elif x_val is not None:
        x_val = min(float(100 - eff_w), x_val)
    return (base.strip() or "图片"), eff_w, wrap_val, x_val, y_val


def parse_image_alt_meta(raw_alt: str) -> tuple[str, int, str]:
    alt, w, wr, _x, _y = parse_image_alt_meta_full(raw_alt)
    return alt, w, wr


def format_image_alt_meta(base_alt: str, width: int = 100, wrap: str = "none", x: float | None = None, y: int | None = None) -> str:
    clean_base = (base_alt or "").split("|")[0].replace("]", "").strip() or "图片"
    w = max(20, min(100, int(width or 100)))
    wr = "left" if wrap == "around" else (wrap if wrap in ("left", "right") else "none")
    parts = ([f"w={w}"] if w != 100 else []) + ([f"wrap={wr}"] if wr != "none" else [])
    if wr != "none" and (x is not None or (y is not None and int(y) > 0)):
        eff_x = max(0.0, min(float(100 - w), round(float(x), 1))) if x is not None else (float(100 - w) if wr == "right" else 0.0)
        eff_y = max(0, int(round(float(y)))) if y is not None else 0
        if not (eff_y == 0 and ((wr == "left" and eff_x <= 0.5) or (wr == "right" and abs(eff_x - float(100 - w)) <= 0.5))):
            parts.append(f"x={int(eff_x) if eff_x == int(eff_x) else f'{eff_x:.1f}'}")
            if eff_y > 0:
                parts.append(f"y={eff_y}")
    return f"{clean_base}|{','.join(parts)}" if parts else clean_base


def markdown_to_html(md_text: str) -> str:
    """Convert clean Markdown (including GFM pipe tables) to sanitized RunNote text-editor HTML."""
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
        stashed: list[str] = []

        def _put_stash(frag: str) -> str:
            tok = f"\x00RNINL_{len(stashed)}\x00"
            stashed.append(frag)
            return tok

        def _wiki_repl(m: re.Match) -> str:
            raw_inner = m.group(1).strip()
            if not raw_inner:
                return html.escape(m.group(0))
            nid, ntitle = "", raw_inner
            if "|" in raw_inner:
                cand_id, cand_title = raw_inner.split("|", 1)
                if SAFE_ID_RE.match(cand_id.strip()) and cand_title.strip():
                    nid, ntitle = cand_id.strip(), cand_title.strip()
            esc_id = html.escape(nid, quote=True)
            esc_title = html.escape(ntitle, quote=True)
            esc_disp = html.escape(ntitle)
            return _put_stash(
                f'<a class="rn-wikilink" data-note-id="{esc_id}" data-note-title="{esc_title}">[[{esc_disp}]]</a>'
            )

        work = re.sub(r"`([^`]+)`", lambda m: _put_stash(f"<code>{html.escape(m.group(1))}</code>"), text)
        work = re.sub(r"\[\[([^\[\]\r\n]+?)\]\]", _wiki_repl, work)
        esc = html.escape(work)
        esc = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", esc)
        esc = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", esc)
        esc = re.sub(r"==([^=]+)==", r"<mark>\1</mark>", esc)
        for s_idx, frag in enumerate(stashed):
            esc = esc.replace(f"\x00RNINL_{s_idx}\x00", frag)
        return esc

    idx = 0
    n_lines = len(lines)
    while idx < n_lines:
        raw_line = lines[idx]
        stripped = raw_line.strip()
        if stripped.startswith("```"):
            _close_list()
            if in_code:
                out.append("<pre><code>" + html.escape("\n".join(code_lines)) + "</code></pre>")
                code_lines = []
                in_code = False
            else:
                in_code = True
            idx += 1
            continue
        if in_code:
            code_lines.append(raw_line)
            idx += 1
            continue
        if not stripped:
            _close_list()
            idx += 1
            continue

        if "|" in stripped and idx + 1 < n_lines:
            aligns = _parse_gfm_delimiter(lines[idx + 1])
            hdr_cells = _split_gfm_row(raw_line) if aligns is not None else None
            if aligns is not None and hdr_cells is not None and len(hdr_cells) == len(aligns) and len(hdr_cells) >= 1:
                _close_list()
                col_count = len(hdr_cells)
                idx += 2
                body_rows: list[list[str]] = []
                while idx < n_lines:
                    b_raw = lines[idx]
                    b_strip = b_raw.strip()
                    if not b_strip or b_strip.startswith("```") or "|" not in b_strip:
                        break
                    if not b_strip.startswith("|") and re.match(r"^(#{1,3}\s+|>\s*|[-*+]\s+|\d+\.\s+)", b_strip):
                        break
                    r_cells = _split_gfm_row(b_raw)
                    if r_cells is None:
                        break
                    if len(r_cells) < col_count:
                        r_cells = r_cells + [""] * (col_count - len(r_cells))
                    else:
                        r_cells = r_cells[:col_count]
                    body_rows.append(r_cells)
                    idx += 1

                th_parts = []
                for c_idx, cell_val in enumerate(hdr_cells):
                    al = aligns[c_idx]
                    attr = f' align="{al}"' if al else ""
                    th_parts.append(f"<th{attr}>{_inline(cell_val)}</th>")
                tb_parts = []
                for r_cells in body_rows:
                    tds = []
                    for c_idx, cell_val in enumerate(r_cells):
                        al = aligns[c_idx]
                        attr = f' align="{al}"' if al else ""
                        tds.append(f"<td{attr}>{_inline(cell_val)}</td>")
                    tb_parts.append("<tr>" + "".join(tds) + "</tr>")
                out.append(
                    "<table><thead><tr>"
                    + "".join(th_parts)
                    + "</tr></thead><tbody>"
                    + "".join(tb_parts)
                    + "</tbody></table>"
                )
                continue

        m_h = re.match(r"^(#{1,3})\s+(.*)$", stripped)
        if m_h:
            _close_list()
            lvl = len(m_h.group(1))
            out.append(f"<h{lvl}>{_inline(m_h.group(2).strip())}</h{lvl}>")
            idx += 1
            continue

        m_chk = re.match(r"^[-*]\s+\[([ xX])\]\s*(.*)$", stripped)
        if m_chk:
            if list_mode != "checklist":
                _close_list()
                out.append('<ul class="checklist">')
                list_mode = "checklist"
            checked = "true" if m_chk.group(1).lower() == "x" else "false"
            out.append(f'<li data-checked="{checked}">{_inline(m_chk.group(2).strip())}</li>')
            idx += 1
            continue

        m_ul = re.match(r"^[-*+]\s+(.*)$", stripped)
        if m_ul:
            if list_mode != "ul":
                _close_list()
                out.append("<ul>")
                list_mode = "ul"
            out.append(f"<li>{_inline(m_ul.group(1).strip())}</li>")
            idx += 1
            continue

        m_ol = re.match(r"^\d+\.\s+(.*)$", stripped)
        if m_ol:
            if list_mode != "ol":
                _close_list()
                out.append("<ol>")
                list_mode = "ol"
            out.append(f"<li>{_inline(m_ol.group(1).strip())}</li>")
            idx += 1
            continue

        m_voice = re.match(r"^!\[[^\]]*\]\(voice://([A-Za-z0-9_-]{1,96})\)$", stripped)
        if m_voice:
            _close_list()
            vid = html.escape(m_voice.group(1), quote=True)
            out.append(f'<div class="rn-voice-block" contenteditable="false" data-voice-id="{vid}"></div>')
            idx += 1
            continue

        m_doc = re.match(r"^!\[[^\]]*\]\(doc://([A-Za-z0-9_-]{1,96})\)$", stripped)
        if m_doc:
            _close_list()
            did = html.escape(m_doc.group(1), quote=True)
            out.append(f'<div class="rn-doc-block" contenteditable="false" data-doc-id="{did}"></div>')
            idx += 1
            continue

        m_img = re.match(r"^!\[([^\]]*)\]\(asset://([a-fA-F0-9]{64})\)$", stripped)
        if m_img:
            _close_list()
            base_alt, img_w, img_wrap, img_x, img_y = parse_image_alt_meta_full(m_img.group(1))
            alt_esc = html.escape(base_alt, quote=True)
            aid = m_img.group(2).lower()
            wrap_attr = f' data-wrap="{img_wrap}"' if img_wrap in ("left", "right") else ""
            x_attr = ""
            y_attr = ""
            if img_wrap in ("left", "right"):
                if img_x is not None:
                    x_s = str(int(img_x)) if img_x == int(img_x) else f"{img_x:.1f}"
                    x_attr = f' data-x="{x_s}"'
                if img_y is not None and img_y > 0:
                    y_attr = f' data-y="{img_y}"'
            out.append(
                f'<figure class="rn-image-block" contenteditable="false" data-asset-id="{aid}" data-width="{img_w}"{wrap_attr}{x_attr}{y_attr}>'
                f'<img data-asset-id="{aid}" alt="{alt_esc}" /></figure>'
            )
            idx += 1
            continue

        if stripped.startswith(">"):
            _close_list()
            out.append(f"<blockquote>{_inline(stripped.lstrip('>').strip())}</blockquote>")
            idx += 1
            continue

        _close_list()
        out.append(f"<p>{_inline(stripped)}</p>")
        idx += 1

    if in_code:
        out.append("<pre><code>" + html.escape("\n".join(code_lines)) + "</code></pre>")
    _close_list()
    return "".join(out) or "<p></p>"


def _wikilink_anchors_to_md(fragment: str) -> str:
    def _repl(m: re.Match) -> str:
        attrs, inner = m.group(1), m.group(2)
        id_m = re.search(r'\bdata-note-id\s*=\s*["\']([^"\']*)["\']', attrs, re.IGNORECASE)
        title_m = re.search(r'\bdata-note-title\s*=\s*["\']([^"\']*)["\']', attrs, re.IGNORECASE)
        nid = html.unescape(id_m.group(1)).strip() if id_m else ""
        if nid and not SAFE_ID_RE.match(nid):
            nid = ""
        ntitle = html.unescape(title_m.group(1)).strip() if title_m else ""
        if not ntitle:
            raw_txt = html.unescape(TAG_RE.sub("", inner)).strip()
            if raw_txt.startswith("[[") and raw_txt.endswith("]]"):
                raw_txt = raw_txt[2:-2].strip()
            ntitle = raw_txt
        if not ntitle:
            return ""
        return f"[[{nid}|{ntitle}]]" if nid else f"[[{ntitle}]]"

    return re.sub(
        r"<a\b([^>]*?(?:\brn-wikilink\b|\bdata-note-(?:id|title)\s*=)[^>]*?)>(.*?)</a>",
        _repl,
        fragment or "",
        flags=re.IGNORECASE | re.DOTALL,
    )


def _inline_html_to_md(fragment: str) -> str:
    s = _wikilink_anchors_to_md(fragment)
    s = re.sub(r"<(?:strong|b)[^>]*>(.*?)</(?:strong|b)>", r"**\1**", s, flags=re.IGNORECASE | re.DOTALL)
    s = re.sub(r"<(?:em|i)[^>]*>(.*?)</(?:em|i)>", r"*\1*", s, flags=re.IGNORECASE | re.DOTALL)
    s = re.sub(r"<code[^>]*>(.*?)</code>", r"`\1`", s, flags=re.IGNORECASE | re.DOTALL)
    s = re.sub(r"<mark[^>]*>(.*?)</mark>", r"==\1==", s, flags=re.IGNORECASE | re.DOTALL)
    return html.unescape(TAG_RE.sub("", s)).strip()


def _html_table_to_md(table_inner: str) -> str:
    from .voice_client import html_table_to_markdown

    return html_table_to_markdown(table_inner, _inline_html_to_md)


def html_to_markdown(html_text: str) -> str:
    """Convert RunNote text-editor HTML into clean canonical Markdown for cross-platform sync."""
    if not html_text:
        return ""
    s = html_text.replace("\r\n", "\n")
    protected_blocks: list[str] = []

    def _stash_block(text_block: str) -> str:
        idx = len(protected_blocks)
        protected_blocks.append(text_block)
        return f"\n\n\x00RNBLK_{idx}\x00\n\n"

    def _code_block(m: re.Match) -> str:
        inner = html.unescape(TAG_RE.sub("", m.group(1)))
        return _stash_block(f"```\n{inner}\n```")

    def _table_block(m: re.Match) -> str:
        tbl_md = _html_table_to_md(m.group(1))
        return _stash_block(tbl_md) if tbl_md else ""

    s = re.sub(r"<pre[^>]*><code[^>]*>(.*?)</code></pre>", _code_block, s, flags=re.IGNORECASE | re.DOTALL)
    s = re.sub(r"<table[^>]*>(.*?)</table>", _table_block, s, flags=re.IGNORECASE | re.DOTALL)
    for lvl in (1, 2, 3):
        prefix = "#" * lvl
        s = re.sub(
            rf"<h{lvl}[^>]*>(.*?)</h{lvl}>",
            lambda m, p=prefix: f"\n{p} {_inline_html_to_md(m.group(1))}\n",
            s,
            flags=re.IGNORECASE | re.DOTALL,
        )
    s = re.sub(
        r"<blockquote[^>]*>(.*?)</blockquote>",
        lambda m: "\n> " + _inline_html_to_md(m.group(1)) + "\n",
        s,
        flags=re.IGNORECASE | re.DOTALL,
    )
    def _todo_div_to_md(m: re.Match) -> str:
        open_tag, inner = m.group(1), m.group(2)
        chk = bool(
            re.search(r'<input\b[^>]*\bchecked\b', inner, re.IGNORECASE)
            or re.search(r'\bdata-checked=["\']true["\']', open_tag, re.IGNORECASE)
        )
        sp_m = re.search(r'<span\b[^>]*\btext-todo-text\b[^>]*>(.*?)</span>', inner, re.IGNORECASE | re.DOTALL)
        txt = _inline_html_to_md(sp_m.group(1) if sp_m else inner)
        due_m = re.search(r'\bdata-due=["\']([^"\']+)["\']', open_tag, re.IGNORECASE)
        if due_m and not re.search(r"@\d{4}-\d{2}-\d{2}", txt):
            due_v = html.unescape(due_m.group(1)).strip()
            if due_v:
                txt = f"{txt} @{due_v}".strip()
        return f"\n- [{'x' if chk else ' '}] {txt}\n"

    s = re.sub(
        r'(<div\b[^>]*(?:\bclass=["\'][^"\']*\b(?:text-todo-item|todo-line)\b[^"\']*["\']|\bdata-todo=["\'][^"\']+["\'])[^>]*>)(.*?)</div>',
        _todo_div_to_md,
        s,
        flags=re.IGNORECASE | re.DOTALL,
    )
    for pat, rep in (
        (r'<li[^>]*data-checked=["\']true["\'][^>]*>(.*?)</li>', lambda m: f"\n- [x] {_inline_html_to_md(m.group(1))}"),
        (r'<li[^>]*data-checked=["\']false["\'][^>]*>(.*?)</li>', lambda m: f"\n- [ ] {_inline_html_to_md(m.group(1))}"),
        (r"<li[^>]*>(.*?)</li>", lambda m: f"\n- {_inline_html_to_md(m.group(1))}"),
    ):
        s = re.sub(pat, rep, s, flags=re.IGNORECASE | re.DOTALL)
    s = re.sub(r'<span[^>]*\brn-wrap-strut\b[^>]*>.*?</span>', "", s, flags=re.IGNORECASE | re.DOTALL)

    def _figure_to_md(m: re.Match) -> str:
        ff, aid = m.group(0), m.group(1).lower()
        m_w = re.search(r'data-width=["\'](\d+)["\']', ff, re.IGNORECASE)
        m_wr = re.search(r'data-wrap=["\'](none|left|right|around)["\']', ff, re.IGNORECASE)
        m_x = re.search(r'data-x=["\'](\d+(?:\.\d+)?)["\']', ff, re.IGNORECASE)
        m_y = re.search(r'data-y=["\'](\d+(?:\.\d+)?)["\']', ff, re.IGNORECASE)
        m_alt = re.search(r'<img[^>]*\balt=["\']([^"\']*)["\']', ff, re.IGNORECASE)
        _, pw, pwr, px, py = parse_image_alt_meta_full(html.unescape(m_alt.group(1)) if m_alt else "image")
        return f"\n![{format_image_alt_meta('image', int(m_w.group(1)) if m_w else pw, m_wr.group(1).lower() if m_wr else pwr, float(m_x.group(1)) if m_x else px, int(round(float(m_y.group(1)))) if m_y else py)}](asset://{aid})\n"

    for kind_attr, label, scheme in (("voice", "语音", "voice"), ("doc", "文档", "doc"), ("video", "视频", "video")):
        s = re.sub(rf'<div[^>]*data-{kind_attr}-id=["\']([A-Za-z0-9_-]{{1,96}})["\'][^>]*>.*?</div>', rf"\n![{label}]({scheme}://\1)\n", s, flags=re.IGNORECASE | re.DOTALL)
    s = re.sub(
        r'<figure[^>]*data-asset-id=["\']([a-f0-9]{64})["\'][^>]*>.*?</figure>',
        _figure_to_md,
        s,
        flags=re.IGNORECASE | re.DOTALL,
    )
    s = re.sub(
        r'<img[^>]*data-asset-id=["\']([a-f0-9]{64})["\'][^>]*/?>',
        r"\n![image](asset://\1)\n",
        s,
        flags=re.IGNORECASE,
    )
    s = re.sub(
        r"<p[^>]*>(.*?)</p>",
        lambda m: "\n" + _inline_html_to_md(m.group(1)) + "\n",
        s,
        flags=re.IGNORECASE | re.DOTALL,
    )
    s = _wikilink_anchors_to_md(s)
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.IGNORECASE)
    s = TAG_RE.sub("", s)
    s = html.unescape(s)
    for idx, blk in enumerate(protected_blocks):
        s = s.replace(f"\x00RNBLK_{idx}\x00", blk)
    lines = [ln.rstrip() for ln in s.splitlines()]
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
        "syncBadge": badge,
        "syncedPeers": peers_list,
        "autoPush": auto_push,
        "noteLocked": note_locked,
        "noteLockBiometric": note_bio,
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
        "syncBadge": str(entry.get("syncBadge") or "none"),
        "syncedPeers": list(entry.get("syncedPeers") or []),
        "autoPush": bool(entry.get("autoPush", False)),
        "noteLocked": note_locked,
        "noteLockBiometric": bool(entry.get("noteLockBiometric", False)) if note_locked else False,
        "excerpt": "已加锁" if note_locked else entry.get("excerpt", ""),
    }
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
    pid = str(peer_id or "").strip().lower()
    if not pid:
        return 0
    updated = 0
    for note_id, entry in list(vault._index.items()):
        peers_summary = entry.get("syncedPeers") or []
        has_peer = any(str(p.get("deviceId") or "").lower() == pid for p in peers_summary if isinstance(p, dict))
        if not has_peer:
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
            pinfo["label"] = new_label.strip()
            changed = True
        if clear_autopush and pinfo.get("autoPush"):
            pinfo["autoPush"] = False
            changed = True
        if clear_synced_assets and pinfo.get("syncedAssetIds"):
            pinfo["syncedAssetIds"] = []
            changed = True
        if changed:
            note["syncMeta"] = sync_meta
            atomic_write_bytes(npath, encrypt_json(note, dek, kind=KIND_NOTE, file_id=note_id))
            prev_ocr = str(entry.get("ocrText", ""))
            vault._index[note_id] = make_index_entry(note, prev_ocr_text=prev_ocr)
            if hasattr(vault, "_fts"):
                vault._fts.upsert_note(vault._index[note_id], note=note, vault=vault)
            updated += 1
    return updated


def max_peer_sync_epoch_in_vault(vault: Any, peer_id: str) -> int:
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
) -> dict[str, Any]:
    """Deterministic 3-way merge for cross-platform note sync."""
    meta = incoming_meta or {}
    inc = copy.deepcopy(incoming_note)
    ntype = inc.get("type", "text")
    if ntype not in VALID_NOTE_TYPES:
        ntype = "text"
    inc["type"] = ntype

    if ntype == "text":
        content = sanitize_text_note_embeds_and_body(inc.get("content") if isinstance(inc.get("content"), dict) else {}, markdown_to_html)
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

    if isinstance(meta.get("_presentAssetIds"), list):
        present_aids = list(
            dict.fromkeys(
                str(a).strip().lower()
                for a in meta["_presentAssetIds"]
                if re.match(r"^[a-f0-9]{64}$", str(a).strip().lower())
            )
        )
    else:
        from .qr_codec import collect_note_asset_ids

        cand_aids = list(
            dict.fromkeys(
                str(a).strip().lower()
                for a in (meta.get("allAssetIds") or collect_note_asset_ids(inc))
                if re.match(r"^[a-f0-9]{64}$", str(a).strip().lower())
            )
        )
        present_aids = [
            aid for aid in cand_aids if (vault.has_asset(aid) if hasattr(vault, "has_asset") else False)
        ]

    if not vault._note_path(note_id).is_file():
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
            "lastModifiedBy": peer_key,
            "ocrAssetIds": list(dict.fromkeys(inc_ocr_aids)),
            "ocrText": inc_ocr_text[:4000],
            "peers": {peer_key: peer_record},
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

    if (
        inc_hash == local_hash
        or inc_norm_hash == local_hash
        or (peer_last_hash and inc_hash == peer_last_hash and local_hash == last_synced_hash)
    ):
        local_sync["ocrAssetIds"] = list(dict.fromkeys([*local_sync["ocrAssetIds"], *inc_ocr_aids]))
        local_note["syncMeta"] = local_sync
        atomic_write_bytes(vault._note_path(note_id), encrypt_json(local_note, dek, kind=KIND_NOTE, file_id=note_id))
        if inc_ocr_text:
            vault.update_note_ocr_text(note_id, inc_ocr_text, append=True)
        summary = vault.record_note_synced(
            note_id, peer_key, sender_label, sender_platform,
            synced_hash=local_hash, peer_last_hash=inc_hash, synced_rev=max(local_sync["rev"], inc_rev),
            synced_asset_ids=present_aids,
        )
        return {"action": "unchanged", "note": vault.get_note(note_id), "summary": summary}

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
            vault._write_history_snapshot(local_note, label="同步前", auto=True)
        merged_note = copy.deepcopy(local_note)
        merged_note["title"] = (inc.get("title") or "").strip() or local_note.get("title", "未命名笔记")
        merged_note["tags"] = [str(t).strip() for t in (inc.get("tags") or []) if str(t).strip()]
        merged_note["content"] = copy.deepcopy(inc.get("content"))
        merged_note["updatedAt"] = inc.get("updatedAt") or utc_now_iso()
        inc_lock = normalize_note_lock(inc.get("noteLock"))
        if inc_lock is not None:
            if inc_lock != normalize_note_lock(local_note.get("noteLock")) and hasattr(vault, "_unlocked_note_ids"):
                vault._unlocked_note_ids.discard(note_id)
            merged_note["noteLock"] = inc_lock
        else:
            merged_note.pop("noteLock", None)
            if hasattr(vault, "_unlocked_note_ids"):
                vault._unlocked_note_ids.discard(note_id)
        if "trashed" in inc:
            merged_note["trashed"] = bool(inc["trashed"])
        if merged_note.get("trashed"):
            merged_note["trashedAt"] = str(inc.get("trashedAt") or local_note.get("trashedAt") or utc_now_iso())
        else:
            merged_note.pop("trashedAt", None)
        saved_hash = compute_note_content_hash(merged_note)
        merged_sync = copy.deepcopy(local_sync)
        merged_sync["rev"] = max(local_sync["rev"], inc_rev)
        merged_sync["contentHash"] = saved_hash
        merged_sync["baseHash"] = saved_hash
        merged_sync["lastModifiedBy"] = peer_key
        prev_ocr = str((vault._index.get(note_id) or {}).get("ocrText") or local_sync.get("ocrText") or "")
        eff_ocr = (inc_ocr_text or prev_ocr)[:4000]
        merged_sync["ocrAssetIds"] = list(dict.fromkeys([*local_sync["ocrAssetIds"], *inc_ocr_aids]))
        merged_sync["ocrText"] = eff_ocr
        merged_note["syncMeta"] = merged_sync

        atomic_write_bytes(vault._note_path(note_id), encrypt_json(merged_note, dek, kind=KIND_NOTE, file_id=note_id))
        vault._index[note_id] = make_index_entry(merged_note, prev_ocr_text=eff_ocr)
        if hasattr(vault, "_fts"):
            vault._fts.upsert_note(vault._index[note_id], note=merged_note, vault=vault)
        vault._persist_index()
        summary = vault.record_note_synced(
            note_id, peer_key, sender_label, sender_platform,
            synced_hash=saved_hash, peer_last_hash=inc_hash, synced_rev=merged_sync["rev"],
            synced_asset_ids=present_aids,
        )
        return {"action": "updated", "note": vault.get_note(note_id), "summary": summary}

    if snapshot_cb is not None:
        snapshot_cb(note_id, label="冲突前")
    else:
        vault._write_history_snapshot(local_note, label="冲突前", auto=True)
    local_ts = str(local_note.get("updatedAt") or "")
    inc_ts = str(inc.get("updatedAt") or "")
    inc_ep = _parse_iso_float(inc_ts)
    loc_ep = _parse_iso_float(local_ts)
    inc_wins = (inc_ep >= loc_ep) if (inc_ep is not None and loc_ep is not None) else (inc_ts >= local_ts)
    prev_ocr = str((vault._index.get(note_id) or {}).get("ocrText") or local_sync.get("ocrText") or "")
    if inc_wins:
        copy_payload = {
            "type": local_note["type"],
            "title": f"{local_note.get('title', '未命名笔记')}（冲突副本）",
            "notebookId": local_note.get("notebookId"),
            "tags": list(local_note.get("tags") or []),
            "pinned": False,
            "sortOrder": float(local_note.get("sortOrder", 0.0)) + 1.0,
            "content": copy.deepcopy(local_note.get("content")),
            "conflictOf": note_id,
            "ocrText": prev_ocr,
        }
        _, conflict_summary = vault.create_note(copy_payload)
        main_note = copy.deepcopy(local_note)
        main_note["title"] = (inc.get("title") or "").strip() or local_note.get("title", "未命名笔记")
        main_note["tags"] = [str(t).strip() for t in (inc.get("tags") or []) if str(t).strip()]
        main_note["content"] = copy.deepcopy(inc.get("content"))
        main_note["updatedAt"] = inc_ts or utc_now_iso()
        inc_lock = normalize_note_lock(inc.get("noteLock"))
        if inc_lock is not None:
            if inc_lock != normalize_note_lock(local_note.get("noteLock")) and hasattr(vault, "_unlocked_note_ids"):
                vault._unlocked_note_ids.discard(note_id)
            main_note["noteLock"] = inc_lock
        else:
            main_note.pop("noteLock", None)
            if hasattr(vault, "_unlocked_note_ids"):
                vault._unlocked_note_ids.discard(note_id)
        saved_hash = compute_note_content_hash(main_note)
        main_sync = copy.deepcopy(local_sync)
        main_sync["rev"] = max(local_sync["rev"], inc_rev) + 1
        main_sync["contentHash"] = saved_hash
        main_sync["baseHash"] = saved_hash
        main_sync["lastModifiedBy"] = peer_key
        main_sync["ocrAssetIds"] = list(dict.fromkeys([*local_sync["ocrAssetIds"], *inc_ocr_aids]))
        main_sync["ocrText"] = (inc_ocr_text or prev_ocr)[:4000]
        main_note["syncMeta"] = main_sync
        atomic_write_bytes(vault._note_path(note_id), encrypt_json(main_note, dek, kind=KIND_NOTE, file_id=note_id))
        vault._index[note_id] = make_index_entry(main_note, prev_ocr_text=inc_ocr_text or prev_ocr)
        if hasattr(vault, "_fts"):
            vault._fts.upsert_note(vault._index[note_id], note=main_note, vault=vault)
        vault._persist_index()
        main_summary = vault.record_note_synced(
            note_id, peer_key, sender_label, sender_platform,
            synced_hash=saved_hash, peer_last_hash=inc_hash, synced_rev=main_sync["rev"],
            synced_asset_ids=present_aids,
        )
        return {"action": "conflict", "note": vault.get_note(note_id), "summary": main_summary, "conflictCopy": conflict_summary}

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
    _, conflict_summary = vault.create_note(copy_payload)
    main_summary = vault.record_note_synced(
        note_id, peer_key, sender_label, sender_platform,
        synced_hash=inc_hash, peer_last_hash=inc_hash, synced_rev=max(local_sync["rev"], inc_rev),
        synced_asset_ids=present_aids,
    )
    return {"action": "conflict", "note": vault.get_note(note_id), "summary": main_summary, "conflictCopy": conflict_summary}
