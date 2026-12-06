"""PDF multi-zone preview, lossless sub-PDF batching, cross-page stitching, and perspective math (`runnote/pdf_tools.py`).

Uses `pypdfium2` + Python stdlib (`zlib`, `struct`, `math`) with ZERO `Pillow` or `numpy` dependencies.
Never holds idle `PdfDocument` handles open across RPC calls so Windows files are never locked.
"""

from __future__ import annotations

import base64
import io
import math
import os
import re
import secrets
import struct
import sys
import tempfile
import threading
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

__all__ = [
    "MAX_BATCH_BYTES",
    "MAX_BATCH_PAGES",
    "MAX_PDF_OPEN_BYTES",
    "PDF_SPOOL_THRESHOLD_BYTES",
    "PDF_TEMP_PREFIX",
    "NormalizedRect",
    "PdfSessionManager",
    "compose_merged_zones",
    "compute_heckbert_homography",
    "crop_rgb_buffer_to_png",
    "dedupe_headers",
    "encode_rgb_png",
    "extract_pdf_text",
    "filter_footers",
    "format_page_spec_unreserved",
    "is_bare_page_number",
    "order_quad_clockwise",
    "parse_page_selection",
    "recover_physical_aspect_ratio",
    "stitch_text_pages",
]

MAX_BATCH_PAGES = 10
MAX_BATCH_BYTES = int(9.5 * 1024 * 1024)
MAX_SINGLE_SUBPDF_BYTES = 14 * 1024 * 1024
MAX_PDF_OPEN_BYTES = 256 * 1024 * 1024
PDF_SPOOL_THRESHOLD_BYTES = 4 * 1024 * 1024
PDF_TEMP_PREFIX = "RunNote_pdf_"
_ZERO_WIPE_BUF = b"\x00" * 65536

_SENTENCE_END_CHARS = set("。！？；：.!?;:”’）)】』]|")
_BLOCK_START_RE = re.compile(
    r"^(?:[\u3000]{2,}|[ \t]{4,}|\t+|#{1,6}\s+|[-*+•·]\s+|\>\s*|\||```|(?:\(?\d{1,3}\)?[.)、]|[一二三四五六七八九十百]+[、.])\s*)"
)
_BARE_PAGE_RE = re.compile(
    r"^\s*[-—–_·•]?\s*(?:(?:第\s*)?\d{1,5}(?:\s*/\s*\d{1,5})?(?:\s*页)?|[pP]\.?\s*\d{1,5}|[ivxlcdmIVXLCDM]{1,8})\s*[-—–_·•]?\s*$"
)
_CJK_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af]")


@dataclass(frozen=True)
class NormalizedRect:
    """Visual upright top-left normalized `[0..1]` box."""

    x: float
    y: float
    w: float
    h: float

    @classmethod
    def from_any(cls, val: Any) -> NormalizedRect | None:
        if val is None:
            return None
        if isinstance(val, NormalizedRect):
            x, y, w, h = val.x, val.y, val.w, val.h
        elif isinstance(val, dict):
            try:
                x = float(val.get("x", 0.0))
                y = float(val.get("y", 0.0))
                w = float(val.get("w", val.get("width", 0.0)))
                h = float(val.get("h", val.get("height", 0.0)))
            except (TypeError, ValueError):
                return None
        elif isinstance(val, (list, tuple)) and len(val) == 4:
            try:
                x, y, w, h = (float(v) for v in val)
            except (TypeError, ValueError):
                return None
        else:
            return None

        if not all(math.isfinite(v) for v in (x, y, w, h)):
            return None
        cx = max(0.0, min(0.999, x))
        cy = max(0.0, min(0.999, y))
        cw = max(0.001, min(1.0 - cx, w))
        ch = max(0.001, min(1.0 - cy, h))
        if cw <= 0.001 or ch <= 0.001:
            return None
        return cls(cx, cy, cw, ch)

    def mirrored_horizontally(self) -> NormalizedRect:
        mx = max(0.0, min(1.0 - self.w, 1.0 - self.x - self.w))
        return NormalizedRect(mx, self.y, self.w, self.h)

    def effective_for_page(
        self,
        page_1based: int,
        mirror_even: bool = False,
        *,
        is_landscape_foldout: bool = False,
    ) -> NormalizedRect:
        if mirror_even and (page_1based % 2 == 0) and not is_landscape_foldout:
            return self.mirrored_horizontally()
        return self

    def to_query_token(self) -> str:
        """RFC-3986 unreserved `x_y_w_h` token (`[0-9._]` only)."""
        return f"{self.x:.4f}_{self.y:.4f}_{self.w:.4f}_{self.h:.4f}"


# ---- Perspective Homography & Zhang-He Aspect Ratio Reference Math ----


def order_quad_clockwise(
    pts: list[tuple[float, float]],
) -> list[tuple[float, float]]:
    """Sort 4 `(x, y)` points clockwise around centroid and rotate so `TL` minimizes `x + y`."""
    if len(pts) != 4:
        raise ValueError("Quad requires 4 points")
    cx = sum(p[0] for p in pts) / 4.0
    cy = sum(p[1] for p in pts) / 4.0
    ordered = sorted(pts, key=lambda p: math.atan2(p[1] - cy, p[0] - cx))
    tl_idx = min(range(4), key=lambda i: ordered[i][0] + ordered[i][1])
    return ordered[tl_idx:] + ordered[:tl_idx]


