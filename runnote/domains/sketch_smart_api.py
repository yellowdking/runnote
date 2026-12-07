"""Sketch freehand shape beautification (`图形规整`) & handwriting OCR (`手写转文字`) (`runnote/domains/sketch_smart_api.py`)."""

from __future__ import annotations

import contextlib
import copy
import io
import math
import threading
import time
from typing import Any

from .diag import _decode_data_url, _err, diag_logger


def _extract_xy_p(raw_points: Any) -> tuple[list[tuple[float, float]], float]:
    pts: list[tuple[float, float]] = []
    pressures: list[float] = []
    for pt in raw_points or []:
        if isinstance(pt, (list, tuple)) and len(pt) >= 2:
            x, y = float(pt[0]), float(pt[1])
            p = float(pt[2]) if len(pt) >= 3 else 1.0
        elif isinstance(pt, dict) and "x" in pt and "y" in pt:
            x, y = float(pt["x"]), float(pt["y"])
            p = float(pt.get("p", pt.get("pressure", 1.0)))
        else:
            continue
        if math.isfinite(x) and math.isfinite(y):
            if not pts or math.hypot(x - pts[-1][0], y - pts[-1][1]) > 0.35:
                pts.append((x, y))
                pressures.append(max(0.35, min(1.5, p if math.isfinite(p) else 1.0)))
    avg_p = round(sum(pressures) / len(pressures), 2) if pressures else 1.0
    return pts, avg_p


def _perp_dist(pt: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    seg_len_sq = dx * dx + dy * dy
    if seg_len_sq <= 1e-9:
        return math.hypot(pt[0] - a[0], pt[1] - a[1])
    t = max(0.0, min(1.0, ((pt[0] - a[0]) * dx + (pt[1] - a[1]) * dy) / seg_len_sq))
    proj_x, proj_y = a[0] + t * dx, a[1] + t * dy
    return math.hypot(pt[0] - proj_x, pt[1] - proj_y)


def _rdp(pts: list[tuple[float, float]], eps: float) -> list[tuple[float, float]]:
    if len(pts) <= 2:
        return list(pts)
    max_d = -1.0
    idx = 0
    a, b = pts[0], pts[-1]
    for i in range(1, len(pts) - 1):
        d = _perp_dist(pts[i], a, b)
        if d > max_d:
            max_d, idx = d, i
    if max_d > eps:
        left = _rdp(pts[: idx + 1], eps)
        right = _rdp(pts[idx:], eps)
        return left[:-1] + right
    return [a, b]


def _path_length(pts: list[tuple[float, float]]) -> float:
    return sum(math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]) for i in range(len(pts) - 1))


def _polygon_area(pts: list[tuple[float, float]]) -> float:
    if len(pts) < 3:
        return 0.0
    acc = 0.0
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        acc += x1 * y2 - x2 * y1
    return abs(acc) * 0.5


def _resample_polyline(vertices: list[tuple[float, float]], p_val: float, samples_per_edge: int = 14) -> list[list[float]]:
    if len(vertices) < 2:
        return [[round(vertices[0][0], 1), round(vertices[0][1], 1), p_val]] if vertices else []
    out: list[list[float]] = []
    for idx in range(len(vertices) - 1):
        x0, y0 = vertices[idx]
        x1, y1 = vertices[idx + 1]
        steps = max(2, samples_per_edge)
        for s in range(steps if idx < len(vertices) - 2 else steps + 1):
            t = s / float(steps)
            out.append([round(x0 + (x1 - x0) * t, 1), round(y0 + (y1 - y0) * t, 1), p_val])
    return out


