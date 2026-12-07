"""Pure ONNX Runtime PP-Layout analysis and SLANet-Plus table reconstruction (`runnote/domains/ocr_nn_layout.py`)."""

from __future__ import annotations

import contextlib
import html as _html
import math
import re
import threading
from collections.abc import Sequence
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import onnxruntime as ort

from .ocr_layout_api import formula_to_latex, is_math_formula_text, reconstruct_table_and_formulas
from .ocr_orient_order import _estimate_skew_theta, _projected_span, join_row_segments, make_ort_session, sort_lines_reading_order, xy_cut_column_blocks
from .ocr_preprocess import LineResult, maybe_invert_dark_mode
from .ocr_smart_format import proofread_ocr_line, reflow_column_blocks

_LAYOUT_IMG_SIZE = (800, 608)
_LAYOUT_STRIDES = (8, 16, 32, 64)
_DEFAULT_LAYOUT_LABELS = ("text", "title", "figure", "figure_caption", "table", "table_caption", "header", "footer", "reference", "equation")
_TABLE_MAX_LEN = 488
_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)


def _softmax(x: np.ndarray, axis: int = -1) -> np.ndarray:
    fin = np.where(np.isfinite(x), x, -1e9)
    exp = np.exp(fin - np.amax(fin, axis=axis, keepdims=True))
    denom = np.sum(exp, axis=axis, keepdims=True)
    return exp / np.where(denom > 0.0, denom, 1.0)