def is_quad_convex(
    pts: list[tuple[float, float]],
    *,
    min_angle_deg: float = 20.0,
    max_angle_deg: float = 165.0,
) -> bool:
    if len(pts) != 4:
        return False
    signs: list[int] = []
    for i in range(4):
        x0, y0 = pts[i]
        x1, y1 = pts[(i + 1) % 4]
        x2, y2 = pts[(i + 2) % 4]
        vx1, vy1 = x1 - x0, y1 - y0
        vx2, vy2 = x2 - x1, y2 - y1
        len1 = math.hypot(vx1, vy1)
        len2 = math.hypot(vx2, vy2)
        if len1 < 1e-6 or len2 < 1e-6:
            return False
        cross = vx1 * vy2 - vy1 * vx2
        if abs(cross) < 1e-9:
            return False
        signs.append(1 if cross > 0 else -1)
        # Interior angle at p1 between (-v1) and (v2)
        dot = (-vx1 * vx2 + -vy1 * vy2) / (len1 * len2)
        dot = max(-1.0, min(1.0, dot))
        ang = math.degrees(math.acos(dot))
        if ang < min_angle_deg or ang > max_angle_deg:
            return False
    return len(set(signs)) == 1


def compute_heckbert_homography(
    quad_px: list[tuple[float, float]],
) -> tuple[float, float, float, float, float, float, float, float]:
    """Closed-form `3x3` homography `(a, b, c, d, e, f, g, h)` mapping `(u, v) in [0,1]^2 -> (x, y)`.

    `quad_px` is `[TL, TR, BR, BL]` in source pixel coordinates.
    `x = (a*u + b*v + c) / (g*u + h*v + 1)`
    `y = (d*u + e*v + f) / (g*u + h*v + 1)`
    """
    (x0, y0), (x1, y1), (x2, y2), (x3, y3) = quad_px
    dx1 = x1 - x2
    dx2 = x3 - x2
    sx = x0 - x1 + x2 - x3
    dy1 = y1 - y2
    dy2 = y3 - y2
    sy = y0 - y1 + y2 - y3

    det = dx1 * dy2 - dx2 * dy1
    if abs(det) < 1e-9:
        g = 0.0
        h = 0.0
    else:
        g = (sx * dy2 - sy * dx2) / det
        h = (dx1 * sy - dy1 * sx) / det

    a = x1 - x0 + g * x1
    b = x3 - x0 + h * x3
    c = x0
    d = y1 - y0 + g * y1
    e = y3 - y0 + h * y3
    f = y0
    return (a, b, c, d, e, f, g, h)


def recover_physical_aspect_ratio(
    quad_px: list[tuple[float, float]],
    img_w: float,
    img_h: float,
    *,
    preset: str = "auto",
) -> float:
    """Zhang & He (2007) single-view planar rectangle `W / H` recovery with 1-VP focal fallback."""
    (x0, y0), (x1, y1), (x2, y2), (x3, y3) = quad_px
    top_w = math.hypot(x1 - x0, y1 - y0)
    bot_w = math.hypot(x2 - x3, y2 - y3)
    left_h = math.hypot(x3 - x0, y3 - y0)
    right_h = math.hypot(x2 - x1, y2 - y1)
    euclid_ratio = max(top_w + bot_w, 1e-3) / max(left_h + right_h, 1e-3)

    p = (preset or "auto").strip().lower()
    if p == "16:9":
        return 16.0 / 9.0
    if p == "4:3":
        return 4.0 / 3.0
    if p == "a4":
        return (1.0 / math.sqrt(2.0)) if euclid_ratio < 1.0 else math.sqrt(2.0)

    if img_w <= 1 or img_h <= 1:
        return max(0.15, min(6.5, euclid_ratio))

    cx, cy = img_w * 0.5, img_h * 0.5
    # m1 = TL, m2 = TR, m3 = BL, m4 = BR
    m1 = (x0 - cx, y0 - cy, 1.0)
    m2 = (x1 - cx, y1 - cy, 1.0)
    m3 = (x3 - cx, y3 - cy, 1.0)
    m4 = (x2 - cx, y2 - cy, 1.0)

    def _cross(u: tuple[float, float, float], v: tuple[float, float, float]) -> tuple[float, float, float]:
        return (
            u[1] * v[2] - u[2] * v[1],
            u[2] * v[0] - u[0] * v[2],
            u[0] * v[1] - u[1] * v[0],
        )

    def _dot(u: tuple[float, float, float], v: tuple[float, float, float]) -> float:
        return u[0] * v[0] + u[1] * v[1] + u[2] * v[2]

    denom2 = _dot(_cross(m2, m4), m3)
    denom3 = _dot(_cross(m3, m4), m2)
    if abs(denom2) < 1e-9 or abs(denom3) < 1e-9:
        return max(0.15, min(6.5, euclid_ratio))

    k2 = _dot(_cross(m1, m4), m3) / denom2
    k3 = _dot(_cross(m1, m4), m2) / denom3
    if k2 <= 0.05 or k3 <= 0.05:
        return max(0.15, min(6.5, euclid_ratio))
    n2 = (k2 * m2[0] - m1[0], k2 * m2[1] - m1[1], k2 * m2[2] - m1[2])
    n3 = (k3 * m3[0] - m1[0], k3 * m3[1] - m1[1], k3 * m3[2] - m1[2])

    diag = math.hypot(img_w, img_h)
    f0 = 0.78 * max(img_w, img_h)
    f_sq = f0 * f0
    if abs(n2[2] * n3[2]) > 1e-6:
        f_cand_sq = -(n2[0] * n3[0] + n2[1] * n3[1]) / (n2[2] * n3[2])
        if f_cand_sq > 0.0:
            f_cand = math.sqrt(f_cand_sq)
            if 0.45 * diag <= f_cand <= 2.8 * diag:
                f_sq = f_cand_sq

    num = n2[0] * n2[0] + n2[1] * n2[1] + f_sq * n2[2] * n2[2]
    den = n3[0] * n3[0] + n3[1] * n3[1] + f_sq * n3[2] * n3[2]
    if num <= 1e-9 or den <= 1e-9:
        return max(0.15, min(6.5, euclid_ratio))
    ratio = math.sqrt(num / den)
    if not math.isfinite(ratio):
        return max(0.15, min(6.5, euclid_ratio))
    return max(0.15, min(6.5, ratio))


# ---- Stdlib RGB -> PNG Encoder (Zero Pillow / numpy) ----


