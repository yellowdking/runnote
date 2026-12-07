"""Layout-aware OCR: editable table reconstruction & math formula recognition (`runnote/domains/ocr_layout_api.py`)."""

from __future__ import annotations

import contextlib
import html as html_lib
import io
import re
import threading
import time
from typing import Any

from .diag import _decode_data_url, _err, diag_logger

_SUPERSCRIPT_MAP = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿ", "0123456789+-=()n")
_SUBSCRIPT_MAP = str.maketrans("₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎", "0123456789+-=()")
_SUPERSCRIPT_RE = re.compile(r"([⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿ]+)")
_SUBSCRIPT_RE = re.compile(r"([₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎]+)")

_GREEK_LATEX_MAP: dict[str, str] = {
    "α": r"\alpha", "β": r"\beta", "γ": r"\gamma", "δ": r"\delta", "ε": r"\epsilon",
    "ζ": r"\zeta", "η": r"\eta", "θ": r"\theta", "λ": r"\lambda", "μ": r"\mu",
    "π": r"\pi", "ρ": r"\rho", "σ": r"\sigma", "τ": r"\tau", "φ": r"\phi",
    "χ": r"\chi", "ψ": r"\psi", "ω": r"\omega", "Δ": r"\Delta", "Σ": r"\Sigma",
    "Π": r"\Pi", "Ω": r"\Omega", "Φ": r"\Phi", "Θ": r"\Theta", "Λ": r"\Lambda",
}
_SYMBOL_LATEX_MAP: dict[str, str] = {
    "∑": r"\sum", "∫": r"\int", "≤": r"\le", "≥": r"\ge", "≠": r"\ne",
    "±": r"\pm", "×": r"\times", "÷": r"\div", "≈": r"\approx", "∞": r"\infty",
    "∂": r"\partial", "∇": r"\nabla", "∈": r"\in", "∉": r"\notin", "⊆": r"\subseteq",
    "→": r"\to", "⇒": r"\Rightarrow", "⇔": r"\Leftrightarrow",
}
_MATH_SIGNAL_RE = re.compile(
    r"[∑∫√≤≥≠±×÷≈∞∂∇∈∉⊆⁰¹²³⁴⁵⁶⁷⁸⁹₀₁₂₃₄₅₆₇₈₉α-ωΑ-Ω]"
    r"|\b[A-Za-z]\s*\^\s*\{?[0-9A-Za-z+-]+\}?"
    r"|(?:^|[\s(=+\-])[A-Za-z0-9()+^\-]+\s*/\s*[A-Za-z0-9()+^\-]+(?=\s*[=+\-≤≥<>]|$)"
)
_EQUATION_EQ_RE = re.compile(r"[A-Za-z0-9)\]}⁰¹²³⁴⁵⁶⁷⁸⁹₀₁₂₃₄₅₆₇₈₉]\s*[=≤≥≠≈]\s*[-+√(A-Za-z0-9]")
_DATE_OR_URL_SLASH_RE = re.compile(r"(?:https?://|\b\d{4}/\d{1,2}(?:/\d{1,2})?\b)", re.IGNORECASE)
_PAREN_FRAC_RE = re.compile(r"\(([^()]+)\)\s*/\s*\(([^()]+)\)")
_LEFT_PAREN_FRAC_RE = re.compile(r"\(([^()]+)\)\s*/\s*([A-Za-z0-9_{}^]+)")
_RIGHT_PAREN_FRAC_RE = re.compile(r"([A-Za-z0-9_{}^]+)\s*/\s*\(([^()]+)\)")
_SIMPLE_FRAC_RE = re.compile(r"(?<![/\w])([A-Za-z0-9]+(?:\^\{[^}]+\}|_\{[^}]+\})?)\s*/\s*([A-Za-z0-9]+(?:\^\{[^}]+\}|_\{[^}]+\})?)(?![/\w])")