def _total_turning_angle(pts: list[tuple[float, float]], diag: float = 100.0) -> float:
    # Simplify micro hand-tremor via RDP before summing turning angle
    sub = _rdp(pts, max(3.5, diag * 0.035))
    total = 0.0
    for i in range(1, len(sub) - 1):
        v1x, v1y = sub[i][0] - sub[i - 1][0], sub[i][1] - sub[i - 1][1]
        v2x, v2y = sub[i + 1][0] - sub[i][0], sub[i + 1][1] - sub[i][1]
        l1, l2 = math.hypot(v1x, v1y), math.hypot(v2x, v2y)
        if l1 > 2.0 and l2 > 2.0:
            cos_a = max(-1.0, min(1.0, (v1x * v2x + v1y * v2y) / (l1 * l2)))
            total += math.acos(cos_a)
    return total


def _clean_closed_corners(pts: list[tuple[float, float]], diag: float) -> list[tuple[float, float]]:
    # Trim closure overlap tail if user drew slightly past starting point
    work = list(pts)
    while len(work) > 8 and math.hypot(work[-1][0] - work[0][0], work[-1][1] - work[0][1]) < diag * 0.08:
        prev_d = math.hypot(work[-2][0] - work[0][0], work[-2][1] - work[0][1])
        cur_d = math.hypot(work[-1][0] - work[0][0], work[-1][1] - work[0][1])
        if prev_d <= cur_d:
            work.pop()
        else:
            break

    simp = _rdp(work, max(4.0, diag * 0.068))
    if len(simp) > 2 and math.hypot(simp[-1][0] - simp[0][0], simp[-1][1] - simp[0][1]) <= diag * 0.22:
        simp = simp[:-1]
    if len(simp) < 3:
        return simp

    # Iteratively prune shallow / nearly-collinear vertices (interior angle > 152 deg)
    changed = True
    while changed and len(simp) > 3:
        changed = False
        n = len(simp)
        for i in range(n):
            p_prev = simp[(i - 1) % n]
            p_cur = simp[i]
            p_next = simp[(i + 1) % n]
            ax, ay = p_prev[0] - p_cur[0], p_prev[1] - p_cur[1]
            bx, by = p_next[0] - p_cur[0], p_next[1] - p_cur[1]
            la, lb = math.hypot(ax, ay), math.hypot(bx, by)
            if la < diag * 0.08 or lb < diag * 0.08:
                simp.pop(i)
                changed = True
                break
            cos_ang = max(-1.0, min(1.0, (ax * bx + ay * by) / (la * lb)))
            if math.degrees(math.acos(cos_ang)) > 152.0:
                simp.pop(i)
                changed = True
                break
    return simp