def _png_chunk(tag: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)


def encode_rgb_png(rgb_bytes: bytes | memoryview, width: int, height: int, stride: int = 0) -> bytes:
    """Encode 24-bit RGB buffer into standard PNG bytes using stdlib `zlib`."""
    w = int(width)
    h = int(height)
    if w <= 0 or h <= 0:
        raise ValueError("Invalid PNG dimensions")
    row_len = w * 3
    eff_stride = int(stride) if stride else row_len
    mv = memoryview(rgb_bytes)
    if len(mv) < (h - 1) * eff_stride + row_len:
        raise ValueError("RGB buffer shorter than dimensions")

    scanlines = b"".join(b"\x00" + bytes(mv[y * eff_stride : y * eff_stride + row_len]) for y in range(h))
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    idat = zlib.compress(scanlines, level=1)
    return b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", idat) + _png_chunk(b"IEND", b"")


def crop_rgb_buffer_to_png(
    rgb_bytes: bytes | memoryview,
    width: int,
    height: int,
    stride: int,
    rect: NormalizedRect,
) -> bytes:
    """Crop normalized `rect` out of an RGB bitmap and return PNG bytes."""
    x0 = max(0, min(width - 1, int(round(rect.x * width))))
    y0 = max(0, min(height - 1, int(round(rect.y * height))))
    x1 = max(x0 + 1, min(width, int(round((rect.x + rect.w) * width))))
    y1 = max(y0 + 1, min(height, int(round((rect.y + rect.h) * height))))
    cw = x1 - x0
    ch = y1 - y0
    eff_stride = stride if stride else width * 3
    mv = memoryview(rgb_bytes)
    sub_rows = b"".join(
        b"\x00" + bytes(mv[y * eff_stride + x0 * 3 : y * eff_stride + x1 * 3])
        for y in range(y0, y1)
    )
    ihdr = struct.pack(">IIBBBBB", cw, ch, 8, 2, 0, 0, 0)
    idat = zlib.compress(sub_rows, level=1)
    return b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", idat) + _png_chunk(b"IEND", b"")


# ---- Page Range Parsing, Query Tokens & Cross-Page Stitching ----


def parse_page_selection(spec: str | None, total_pages: int) -> list[int]:
    """Parse 1-based page specification (`''`, `'all'`, `'1-15, 18'`, `'2-5_8'`) into sorted unique pages."""
    if total_pages <= 0:
        raise ValueError("PDF 无有效页面")
    s = (spec or "").strip()
    if not s or s.lower() in ("all", "全部", "*"):
        return list(range(1, total_pages + 1))

    normalized = s.replace("，", ",").replace("、", ",").replace(";", ",").replace("_", ",")
    normalized = normalized.replace("~", "-").replace("–", "-").replace("—", "-")
    pages: set[int] = set()
    for raw_part in normalized.split(","):
        tok = raw_part.strip()
        if not tok:
            continue
        if "-" in tok:
            pieces = tok.split("-")
            if len(pieces) != 2 or not pieces[0].strip().isdigit() or not pieces[1].strip().isdigit():
                raise ValueError("页码范围无效")
            a = int(pieces[0].strip())
            b = int(pieces[1].strip())
            if a > b:
                a, b = b, a
            if a < 1 or b > total_pages:
                raise ValueError(f"页码超出范围（共 {total_pages} 页）")
            pages.update(range(a, b + 1))
        else:
            if not tok.isdigit():
                raise ValueError("页码范围无效")
            p = int(tok)
            if p < 1 or p > total_pages:
                raise ValueError(f"页码超出范围（共 {total_pages} 页）")
            pages.add(p)

    if not pages:
        raise ValueError("页码范围无效")
    return sorted(pages)


def format_page_spec_unreserved(pages_1based: list[int]) -> str:
    """Format sorted 1-based page numbers into RFC-3986 unreserved `1-5_8_10-12`."""
    if not pages_1based:
        return ""
    nums = sorted(set(int(p) for p in pages_1based if int(p) >= 1))
    if not nums:
        return ""
    spans: list[str] = []
    start = prev = nums[0]
    for p in nums[1:]:
        if p == prev + 1:
            prev = p
        else:
            spans.append(f"{start}-{prev}" if prev > start else str(start))
            start = prev = p
    spans.append(f"{start}-{prev}" if prev > start else str(start))
    return "_".join(spans)


def _visual_char_len(line: str) -> float:
    total = 0.0
    for ch in line:
        total += 2.0 if ord(ch) > 0x2E7F else 1.0
    return total


