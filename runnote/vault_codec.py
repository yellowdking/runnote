"""Stateless Markdown/HTML conversion, note search ranking, and backup archive helpers for RunNote."""

from __future__ import annotations

import base64
import binascii
import copy
import hashlib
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
from .sync_room_bridge import sanitize_text_note_embeds_and_body
from .templates import DEFAULT_NOTEBOOKS

KIND_HISTORY = 5
KIND_SYNC_STATE = 6

DEFAULT_OCR_PORT = 18620
SORT_STEP = 1000.0
SORT_REBALANCE_EPS = 1e-4

VALID_NOTE_TYPES = {"text", "sketch", "mindmap", "topology"}
TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,96}$")
ASSET_HEX_RE = re.compile(r"[a-f0-9]{64}")
_MD_INLINE_ASSET_RE = re.compile(r"!\[[^\]]*\]\(asset://[a-f0-9]{64}\)", re.IGNORECASE)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_iso_to_epoch(iso_str: Any) -> int | None:
    s = str(iso_str or "").strip()
    if not s:
        return None
    try:
        if s.endswith("Z") or s.endswith("z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except (ValueError, TypeError, OSError):
        return None


def resolve_app_dir() -> Path:
    """Return the portable program directory (beside exe when frozen, else project root)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def resolve_data_dir(custom_dir: str | Path | None = None) -> Path:
    """Resolve portable RunNoteConfig (Windows/Linux) or ~/Library/Application Support/RunNote (macOS)."""
    if custom_dir:
        return Path(custom_dir).resolve()
    env_dir = os.environ.get("RUNNOTE_DATA_DIR")
    if env_dir:
        return Path(env_dir).resolve()
    if sys.platform == "darwin":
        return (Path.home() / "Library" / "Application Support" / "RunNote").resolve()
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
    raw = canonical_json_str(
        {
            "type": str(note.get("type") or "text"),
            "title": (note.get("title") or "").strip(),
            "tags": sorted(
                unicodedata.normalize("NFC", str(t).strip())
                for t in (note.get("tags") or [])
                if str(t).strip()
            ),
            "content": note.get("content"),
        }
    )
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
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "\\" and i + 1 < n and s[i + 1] == "|":
            buf.append("|")
            i += 2
            continue
        if ch == "|":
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
        left = c.startswith(":")
        right = c.endswith(":")
        if left and right:
            aligns.append("center")
        elif left:
            aligns.append("left")
        elif right:
            aligns.append("right")
        else:
            aligns.append(None)
    return aligns


def parse_image_alt_meta(raw_alt: str) -> tuple[str, int, str]:
    s = (raw_alt or "").strip()
    if "|" not in s:
        return (s or "图片"), 100, "none"
    base, meta = s.rsplit("|", 1)
    w_val: int | None = None
    wrap_val = "none"
    matched = False
    for token in meta.split(","):
        tok = token.strip().lower()
        if tok.startswith("w=") and tok[2:].isdigit():
            w_val = max(20, min(100, int(tok[2:])))
            matched = True
        elif tok.startswith("wrap=") and tok[5:] in ("none", "left", "right"):
            wrap_val = tok[5:]
            matched = True
    if not matched:
        return (s or "图片"), 100, "none"
    eff_w = w_val if w_val is not None else (45 if wrap_val in ("left", "right") else 100)
    return (base.strip() or "图片"), eff_w, wrap_val


def format_image_alt_meta(base_alt: str, width: int = 100, wrap: str = "none") -> str:
    clean_base = (base_alt or "").split("|")[0].replace("]", "").strip() or "图片"
    w = max(20, min(100, int(width or 100)))
    wr = wrap if wrap in ("left", "right") else "none"
    parts: list[str] = []
    if w != 100:
        parts.append(f"w={w}")
    if wr != "none":
        parts.append(f"wrap={wr}")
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
        esc = html.escape(text)
        esc = re.sub(r"`([^`]+)`", r"<code>\1</code>", esc)
        esc = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", esc)
        esc = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", esc)
        esc = re.sub(r"==([^=]+)==", r"<mark>\1</mark>", esc)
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

        m_img = re.match(r"^!\[([^\]]*)\]\(asset://([a-fA-F0-9]{64})\)$", stripped)
        if m_img:
            _close_list()
            base_alt, img_w, img_wrap = parse_image_alt_meta(m_img.group(1))
            alt_esc = html.escape(base_alt, quote=True)
            aid = m_img.group(2).lower()
            wrap_attr = f' data-wrap="{img_wrap}"' if img_wrap in ("left", "right") else ""
            out.append(
                f'<figure class="rn-image-block" contenteditable="false" data-asset-id="{aid}" data-width="{img_w}"{wrap_attr}>'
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


def _inline_html_to_md(fragment: str) -> str:
    s = fragment
    s = re.sub(r"<(?:strong|b)[^>]*>(.*?)</(?:strong|b)>", r"**\1**", s, flags=re.IGNORECASE | re.DOTALL)
    s = re.sub(r"<(?:em|i)[^>]*>(.*?)</(?:em|i)>", r"*\1*", s, flags=re.IGNORECASE | re.DOTALL)
    s = re.sub(r"<code[^>]*>(.*?)</code>", r"`\1`", s, flags=re.IGNORECASE | re.DOTALL)
    s = re.sub(r"<mark[^>]*>(.*?)</mark>", r"==\1==", s, flags=re.IGNORECASE | re.DOTALL)
    return html.unescape(TAG_RE.sub("", s)).strip()


def _html_table_to_md(table_inner: str) -> str:
    tr_matches = re.findall(r"<tr[^>]*>(.*?)</tr>", table_inner, flags=re.IGNORECASE | re.DOTALL)
    if not tr_matches:
        return ""
    parsed_rows: list[list[str]] = []
    parsed_aligns: list[list[str | None]] = []
    for tr_html in tr_matches:
        cell_matches = re.findall(
            r"<(?:th|td)([^>]*)>(.*?)</(?:th|td)>",
            tr_html,
            flags=re.IGNORECASE | re.DOTALL,
        )
        if not cell_matches:
            continue
        row_vals: list[str] = []
        row_aligns: list[str | None] = []
        for attrs, cell_inner in cell_matches:
            m_al = re.search(r'\balign\s*=\s*["\']?(left|center|right)["\']?', attrs, flags=re.IGNORECASE)
            if not m_al:
                m_al = re.search(r"text-align\s*:\s*(left|center|right)", attrs, flags=re.IGNORECASE)
            row_aligns.append(m_al.group(1).lower() if m_al else None)
            cleaned_inner = re.sub(r"<br\s*/?>", " ", cell_inner, flags=re.IGNORECASE)
            md_cell = _inline_html_to_md(cleaned_inner)
            md_cell = re.sub(r"[\r\n]+", " ", md_cell)
            md_cell = re.sub(r"\s+", " ", md_cell).strip().replace("|", r"\|")
            row_vals.append(md_cell)
        parsed_rows.append(row_vals)
        parsed_aligns.append(row_aligns)

    if not parsed_rows:
        return ""
    col_count = max(len(r) for r in parsed_rows)
    if col_count == 0:
        return ""

    hdr = parsed_rows[0] + [""] * (col_count - len(parsed_rows[0]))
    hdr_al = parsed_aligns[0] + [None] * (col_count - len(parsed_aligns[0]))
    delims: list[str] = []
    for al in hdr_al:
        if al == "left":
            delims.append(":---")
        elif al == "center":
            delims.append(":---:")
        elif al == "right":
            delims.append("---:")
        else:
            delims.append("---")

    out_lines = [
        "| " + " | ".join(hdr) + " |",
        "| " + " | ".join(delims) + " |",
    ]
    for row in parsed_rows[1:]:
        padded = row + [""] * (col_count - len(row))
        out_lines.append("| " + " | ".join(padded) + " |")
    return "\n".join(out_lines)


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
            lambda m, p=prefix: f"\n{p} {_strip_html(m.group(1))}\n",
            s,
            flags=re.IGNORECASE | re.DOTALL,
        )
    s = re.sub(
        r"<blockquote[^>]*>(.*?)</blockquote>",
        lambda m: "\n> " + _strip_html(m.group(1)) + "\n",
        s,
        flags=re.IGNORECASE | re.DOTALL,
    )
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
    def _figure_to_md(m: re.Match) -> str:
        full_fig = m.group(0)
        aid = m.group(1).lower()
        m_w = re.search(r'data-width=["\'](\d+)["\']', full_fig, re.IGNORECASE)
        m_wr = re.search(r'data-wrap=["\'](none|left|right)["\']', full_fig, re.IGNORECASE)
        m_alt = re.search(r'<img[^>]*\balt=["\']([^"\']*)["\']', full_fig, re.IGNORECASE)
        _, parsed_w, parsed_wr = parse_image_alt_meta(html.unescape(m_alt.group(1)) if m_alt else "image")
        w = int(m_w.group(1)) if m_w else parsed_w
        wr = m_wr.group(1).lower() if m_wr else parsed_wr
        return f"\n![{format_image_alt_meta('image', w, wr)}](asset://{aid})\n"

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
        sanitized = sanitize_text_note_embeds_and_body(content if isinstance(content, dict) else {}, markdown_to_html)
        raw_plain = _strip_html(sanitized.get("html", "")) or str(sanitized.get("markdown") or "").strip()
        plain = WS_RE.sub(" ", _MD_INLINE_ASSET_RE.sub(" ", raw_plain)).strip()
        if plain:
            parts.append(plain)
        diagrams = sanitized.get("embeds") or []
        for emb in diagrams:
            if isinstance(emb, dict) and emb.get("title"):
                parts.append(str(emb["title"]))
        combined_refs = f"{sanitized.get('html', '')}\n{sanitized.get('markdown', '')}"
        img_assets = set(ASSET_HEX_RE.findall(combined_refs.lower()))
        if plain:
            excerpt = plain[:96]
        elif img_assets:
            excerpt = f"[图片 · {len(img_assets)}张]"
        elif diagrams:
            excerpt = f"[关联图示 · {len(diagrams)}]"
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
    is_trashed = bool(note.get("trashed", False))
    trashed_at = str(note.get("trashedAt") or "").strip() or None if is_trashed else None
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
        "excerpt": excerpt,
        "searchText": search_text,
        "ocrText": (prev_ocr_text or "")[:4000],
    }


def public_summary(entry: dict[str, Any]) -> dict[str, Any]:
    is_trashed = bool(entry.get("trashed", False))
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
        "excerpt": entry.get("excerpt", ""),
    }
    if is_trashed and entry.get("trashedAt"):
        out["trashedAt"] = str(entry["trashedAt"])
    return out


def default_config() -> dict[str, Any]:
    return {
        "theme": "light",
        "idleLockMin": 0,
        "sidebarCollapsed": False,
        "notebooks": copy.deepcopy(DEFAULT_NOTEBOOKS),
        "lastNoteId": None,
        "minimizeToTray": False,
        "quickCaptureHotkey": "Ctrl+Alt+N",
        "windowWidth": 1280,
        "windowHeight": 820,
        "ocr": {
            "mode": "builtin",
            "host": "",
            "port": DEFAULT_OCR_PORT,
            "autoIndex": True,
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
    if not raw_bytes:
        raise ValueError("图片数据为空")
    asset_id = hashlib.sha256(raw_bytes).hexdigest()
    asset_path = assets_dir / f"{asset_id}.rna"
    if not asset_path.is_file():
        meta_prefix = json.dumps({"mime": detected_mime}, separators=(",", ":")).encode("utf-8")
        payload = len(meta_prefix).to_bytes(4, "big") + meta_prefix + raw_bytes
        blob = encrypt_envelope(payload, dek, kind=KIND_ASSET, file_id=asset_id, compress=False)
        atomic_write_bytes(asset_path, blob)
    return asset_id, detected_mime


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
) -> int:
    if not assets_dir.is_dir():
        return 0
    asset_files = {
        p.stem: p
        for p in assets_dir.glob("*.rna")
        if re.match(r"^[a-f0-9]{64}$", p.stem)
    }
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

    removed = 0
    for aid, path in asset_files.items():
        if aid not in referenced:
            try:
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


def stage_parcel_files_for_send(
    vault: Any,
    note_id: str,
    *,
    asset_ids: list[str],
    mime_to_ext: dict[str, str],
    origin_device_id: str = "",
    origin_platform: str = "windows",
) -> tuple[Path, Path, list[tuple[Path, str]], dict[str, Any]]:
    import tempfile

    note = vault.get_note(note_id)
    export_note = json.loads(json.dumps(note, ensure_ascii=False))
    export_note["schemaVersion"] = 2

    if export_note.get("type") == "text":
        content = export_note.get("content") if isinstance(export_note.get("content"), dict) else {}
        if content.get("html") and not content.get("markdown"):
            content["markdown"] = html_to_markdown(str(content.get("html") or ""))
        export_note["content"] = content

    stage_dir = Path(tempfile.mkdtemp(prefix=f"RunNote_send_{os.getpid()}_"))
    try:
        os.chmod(stage_dir, 0o700)
    except OSError:
        pass

    note_file = stage_dir / "note.json"
    note_file.write_text(json.dumps(export_note, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    file_specs: list[tuple[Path, str]] = [(note_file, "note")]
    asset_metas: list[dict[str, str]] = []

    for idx, aid in enumerate(asset_ids):
        try:
            data_url, mime = vault.get_asset(aid)
        except Exception:
            continue
        b64_part = data_url.split(",", 1)[1] if "," in data_url else data_url
        raw_bytes = base64.b64decode(b64_part)
        ext = mime_to_ext.get((mime or "").lower(), ".bin")
        fname = f"asset_{idx}_{aid[:12]}{ext}"
        apath = stage_dir / fname
        apath.write_bytes(raw_bytes)
        file_specs.append((apath, "asset"))
        asset_metas.append(
            {
                "assetId": aid,
                "sha256": aid,
                "mime": mime or "application/octet-stream",
                "fileName": fname,
            }
        )

    ocr_text = ""
    if hasattr(vault, "get_note_ocr_text"):
        try:
            ocr_text = str(vault.get_note_ocr_text(note_id) or "")
        except Exception:
            ocr_text = ""
    elif hasattr(vault, "_index") and isinstance(vault._index, dict):
        ocr_text = str((vault._index.get(note_id) or {}).get("ocrText") or "")

    sync_meta = note.get("syncMeta") if isinstance(note.get("syncMeta"), dict) else {}
    local_hash = compute_note_content_hash(note)
    content_hash = compute_note_content_hash(export_note)
    rev = max(1, int(sync_meta.get("rev") or 1))
    base_hash = str(sync_meta.get("baseHash") or "")
    ocr_asset_ids = list(sync_meta.get("ocrAssetIds") or [])

    inline_meta = {
        "schemaVersion": 2,
        "format": 2,
        "noteId": str(note.get("id") or ""),
        "title": str(note.get("title") or "未命名笔记")[:120],
        "noteType": str(note.get("type") or "text"),
        "rev": rev,
        "contentHash": content_hash,
        "localContentHash": local_hash,
        "baseHash": base_hash,
        "sortOrder": float(note.get("sortOrder", 0.0)),
        "originDeviceId": origin_device_id,
        "originPlatform": origin_platform,
        "updatedAt": str(note.get("updatedAt") or ""),
        "assetCount": len(asset_metas),
        "assets": asset_metas,
        "ocrText": ocr_text[:4000],
        "ocrAssetIds": ocr_asset_ids,
    }
    meta_file = stage_dir / "meta.json"
    meta_file.write_text(json.dumps(inline_meta, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return stage_dir, meta_file, file_specs, inline_meta


def import_pulled_parcel_into_vault(
    vault: Any,
    manifest: Any,
    files: list[str],
    *,
    ext_to_mime: dict[str, str],
) -> list[dict[str, Any]]:
    if not isinstance(manifest, dict):
        return []
    inline = manifest.get("inline_payload") if isinstance(manifest.get("inline_payload"), dict) else {}
    blobs_meta = manifest.get("blobs") if isinstance(manifest.get("blobs"), list) else []
    sender = manifest.get("sender") if isinstance(manifest.get("sender"), dict) else {}

    mime_by_name: dict[str, str] = {}
    for am in inline.get("assets") or []:
        if isinstance(am, dict) and am.get("fileName"):
            mime_by_name[str(am["fileName"])] = str(am.get("mime") or "application/octet-stream")
    for bm in blobs_meta:
        if isinstance(bm, dict) and bm.get("name") and bm.get("mime"):
            mime_by_name.setdefault(str(bm["name"]), str(bm["mime"]))

    note_payload: dict[str, Any] | None = None
    asset_files: list[Path] = []

    for fstr in files or []:
        fpath = Path(fstr)
        if not fpath.is_file():
            continue
        fname = fpath.name
        if note_payload is None and (fname == "note.json" or (fname.startswith("note_") and fname.endswith(".json"))):
            try:
                parsed = json.loads(fpath.read_text(encoding="utf-8"))
                if isinstance(parsed, dict) and ("content" in parsed or "title" in parsed):
                    note_payload = parsed
                    continue
            except Exception:
                pass
        asset_files.append(fpath)

    for af in asset_files:
        raw = af.read_bytes()
        mime = mime_by_name.get(af.name) or ext_to_mime.get(af.suffix.lower(), "application/octet-stream")
        data_url = f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"
        vault.save_asset(data_url, mime=mime)

    if note_payload is None:
        if isinstance(inline.get("note"), dict):
            note_payload = inline["note"]
        elif isinstance(inline.get("text"), str):
            text_body = inline["text"]
            first_line = next((ln.strip() for ln in text_body.splitlines() if ln.strip()), "")
            title = str(inline.get("title") or first_line[:36] or "同步笔记")
            escaped_body = html.escape(text_body).replace("\r\n", "\n").replace("\n", "<br>")
            note_payload = {
                "type": "text",
                "title": title,
                "content": {"html": f"<p>{escaped_body}</p>", "markdown": text_body, "embeds": []},
            }
        else:
            return []

    sender_id = str(sender.get("device_id") or inline.get("originDeviceId") or "").strip()
    sender_label = str(sender.get("label") or "已配对设备").strip()
    sender_platform = str(sender.get("platform") or inline.get("originPlatform") or "").strip()

    if hasattr(vault, "apply_incoming_sync_note"):
        merge_res = vault.apply_incoming_sync_note(
            note_payload,
            sender_id=sender_id,
            sender_label=sender_label,
            sender_platform=sender_platform,
            incoming_meta=inline,
            snapshot_cb=getattr(vault, "create_note_snapshot", None),
        )
        summary = merge_res["summary"]
        item: dict[str, Any] = {
            "id": summary["id"],
            "title": summary["title"],
            "type": summary["type"],
            "action": merge_res.get("action", "updated"),
            "summary": summary,
        }
        if merge_res.get("conflictCopy"):
            item["conflictCopy"] = merge_res["conflictCopy"]
        return [item]

    note_id = str(note_payload.get("id") or "").strip()
    if note_id:
        try:
            vault.get_note(note_id)
            if hasattr(vault, "create_note_snapshot"):
                vault.create_note_snapshot(note_id, label="同步前")
        except Exception:
            pass
        _, summary = vault.save_note(note_payload)
    else:
        _, summary = vault.create_note(note_payload)
    imported_ocr = str(inline.get("ocrText") or note_payload.get("ocrText") or "").strip()
    if imported_ocr and hasattr(vault, "update_note_ocr_text"):
        try:
            vault.update_note_ocr_text(summary["id"], imported_ocr, append=False)
        except Exception:
            pass
    return [{"id": summary["id"], "title": summary["title"], "type": summary["type"], "action": "updated"}]


def purge_expired_trash_in_vault(
    vault: Any,
    dek: bytes,
    *,
    retention_days: int = 30,
    now_sec: float | None = None,
) -> tuple[int, bool]:
    """Purge trashed notes older than `retention_days` and backfill missing `trashedAt` with `utc_now_iso()`."""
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
            # Legacy soft-deleted note without trashedAt: start 30-day countdown from first scan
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
            # Clock rollback guard: skip safely
            continue
        if elapsed >= cutoff_sec:
            npath = vault._note_path(note_id)
            if npath.is_file():
                npath.unlink(missing_ok=True)
            hdir = vault._note_history_dir(note_id)
            if hdir.is_dir():
                shutil.rmtree(hdir, ignore_errors=True)
            vault._last_snapshot_meta.pop(note_id, None)
            vault._index.pop(note_id, None)
            purged += 1
            index_dirty = True

    return purged, index_dirty


def empty_all_trash_in_vault(vault: Any) -> int:
    """Permanently remove all trashed notes and their history directories."""
    import shutil

    removed = 0
    for note_id, entry in list(vault._index.items()):
        if not bool(entry.get("trashed", False)):
            continue
        npath = vault._note_path(note_id)
        if npath.is_file():
            npath.unlink(missing_ok=True)
        hdir = vault._note_history_dir(note_id)
        if hdir.is_dir():
            shutil.rmtree(hdir, ignore_errors=True)
        vault._last_snapshot_meta.pop(note_id, None)
        vault._index.pop(note_id, None)
        removed += 1
    return removed


def mutate_peer_meta_in_vault(
    vault: Any,
    dek: bytes,
    peer_id: str,
    *,
    new_label: str | None = None,
    clear_autopush: bool = False,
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
        if changed:
            note["syncMeta"] = sync_meta
            atomic_write_bytes(npath, encrypt_json(note, dek, kind=KIND_NOTE, file_id=note_id))
            prev_ocr = str(entry.get("ocrText", ""))
            vault._index[note_id] = make_index_entry(note, prev_ocr_text=prev_ocr)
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
        }
        created["syncMeta"] = {
            "rev": inc_rev,
            "contentHash": saved_hash,
            "baseHash": saved_hash,
            "lastModifiedBy": peer_key,
            "ocrAssetIds": list(dict.fromkeys(inc_ocr_aids)),
            "peers": {peer_key: peer_record},
        }
        atomic_write_bytes(vault._note_path(note_id), encrypt_json(created, dek, kind=KIND_NOTE, file_id=note_id))
        vault._index[note_id] = make_index_entry(created, prev_ocr_text=inc_ocr_text)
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
        merged_sync["ocrAssetIds"] = list(dict.fromkeys([*local_sync["ocrAssetIds"], *inc_ocr_aids]))
        merged_note["syncMeta"] = merged_sync

        atomic_write_bytes(vault._note_path(note_id), encrypt_json(merged_note, dek, kind=KIND_NOTE, file_id=note_id))
        prev_ocr = str((vault._index.get(note_id) or {}).get("ocrText", ""))
        vault._index[note_id] = make_index_entry(merged_note, prev_ocr_text=inc_ocr_text or prev_ocr)
        vault._persist_index()
        summary = vault.record_note_synced(
            note_id, peer_key, sender_label, sender_platform,
            synced_hash=saved_hash, peer_last_hash=inc_hash, synced_rev=merged_sync["rev"],
        )
        return {"action": "updated", "note": vault.get_note(note_id), "summary": summary}

    if snapshot_cb is not None:
        snapshot_cb(note_id, label="冲突前")
    else:
        vault._write_history_snapshot(local_note, label="冲突前", auto=True)
    local_ts = str(local_note.get("updatedAt") or "")
    inc_ts = str(inc.get("updatedAt") or "")
    if inc_ts >= local_ts:
        copy_payload = {
            "type": local_note["type"],
            "title": f"{local_note.get('title', '未命名笔记')}（冲突副本）",
            "notebookId": local_note.get("notebookId"),
            "tags": list(local_note.get("tags") or []),
            "pinned": False,
            "sortOrder": float(local_note.get("sortOrder", 0.0)) + 1.0,
            "content": copy.deepcopy(local_note.get("content")),
            "conflictOf": note_id,
            "ocrText": str((vault._index.get(note_id) or {}).get("ocrText", "")),
        }
        _, conflict_summary = vault.create_note(copy_payload)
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
        atomic_write_bytes(vault._note_path(note_id), encrypt_json(main_note, dek, kind=KIND_NOTE, file_id=note_id))
        vault._index[note_id] = make_index_entry(main_note, prev_ocr_text=inc_ocr_text)
        vault._persist_index()
        main_summary = vault.record_note_synced(
            note_id, peer_key, sender_label, sender_platform,
            synced_hash=saved_hash, peer_last_hash=inc_hash, synced_rev=main_sync["rev"],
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
        synced_hash=inc_hash, peer_last_hash=inc_hash, synced_rev=inc_rev,
    )
    return {"action": "conflict", "note": vault.get_note(note_id), "summary": main_summary, "conflictCopy": conflict_summary}