def _fit_single_stroke(pts: list[tuple[float, float]], p_val: float) -> tuple[str | None, list[list[float]]]:
    if len(pts) < 3:
        return None, []
    path_len = _path_length(pts)
    if path_len < 18.0:
        return None, []

    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    bw, bh = max_x - min_x, max_y - min_y
    diag = math.hypot(bw, bh)
    if diag < 16.0:
        return None, []

    chord = math.hypot(pts[-1][0] - pts[0][0], pts[-1][1] - pts[0][1])

    # 1. Wobbly straight line
    if chord / path_len >= 0.905:
        max_dev = max(_perp_dist(pt, pts[0], pts[-1]) for pt in pts)
        if max_dev <= max(6.0, chord * 0.085):
            x0, y0 = pts[0]
            x1, y1 = pts[-1]
            ang_deg = abs(math.degrees(math.atan2(y1 - y0, x1 - x0)))
            if ang_deg <= 4.5 or ang_deg >= 175.5:
                ym = (y0 + y1) * 0.5
                y0 = y1 = ym
            elif abs(ang_deg - 90.0) <= 4.5:
                xm = (x0 + x1) * 0.5
                x0 = x1 = xm
            return "line", _resample_polyline([(x0, y0), (x1, y1)], p_val, samples_per_edge=20)

    # 2. Single-stroke arrow (straight shaft + terminal barb hook)
    if len(pts) >= 6 and 0.65 <= chord / path_len < 0.905:
        split_idx = max(2, int(len(pts) * 0.82))
        shaft_pts = pts[: split_idx + 1]
        shaft_len = _path_length(shaft_pts)
        shaft_chord = math.hypot(shaft_pts[-1][0] - shaft_pts[0][0], shaft_pts[-1][1] - shaft_pts[0][1])
        if shaft_len > 24.0 and shaft_chord / shaft_len >= 0.92:
            tail_vec = (pts[-1][0] - shaft_pts[-1][0], pts[-1][1] - shaft_pts[-1][1])
            shaft_vec = (shaft_pts[-1][0] - shaft_pts[0][0], shaft_pts[-1][1] - shaft_pts[0][1])
            tl = math.hypot(*tail_vec)
            if 6.0 <= tl <= shaft_chord * 0.45:
                cos_t = (tail_vec[0] * shaft_vec[0] + tail_vec[1] * shaft_vec[1]) / max(1e-6, tl * shaft_chord)
                if cos_t < -0.25:
                    ang = math.atan2(shaft_vec[1], shaft_vec[0])
                    head_len = min(22.0, max(10.0, shaft_chord * 0.18))
                    tip = shaft_pts[-1]
                    b1 = (tip[0] - head_len * math.cos(ang - 0.5), tip[1] - head_len * math.sin(ang - 0.5))
                    b2 = (tip[0] - head_len * math.cos(ang + 0.5), tip[1] - head_len * math.sin(ang + 0.5))
                    return "arrow", _resample_polyline([shaft_pts[0], tip, b1, tip, b2], p_val, samples_per_edge=8)

    # 3. Closed shapes (circle/ellipse, rectangle, triangle) — leave open/multi-curve handwriting untouched
    if chord > max(30.0, path_len * 0.24) or min(bw, bh) < 16.0 or path_len < 56.0:
        return None, []

    total_turn = _total_turning_angle(pts, diag)
    if total_turn > 10.5:
        return None, []

    area = _polygon_area(pts)
    perim = path_len + chord
    circularity = (4.0 * math.pi * area) / max(1e-6, perim * perim)
    if circularity < 0.28:
        return None, []

    box_area = max(1.0, bw * bh)
    fill_ratio = area / box_area

    cx, cy = (min_x + max_x) * 0.5, (min_y + max_y) * 0.5
    rx, ry = max(8.0, bw * 0.5), max(8.0, bh * 0.5)
    radial_err = sum(abs(math.hypot((x - cx) / rx, (y - cy) / ry) - 1.0) for x, y in pts) / len(pts)

    corners = _clean_closed_corners(pts, diag)
    n_corners = len(corners)

    # Circle / Ellipse vs Polygon decision
    if radial_err <= 0.125 and 0.62 <= fill_ratio <= 0.87 and circularity >= 0.68 and n_corners != 3:
        if 0.84 <= bw / bh <= 1.19:
            r_avg = (rx + ry) * 0.5
            rx = ry = r_avg
        ell_pts = [
            [round(cx + rx * math.cos(2.0 * math.pi * i / 64), 1), round(cy + ry * math.sin(2.0 * math.pi * i / 64), 1), p_val]
            for i in range(65)
        ]
        return "ellipse", ell_pts

    # Triangle
    if n_corners == 3 and 0.30 <= fill_ratio <= 0.68:
        c0, c1, c2 = corners[0], corners[1], corners[2]
        tri_area = _polygon_area([c0, c1, c2])
        if tri_area / max(1.0, area) >= 0.72:
            verts = [c0, c1, c2, c0]
            return "triangle", _resample_polyline(verts, p_val, samples_per_edge=16)

    # Axis-aligned or 4-corner Rectangle
    box_edge_err = sum(min(abs(x - min_x), abs(x - max_x), abs(y - min_y), abs(y - max_y)) for x, y in pts) / len(pts)
    if (n_corners == 4 and 0.68 <= fill_ratio <= 1.12) or (box_edge_err <= diag * 0.055 and fill_ratio >= 0.76):
        rect_verts = [(min_x, min_y), (max_x, min_y), (max_x, max_y), (min_x, max_y), (min_x, min_y)]
        return "rect", _resample_polyline(rect_verts, p_val, samples_per_edge=14)

    # Fallback relaxed circle/ellipse if user drew slightly wobbly oval
    if radial_err <= 0.155 and 0.60 <= fill_ratio <= 0.88 and circularity >= 0.64:
        if 0.84 <= bw / bh <= 1.19:
            rx = ry = (rx + ry) * 0.5
        ell_pts = [
            [round(cx + rx * math.cos(2.0 * math.pi * i / 64), 1), round(cy + ry * math.sin(2.0 * math.pi * i / 64), 1), p_val]
            for i in range(65)
        ]
        return "ellipse", ell_pts

    return None, []