class _HtmlTableGridParser(HTMLParser):
    """Parse HTML <table> into dense 2D Markdown grid AND normalized `<table class="rn-table">`."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.grid: list[list[str]] = []
        self.raw_rows: list[list[tuple[str, int, int]]] = []
        self._occupied: set[tuple[int, int]] = set()
        self._r, self._c = -1, 0
        self._in_td = False
        self._buf: list[str] = []
        self._cs, self._rs = 1, 1

    def _flush(self) -> None:
        if not self._in_td:
            return
        self._r = max(self._r, 0)
        while (self._r, self._c) in self._occupied:
            self._c += 1
        txt = re.sub(r"\s+", " ", "".join(self._buf)).strip()
        if is_math_formula_text(txt):
            txt = formula_to_latex(txt, display=False)
        elif txt:
            txt = proofread_ocr_line(txt)
        while len(self.raw_rows) <= self._r:
            self.raw_rows.append([])
        self.raw_rows[self._r].append((txt, self._cs, self._rs))
        for dr in range(self._rs):
            for dc in range(self._cs):
                rr, cc = self._r + dr, self._c + dc
                while len(self.grid) <= rr:
                    self.grid.append([])
                while len(self.grid[rr]) <= cc:
                    self.grid[rr].append("")
                self._occupied.add((rr, cc))
        self.grid[self._r][self._c] = txt.replace("|", r"\|")
        self._c += self._cs
        self._in_td, self._buf = False, []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "tr":
            self._flush()
            self._r += 1
            self._c = 0
        elif t in ("td", "th"):
            self._flush()
            if self._r < 0:
                self._r, self._c = 0, 0
            amap = {k.lower(): (v or "") for k, v in attrs}
            with contextlib.suppress(ValueError):
                self._cs = min(64, max(1, int(amap.get("colspan", "1"))))
            with contextlib.suppress(ValueError):
                self._rs = min(128, max(1, int(amap.get("rowspan", "1"))))
            self._in_td, self._buf = True, []
        elif t == "br" and self._in_td:
            self._buf.append(" ")

    def handle_data(self, data: str) -> None:
        if self._in_td:
            self._buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in ("td", "th", "tr", "table"):
            self._flush()
            self._cs, self._rs = 1, 1


def html_table_to_rn_and_markdown(html_str: str) -> tuple[str, str, int]:
    """Convert SLANet-Plus HTML table into `<table class="rn-table">`, GFM Markdown table, and cell count."""
    if not html_str or ("<td" not in html_str.lower() and "<th" not in html_str.lower()):
        return "", "", 0
    p = _HtmlTableGridParser()
    p.feed(html_str)
    p._flush()
    rows = [r for r in p.grid[: p._r + 1] if r]
    if not rows:
        return "", "", 0
    n_cols = max(len(r) for r in rows)
    total_cells = len(rows) * n_cols
    if n_cols < 1 or total_cells < 2:
        return "", "", total_cells
    norm = [r + [""] * (n_cols - len(r)) for r in rows]
    if not any(c for r in norm for c in r):
        return "", "", 0
    md = "\n".join(["| " + " | ".join(norm[0]) + " |", "| " + " | ".join(["---"] * n_cols) + " |", *("| " + " | ".join(r) + " |" for r in norm[1:])])

    def _fmt_row(cells: list[tuple[str, int, int]], tag: str) -> str:
        out = [f"<{tag}{f' colspan=\"{cs}\"' if cs > 1 else ''}{f' rowspan=\"{rs}\"' if rs > 1 else ''}>{_html.escape(v)}</{tag}>" for v, cs, rs in cells]
        return "<tr>" + "".join(out) + "</tr>"

    active_raw = [r for r in p.raw_rows[: p._r + 1] if r]
    thead = f"<thead>{_fmt_row(active_raw[0], 'th')}</thead>" if active_raw else ""
    tbody = "<tbody>" + "".join(_fmt_row(r, "td") for r in active_raw[1:]) + "</tbody>" if len(active_raw) > 1 else "<tbody></tbody>"
    return f'<table class="rn-table">{thead}{tbody}</table>', md, total_cells


def _hard_nms(box_scores: np.ndarray, iou_thres: float, top_k: int = 100) -> np.ndarray:
    if len(box_scores) == 0:
        return box_scores
    order, boxes = np.argsort(box_scores[:, -1])[-200:], box_scores[:, :-1]
    picked: list[int] = []
    while len(order) > 0:
        cur = int(order[-1])
        picked.append(cur)
        if len(picked) == top_k or len(order) == 1:
            break
        order = order[:-1]
        wh = np.clip(np.minimum(boxes[cur][2:], boxes[order][:, 2:]) - np.maximum(boxes[cur][:2], boxes[order][:, :2]), 0.0, None)
        inter = wh[:, 0] * wh[:, 1]
        a_cur = max(0.0, float((boxes[cur][2] - boxes[cur][0]) * (boxes[cur][3] - boxes[cur][1])))
        a_ord = np.clip(boxes[order][:, 2] - boxes[order][:, 0], 0.0, None) * np.clip(boxes[order][:, 3] - boxes[order][:, 1], 0.0, None)
        order = order[(inter / (a_cur + a_ord - inter + 1e-5)) <= iou_thres]
    return box_scores[picked]


def _has_explicit_table_grid(bgr_img: np.ndarray) -> bool:
    h, w = bgr_img.shape[:2]
    if h < 64 or w < 64:
        return False
    bw = cv2.adaptiveThreshold(255 - cv2.cvtColor(bgr_img, cv2.COLOR_BGR2GRAY), 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY, 15, -4)
    horiz = cv2.morphologyEx(bw, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (max(25, w // 12), 1)))
    vert = cv2.morphologyEx(bw, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(25, h // 12))))
    n_h, _ = cv2.connectedComponents(horiz)
    n_v, _ = cv2.connectedComponents(vert)
    return (n_h - 1) >= 2 and (n_v - 1) >= 2 and int(np.count_nonzero(cv2.bitwise_and(horiz, vert))) >= 4


def _line_xyxy(line: LineResult) -> list[float]:
    if line.box and len(line.box) >= 4:
        xs, ys = [float(p[0]) for p in line.box], [float(p[1]) for p in line.box]
        return [min(xs), min(ys), max(xs), max(ys)]
    x, y, w, h = line.rect
    return [float(x), float(y), float(x + w), float(y + h)]


def _center_in_box(lbox: Sequence[float], rbox: Sequence[float], pad: float = 4.0) -> bool:
    cx, cy = 0.5 * (lbox[0] + lbox[2]), 0.5 * (lbox[1] + lbox[3])
    return (rbox[0] - pad) <= cx <= (rbox[2] + pad) and (rbox[1] - pad) <= cy <= (rbox[3] + pad)


class LayoutTableFormatter:
    """Pure ONNX Runtime PP-Layout + SLANet-Plus document/table/formula analyzer."""

    def __init__(self, ocr_dir: Path, *, intra_threads: int = 0) -> None:
        self.ocr_dir, self.intra_threads = ocr_dir, intra_threads
        self._lock = threading.Lock()
        self._layout_sess: ort.InferenceSession | None = None
        self._layout_in, self._layout_outs = "image", []
        self._layout_labels: tuple[str, ...] = _DEFAULT_LAYOUT_LABELS
        self._table_sess: ort.InferenceSession | None = None
        self._table_in, self._table_outs, self._table_chars = "x", [], []

    def ensure_loaded(self) -> bool:
        with self._lock:
            lpath, tpath = self.ocr_dir / "layout_cdla.onnx", self.ocr_dir / "slanet-plus.onnx"
            if not (lpath.is_file() and tpath.is_file()):
                return False
            if self._layout_sess is None:
                ls = make_ort_session(lpath, self.intra_threads)
                self._layout_in, self._layout_outs = ls.get_inputs()[0].name, [o.name for o in ls.get_outputs()]
                meta = ls.get_modelmeta().custom_metadata_map
                if meta.get("character", "").strip():
                    self._layout_labels = tuple(ln.strip() for ln in meta["character"].splitlines() if ln.strip())
                self._layout_sess = ls
            if self._table_sess is None:
                ts = make_ort_session(tpath, self.intra_threads)
                self._table_in, self._table_outs = ts.get_inputs()[0].name, [o.name for o in ts.get_outputs()]
                chars = [ln for ln in ts.get_modelmeta().custom_metadata_map.get("character", "").splitlines() if ln != ""]
                if "<td></td>" not in chars:
                    chars.append("<td></td>")
                if "<td>" in chars:
                    chars.remove("<td>")
                self._table_chars = ["sos", *chars, "eos"]
                self._table_sess = ts
            return True

    def unload(self) -> None:
        with self._lock:
            self._layout_sess = None
            self._table_sess = None

    def _detect_layout(self, bgr_img: np.ndarray) -> list[tuple[list[float], float, str]]:
        ori_h, ori_w = bgr_img.shape[:2]
        in_h, in_w = _LAYOUT_IMG_SIZE
        norm = (cv2.resize(bgr_img, (in_w, in_h))[:, :, ::-1].astype(np.float32) / 255.0 - _MEAN) / _STD
        inp = norm.transpose((2, 0, 1))[None, ...].astype(np.float32, copy=False)
        with self._lock:
            if self._layout_sess is None:
                return []
            preds, labels = self._layout_sess.run(self._layout_outs, {self._layout_in: inp}), self._layout_labels
        num_outs = len(preds) // 2
        if num_outs == 0:
            return []
        score_outs, box_outs = preds[:num_outs], preds[num_outs:]
        reg_max = int(box_outs[0].shape[-1] // 4 - 1)
        reg_range = np.arange(reg_max + 1, dtype=np.float32)
        sy, sx = float(in_h) / float(max(1, ori_h)), float(in_w) / float(max(1, ori_w))
        d_boxes, s_scores = [], []
        for stride, b_dist, s_map in zip(_LAYOUT_STRIDES, box_outs, score_outs):
            b_dist, s_map = b_dist[0], s_map[0]
            ww, hh = np.meshgrid(np.arange(math.ceil(in_w / stride)), np.arange(math.ceil(in_h / stride)))
            ct_r, ct_c = (hh.reshape(-1) + 0.5) * stride, (ww.reshape(-1) + 0.5) * stride
            center = np.stack((ct_c, ct_r, ct_c, ct_r), axis=1)
            dist = np.sum(_softmax(b_dist.reshape((-1, reg_max + 1)), axis=1) * reg_range[None, :], axis=1).reshape((-1, 4)) * stride
            top_k = np.argsort(s_map.max(axis=1))[::-1][:1000]
            d_boxes.append(center[top_k] + np.array([-1.0, -1.0, 1.0, 1.0], dtype=np.float32) * dist[top_k])
            s_scores.append(s_map[top_k])
        bboxes, confs = np.concatenate(d_boxes, axis=0), np.concatenate(s_scores, axis=0)
        res: list[tuple[list[float], float, str]] = []
        for c_idx in range(confs.shape[1]):
            mask = confs[:, c_idx] > 0.45
            if not np.any(mask):
                continue
            kept = _hard_nms(np.concatenate([bboxes[mask], confs[:, c_idx][mask].reshape(-1, 1)], axis=1), 0.5, 100)
            lbl = labels[c_idx] if c_idx < len(labels) else f"class_{c_idx}"
            for row in kept:
                x1, y1 = float(np.clip(row[0] / sx, 0.0, float(ori_w))), float(np.clip(row[1] / sy, 0.0, float(ori_h)))
                x2, y2 = float(np.clip(row[2] / sx, 0.0, float(ori_w))), float(np.clip(row[3] / sy, 0.0, float(ori_h)))
                if x2 > x1 and y2 > y1:
                    res.append(([x1, y1, x2, y2], float(row[4]), lbl))
        res.sort(key=lambda it: (it[0][1], it[0][0]))
        return res

    def _infer_table_crop(
        self, crop_bgr: np.ndarray, local_boxes: list[list[float]], local_lines: Sequence[LineResult]
    ) -> tuple[str, str, int, set[int]]:
        ch, cw = crop_bgr.shape[:2]
        if ch < 8 or cw < 8 or not local_lines:
            return "", "", 0, set()
        ratio = float(_TABLE_MAX_LEN) / float(max(ch, cw))
        rw, rh = max(1, int(cw * ratio)), max(1, int(ch * ratio))
        padded = np.zeros((_TABLE_MAX_LEN, _TABLE_MAX_LEN, 3), dtype=np.float32)
        padded[:rh, :rw, :] = (cv2.resize(crop_bgr, (rw, rh)).astype(np.float32) / 255.0 - _MEAN) / _STD
        inp = padded.transpose((2, 0, 1))[None, ...].astype(np.float32, copy=False)
        with self._lock:
            if self._table_sess is None:
                return "", "", 0, set()
            bbox_preds, struct_probs = self._table_sess.run(self._table_outs, {self._table_in: inp})
            chars = self._table_chars
        end_idx = chars.index("eos")
        tokens, raw_bboxes, inv_scale = [], [], float(_TABLE_MAX_LEN) / ratio
        for step_i, ci_val in enumerate(struct_probs.argmax(axis=2)[0]):
            ci = int(ci_val)
            if step_i > 0 and ci == end_idx:
                break
            if ci in (0, end_idx) or ci >= len(chars):
                continue
            tok = chars[ci]
            tokens.append(tok)
            if tok in ("<td>", "<td", "<td></td>"):
                bb = bbox_preds[0, step_i].copy()
                bb[0::2] *= inv_scale
                bb[1::2] *= inv_scale
                raw_bboxes.append(bb)
        if len(raw_bboxes) < 2 or sum(1 for b in raw_bboxes if not np.all(b == 0)) < 2:
            return "", "", 0, set()

        cb = np.stack(raw_bboxes, axis=0)
        pred_rects = np.stack([cb[:, 0:8:2].min(axis=1), cb[:, 1:8:2].min(axis=1), cb[:, 0:8:2].max(axis=1), cb[:, 1:8:2].max(axis=1)], axis=1).astype(np.float64) if cb.shape[1] >= 8 else cb[:, :4].astype(np.float64)
        valid_cells = (pred_rects[:, 2] > pred_rects[:, 0]) & (pred_rects[:, 3] > pred_rects[:, 1])
        if not np.any(valid_cells):
            return "", "", 0, set()
        vr = pred_rects[valid_cells]
        xmin_t, ymin_t, xmax_t, ymax_t = float(np.min(vr[:, 0])), float(np.min(vr[:, 1])), float(np.max(vr[:, 2])), float(np.max(vr[:, 3]))
        gt = np.asarray(local_boxes, dtype=np.float64)
        wh = np.clip(np.minimum(gt[:, None, 2:], pred_rects[None, :, 2:]) - np.maximum(gt[:, None, :2], pred_rects[None, :, :2]), 0.0, None)
        inter = wh[:, :, 0] * wh[:, :, 1]
        union = (np.clip(gt[:, 2] - gt[:, 0], 0.0, None) * np.clip(gt[:, 3] - gt[:, 1], 0.0, None))[:, None] + (np.clip(pred_rects[:, 2] - pred_rects[:, 0], 0.0, None) * np.clip(pred_rects[:, 3] - pred_rects[:, 1], 0.0, None))[None, :] - inter
        iou_mat = np.where((union > 0.0) & valid_cells[None, :], inter / np.maximum(union, 1e-12), 0.0)
        diff = np.abs(pred_rects[None, :, :] - gt[:, None, :])
        l1_mat = (diff[:, :, 0] + diff[:, :, 1]) + (diff[:, :, 2] + diff[:, :, 3]) + np.minimum(diff[:, :, 0] + diff[:, :, 1], diff[:, :, 2] + diff[:, :, 3])
        valid_idxs = np.flatnonzero(valid_cells)

        matched: dict[int, list[int]] = {}
        matched_set: set[int] = set()
        for oi in range(len(local_boxes)):
            gx1, gy1, gx2, gy2 = gt[oi]
            if gy2 < ymin_t - 4.0 or gy1 > ymax_t + 4.0 or gx2 < xmin_t - 4.0 or gx1 > xmax_t + 4.0:
                continue
            cand = np.flatnonzero(iou_mat[oi] > 1e-8)
            best_c = int(cand[np.lexsort((l1_mat[oi, cand], -iou_mat[oi, cand]))[0]]) if cand.size > 0 else (-1)
            if best_c < 0 and xmin_t <= 0.5 * (gx1 + gx2) <= xmax_t and ymin_t <= 0.5 * (gy1 + gy2) <= ymax_t:
                best_c = int(valid_idxs[np.argmin(l1_mat[oi, valid_idxs])])
            if best_c >= 0:
                matched.setdefault(best_c, []).append(oi)
                matched_set.add(oi)

        def _cell_txt(c_idx: int) -> str:
            if c_idx not in matched:
                return ""
            cl = [local_lines[i] for i in matched[c_idx]]
            return _html.escape(cl[0].text if len(cl) == 1 else sort_lines_reading_order(cl)[1], quote=False)

        parts, next_b, in_td, open_i = ["<table>"], 0, False, -1
        for tag in tokens:
            if tag in ("<thead>", "</thead>", "<tbody>", "</tbody>"):
                continue
            if tag == "<td></td>":
                if in_td:
                    parts.append(f"{_cell_txt(open_i)}</td>")
                    in_td = False
                parts.append(f"<td>{_cell_txt(next_b)}</td>")
                next_b += 1
            elif tag in ("<td", "<td>"):
                if in_td:
                    parts.append(f"{_cell_txt(open_i)}</td>")
                open_i, next_b, in_td = next_b, next_b + 1, True
                parts.append(tag)
            elif "</td>" in tag:
                if in_td:
                    parts.append(f"{_cell_txt(open_i)}{tag}")
                    in_td = False
            elif tag in ("</tr>", "</table>"):
                if in_td:
                    parts.append(f"{_cell_txt(open_i)}</td>")
                    in_td = False
                parts.append(tag)
            else:
                parts.append(tag)
        if in_td:
            parts.append(f"{_cell_txt(open_i)}</td>")
        parts.append("</table>")
        rn_html, md_tbl, n_cells = html_table_to_rn_and_markdown("".join(parts))
        return rn_html, md_tbl, n_cells, matched_set

    def analyze_page(self, bgr_img: np.ndarray, lines: Sequence[LineResult]) -> dict[str, Any]:
        """Run neural layout + SLANet-Plus table + formula LaTeX + XY-cut reading order."""
        if not lines:
            return {"hasTable": False, "tableHtml": "", "tableMarkdown": "", "formulas": [], "text": "", "markdown": "", "richHtml": ""}
        work_bgr = maybe_invert_dark_mode(bgr_img)
        h, w = work_bgr.shape[:2]
        line_boxes = [_line_xyxy(ln) for ln in lines]
        regions = self._detect_layout(work_bgr) if self.ensure_loaded() else []
        table_boxes = [b for b, _s, lbl in regions if lbl == "table"]
        title_boxes = [b for b, _s, lbl in regions if lbl == "title"]
        eq_boxes = [b for b, _s, lbl in regions if lbl == "equation"]

        used_grid_fb = False
        if not table_boxes and _has_explicit_table_grid(work_bgr):
            x1, y1 = max(0.0, min(b[0] for b in line_boxes) - 16.0), max(0.0, min(b[1] for b in line_boxes) - 16.0)
            x2, y2 = min(float(w), max(b[2] for b in line_boxes) + 16.0), min(float(h), max(b[3] for b in line_boxes) + 16.0)
            if (x2 - x1) >= 32.0 and (y2 - y1) >= 32.0:
                table_boxes, used_grid_fb = [[x1, y1, x2, y2]], True

        consumed: set[int] = set()
        blocks: list[tuple[float, str, str, str]] = []
        first_tbl_html, first_tbl_md = "", ""
        formulas: list[dict[str, Any]] = []

        for tbox in table_boxes:
            tx1, ty1 = max(0, int(np.floor(tbox[0]))), max(0, int(np.floor(tbox[1])))
            tx2, ty2 = min(w, int(np.ceil(tbox[2]))), min(h, int(np.ceil(tbox[3])))
            if tx2 <= tx1 or ty2 <= ty1:
                continue
            m_idxs = [i for i, lb in enumerate(line_boxes) if i not in consumed and _center_in_box(lb, tbox)]
            if len(m_idxs) < 2:
                continue
            crop = np.ascontiguousarray(work_bgr[ty1:ty2, tx1:tx2])
            loc_b = [[line_boxes[i][0] - tx1, line_boxes[i][1] - ty1, line_boxes[i][2] - tx1, line_boxes[i][3] - ty1] for i in m_idxs]
            rn_html, md_tbl, n_cells, matched_loc = self._infer_table_crop(crop, loc_b, [lines[i] for i in m_idxs])
            if md_tbl and n_cells >= 2:
                consumed.update((m_idxs[k] for k in matched_loc) if used_grid_fb else m_idxs)
                for idx_m in (m_idxs[k] for k in matched_loc):
                    if is_math_formula_text(lines[idx_m].text):
                        formulas.append({"raw": lines[idx_m].text, "latex": formula_to_latex(lines[idx_m].text, display=False), "display": False})
                if not first_tbl_html:
                    first_tbl_html, first_tbl_md = rn_html, md_tbl
                blocks.append((float(ty1), "table", md_tbl, rn_html))

        rem = [ln for i, ln in enumerate(lines) if i not in consumed]
        rem_th = _estimate_skew_theta(rem) if rem else 0.0
        xy_cols = xy_cut_column_blocks(rem, skew_theta=rem_th) if rem else []
        xy_rows = [r for col in xy_cols for r in col]
        has_tbl_blocks = bool(blocks)
        order_seq = 0
        for col_rows in xy_cols:
            col_blocks = reflow_column_blocks(
                col_rows,
                join_row_fn=lambda r, t=rem_th: join_row_segments(r, skew_theta=t),
                span_fn=lambda s, t=rem_th: _projected_span(s, t),
            )
            col_xs = [0.5 * (b[0] + b[2]) for r in col_rows for s in r for b in (_line_xyxy(s),)]
            col_cx = float(np.median(col_xs)) if col_xs else 0.0
            for kind, r_txt, y_top, _m in col_blocks:
                if not r_txt:
                    continue
                y_key = y_top if has_tbl_blocks else float(order_seq)
                order_seq += 1
                probe_box = [col_cx - 2.0, y_top, col_cx + 2.0, y_top + 16.0]
                is_eq = kind == "formula" or is_math_formula_text(r_txt) or any(_center_in_box(probe_box, eb) for eb in eq_boxes)
                is_ttl = kind == "heading" or any(_center_in_box(probe_box, tb) for tb in title_boxes)
                if is_eq and (is_math_formula_text(r_txt) or any(ch in r_txt for ch in "=+-*/^")):
                    ltx = formula_to_latex(r_txt, display=True)
                    formulas.append({"raw": r_txt, "latex": ltx, "display": True})
                    blocks.append((y_key, "formula", ltx, f'<p class="rn-formula">{_html.escape(ltx)}</p>'))
                elif is_ttl:
                    clean_h = r_txt.lstrip("#").strip() or r_txt
                    md_h = r_txt if r_txt.lstrip().startswith("#") else f"# {clean_h}"
                    blocks.append((y_key, "heading", md_h, f"<h2>{_html.escape(clean_h)}</h2>"))
                elif kind in ("list", "kv", "code"):
                    blocks.append((y_key, "line", r_txt, f"<p>{_html.escape(r_txt)}</p>"))
                else:
                    blocks.append((y_key, "para", r_txt, f"<p>{_html.escape(r_txt)}</p>"))

        if not first_tbl_html and sum(1 for r in xy_rows if len(r) >= 2) >= 2:
            norm_b = [{"text": ln.text, "x": lb[0] / max(1.0, float(w)), "y": lb[1] / max(1.0, float(h)), "w": (lb[2] - lb[0]) / max(1.0, float(w)), "h": (lb[3] - lb[1]) / max(1.0, float(h))} for ln, lb in zip(lines, line_boxes)]
            fb = reconstruct_table_and_formulas(norm_b, None)
            if fb["hasTable"]:
                return {**fb, "markdown": fb["tableMarkdown"]}

        blocks.sort(key=lambda b: b[0])
        md_parts, html_parts, prev_k = [], [], None
        for _, kind, md_c, h_c in blocks:
            md_parts.append(md_c if not md_parts else (("\n" + md_c) if kind == "line" and prev_k == "line" else ("\n\n" + md_c)))
            html_parts.append(h_c)
            prev_k = kind

        _, plain_txt = sort_lines_reading_order(lines)
        md_out = "".join(md_parts).strip() or plain_txt
        return {
            "hasTable": bool(first_tbl_html),
            "tableHtml": first_tbl_html,
            "tableMarkdown": first_tbl_md,
            "formulas": formulas,
            "text": plain_txt,
            "markdown": md_out,
            "richHtml": "".join(html_parts) or "".join(f"<p>{_html.escape(ln)}</p>" for ln in plain_txt.splitlines() if ln.strip()),
        }

    def format_page(self, bgr_img: np.ndarray, lines: Sequence[LineResult]) -> str:
        return str(self.analyze_page(bgr_img, lines)["markdown"])
