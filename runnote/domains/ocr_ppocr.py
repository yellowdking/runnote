"""Resident in-process PP-OCRv6_medium engine, 2048/256 slicing, and PDF native/300-DPI pipeline (`runnote/domains/ocr_ppocr.py`)."""

from __future__ import annotations

import contextlib, difflib, gc, math, threading, time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2, numpy as np, pypdfium2 as pdfium, pypdfium2.raw as pdfium_c
from rapidocr import EngineType, LangCls, LangDet, LangRec, ModelType, OCRVersion, RapidOCR

from .ocr_nn_layout import LayoutTableFormatter, html_table_to_rn_and_markdown
from .ocr_orient_order import (
    OCR_FILES, OrientationDetector, deskew_bgr_image, group_visual_lines,
    map_upright_box_to_original, resolve_ocr_intra_threads, sort_lines_reading_order, unmap_deskew_box,
)
from .ocr_preprocess import (
    InvalidImageError, LineResult, PreparedImage, box_xyxy, decode_image_bytes,
    enhance_shadowed_document_photo, maybe_invert_dark_mode, pil_to_bgr, prepare_bgr_image, xyxy_to_rect,
)
from .ocr_smart_format import coalesce_and_pad_det_boxes, make_punct_aware_ctc_postprocess

PDF_POINTS_PER_INCH = 72.0
_SLICE_WINDOW, _SLICE_OVERLAP = 2048, 256
_SLICE_STEP = _SLICE_WINDOW - _SLICE_OVERLAP
_SLICE_MAX_SHORT_SIDE, _SLICE_MAX_LONG_SIDE = 2048, 32768
_MAX_PDF_SCAN_SIDE, _MAX_PDF_RENDER_PIXELS = 2800, 36_000_000
_DEFAULT_MIN_SCORE = 0.45


@dataclass(slots=True)
class _SliceCandidate:
    xyxy: tuple[float, float, float, float]
    box: list[list[float]]
    text: str
    score: float
    edge_dist: float
    slice_idx: int


def _deduplicate_seam_candidates(candidates: list[_SliceCandidate], *, cuts: list[float], vertical: bool) -> list[_SliceCandidate]:
    if len(candidates) <= 1 or not cuts:
        return candidates
    in_seam = lambda xy: any(abs((0.5 * (xy[1] + xy[3]) if vertical else 0.5 * (xy[0] + xy[2])) - c) <= float(_SLICE_OVERLAP) for c in cuts)
    kept: list[_SliceCandidate] = []
    for cand in sorted(candidates, key=lambda c: (-c.edge_dist, -c.score, -len(c.text))):
        ax1, ay1, ax2, ay2 = cand.xyxy
        area_a, c_seam, dup = max(1e-6, (ax2 - ax1) * (ay2 - ay1)), in_seam(cand.xyxy), False
        for prev in kept:
            if prev.slice_idx == cand.slice_idx or not (c_seam or in_seam(prev.xyxy)):
                continue
            bx1, by1, bx2, by2 = prev.xyxy
            ix1, iy1, ix2, iy2 = max(ax1, bx1), max(ay1, by1), min(ax2, bx2), min(ay2, by2)
            if ix2 <= ix1 or iy2 <= iy1:
                continue
            inter, area_b = (ix2 - ix1) * (iy2 - iy1), max(1e-6, (bx2 - bx1) * (by2 - by1))
            if (inter / (area_a + area_b - inter)) > 0.45:
                dup = True
                break
            if (inter / min(area_a, area_b)) > 0.65:
                ov = ((iy2 - iy1) / max(1e-6, min(ay2 - ay1, by2 - by1))) if vertical else ((ix2 - ix1) / max(1e-6, min(ax2 - ax1, bx2 - bx1)))
                if ov > 0.5 or difflib.SequenceMatcher(None, cand.text, prev.text).ratio() >= 0.6:
                    dup = True
                    break
        if not dup:
            kept.append(cand)
    return kept