def beautify_strokes_list(strokes: list[dict[str, Any]]) -> dict[str, Any]:
    """Snap wobbly single-stroke lines, arrows, triangles, rectangles, and circles while preserving handwriting."""
    if not isinstance(strokes, list):
        return {"ok": True, "strokes": [], "convertedCount": 0}
    out_strokes: list[dict[str, Any]] = []
    converted = 0
    for st in strokes:
        if not isinstance(st, dict):
            continue
        cloned = copy.deepcopy(st)
        if cloned.get("tool") == "highlighter" or cloned.get("beautified"):
            out_strokes.append(cloned)
            continue
        pts, avg_p = _extract_xy_p(cloned.get("points"))
        kind, snapped_pts = _fit_single_stroke(pts, avg_p)
        if kind and snapped_pts:
            cloned["points"] = snapped_pts
            cloned["beautified"] = True
            cloned["shapeHint"] = kind
            converted += 1
        out_strokes.append(cloned)
    return {"ok": True, "strokes": out_strokes, "convertedCount": converted}


def render_strokes_for_ocr_png(strokes: list[dict[str, Any]], shapes: list[dict[str, Any]] | None = None) -> bytes:
    """Render sketch strokes & text shapes onto a white-padded high-contrast PNG for OCR."""
    from PIL import Image, ImageDraw  # type: ignore

    from .note_export_render import _load_cjk_font

    all_x: list[float] = []
    all_y: list[float] = []
    parsed_strokes: list[tuple[list[tuple[float, float]], float]] = []
    for st in strokes or []:
        if not isinstance(st, dict):
            continue
        pts, _ = _extract_xy_p(st.get("points"))
        if pts:
            w = float(st.get("width") or 4.0)
            parsed_strokes.append((pts, w))
            all_x.extend(p[0] for p in pts)
            all_y.extend(p[1] for p in pts)

    text_shapes: list[dict[str, Any]] = []
    for sh in shapes or []:
        if isinstance(sh, dict) and sh.get("kind") == "text" and str(sh.get("text") or "").strip():
            text_shapes.append(sh)
            all_x.extend([float(sh.get("x", 0)), float(sh.get("x", 0)) + float(sh.get("w", 120))])
            all_y.extend([float(sh.get("y", 0)), float(sh.get("y", 0)) + float(sh.get("h", 36))])

    if not all_x or not all_y:
        img = Image.new("RGB", (240, 120), (255, 255, 255))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()

    min_x, max_x = min(all_x), max(all_x)
    min_y, max_y = min(all_y), max(all_y)
    span_x = max(64.0, max_x - min_x)
    span_y = max(48.0, max_y - min_y)
    scale = max(1.0, min(2.5, 960.0 / max(span_x, span_y)))
    pad = 56
    out_w = max(160, min(2400, int(round(span_x * scale)) + pad * 2))
    out_h = max(120, min(2400, int(round(span_y * scale)) + pad * 2))

    canvas = Image.new("RGB", (out_w, out_h), (255, 255, 255))
    draw = ImageDraw.Draw(canvas)

    for pts, w in parsed_strokes:
        mapped = [((x - min_x) * scale + pad, (y - min_y) * scale + pad) for x, y in pts]
        pw = max(3, min(14, int(round(w * scale))))
        if len(mapped) >= 2:
            draw.line(mapped, fill=(0, 0, 0), width=pw, joint="curve")
        else:
            r = pw * 0.5
            draw.ellipse((mapped[0][0] - r, mapped[0][1] - r, mapped[0][0] + r, mapped[0][1] + r), fill=(0, 0, 0))

    for sh in text_shapes:
        fs = max(16, int(round(float(sh.get("fontSize") or 18) * scale)))
        tx = (float(sh.get("x", 0)) - min_x) * scale + pad
        ty = (float(sh.get("y", 0)) - min_y) * scale + pad
        draw.text((tx, ty), str(sh.get("text") or ""), font=_load_cjk_font(fs), fill=(0, 0, 0))

    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return buf.getvalue()