def _should_join_across_page(prev_page_text: str, next_page_text: str) -> bool:
    prev_lines = [ln.rstrip() for ln in prev_page_text.splitlines() if ln.strip()]
    next_lines = [ln for ln in next_page_text.splitlines() if ln.strip()]
    if not prev_lines or not next_lines:
        return False

    last_ln = prev_lines[-1].strip()
    first_ln_raw = next_lines[0]
    first_ln = first_ln_raw.strip()
    if not last_ln or not first_ln:
        return False
    if last_ln[-1] in _SENTENCE_END_CHARS:
        return False
    if last_ln.startswith(("#", "|", "```", ">")) or _BLOCK_START_RE.match(first_ln_raw):
        return False

    lengths = sorted(_visual_char_len(ln.strip()) for ln in prev_lines if ln.strip())
    if len(lengths) >= 3:
        med = lengths[len(lengths) // 2]
        if med > 10.0 and _visual_char_len(last_ln) < 0.72 * med:
            return False
    return True


def _join_two_lines(left_text: str, right_text: str) -> str:
    l_stripped = left_text.rstrip()
    r_stripped = right_text.lstrip()
    if not l_stripped:
        return r_stripped
    if not r_stripped:
        return l_stripped
    # English end-of-line hyphenation (`algo-\nrithm` -> `algorithm`)
    if len(l_stripped) >= 2 and l_stripped[-1] == "-" and l_stripped[-2].isascii() and l_stripped[-2].isalpha() and r_stripped[0].isascii() and r_stripped[0].islower():
        return l_stripped[:-1] + r_stripped
    last_ch = l_stripped[-1]
    first_ch = r_stripped[0]
    if _CJK_RE.match(last_ch) or _CJK_RE.match(first_ch):
        return l_stripped + r_stripped
    return l_stripped + " " + r_stripped


def stitch_text_pages(page_items: list[tuple[int, str]]) -> str:
    """Stitch `(orig_page_1based, page_text)` items continuously ONLY when `p_next == p_prev + 1`."""
    non_empty = [
        (int(p), (txt or "").replace("\r\n", "\n").strip("\n").rstrip())
        for p, txt in page_items
        if (txt or "").strip()
    ]
    if not non_empty:
        return ""
    acc_text = non_empty[0][1]
    prev_p = non_empty[0][0]
    prev_page_txt = non_empty[0][1]
    for cur_p, cur_txt in non_empty[1:]:
        if cur_p == prev_p + 1 and _should_join_across_page(prev_page_txt, cur_txt):
            acc_text = _join_two_lines(acc_text, cur_txt)
        else:
            acc_text = acc_text.rstrip() + "\n\n" + cur_txt.lstrip("\n")
        prev_p = cur_p
        prev_page_txt = cur_txt
    return acc_text.strip("\n").rstrip()


def is_bare_page_number(text: str) -> bool:
    s = (text or "").strip()
    if not s:
        return True
    lines = [ln.strip() for ln in s.splitlines() if ln.strip()]
    if not lines:
        return True
    return all(bool(_BARE_PAGE_RE.match(ln)) for ln in lines)


def _normalize_header_key(text: str, page_num: int = 0, *, keep_leading_num: bool = False) -> str:
    # Strip leading/trailing running page numbers while preserving titles like "Chapter 3" or "3 传输层"
    s = re.sub(r"\s+", " ", (text or "").strip())
    if not keep_leading_num:
        m_lead = re.match(r"^(\d{1,5})\s+(.+)$", s)
        if m_lead and not re.match(r"^(?:章|节|篇|部分|讲|课|单元|附录)", m_lead.group(2)):
            s = m_lead.group(2)
    m_trail = re.match(r"^(.+?)\s+(\d{1,5})$", s)
    if m_trail and not re.search(r"\b(?:chapter|chap|section|sec|part|vol|no|unit|lesson)\.?$", m_trail.group(1), re.IGNORECASE):
        if page_num <= 0 or abs(int(m_trail.group(2)) - page_num) <= 30 or len(m_trail.group(1)) >= 4:
            s = m_trail.group(1)
    return s.strip()


def dedupe_headers(header_items: list[tuple[int, str]]) -> tuple[str, list[str]]:
    """Deduplicate consecutive repeated headers into `[P1-15] 标题` and `> 标题（P1-15）`."""
    cleaned_list: list[tuple[int, str]] = []
    lead_nums: dict[int, str] = {}
    for p, raw in header_items:
        cleaned = re.sub(r"\s+", " ", (raw or "").strip())
        if not cleaned or is_bare_page_number(cleaned):
            continue
        pi = int(p)
        cleaned_list.append((pi, cleaned))
        m_lead = re.match(r"^(\d{1,5})\s+\S+", cleaned)
        if m_lead:
            lead_nums[pi] = m_lead.group(1)

    spans: list[list[Any]] = []  # [start_p, end_p, key, display]
    for pi, cleaned in cleaned_list:
        cur_lead = lead_nums.get(pi)
        same_adj_lead = bool(cur_lead and (lead_nums.get(pi - 1) == cur_lead or lead_nums.get(pi + 1) == cur_lead))
        key = _normalize_header_key(cleaned, pi, keep_leading_num=same_adj_lead) or cleaned
        if spans and spans[-1][2] == key and pi == spans[-1][1] + 1:
            spans[-1][1] = pi
        else:
            spans.append([pi, pi, key, key])

    plain_lines: list[str] = []
    quote_lines: list[str] = []
    for sp, ep, _key, disp in spans:
        pr = f"P{sp}-{ep}" if ep > sp else f"P{sp}"
        plain_lines.append(f"[{pr}] {disp}")
        quote_lines.append(f"> {disp}（{pr}）")
    return "\n".join(plain_lines), quote_lines


def filter_footers(footer_items: list[tuple[int, str]]) -> str:
    """Filter out bare page-number footers while tagging real footnotes with `[P3] ...`."""
    out: list[str] = []
    for p, raw in footer_items:
        lines = [ln.strip() for ln in (raw or "").splitlines() if ln.strip() and not is_bare_page_number(ln)]
        if not lines:
            continue
        joined = " ".join(lines)
        out.append(f"[P{int(p)}] {joined}")
    return "\n".join(out)


def compose_merged_zones(
    main_text: str,
    main_md: str,
    header_quotes: list[str],
    footer_text: str,
) -> dict[str, str]:
    """Build `merged` `{text, markdown}` combining deduplicated headers, stitched main, and real footers."""
    hdr_block_md = "\n".join(header_quotes).strip()
    hdr_block_txt = "\n".join(q.lstrip("> ").strip() for q in header_quotes).strip()
    ftr_clean = (footer_text or "").strip()

    parts_txt: list[str] = []
    parts_md: list[str] = []
    if hdr_block_txt:
        parts_txt.append(hdr_block_txt)
        parts_md.append(hdr_block_md)
    if (main_text or "").strip():
        parts_txt.append(main_text.strip())
    if (main_md or main_text or "").strip():
        parts_md.append((main_md or main_text).strip())
    if ftr_clean:
        parts_txt.append(ftr_clean)
        parts_md.append("---\n\n" + ftr_clean)
    return {
        "text": "\n\n".join(parts_txt).strip(),
        "markdown": "\n\n".join(parts_md).strip(),
    }


# ---- Lock-Free / Zero-Leak PDF Session Manager ----


@dataclass
class _PdfSession:
    session_id: str
    file_name: str
    page_count: int
    page_sizes: list[tuple[float, float]]
    file_path: Path | None = None
    raw_bytes: bytes | None = None
    owns_temp_file: bool = False
    active_refs: int = 0
    closed: bool = False


@dataclass
class _PdfJobState:
    job_id: str
    cancelled: threading.Event = field(default_factory=threading.Event)
    done_pages: int = 0
    total_pages: int = 0
    status: str = "running"


class PdfSessionManager:
    """Manages desktop PDF preview & multi-zone batch extraction without holding open OS file locks."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: dict[str, _PdfSession] = {}
        self._jobs: dict[str, _PdfJobState] = {}

    def _open_pdfium_doc(self, sess: _PdfSession):
        import pypdfium2 as pdfium

        if sess.raw_bytes is not None:
            return pdfium.PdfDocument(sess.raw_bytes)
        if sess.file_path is not None and sess.file_path.is_file():
            return pdfium.PdfDocument(str(sess.file_path))
        raise FileNotFoundError("PDF 文件不存在或已关闭")

    def open_file(self, path: str | Path) -> dict[str, Any]:
        p = Path(path)
        if not p.is_file():
            raise FileNotFoundError("找不到该 PDF 文件")
        if p.stat().st_size > MAX_PDF_OPEN_BYTES:
            raise ValueError("PDF 文件过大（上限 256 MB）")

        import pypdfium2 as pdfium

        doc = pdfium.PdfDocument(str(p))
        try:
            page_count = len(doc)
            if page_count <= 0:
                raise ValueError("PDF 无有效页面")
            sizes = [tuple(float(v) for v in doc.get_page_size(i)) for i in range(page_count)]
        finally:
            doc.close()

        sid = secrets.token_hex(12)
        sess = _PdfSession(
            session_id=sid,
            file_name=p.name,
            page_count=page_count,
            page_sizes=sizes,
            file_path=p,
            raw_bytes=None,
        )
        evicted_paths: list[Path] = []
        with self._lock:
            while len(self._sessions) >= 6:
                oldest_id = next(iter(self._sessions))
                p_old = self._cleanup_session_unlocked(oldest_id)
                if p_old is not None:
                    evicted_paths.append(p_old)
            self._sessions[sid] = sess
        for p_old in evicted_paths:
            self._secure_unlink_temp(p_old)

        try:
            first_preview = self.render_page(sid, 1, max_side=1200)
        except Exception:
            self.close_session(sid)
            raise
        return {
            "sessionId": sid,
            "fileName": p.name,
            "pageCount": page_count,
            "firstPage": first_preview,
        }

    @staticmethod
    def _secure_unlink_temp(path: Path | None) -> None:
        if path is None:
            return
        try:
            if path.is_file() and not path.is_symlink():
                sz = min(path.stat().st_size, 64 * 1024 * 1024)
                if sz > 0:
                    with open(path, "r+b") as f:
                        rem = sz
                        while rem > 0:
                            step = min(len(_ZERO_WIPE_BUF), rem)
                            f.write(_ZERO_WIPE_BUF[:step])
                            rem -= step
                        f.flush()
        except OSError:
            pass
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass

    def open_bytes(self, pdf_bytes: bytes, file_name: str = "文档.pdf") -> dict[str, Any]:
        if not pdf_bytes or not bytes(pdf_bytes[:5]).startswith(b"%PDF-"):
            raise ValueError("无效的 PDF 文件")
        if len(pdf_bytes) > MAX_PDF_OPEN_BYTES:
            raise ValueError("PDF 文件过大（上限 256 MB）")

        import pypdfium2 as pdfium

        spooled_path: Path | None = None
        raw_mem: bytes | None = None
        if len(pdf_bytes) > PDF_SPOOL_THRESHOLD_BYTES:
            fd, tmp_name = tempfile.mkstemp(prefix=f"{PDF_TEMP_PREFIX}{os.getpid()}_", suffix=".pdf")
            spooled_path = Path(tmp_name)
            try:
                if sys.platform != "win32":
                    try:
                        os.chmod(spooled_path, 0o600)
                    except OSError:
                        pass
                with os.fdopen(fd, "wb") as f:
                    f.write(pdf_bytes)
            except Exception:
                self._secure_unlink_temp(spooled_path)
                raise
        else:
            raw_mem = bytes(pdf_bytes)

        try:
            doc = pdfium.PdfDocument(str(spooled_path)) if spooled_path is not None else pdfium.PdfDocument(raw_mem)
            try:
                page_count = len(doc)
                if page_count <= 0:
                    raise ValueError("PDF 无有效页面")
                sizes = [tuple(float(v) for v in doc.get_page_size(i)) for i in range(page_count)]
            finally:
                doc.close()
        except Exception:
            self._secure_unlink_temp(spooled_path)
            raise

        sid = secrets.token_hex(12)
        sess = _PdfSession(
            session_id=sid,
            file_name=file_name or "文档.pdf",
            page_count=page_count,
            page_sizes=sizes,
            file_path=spooled_path,
            raw_bytes=raw_mem,
            owns_temp_file=(spooled_path is not None),
        )
        evicted_paths: list[Path] = []
        with self._lock:
            while len(self._sessions) >= 6:
                oldest_id = next(iter(self._sessions))
                p_old = self._cleanup_session_unlocked(oldest_id)
                if p_old is not None:
                    evicted_paths.append(p_old)
            self._sessions[sid] = sess
        for p_old in evicted_paths:
            self._secure_unlink_temp(p_old)

        try:
            first_preview = self.render_page(sid, 1, max_side=1200)
        except Exception:
            self.close_session(sid)
            raise
        return {
            "sessionId": sid,
            "fileName": sess.file_name,
            "pageCount": page_count,
            "firstPage": first_preview,
        }

    def _get_session(self, session_id: str) -> _PdfSession:
        with self._lock:
            sess = self._sessions.get(str(session_id or ""))
            if sess is None or sess.closed:
                raise KeyError("PDF 会话已过期")
        return sess

    def _acquire_session(self, session_id: str) -> _PdfSession:
        with self._lock:
            sess = self._sessions.get(str(session_id or ""))
            if sess is None or sess.closed:
                raise KeyError("PDF 会话已过期")
            sess.active_refs += 1
            return sess

    def _release_session(self, sess: _PdfSession) -> None:
        unlink_path: Path | None = None
        with self._lock:
            sess.active_refs = max(0, sess.active_refs - 1)
            if sess.closed and sess.active_refs == 0 and sess.owns_temp_file and sess.file_path:
                unlink_path = sess.file_path
                sess.file_path = None
        if unlink_path is not None:
            self._secure_unlink_temp(unlink_path)

    def _cleanup_session_unlocked(self, session_id: str) -> Path | None:
        sess = self._sessions.pop(session_id, None)
        if sess is None:
            return None
        sess.closed = True
        if sess.active_refs == 0 and sess.owns_temp_file and sess.file_path:
            p = sess.file_path
            sess.file_path = None
            return p
        return None

    def close_session(self, session_id: str) -> None:
        with self._lock:
            p = self._cleanup_session_unlocked(str(session_id or ""))
        if p is not None:
            self._secure_unlink_temp(p)

    def close_all(self) -> None:
        unlink_paths: list[Path] = []
        with self._lock:
            for j in self._jobs.values():
                j.cancelled.set()
            self._jobs.clear()
            for sid in list(self._sessions.keys()):
                p = self._cleanup_session_unlocked(sid)
                if p is not None:
                    unlink_paths.append(p)
        for p in unlink_paths:
            self._secure_unlink_temp(p)

    def render_page_rgb(self, session_id: str, page_1based: int, max_side: int = 1280) -> tuple[bytes, int, int, int, float, float]:
        """Render 1-based page upright to `(rgb_bytes, width_px, height_px, stride, width_pt, height_pt)`."""
        sess = self._acquire_session(session_id)
        try:
            p_idx = int(page_1based) - 1
            if p_idx < 0 or p_idx >= sess.page_count:
                raise ValueError("页码超出范围")
            clamped_side = max(128, min(4096, int(max_side or 1280)))

            doc = self._open_pdfium_doc(sess)
            try:
                page = doc[p_idx]
                try:
                    w_pt, h_pt = page.get_size()
                    long_pt = max(w_pt, h_pt, 1.0)
                    scale = min(max(0.25, min(4.2, float(clamped_side) / long_pt)), 4096.0 / long_pt)
                    bmp = page.render(scale=scale, rev_byteorder=True)
                    try:
                        raw_rgb = bytes(bmp.buffer)
                        w_px, h_px, stride = int(bmp.width), int(bmp.height), int(bmp.stride)
                    finally:
                        bmp.close()
                finally:
                    page.close()
            finally:
                doc.close()

            return raw_rgb, w_px, h_px, stride, float(w_pt), float(h_pt)
        finally:
            self._release_session(sess)

    def render_page(self, session_id: str, page_1based: int = 1, max_side: int = 1280) -> dict[str, Any]:
        raw_rgb, w_px, h_px, stride, w_pt, h_pt = self.render_page_rgb(session_id, page_1based, max_side=max_side)
        png_bytes = encode_rgb_png(raw_rgb, w_px, h_px, stride)
        return {
            "pageNumber": int(page_1based),
            "widthPx": w_px,
            "heightPx": h_px,
            "widthPt": round(w_pt, 2),
            "heightPt": round(h_pt, 2),
            "dataUrl": "data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii"),
        }

    def build_subpdf_batches(
        self,
        session_id: str,
        pages_1based: list[int],
        *,
        max_pages: int = MAX_BATCH_PAGES,
        max_bytes: int = MAX_BATCH_BYTES,
    ) -> list[tuple[list[int], bytes, str]]:
        """Slice selected 1-based pages into lossless vector sub-PDF batches `(orig_pages, payload_bytes, mime)`.

        If a chunk exceeds `max_bytes`, recursively splits it; if a single page sub-PDF exceeds
        `MAX_SINGLE_SUBPDF_BYTES` (`14 MiB`), falls back to a crisp `2200px` upright PNG for that page.
        """
        sess = self._acquire_session(session_id)
        import pypdfium2 as pdfium

        batches: list[tuple[list[int], bytes, str]] = []
        try:
            doc = self._open_pdfium_doc(sess)
            try:
                def _slice_chunk(chunk_pages: list[int]) -> None:
                    zero_idx = [p - 1 for p in chunk_pages]
                    sub = pdfium.PdfDocument.new()
                    try:
                        sub.import_pages(doc, pages=zero_idx)
                        bio = io.BytesIO()
                        sub.save(bio)
                        sub_bytes = bio.getvalue()
                    finally:
                        sub.close()

                    if len(sub_bytes) <= max_bytes:
                        batches.append((chunk_pages, sub_bytes, "application/pdf"))
                        return
                    if len(chunk_pages) > 1:
                        mid = len(chunk_pages) // 2
                        _slice_chunk(chunk_pages[:mid])
                        _slice_chunk(chunk_pages[mid:])
                        return
                    if len(sub_bytes) <= MAX_SINGLE_SUBPDF_BYTES:
                        batches.append((chunk_pages, sub_bytes, "application/pdf"))
                        return
                    p1 = chunk_pages[0]
                    page = doc[p1 - 1]
                    try:
                        w_pt, h_pt = page.get_size()
                        scale = max(0.5, min(4.0, 2200.0 / max(w_pt, h_pt, 1.0)))
                        bmp = page.render(scale=scale, rev_byteorder=True)
                        try:
                            png_b = encode_rgb_png(bytes(bmp.buffer), int(bmp.width), int(bmp.height), int(bmp.stride))
                        finally:
                            bmp.close()
                    finally:
                        page.close()
                    batches.append((chunk_pages, png_b, "image/png"))

                step = max(1, min(20, int(max_pages)))
                for i in range(0, len(pages_1based), step):
                    _slice_chunk(pages_1based[i : i + step])
            finally:
                doc.close()
        finally:
            self._release_session(sess)

        return batches

    def start_job(self, job_id: str, total_pages: int) -> _PdfJobState:
        jid = str(job_id or "").strip() or secrets.token_hex(8)
        st = _PdfJobState(job_id=jid, total_pages=total_pages)
        with self._lock:
            if len(self._jobs) >= 16:
                finished = [k for k, v in self._jobs.items() if v.status != "running"]
                for k in finished[: max(1, len(self._jobs) - 15)]:
                    self._jobs.pop(k, None)
            self._jobs[jid] = st
        return st

    def get_job(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            st = self._jobs.get(str(job_id or ""))
            if st is None:
                return {"ok": True, "status": "idle", "donePages": 0, "totalPages": 0}
            return {
                "ok": True,
                "jobId": st.job_id,
                "status": st.status,
                "donePages": st.done_pages,
                "totalPages": st.total_pages,
            }

    def cancel_job(self, job_id: str) -> bool:
        with self._lock:
            st = self._jobs.get(str(job_id or ""))
            if st is None:
                return False
            st.cancelled.set()
            st.status = "cancelled"
            return True

    def recognize_zones(
        self,
        session_id: str,
        *,
        host: str,
        port: int,
        z_main: NormalizedRect | None,
        z_header: NormalizedRect | None,
        z_footer: NormalizedRect | None,
        mirror_even: bool = False,
        page_spec: str = "",
        job_id: str = "",
        mode: str = "",
        on_progress: Callable[[int, int], None] | None = None,
    ) -> dict[str, Any]:
        """Execute multi-zone OCR across selected pages using `v0.6.0` `zones_v1` or local crop fallback."""
        from . import ocr_client
        from .domains.offline_ai import offline_ocr_recognize_bytes

        sess = self._get_session(session_id)
        selected_pages = parse_page_selection(page_spec, sess.page_count)
        active_zones = [z for z in (z_main, z_header, z_footer) if z is not None]
        if not active_zones:
            raise ValueError("请至少启用一个识图区域")

        is_offline = str(mode or "").strip().lower() == "offline"
        job = self.start_job(job_id, len(selected_pages))
        caps = set() if is_offline else ocr_client.ocr_capabilities(host, port)
        has_zones_v1 = (not is_offline) and ("zones_v1" in caps)

        # Determine portrait majority for landscape foldout guard
        sel_sizes = [sess.page_sizes[p - 1] for p in selected_pages if 1 <= p <= len(sess.page_sizes)]
        portrait_votes = sum(1 for w, h in sel_sizes if h >= w * 0.95)
        expect_portrait = portrait_votes > (len(sel_sizes) / 2.0)

        main_txt_pages: list[tuple[int, str]] = []
        main_md_pages: list[tuple[int, str]] = []
        header_pages: list[tuple[int, str]] = []
        footer_pages: list[tuple[int, str]] = []

        try:
            if has_zones_v1:
                batches = self.build_subpdf_batches(session_id, selected_pages)
                done_count = 0
                for batch_pages, payload_bytes, mime in batches:
                    if job.cancelled.is_set():
                        job.status = "cancelled"
                        return {"ok": False, "error": "已取消", "code": "CANCELLED", "cancelled": True}

                    pmap_tok = format_page_spec_unreserved(batch_pages)
                    res = ocr_client.ocr_recognize_zones_bytes(
                        payload_bytes,
                        mime=mime,
                        host=host,
                        port=port,
                        page_map=pmap_tok,
                        z_main=z_main.to_query_token() if z_main else "",
                        z_header=z_header.to_query_token() if z_header else "",
                        z_footer=z_footer.to_query_token() if z_footer else "",
                        mirror=mirror_even,
                        include_markdown=(z_main is not None),
                    )
                    if not res.get("ok"):
                        job.status = "failed"
                        return res

                    zones_obj = res.get("zones") if isinstance(res.get("zones"), dict) else {}
                    m_zone = zones_obj.get("main") if isinstance(zones_obj.get("main"), dict) else {}
                    h_zone = zones_obj.get("header") if isinstance(zones_obj.get("header"), dict) else {}
                    f_zone = zones_obj.get("footer") if isinstance(zones_obj.get("footer"), dict) else {}

                    # Prefer per-page array when provided by server; otherwise use batch block anchored at start/end page
                    if isinstance(m_zone.get("pages"), list) and m_zone["pages"]:
                        for item in m_zone["pages"]:
                            if isinstance(item, dict):
                                pn = int(item.get("page") or batch_pages[0])
                                pt = str(item.get("text") or "")
                                pm = str(item.get("markdown") or pt)
                                main_txt_pages.append((pn, pt))
                                main_md_pages.append((pn, pm))
                    elif z_main is not None:
                        b_txt = str(m_zone.get("text") if "text" in m_zone else res.get("text") or "")
                        b_md = str(m_zone.get("markdown") if "markdown" in m_zone else res.get("markdown") or b_txt)
                        # Store under last page of contiguous batch so next batch `batch_pages[-1] + 1` stitches cleanly!
                        anchor_p = batch_pages[-1]
                        main_txt_pages.append((anchor_p, b_txt))
                        main_md_pages.append((anchor_p, b_md))

                    if z_header is not None:
                        if isinstance(h_zone.get("pages"), list) and h_zone["pages"]:
                            for item in h_zone["pages"]:
                                if isinstance(item, dict):
                                    header_pages.append((int(item.get("page") or batch_pages[0]), str(item.get("text") or "")))
                        elif h_zone.get("text"):
                            # Parse `[P1-5] Title` lines returned by server or record per batch pages
                            raw_ht = str(h_zone.get("text") or "")
                            parsed_any = False
                            for ln in raw_ht.splitlines():
                                m = re.match(r"^\[P(\d+)(?:-(\d+))?\]\s*(.+)$", ln.strip())
                                if m:
                                    p_a = int(m.group(1))
                                    p_b = int(m.group(2) or p_a)
                                    for pp in range(p_a, p_b + 1):
                                        header_pages.append((pp, m.group(3)))
                                    parsed_any = True
                            if not parsed_any:
                                for pp in batch_pages:
                                    header_pages.append((pp, raw_ht))

                    if z_footer is not None:
                        if isinstance(f_zone.get("pages"), list) and f_zone["pages"]:
                            for item in f_zone["pages"]:
                                if isinstance(item, dict):
                                    footer_pages.append((int(item.get("page") or batch_pages[0]), str(item.get("text") or "")))
                        elif f_zone.get("text"):
                            raw_ft = str(f_zone.get("text") or "")
                            for ln in raw_ft.splitlines():
                                m = re.match(r"^\[P(\d+)\]\s*(.+)$", ln.strip())
                                if m:
                                    footer_pages.append((int(m.group(1)), m.group(2)))
                                elif ln.strip():
                                    footer_pages.append((batch_pages[0], ln.strip()))

                    done_count += len(batch_pages)
                    job.done_pages = done_count
                    if on_progress:
                        on_progress(done_count, len(selected_pages))
            else:
                # Automatic backward-compatible fallback for older custom v0.5.0 servers:
                # Render upright 2000px RGB bitmap per page and serially crop active zones
                done_count = 0
                for p1 in selected_pages:
                    if job.cancelled.is_set():
                        job.status = "cancelled"
                        return {"ok": False, "error": "已取消", "code": "CANCELLED", "cancelled": True}

                    raw_rgb, w_px, h_px, stride, w_pt, h_pt = self.render_page_rgb(session_id, p1, max_side=2000)
                    is_foldout = expect_portrait and (w_pt > h_pt * 1.05)

                    if z_main is not None:
                        eff_m = z_main.effective_for_page(p1, mirror_even, is_landscape_foldout=is_foldout)
                        crop_png = crop_rgb_buffer_to_png(raw_rgb, w_px, h_px, stride, eff_m)
                        if is_offline:
                            r_txt = offline_ocr_recognize_bytes(crop_png, mime_type="image/png")
                            if not r_txt.get("ok"):
                                job.status = "failed"
                                return r_txt
                            m_txt = m_md = str(r_txt.get("text") or "")
                        else:
                            r_txt = ocr_client.ocr_recognize_bytes(crop_png, mime="image/png", host=host, port=port, fmt="text")
                            if not r_txt.get("ok"):
                                job.status = "failed"
                                return r_txt
                            r_md = ocr_client.ocr_recognize_bytes(crop_png, mime="image/png", host=host, port=port, fmt="markdown")
                            m_txt = str(r_txt.get("text") or "")
                            m_md = str(r_md.get("text") or m_txt) if r_md.get("ok") else m_txt
                        main_txt_pages.append((p1, m_txt))
                        main_md_pages.append((p1, m_md))

                    if z_header is not None:
                        eff_h = z_header.effective_for_page(p1, mirror_even, is_landscape_foldout=is_foldout)
                        crop_h = crop_rgb_buffer_to_png(raw_rgb, w_px, h_px, stride, eff_h)
                        r_h = (
                            offline_ocr_recognize_bytes(crop_h, mime_type="image/png")
                            if is_offline
                            else ocr_client.ocr_recognize_bytes(crop_h, mime="image/png", host=host, port=port, fmt="text")
                        )
                        if not r_h.get("ok"):
                            job.status = "failed"
                            return r_h
                        header_pages.append((p1, str(r_h.get("text") or "")))

                    if z_footer is not None:
                        eff_f = z_footer.effective_for_page(p1, mirror_even, is_landscape_foldout=is_foldout)
                        crop_f = crop_rgb_buffer_to_png(raw_rgb, w_px, h_px, stride, eff_f)
                        r_f = (
                            offline_ocr_recognize_bytes(crop_f, mime_type="image/png")
                            if is_offline
                            else ocr_client.ocr_recognize_bytes(crop_f, mime="image/png", host=host, port=port, fmt="text")
                        )
                        if not r_f.get("ok"):
                            job.status = "failed"
                            return r_f
                        footer_pages.append((p1, str(r_f.get("text") or "")))

                    done_count += 1
                    job.done_pages = done_count
                    if on_progress:
                        on_progress(done_count, len(selected_pages))

            stitched_main_txt = stitch_text_pages(main_txt_pages)
            stitched_main_md = stitch_text_pages(main_md_pages) if main_md_pages else stitched_main_txt
            header_txt, header_quotes = dedupe_headers(header_pages)
            footer_txt = filter_footers(footer_pages)
            merged_pair = compose_merged_zones(stitched_main_txt, stitched_main_md, header_quotes, footer_txt)

            job.status = "completed"
            return {
                "ok": True,
                "processedPages": len(selected_pages),
                "activeZoneCount": len(active_zones),
                "main": {"text": stitched_main_txt, "markdown": stitched_main_md},
                "header": {"text": header_txt, "markdown": "\n".join(header_quotes)},
                "footer": {"text": footer_txt, "markdown": footer_txt},
                "merged": merged_pair,
            }
        finally:
            if job.status == "running":
                job.status = "cancelled" if job.cancelled.is_set() else "failed"


def extract_pdf_text(raw_bytes: bytes, max_chars: int = 8000) -> str:
    """Extract bounded plain text from PDF bytes using pypdfium2 without leaving handles open."""
    from .office_codec import extract_pdf_metadata_and_text

    meta = extract_pdf_metadata_and_text(raw_bytes, max_chars=max(1, int(max_chars or 8000)))
    return str(meta.get("previewText") or "").strip()[: max(1, int(max_chars or 8000))]