def is_math_formula_text(text: str) -> bool:
    """Heuristic detector for mathematical expressions and scientific equations."""
    s = (text or "").strip()
    if not s or len(s) > 220 or _DATE_OR_URL_SLASH_RE.search(s):
        return False
    if _MATH_SIGNAL_RE.search(s):
        return True
    if _EQUATION_EQ_RE.search(s) and any(op in s for op in ("+", "-", "*", "/", "^", "=")):
        cjk_cnt = sum(1 for ch in s if "\u4e00" <= ch <= "\u9fff")
        if cjk_cnt <= max(2, len(s) // 5):
            return True
    return False


def formula_to_latex(raw_text: str, *, display: bool = False) -> str:
    """Convert Unicode/ASCII mathematical expression into clean LaTeX (`$...$` or `$$...$$`)."""
    s = (raw_text or "").strip()
    if not s:
        return ""
    if (s.startswith("$$") and s.endswith("$$")) or (s.startswith("$") and s.endswith("$")):
        return s

    s = _SUPERSCRIPT_RE.sub(lambda m: "^{" + m.group(1).translate(_SUPERSCRIPT_MAP) + "}", s)
    s = _SUBSCRIPT_RE.sub(lambda m: "_{" + m.group(1).translate(_SUBSCRIPT_MAP) + "}", s)
    s = re.sub(r"\^\s*([0-9A-Za-z]{2,})", r"^{\1}", s)
    s = re.sub(r"√\s*\(([^()]+)\)", r"\\sqrt{\1}", s)
    s = re.sub(r"√\s*([A-Za-z0-9]+(?:\^\{[^}]+\})?)", r"\\sqrt{\1}", s)

    has_eq_ctx = any(ch in s for ch in ("=", "≤", "≥", "≠", "≈", "+", "-", "∑", "∫", "^", "_"))
    if not _DATE_OR_URL_SLASH_RE.search(s):
        s = _PAREN_FRAC_RE.sub(r"\\frac{\1}{\2}", s)
        s = _LEFT_PAREN_FRAC_RE.sub(r"\\frac{\1}{\2}", s)
        s = _RIGHT_PAREN_FRAC_RE.sub(r"\\frac{\1}{\2}", s)
        if has_eq_ctx:
            s = _SIMPLE_FRAC_RE.sub(r"\\frac{\1}{\2}", s)

    for sym, cmd in _GREEK_LATEX_MAP.items():
        if sym in s:
            s = re.sub(rf"{re.escape(sym)}(?=[A-Za-z])", lambda _m, c=cmd: f"{c} ", s)
            s = s.replace(sym, cmd)
    for sym, cmd in _SYMBOL_LATEX_MAP.items():
        if sym in s:
            s = re.sub(rf"{re.escape(sym)}(?=[A-Za-z])", lambda _m, c=cmd: f"{c} ", s)
            s = s.replace(sym, cmd)

    s = re.sub(r"\s+", " ", s).strip()
    return f"$${s}$$" if display else f"${s}$"


def _detect_ruled_separators(image_bytes: bytes | None) -> tuple[list[float], list[float]]:
    """Detect normalized (`0..1`) vertical & horizontal grid rule positions via Pillow/NumPy."""
    if not image_bytes:
        return [], []
    try:
        from PIL import Image  # type: ignore

        with Image.open(io.BytesIO(image_bytes)) as im:
            gray = im.convert("L")
            w, h = gray.size
            if w < 24 or h < 24:
                return [], []
            scale = min(1.0, 640.0 / max(w, h))
            sw, sh = max(16, int(round(w * scale))), max(16, int(round(h * scale)))
            if (sw, sh) != (w, h):
                gray = gray.resize((sw, sh))
            raw = gray.tobytes()
    except Exception:
        return [], []

    mean_lum = sum(raw) / max(1, len(raw))
    dark_bg = mean_lum < 110
    thresh = int(mean_lum + 34) if dark_bg else int(mean_lum - 34)

    def _cluster_1d(coords: list[float], min_gap: float = 0.035) -> list[float]:
        if not coords:
            return []
        groups: list[list[float]] = [[coords[0]]]
        for c in coords[1:]:
            if c - groups[-1][-1] <= min_gap:
                groups[-1].append(c)
            else:
                groups.append([c])
        return [round(sum(g) / len(g), 4) for g in groups]

    v_hits: list[float] = []
    h_hits: list[float] = []
    min_h_span = int(sh * 0.35)
    min_w_span = int(sw * 0.35)
    for x in range(2, sw - 2):
        cnt = sum(1 for y in range(sh) if (raw[y * sw + x] > thresh if dark_bg else raw[y * sw + x] < thresh))
        if cnt >= min_h_span:
            v_hits.append(x / sw)
    for y in range(2, sh - 2):
        row_off = y * sw
        cnt = sum(1 for x in range(sw) if (raw[row_off + x] > thresh if dark_bg else raw[row_off + x] < thresh))
        if cnt >= min_w_span:
            h_hits.append(y / sh)
    return _cluster_1d(v_hits), _cluster_1d(h_hits)


def _normalize_boxes_coords(raw_boxes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    valid: list[dict[str, Any]] = []
    max_r, max_b = 1.0, 1.0
    for b in raw_boxes or []:
        if not isinstance(b, dict):
            continue
        txt = str(b.get("text") or "").strip()
        if not txt:
            continue
        x, y = float(b.get("x", 0.0)), float(b.get("y", 0.0))
        w, h = max(0.005, float(b.get("w", 0.05))), max(0.005, float(b.get("h", 0.03)))
        max_r = max(max_r, x + w)
        max_b = max(max_b, y + h)
        valid.append({"text": txt, "x": x, "y": y, "w": w, "h": h})
    if not valid:
        return []
    is_px = max_r > 1.5 or max_b > 1.5
    scale_x = max_r if is_px else 1.0
    scale_y = max_b if is_px else 1.0
    out: list[dict[str, Any]] = []
    for b in valid:
        nx, ny = b["x"] / scale_x, b["y"] / scale_y
        nw, nh = b["w"] / scale_x, b["h"] / scale_y
        # Split explicit multi-space / tab / pipe delimited cells inside a single OCR line box
        parts = [p.strip() for p in re.split(r"\t+|\s{3,}|\s+\|\s+", b["text"]) if p.strip()]
        if len(parts) >= 2:
            seg_w = nw / len(parts)
            for idx, part in enumerate(parts):
                out.append({"text": part, "x": nx + idx * seg_w, "y": ny, "w": seg_w * 0.9, "h": nh})
        else:
            out.append({"text": b["text"], "x": nx, "y": ny, "w": nw, "h": nh})
    return out


def _group_boxes_into_rows(boxes: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    sorted_b = sorted(boxes, key=lambda b: (b["y"] + b["h"] * 0.5, b["x"]))
    rows: list[list[dict[str, Any]]] = []
    for b in sorted_b:
        cy = b["y"] + b["h"] * 0.5
        placed = False
        for row in rows:
            r_cy = sum(it["y"] + it["h"] * 0.5 for it in row) / len(row)
            r_h = max(it["h"] for it in row)
            if abs(cy - r_cy) <= max(r_h, b["h"]) * 0.6:
                row.append(b)
                placed = True
                break
        if not placed:
            rows.append([b])
    for r in rows:
        r.sort(key=lambda it: it["x"])
    rows.sort(key=lambda r: sum(it["y"] for it in r) / len(r))
    return rows


def _cluster_columns_and_build_grid(
    table_rows: list[list[dict[str, Any]]],
    v_rules: list[float],
) -> list[list[str]]:
    internal_v = [v for v in v_rules if 0.06 < v < 0.94]
    # Collect horizontal intervals of cells across all candidate rows
    intervals = sorted(
        [(b["x"], b["x"] + b["w"], b["x"] + b["w"] * 0.5) for r in table_rows for b in r],
        key=lambda t: t[0],
    )
    if not intervals:
        return []

    if len(internal_v) >= 1 and len(internal_v) <= 12:
        # Check if vertical rule separators cleanly partition cells
        bounds = [0.0, *internal_v, 1.01]
        used_cols = set()
        for _x0, _x1, cx in intervals:
            for ci in range(len(bounds) - 1):
                if bounds[ci] <= cx < bounds[ci + 1]:
                    used_cols.add(ci)
                    break
        if len(used_cols) >= 2:
            active_cols = sorted(used_cols)
            grid: list[list[str]] = []
            for r in table_rows:
                row_cells = [""] * len(active_cols)
                for b in r:
                    cx = b["x"] + b["w"] * 0.5
                    best_ci = min(range(len(active_cols)), key=lambda idx: abs(cx - 0.5 * (bounds[active_cols[idx]] + bounds[active_cols[idx] + 1])))
                    row_cells[best_ci] = f"{row_cells[best_ci]} {b['text']}".strip() if row_cells[best_ci] else b["text"]
                grid.append(row_cells)
            return grid

    # Anchor clustering by horizontal x-interval overlap / center proximity
    clusters: list[tuple[float, float, list[float]]] = []
    for x0, x1, cx in intervals:
        best_idx = -1
        best_score = -1.0
        for idx, (c0, c1, centers) in enumerate(clusters):
            overlap = min(x1, c1) - max(x0, c0)
            mean_c = sum(centers) / len(centers)
            if overlap > 0.002 or abs(cx - mean_c) <= 0.065:
                score = overlap - abs(cx - mean_c)
                if best_idx < 0 or score > best_score:
                    best_idx, best_score = idx, score
        if best_idx >= 0:
            c0, c1, centers = clusters[best_idx]
            clusters[best_idx] = (min(c0, x0), max(c1, x1), [*centers, cx])
        else:
            clusters.append((x0, x1, [cx]))

    clusters.sort(key=lambda c: sum(c[2]) / len(c[2]))
    if len(clusters) < 2:
        return []
    col_centers = [sum(c[2]) / len(c[2]) for c in clusters]
    grid_out: list[list[str]] = []
    for r in table_rows:
        row_cells = [""] * len(col_centers)
        for b in r:
            cx = b["x"] + b["w"] * 0.5
            ci = min(range(len(col_centers)), key=lambda idx: abs(cx - col_centers[idx]))
            row_cells[ci] = f"{row_cells[ci]} {b['text']}".strip() if row_cells[ci] else b["text"]
        grid_out.append(row_cells)
    return grid_out


def _render_table_html_and_md(grid: list[list[str]]) -> tuple[str, str]:
    if len(grid) < 2 or not grid[0] or len(grid[0]) < 2:
        return "", ""
    n_cols = len(grid[0])
    # Drop completely empty columns
    keep_cols = [ci for ci in range(n_cols) if any(ci < len(r) and r[ci].strip() for r in grid)]
    if len(keep_cols) < 2:
        return "", ""
    norm_grid = [[(r[ci].strip() if ci < len(r) else "") for ci in keep_cols] for r in grid]

    def _cell_html(val: str) -> str:
        if is_math_formula_text(val):
            return html_lib.escape(formula_to_latex(val, display=False))
        return html_lib.escape(val)

    head = norm_grid[0]
    body = norm_grid[1:]
    ths = "".join(f"<th>{_cell_html(c)}</th>" for c in head)
    trs = "".join("<tr>" + "".join(f"<td>{_cell_html(c)}</td>" for c in r) + "</tr>" for r in body)
    table_html = f'<table class="rn-table"><thead><tr>{ths}</tr></thead><tbody>{trs}</tbody></table>'

    def _esc_md(val: str) -> str:
        s = formula_to_latex(val, display=False) if is_math_formula_text(val) else val
        return s.replace("|", r"\|").replace("\n", " ").strip()

    md_lines = [
        "| " + " | ".join(_esc_md(c) for c in head) + " |",
        "| " + " | ".join("---" for _ in head) + " |",
        *("| " + " | ".join(_esc_md(c) for c in r) + " |" for r in body),
    ]
    return table_html, "\n".join(md_lines)


def reconstruct_table_and_formulas(
    boxes: list[dict[str, Any]],
    image_bytes: bytes | None = None,
) -> dict[str, Any]:
    """Reconstruct bordered/borderless tables and math formulas from 2D OCR bounding boxes."""
    norm_boxes = _normalize_boxes_coords(boxes or [])
    if not norm_boxes:
        return {
            "hasTable": False,
            "tableHtml": "",
            "tableMarkdown": "",
            "formulas": [],
            "text": "",
            "richHtml": "",
        }
    from .ocr_smart_format import proofread_ocr_line

    for b in norm_boxes:
        if b["text"] and not is_math_formula_text(b["text"]):
            b["text"] = proofread_ocr_line(b["text"])

    v_rules, _h_rules = _detect_ruled_separators(image_bytes)
    rows = _group_boxes_into_rows(norm_boxes)

    # Detect contiguous multi-column spans (>= 2 rows with >= 2 cells)
    best_span: tuple[int, int] | None = None
    cur_start = -1
    for idx, r in enumerate(rows):
        if len(r) >= 2:
            if cur_start < 0:
                cur_start = idx
        else:
            if cur_start >= 0 and idx - cur_start >= 2:
                if best_span is None or (idx - cur_start) > (best_span[1] - best_span[0]):
                    best_span = (cur_start, idx)
            cur_start = -1
    if cur_start >= 0 and len(rows) - cur_start >= 2:
        if best_span is None or (len(rows) - cur_start) > (best_span[1] - best_span[0]):
            best_span = (cur_start, len(rows))

    table_html, table_md = "", ""
    has_table = False
    t_start, t_end = (-1, -1)
    if best_span is not None:
        grid = _cluster_columns_and_build_grid(rows[best_span[0] : best_span[1]], v_rules)
        table_html, table_md = _render_table_html_and_md(grid)
        if table_html:
            has_table = True
            t_start, t_end = best_span

    formulas: list[dict[str, Any]] = []
    plain_lines: list[str] = []
    rich_blocks: list[str] = []
    inserted_table = False

    for idx, r in enumerate(rows):
        row_text = "  ".join(b["text"] for b in r).strip()
        if plain_lines or row_text:
            plain_lines.append(row_text)
        if has_table and t_start <= idx < t_end:
            if not inserted_table:
                rich_blocks.append(table_html)
                inserted_table = True
            for b in r:
                if is_math_formula_text(b["text"]):
                    ltx = formula_to_latex(b["text"], display=False)
                    formulas.append({"raw": b["text"], "latex": ltx, "display": False})
            continue

        line_str = " ".join(b["text"] for b in r).strip()
        if not line_str:
            continue
        if is_math_formula_text(line_str):
            ltx = formula_to_latex(line_str, display=True)
            formulas.append({"raw": line_str, "latex": ltx, "display": True})
            rich_blocks.append(f'<p class="rn-formula">{html_lib.escape(ltx)}</p>')
        else:
            rich_blocks.append(f"<p>{html_lib.escape(line_str)}</p>")

    return {
        "hasTable": has_table,
        "tableHtml": table_html,
        "tableMarkdown": table_md,
        "formulas": formulas,
        "text": "\n".join(plain_lines).strip(),
        "richHtml": "".join(rich_blocks),
    }


class OcrLayoutApiMixin:
    """Structured OCR endpoint reconstructing editable tables and LaTeX formulas."""

    _vault: Any
    _lock: threading.RLock

    def ocr_recognize_structured(self, asset_id: str = "", data_url: str = "") -> dict[str, Any]:
        """Recognize image layout into editable `<table class="rn-table">`, Markdown table, and formulas."""
        from .offline_ai import offline_ocr_recognize_bytes

        t0 = time.monotonic()
        raw_bytes = b""
        mime = "image/png"
        aid = str(asset_id or "").strip().lower()
        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")
            if aid:
                try:
                    raw_bytes, mime = self._vault.get_asset_bytes(aid)
                except FileNotFoundError:
                    return _err("找不到图片资源", code="NOT_FOUND")
                except Exception as exc:
                    return _err(f"读取图片失败：{exc}", code="ASSET_ERROR")

        if not raw_bytes:
            if not data_url:
                return _err("图片数据无效", code="INVALID_ARGUMENT")
            try:
                raw_bytes, mime = _decode_data_url(data_url)
            except Exception as exc:
                return _err(f"图片数据无效：{exc}", code="INVALID_ARGUMENT")

        try:
            ocr_res = offline_ocr_recognize_bytes(raw_bytes, mime_type=mime, fmt="markdown", want_structured=True)
        except TypeError:
            ocr_res = offline_ocr_recognize_bytes(raw_bytes, mime_type=mime)
        if not ocr_res.get("ok") and hasattr(self, "_ocr_recognize_bytes_and_index"):
            with contextlib.suppress(Exception):
                fallback_res = self._ocr_recognize_bytes_and_index(raw_bytes, mime, update_index=False, fmt="markdown")
                if fallback_res.get("ok"):
                    ocr_res = fallback_res

        if not ocr_res.get("ok"):
            return _err(str(ocr_res.get("error") or "识别失败"), code=str(ocr_res.get("code") or "OCR_ERROR"))

        nn_struct = ocr_res.get("structured") if isinstance(ocr_res.get("structured"), dict) else None
        if nn_struct is not None and (nn_struct.get("hasTable") or nn_struct.get("formulas")):
            structured = {
                "hasTable": bool(nn_struct.get("hasTable")),
                "tableHtml": str(nn_struct.get("tableHtml") or ""),
                "tableMarkdown": str(nn_struct.get("tableMarkdown") or ""),
                "formulas": list(nn_struct.get("formulas") or []),
                "text": str(nn_struct.get("text") or ocr_res.get("plainText") or ocr_res.get("text") or "").strip(),
                "richHtml": str(nn_struct.get("richHtml") or ""),
            }
        else:
            raw_boxes = list(ocr_res.get("boxes") or [])
            if not raw_boxes:
                src_txt = str(ocr_res.get("plainText") or ocr_res.get("text") or "")
                raw_lines = ocr_res.get("lines") or [ln for ln in src_txt.splitlines() if ln.strip()]
                n_l = max(1, len(raw_lines))
                for idx, item in enumerate(raw_lines):
                    txt = str(item.get("text") if isinstance(item, dict) else item).strip()
                    if txt:
                        raw_boxes.append({"text": txt, "x": 0.05, "y": (idx + 0.5) / (n_l + 1), "w": 0.9, "h": 0.6 / (n_l + 1)})
            structured = reconstruct_table_and_formulas(raw_boxes, image_bytes=raw_bytes)
            if nn_struct is not None and not structured["hasTable"] and nn_struct.get("richHtml"):
                structured["text"] = str(nn_struct.get("text") or structured["text"]).strip()
                structured["richHtml"] = str(nn_struct["richHtml"])
        if not structured["text"] and ocr_res.get("text"):
            structured["text"] = str(ocr_res["text"]).strip()
        if not structured["richHtml"] and structured["text"]:
            structured["richHtml"] = "".join(f"<p>{html_lib.escape(ln)}</p>" for ln in structured["text"].splitlines() if ln.strip())

        diag_logger.record(
            "OCR",
            "OCR-LAYOUT_OK",
            "ocr_recognize_structured",
            ok=True,
            duration_ms=(time.monotonic() - t0) * 1000.0,
            detail=f"table={structured['hasTable']},formulas={len(structured['formulas'])}",
        )
        return {"ok": True, **structured}