class SketchSmartApiMixin:
    """Pywebview API endpoints for freehand shape beautification & sketch handwriting OCR."""

    _vault: Any
    _lock: threading.RLock

    def beautify_sketch_strokes(self, strokes: list[dict[str, Any]]) -> dict[str, Any]:
        t0 = time.monotonic()
        res = beautify_strokes_list(strokes or [])
        diag_logger.record(
            "NOTE",
            "NOTE-SKETCH_BEAUTIFY",
            "beautify_sketch_strokes",
            ok=True,
            duration_ms=(time.monotonic() - t0) * 1000.0,
            detail=f"converted={res['convertedCount']}",
        )
        return res

    def recognize_sketch_handwriting(
        self,
        note_id: str = "",
        strokes: list[dict[str, Any]] | None = None,
        data_url: str = "",
    ) -> dict[str, Any]:
        from .offline_ai import offline_ocr_recognize_bytes

        t0 = time.monotonic()
        nid = str(note_id or "").strip()
        shapes: list[dict[str, Any]] = []
        eff_strokes = strokes

        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")
            if nid:
                if self._vault.is_note_locked_effective(nid):
                    return _err("该笔记已加锁", code="NOTE_LOCKED")
                if eff_strokes is None and not data_url and self._vault.has_note(nid):
                    note_obj = self._vault.get_note(nid)
                    content = note_obj.get("content") if isinstance(note_obj.get("content"), dict) else {}
                    eff_strokes = list(content.get("strokes") or [])
                    shapes = list(content.get("shapes") or [])

        if data_url:
            try:
                png_bytes, mime = _decode_data_url(data_url)
            except Exception as exc:
                return _err(f"图像数据无效：{exc}", code="INVALID_ARGUMENT")
        else:
            if not eff_strokes and not shapes:
                return {"ok": True, "text": ""}
            png_bytes = render_strokes_for_ocr_png(eff_strokes or [], shapes)
            mime = "image/png"

        ocr_res = offline_ocr_recognize_bytes(png_bytes, mime_type=mime)
        if not ocr_res.get("ok") and hasattr(self, "_ocr_recognize_bytes_and_index"):
            with contextlib.suppress(Exception):
                fb = self._ocr_recognize_bytes_and_index(png_bytes, mime, update_index=False, fmt="text")
                if fb.get("ok"):
                    ocr_res = fb

        if not ocr_res.get("ok"):
            return _err(str(ocr_res.get("error") or "手写识别失败"), code=str(ocr_res.get("code") or "OCR_ERROR"))

        text = str(ocr_res.get("text") or "").strip()
        if not text and shapes:
            text = "\n".join(str(s.get("text") or "").strip() for s in shapes if str(s.get("text") or "").strip())

        diag_logger.record(
            "OCR",
            "OCR-SKETCH_HW",
            "recognize_sketch_handwriting",
            ok=True,
            duration_ms=(time.monotonic() - t0) * 1000.0,
        )
        return {"ok": True, "text": text}