def _transform_pdf_rect_to_upright_px(
    rect_lbrt: tuple[float, float, float, float], bbox_lbrt: tuple[float, float, float, float], *, rotation_deg: int, scale: float
) -> tuple[float, float, float, float, int, int]:
    l, b, r, t = (float(v) for v in rect_lbrt)
    rbx0, rby0, rbx1, rby1 = (float(v) for v in bbox_lbrt)
    bx0, bx1, by0, by1 = min(rbx0, rbx1), max(rbx0, rbx1), min(rby0, rby1), max(rby0, rby1)
    uw, uh, rot = max(1e-6, bx1 - bx0), max(1e-6, by1 - by0), int(rotation_deg or 0) % 360
    pw, ph = max(1, round((uh if rot in (90, 270) else uw) * scale)), max(1, round((uw if rot in (90, 270) else uh) * scale))
    xs, ys = [], []
    for x_u, y_u in ((l, t), (r, t), (r, b), (l, b)):
        ux, uy = x_u - bx0, by1 - y_u
        rx_pt, ry_pt = (uh - uy, ux) if rot == 90 else ((uw - ux, uh - uy) if rot == 180 else ((uy, uw - ux) if rot == 270 else (ux, uy)))
        xs.append(min(max(0.0, rx_pt * scale), float(pw)))
        ys.append(min(max(0.0, ry_pt * scale), float(ph)))
    x1, y1 = min(xs), min(ys)
    return x1, y1, max(x1, max(xs)), max(y1, max(ys)), pw, ph


def render_pdf_page_bgr(page: pdfium.PdfPage, scale: float) -> np.ndarray:
    bmp = page.render(scale=scale, limit_image_cache=True)
    try:
        arr = np.array(bmp.to_numpy(), dtype=np.uint8, copy=True, order="C")
    finally:
        bmp.close()
    if arr.ndim == 2 or (arr.ndim == 3 and arr.shape[2] == 1):
        return cv2.cvtColor(arr, cv2.COLOR_GRAY2BGR)
    return cv2.cvtColor(arr, cv2.COLOR_BGRA2BGR) if (arr.ndim == 3 and arr.shape[2] == 4) else arr


def try_extract_pdf_native_page(
    page: pdfium.PdfPage, *, page_num: int = 1, scale: float = 300.0 / 72.0
) -> tuple[bool, list[LineResult], str, int, int]:
    """Extract upright vector text lines when a digital PDF page has clean non-garbled text."""
    bx0, by0, bx1, by1 = page.get_bbox()
    bw_pt, bh_pt, rot = max(1e-6, float(bx1 - bx0)), max(1e-6, float(by1 - by0)), int(page.get_rotation() or 0) % 360
    pw, ph = max(1, round((bh_pt if rot in (90, 270) else bw_pt) * scale)), max(1, round((bw_pt if rot in (90, 270) else bh_pt) * scale))
    tp = page.get_textpage()
    try:
        non_ws = [c for c in (tp.get_text_bounded() or "") if not c.isspace()]
        if not non_ws:
            return False, [], "", pw, ph
        garbled = sum(1 for c in non_ws if c == "\ufffd" or ("\ue000" <= c <= "\uf8ff") or (ord(c) < 32 and c not in ("\t", "\n", "\r")))
        if (float(garbled) / float(len(non_ws))) >= 0.05:
            return False, [], "", pw, ph

        p_area, max_ia, sum_ia = max(1e-6, bw_pt * bh_pt), 0.0, 0.0
        for obj in page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_IMAGE]):
            ol, ob, or_, ot = obj.get_bounds()
            oa = max(0.0, min(float(bx1), float(or_)) - max(float(bx0), float(ol))) * max(0.0, min(float(by1), float(ot)) - max(float(by0), float(ob)))
            sum_ia += oa
            max_ia = max(max_ia, oa / p_area)
        img_backed = max_ia >= 0.45 or min(1.0, sum_ia / p_area) >= 0.55
        if (not img_backed and len(non_ws) < 4) or (img_backed and len(non_ws) < 200):
            return False, [], "", pw, ph

        span_y0, span_y1, native_lines = float("inf"), float("-inf"), []
        bbox_t = (float(bx0), float(by0), float(bx1), float(by1))
        for r_idx in range(tp.count_rects()):
            l, b, r, t = tp.get_rect(r_idx)
            seg_txt = " ".join((tp.get_text_bounded(l, b, r, t) or "").splitlines()).strip()
            if not seg_txt:
                continue
            x1, y1, x2, y2, _, _ = _transform_pdf_rect_to_upright_px((float(l), float(b), float(r), float(t)), bbox_t, rotation_deg=rot, scale=scale)
            span_y0, span_y1 = min(span_y0, y1, y2), max(span_y1, y1, y2)
            box = [[round(x1, 2), round(y1, 2)], [round(x2, 2), round(y1, 2)], [round(x2, 2), round(y2, 2)], [round(x1, 2), round(y2, 2)]]
            native_lines.append(LineResult(text=seg_txt, score=1.0, box=box, rect=xyxy_to_rect((x1, y1, x2, y2), pw, ph), page=page_num))

        if not native_lines or (img_backed and (max(0.0, span_y1 - span_y0) / float(max(1, ph))) < 0.15):
            return False, [], "", pw, ph
        ordered, p_text = sort_lines_reading_order(native_lines)
        return True, ordered, p_text, pw, ph
    finally:
        with contextlib.suppress(Exception):
            tp.close()


class PpOcrV6Runtime:
    """Thread-safe resident PP-OCRv6_medium + Orientation + Layout + SLANet-Plus engine."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._pdf_lock = threading.Lock()
        self._ocr_dir: Path | None = None
        self._engine: RapidOCR | None = None
        self._orient: OrientationDetector | None = None
        self._layout: LayoutTableFormatter | None = None

    def is_loaded(self, models_dir: Path) -> bool:
        with self._lock:
            return self._engine is not None and self._ocr_dir == (models_dir / "ocr")

    def ensure_loaded(self, models_dir: Path, *, load_layout: bool = False) -> None:
        ocr_dir = models_dir / "ocr"
        if not all((ocr_dir / fn).is_file() and (ocr_dir / fn).stat().st_size > 0 for fn in OCR_FILES[:3]):
            raise RuntimeError("离线识图模型未就绪")
        intra = resolve_ocr_intra_threads()
        with self._lock:
            if self._engine is None or self._ocr_dir != ocr_dir:
                params: dict[str, Any] = {
                    "Global.use_preprocess_img": False, "Global.text_score": 0.0, "Global.max_side_len": 4096,
                    "Global.log_level": "warning", "Global.model_root_dir": str(ocr_dir),
                    "Det.engine_type": EngineType.ONNXRUNTIME, "Det.ocr_version": OCRVersion.PPOCRV6,
                    "Det.lang_type": LangDet.CH, "Det.model_type": ModelType.MEDIUM,
                    "Det.limit_type": "max", "Det.limit_side_len": 2240,
                    "Det.unclip_ratio": 1.95, "Det.box_thresh": 0.36, "Det.thresh": 0.22,
                    "Cls.engine_type": EngineType.ONNXRUNTIME, "Cls.ocr_version": OCRVersion.PPOCRV5,
                    "Cls.lang_type": LangCls.CH, "Cls.model_type": ModelType.MOBILE, "Cls.cls_thresh": 0.98,
                    "Rec.engine_type": EngineType.ONNXRUNTIME, "Rec.ocr_version": OCRVersion.PPOCRV6,
                    "Rec.lang_type": LangRec.CH, "Rec.model_type": ModelType.MEDIUM, "Rec.rec_batch_num": 8,
                    "EngineConfig.onnxruntime.intra_op_num_threads": intra,
                    "EngineConfig.onnxruntime.inter_op_num_threads": 1,
                }
                eng = RapidOCR(params=params)
                orig_det = eng._load_det_model()
                eng._load_cls_model()
                rec_m = eng._load_rec_model()
                rec_m.postprocess_op = make_punct_aware_ctc_postprocess(rec_m.postprocess_op)

                def _coalesced_det(det_img: np.ndarray) -> Any:
                    d_out = orig_det(det_img)
                    if d_out.boxes is not None and len(d_out.boxes) > 0:
                        ih, iw = det_img.shape[:2]
                        d_out.boxes, d_out.scores = coalesce_and_pad_det_boxes(d_out.boxes, d_out.scores, iw, ih)
                    return d_out

                eng.text_det = _coalesced_det  # type: ignore[assignment]
                self._engine = eng
                self._orient = OrientationDetector(ocr_dir, intra_threads=intra)
                self._orient.ensure_loaded()
                self._layout = LayoutTableFormatter(ocr_dir, intra_threads=intra)
                self._ocr_dir = ocr_dir
            if load_layout and self._layout is not None:
                self._layout.ensure_loaded()

    def unload(self) -> bool:
        with self._lock:
            had = self._engine is not None
            if self._orient is not None:
                self._orient.unload()
            if self._layout is not None:
                self._layout.unload()
            self._engine, self._orient, self._layout, self._ocr_dir = None, None, None, None
        if had:
            gc.collect()
        return had

    def _infer_prepared(self, prepared: PreparedImage, *, min_score: float, page_num: int) -> list[LineResult]:
        with self._lock:
            assert self._engine is not None
            out = self._engine(prepared.image, text_score=min_score)
        if out is None or getattr(out, "boxes", None) is None or getattr(out, "txts", None) is None or getattr(out, "scores", None) is None or len(out.txts) == 0:
            return []
        lines: list[LineResult] = []
        for raw_box, txt, sc in zip(out.boxes, out.txts, out.scores):
            sv, ct = float(sc), str(txt).strip()
            if sv >= min_score and ct:
                b, r = prepared.map_box(raw_box)
                lines.append(LineResult(text=ct, score=round(sv, 4), box=b, rect=r, page=page_num))
        return lines

    def _infer_sliced(self, work_bgr: np.ndarray, *, min_score: float, page_num: int) -> list[LineResult]:
        work = maybe_invert_dark_mode(work_bgr)
        if work is work_bgr:
            work, _ = enhance_shadowed_document_photo(work)
        oh, ow = work.shape[:2]
        vertical = oh >= ow
        s_dim, l_dim = (ow, oh) if vertical else (oh, ow)
        scale = min(1.0, (float(_SLICE_MAX_SHORT_SIDE) / float(max(1, s_dim))) if s_dim > _SLICE_MAX_SHORT_SIDE else 1.0, (float(_SLICE_MAX_LONG_SIDE) / float(max(1, l_dim))) if l_dim > _SLICE_MAX_LONG_SIDE else 1.0)
        if scale < 1.0:
            sw, sh = max(1, round(ow * scale)), max(1, round(oh * scale))
            scaled, sx, sy = cv2.resize(work, (sw, sh), interpolation=cv2.INTER_AREA), float(sw) / float(ow), float(sh) / float(oh)
        else:
            scaled, sh, sw, sx, sy = work, oh, ow, 1.0, 1.0

        axis_len, intervals, pos = (sh if vertical else sw), [], 0
        while pos < axis_len:
            end = min(axis_len, pos + _SLICE_WINDOW)
            intervals.append((pos, end))
            if end >= axis_len:
                break
            pos += _SLICE_STEP
        cuts = [0.5 * float(intervals[i + 1][0] + intervals[i][1]) for i in range(len(intervals) - 1)]

        cands: list[_SliceCandidate] = []
        for s_idx, (s0, s1) in enumerate(intervals):
            sl_bgr = np.ascontiguousarray(scaled[s0:s1, :] if vertical else scaled[:, s0:s1])
            prep = prepare_bgr_image(sl_bgr, preprocess=True, max_image_side=4096, invert_dark=False, enhance_photo=False)
            for item in self._infer_prepared(prep, min_score=min_score, page_num=page_num):
                sh_box = [[pt[0] if vertical else pt[0] + float(s0), pt[1] + float(s0) if vertical else pt[1]] for pt in item.box]
                xyxy = box_xyxy(sh_box)
                c_ax = 0.5 * (xyxy[1] + xyxy[3]) if vertical else 0.5 * (xyxy[0] + xyxy[2])
                edge_d = min((c_ax - float(s0)) if s_idx > 0 else float("inf"), (float(s1) - c_ax) if (s_idx + 1) < len(intervals) else float("inf"))
                cands.append(_SliceCandidate(xyxy=xyxy, box=sh_box, text=item.text, score=item.score, edge_dist=edge_d, slice_idx=s_idx))

        out_lines: list[LineResult] = []
        for cand in _deduplicate_seam_candidates(cands, cuts=cuts, vertical=vertical):
            ob = [[round(min(max(0.0, pt[0] / sx), float(ow)), 2), round(min(max(0.0, pt[1] / sy), float(oh)), 2)] for pt in cand.box]
            out_lines.append(LineResult(text=cand.text, score=cand.score, box=ob, rect=xyxy_to_rect(box_xyxy(ob), ow, oh), page=page_num))
        return out_lines

    def recognize_bgr_page(
        self, orig_bgr: np.ndarray, models_dir: Path, *, fmt: str = "text", want_structured: bool = False, page_num: int = 1, min_score: float = _DEFAULT_MIN_SCORE
    ) -> dict[str, Any]:
        need_layout = want_structured or (fmt == "markdown")
        self.ensure_loaded(models_dir, load_layout=need_layout)
        orig_h, orig_w = orig_bgr.shape[:2]
        assert self._orient is not None and self._layout is not None

        orient_bgr, angle_90 = self._orient.detect_and_orient(orig_bgr)
        oh, ow = orient_bgr.shape[:2]
        l_side, s_side = max(oh, ow), max(1, min(oh, ow))
        should_slice = (l_side > 2560 and (float(l_side) / float(s_side)) >= 2.8) or l_side > 4096

        if should_slice:
            work_bgr, inv_deskew = orient_bgr, None
            work_lines = self._infer_sliced(work_bgr, min_score=min_score, page_num=page_num)
        else:
            work_bgr, _deg, inv_deskew = deskew_bgr_image(orient_bgr)
            work_lines = self._infer_prepared(prepare_bgr_image(work_bgr, preprocess=True, max_image_side=4096), min_score=min_score, page_num=page_num)

        ordered_work, plain_txt = sort_lines_reading_order(work_lines)
        structured = self._layout.analyze_page(work_bgr, ordered_work) if (need_layout and ordered_work and not should_slice) else None
        md_txt = str(structured.get("markdown") or plain_txt) if structured else plain_txt

        norm_boxes: list[dict[str, Any]] = []
        for ln in ordered_work:
            b_cur, r_cur = ln.box, ln.rect
            if inv_deskew is not None:
                b_cur, r_cur = unmap_deskew_box(b_cur, inv_deskew, ow, oh)
            if angle_90 != 0:
                b_cur, r_cur = map_upright_box_to_original(b_cur, angle_90, orig_w, orig_h)
            norm_boxes.append({
                "text": ln.text, "x": round(float(r_cur[0]) / float(max(1, orig_w)), 5),
                "y": round(float(r_cur[1]) / float(max(1, orig_h)), 5), "w": round(float(r_cur[2]) / float(max(1, orig_w)), 5),
                "h": round(float(r_cur[3]) / float(max(1, orig_h)), 5), "score": ln.score, "page": page_num,
            })

        return {
            "ok": True, "text": md_txt if fmt == "markdown" else plain_txt,
            "plainText": plain_txt, "markdown": md_txt,
            "lines": [{"text": ln, "page": page_num} for ln in plain_txt.splitlines() if ln.strip()],
            "boxes": norm_boxes, "width": orig_w, "height": orig_h, "structured": structured,
        }

    def recognize_pdf_page_zones(
        self, page: pdfium.PdfPage, models_dir: Path, *, page_num: int, zones: dict[str, tuple[float, float, float, float]]
    ) -> dict[str, tuple[str, str]]:
        """Extract `(text, markdown)` per active zone (`main`/`header`/`footer`) via vector fast-path or 300 DPI OCR."""
        has_main = "main" in zones
        self.ensure_loaded(models_dir, load_layout=has_main)
        assert self._layout is not None
        w_pt, h_pt = page.get_size()
        long_pt, short_pt = max(float(w_pt), float(h_pt), 1.0), max(1e-6, min(float(w_pt), float(h_pt)))
        scale = min(300.0 / PDF_POINTS_PER_INCH, (float(_SLICE_MAX_SHORT_SIDE) / short_pt) if (long_pt / short_pt) >= 2.8 else (float(_MAX_PDF_SCAN_SIDE) / long_pt))
        if (w_pt * scale) * (h_pt * scale) > float(_MAX_PDF_RENDER_PIXELS):
            scale = min(scale, math.sqrt(float(_MAX_PDF_RENDER_PIXELS) / max(1e-6, w_pt * h_pt)))

        used_native, n_lines, _ntxt, pw, ph = try_extract_pdf_native_page(page, page_num=page_num, scale=scale)
        out: dict[str, tuple[str, str]] = {}
        if used_native:
            md_bgr: np.ndarray | None = None
            for z_key, (zx, zy, zw, zh) in zones.items():
                rx0, ry0 = max(0, min(pw - 1, math.floor(zx * pw))), max(0, min(ph - 1, math.floor(zy * ph)))
                rx1, ry1 = max(rx0 + 1, min(pw, math.ceil((zx + zw) * pw))), max(ry0 + 1, min(ph, math.ceil((zy + zh) * ph)))
                z_lns = [
                    LineResult(
                        text=ln.text, score=ln.score, page=page_num,
                        box=[[max(0.0, pt[0] - rx0), max(0.0, pt[1] - ry0)] for pt in ln.box],
                        rect=xyxy_to_rect((max(0.0, ln.rect[0] - rx0), max(0.0, ln.rect[1] - ry0), max(1.0, ln.rect[0] + ln.rect[2] - rx0), max(1.0, ln.rect[1] + ln.rect[3] - ry0)), rx1 - rx0, ry1 - ry0),
                    )
                    for ln in n_lines
                    if rx0 <= (ln.rect[0] + 0.5 * ln.rect[2]) <= rx1 and ry0 <= (ln.rect[1] + 0.5 * ln.rect[3]) <= ry1
                ]
                ord_z, z_txt = sort_lines_reading_order(z_lns)
                z_md = z_txt
                if z_key == "main" and ord_z and any(len(r) >= 2 for r in group_visual_lines(ord_z)):
                    if md_bgr is None:
                        md_bgr = render_pdf_page_bgr(page, scale)
                    z_md = self._layout.format_page(np.ascontiguousarray(md_bgr[ry0:ry1, rx0:rx1]), ord_z)
                out[z_key] = (z_txt, z_md)
            return out

        page_bgr = render_pdf_page_bgr(page, scale)
        assert self._orient is not None
        orient_bgr, _ = self._orient.detect_and_orient(page_bgr)
        work_bgr, _deg, _inv = deskew_bgr_image(orient_bgr)
        wh, ww = work_bgr.shape[:2]
        w_lines = self._infer_prepared(prepare_bgr_image(work_bgr, preprocess=True, max_image_side=4096), min_score=_DEFAULT_MIN_SCORE, page_num=page_num)
        for z_key, (zx, zy, zw, zh) in zones.items():
            rx0, ry0 = max(0, min(ww - 1, math.floor(zx * ww))), max(0, min(wh - 1, math.floor(zy * wh)))
            rx1, ry1 = max(rx0 + 1, min(ww, math.ceil((zx + zw) * ww))), max(ry0 + 1, min(wh, math.ceil((zy + zh) * wh)))
            z_lns = [
                LineResult(
                    text=ln.text, score=ln.score, page=page_num,
                    box=[[max(0.0, pt[0] - rx0), max(0.0, pt[1] - ry0)] for pt in ln.box],
                    rect=xyxy_to_rect((max(0.0, ln.rect[0] - rx0), max(0.0, ln.rect[1] - ry0), max(1.0, ln.rect[0] + ln.rect[2] - rx0), max(1.0, ln.rect[1] + ln.rect[3] - ry0)), rx1 - rx0, ry1 - ry0),
                )
                for ln in w_lines
                if rx0 <= (ln.rect[0] + 0.5 * ln.rect[2]) <= rx1 and ry0 <= (ln.rect[1] + 0.5 * ln.rect[3]) <= ry1
            ]
            ord_z, z_txt = sort_lines_reading_order(z_lns)
            z_md = self._layout.format_page(np.ascontiguousarray(work_bgr[ry0:ry1, rx0:rx1]), ord_z) if (z_key == "main" and ord_z) else z_txt
            out[z_key] = (z_txt, z_md)
        return out

    def recognize_pdf_bytes(self, raw_pdf: bytes, models_dir: Path, *, fmt: str = "text") -> dict[str, Any]:
        t0, need_layout = time.perf_counter(), (fmt == "markdown")
        self.ensure_loaded(models_dir, load_layout=need_layout)
        assert self._layout is not None
        with self._pdf_lock:
            doc = pdfium.PdfDocument(raw_pdf)
        try:
            total = len(doc)
            if total <= 0:
                return {"ok": False, "code": "INVALID_IMAGE", "error": "PDF 无有效页面"}
            page_texts, page_mds, all_lines, all_boxes, first_w, first_h = [], [], [], [], 0, 0
            dpi_scale = 300.0 / PDF_POINTS_PER_INCH
            for idx in range(min(total, 50)):
                p1 = idx + 1
                with self._pdf_lock:
                    page = doc[idx]
                    try:
                        w_pt, h_pt = page.get_size()
                        long_pt, short_pt = max(float(w_pt), float(h_pt), 1.0), max(1e-6, min(float(w_pt), float(h_pt)))
                        eff_s = min(dpi_scale, (float(_SLICE_MAX_SHORT_SIDE) / short_pt) if (long_pt / short_pt) >= 2.8 else (float(_MAX_PDF_SCAN_SIDE) / long_pt))
                        if (w_pt * eff_s) * (h_pt * eff_s) > float(_MAX_PDF_RENDER_PIXELS):
                            eff_s = min(eff_s, math.sqrt(float(_MAX_PDF_RENDER_PIXELS) / max(1e-6, w_pt * h_pt)))
                        used_native, n_lines, n_txt, pw, ph = try_extract_pdf_native_page(page, page_num=p1, scale=eff_s)
                        md_bgr = render_pdf_page_bgr(page, eff_s) if (used_native and need_layout and n_lines and any(len(r) >= 2 for r in group_visual_lines(n_lines))) else None
                        page_bgr = None if used_native else render_pdf_page_bgr(page, eff_s)
                    finally:
                        with contextlib.suppress(Exception):
                            page.close()

                if used_native:
                    if idx == 0:
                        first_w, first_h = pw, ph
                    p_md = self._layout.format_page(md_bgr, n_lines) if (need_layout and md_bgr is not None) else n_txt
                    if n_txt:
                        page_texts.append(n_txt)
                        all_lines.extend({"text": ln, "page": p1} for ln in n_txt.splitlines() if ln.strip())
                    if p_md:
                        page_mds.append(p_md)
                    all_boxes.extend({"text": ln.text, "x": round(ln.rect[0] / max(1, pw), 5), "y": round(ln.rect[1] / max(1, ph), 5), "w": round(ln.rect[2] / max(1, pw), 5), "h": round(ln.rect[3] / max(1, ph), 5), "score": 1.0, "page": p1} for ln in n_lines)
                else:
                    assert page_bgr is not None
                    pres = self.recognize_bgr_page(page_bgr, models_dir, fmt=fmt, page_num=p1)
                    if idx == 0:
                        first_w, first_h = int(pres["width"]), int(pres["height"])
                    if pres["plainText"]:
                        page_texts.append(str(pres["plainText"]))
                        all_lines.extend(pres["lines"])
                    if pres["markdown"]:
                        page_mds.append(str(pres["markdown"]))
                    all_boxes.extend(pres["boxes"])

            plain_all = "\n\n".join(page_texts).strip()
            md_all = "\n\n---\n\n".join(page_mds).strip() if need_layout else plain_all
            return {
                "ok": True, "text": md_all if need_layout else plain_all, "markdown": md_all,
                "lines": all_lines, "boxes": all_boxes, "width": first_w, "height": first_h,
                "pages": min(total, 50), "elapsedMs": max(1, int(round((time.perf_counter() - t0) * 1000))),
            }
        finally:
            with self._pdf_lock, contextlib.suppress(Exception):
                doc.close()


_RUNTIME = PpOcrV6Runtime()


def is_ppocr_loaded(models_dir: Path) -> bool:
    return _RUNTIME.is_loaded(models_dir)


def warmup_ppocr_engine(models_dir: Path) -> None:
    _RUNTIME.ensure_loaded(models_dir, load_layout=False)


def unload_ppocr_engine() -> bool:
    return _RUNTIME.unload()


def ppocr_recognize_pdf_page_zones(
    page: pdfium.PdfPage, models_dir: Path, *, page_num: int, zones: dict[str, tuple[float, float, float, float]]
) -> dict[str, tuple[str, str]]:
    return _RUNTIME.recognize_pdf_page_zones(page, models_dir, page_num=page_num, zones=zones)


def ppocr_recognize_bytes(raw_bytes: bytes, models_dir: Path, *, fmt: str = "text", want_structured: bool = False) -> dict[str, Any]:
    t0 = time.perf_counter()
    if raw_bytes[:5] == b"%PDF-":
        return _RUNTIME.recognize_pdf_bytes(raw_bytes, models_dir, fmt=fmt)
    bgr = pil_to_bgr(decode_image_bytes(raw_bytes))
    res = _RUNTIME.recognize_bgr_page(bgr, models_dir, fmt=fmt, want_structured=want_structured)
    res["elapsedMs"] = max(1, int(round((time.perf_counter() - t0) * 1000)))
    return res
