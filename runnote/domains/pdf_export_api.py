"""Inline PDF attachment preview/ink compositing and note PDF & long-image export (`runnote/domains/pdf_export_api.py`)."""

from __future__ import annotations

import base64, binascii, contextlib, io, json, math, os, re, threading, unicodedata
from pathlib import Path
from typing import Any

from ..crypto import atomic_write_bytes
from ..office_codec import (
    MAX_OFFICE_RAW_BYTES,
    classify_doc_kind,
    extract_pdf_metadata_and_text,
    normalize_doc_mime_and_ext,
    parse_office_bytes,
)
from ..vault import VaultLockedError
from .diag import _decode_data_url, _err, diag_logger
from .note_export_render import (
    A4_DPI,
    A4_HEIGHT_PX,
    A4_WIDTH_PX,
    PAGE_SLICE_BAND_PX,
    WARM_PAPER_RGB,
    parse_rgb_color,
    render_note_long_pil,
    slice_long_image_to_a4_pages,
)

__all__ = [
    "A4_DPI",
    "A4_HEIGHT_PX",
    "A4_WIDTH_PX",
    "PAGE_SLICE_BAND_PX",
    "PdfExportApiMixin",
    "composite_strokes_on_image",
    "normalize_pdf_page_annotations",
    "render_note_long_pil",
    "slice_long_image_to_a4_pages",
]


def _normalize_stroke_item(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    tool = "highlighter" if str(raw.get("tool") or raw.get("kind") or "pen").strip().lower() == "highlighter" else "pen"
    pts: list[tuple[float, float]] = []
    for pt in raw.get("points") or []:
        with contextlib.suppress(KeyError, TypeError, ValueError, IndexError):
            nx, ny = (float(pt["x"]), float(pt["y"])) if isinstance(pt, dict) else (float(pt[0]), float(pt[1]))
            if math.isfinite(nx) and math.isfinite(ny):
                pts.append((max(0.0, min(1.0, nx)), max(0.0, min(1.0, ny))))
    if not pts:
        return None
    default_w = 18.0 if tool == "highlighter" else 3.5
    try:
        width = float(raw.get("width") or default_w)
    except (TypeError, ValueError):
        width = default_w
    return {"tool": tool, "color": raw.get("color") or "#D94B4B", "width": width, "points": pts}


def normalize_pdf_page_annotations(raw_anns: Any) -> dict[int, list[dict[str, Any]]]:
    parsed = raw_anns
    if isinstance(parsed, str):
        if not parsed.strip():
            return {}
        with contextlib.suppress(json.JSONDecodeError):
            parsed = json.loads(parsed)
    out: dict[int, list[dict[str, Any]]] = {}
    if isinstance(parsed, dict):
        for k, val in parsed.items():
            with contextlib.suppress(ValueError):
                p_idx = int(str(k).strip())
                if p_idx >= 0 and isinstance(val, list):
                    if strokes := [st for item in val if (st := _normalize_stroke_item(item)) is not None]:
                        out[p_idx] = strokes
    elif isinstance(parsed, list):
        for idx, entry in enumerate(parsed):
            items = entry.get("strokes") if isinstance(entry, dict) else (entry if isinstance(entry, list) else None)
            if not isinstance(items, list):
                continue
            with contextlib.suppress(TypeError, ValueError):
                p_idx = int(entry.get("pageIndex", entry.get("page", idx))) if isinstance(entry, dict) else idx
                if p_idx >= 0 and (strokes := [st for item in items if (st := _normalize_stroke_item(item)) is not None]):
                    out[p_idx] = strokes
    return out


def composite_strokes_on_image(base_rgb: Any, strokes: list[dict[str, Any]]) -> Any:
    from PIL import Image, ImageDraw

    if not strokes:
        return base_rgb.convert("RGB")
    w, h = base_rgb.size
    rgba = base_rgb.convert("RGBA")
    for st in strokes:
        pts = st.get("points") or []
        if not pts:
            continue
        is_hl = st.get("tool") == "highlighter"
        r, g, b = parse_rgb_color(st.get("color"))
        alpha = 96 if is_hl else 245
        raw_w = float(st.get("width") or (18.0 if is_hl else 3.5))
        px_w = max(2, int(round(raw_w * w if 0.0 < raw_w < 0.2 else raw_w * (w / 900.0))))
        rad = px_w * 0.5
        layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(layer)
        px_pts = [(nx * w, ny * h) for nx, ny in pts]
        if len(px_pts) >= 2:
            draw.line(px_pts, fill=(r, g, b, alpha), width=px_w, joint="curve")
        for x, y in (px_pts[0], px_pts[-1]) if len(px_pts) > 2 else px_pts:
            draw.ellipse((x - rad, y - rad, x + rad, y + rad), fill=(r, g, b, alpha))
        rgba = Image.alpha_composite(rgba, layer)
    return rgba.convert("RGB")


class PdfExportApiMixin:
    """Inline PDF attachment preview/annotation export and full-note PDF / long-image export."""

    _vault: Any
    _lock: threading.RLock
    _window: Any

    def _finish_binary_export(
        self,
        raw_bytes: bytes,
        default_name: str,
        file_types: tuple[str, ...],
        headless_payload: dict[str, Any],
        extra_meta: dict[str, Any],
    ) -> dict[str, Any]:
        if self._window is None:
            return {"ok": True, **headless_payload, **extra_meta}
        chosen = self._pick_save_path(default_name, file_types)
        if not chosen:
            return _err("已取消", code="CANCELLED", cancelled=True)
        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")
        try:
            atomic_write_bytes(Path(chosen), raw_bytes)
            return {"ok": True, "path": chosen, **extra_meta}
        except OSError as exc:
            return _err(str(exc) or "导出失败", code="IO_ERROR")

    def office_import_attachment(
        self,
        file_path_or_data_url: str = "",
        file_name: str = "",
        note_id: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")
        src = (file_path_or_data_url or "").strip()
        eff_name = (file_name or "").strip()
        detected_mime = ""
        if not src:
            chosen = self._pick_open_path(("文档表格演示 (*.pdf;*.docx;*.xlsx;*.pptx;*.csv;*.tsv;*.txt;*.md;*.rtf;*.doc;*.xls;*.ppt)", "所有文件 (*.*)"))
            if not chosen:
                return _err("已取消", code="CANCELLED", cancelled=True)
            src = chosen
        try:
            if src.startswith("data:"):
                raw, detected_mime = _decode_data_url(src)
            elif Path(src).is_file():
                fpath = Path(src)
                if fpath.stat().st_size > MAX_OFFICE_RAW_BYTES:
                    raise ValueError("文档体积超出上限")
                raw = fpath.read_bytes()
                eff_name = eff_name or fpath.name
            else:
                try:
                    raw = base64.b64decode(src, validate=True)
                except (binascii.Error, ValueError) as exc:
                    raise FileNotFoundError("找不到所选文件") from exc
            if not raw:
                raise ValueError("所选文件为空")
            if len(raw) > MAX_OFFICE_RAW_BYTES:
                raise ValueError("文档体积超出上限")

            is_pdf = bytes(raw[:5]).startswith(b"%PDF-")
            fname = unicodedata.normalize("NFC", os.path.basename(eff_name or ("文档.pdf" if is_pdf else "文档.docx")))
            norm_mime, _ = normalize_doc_mime_and_ext(fname, "application/pdf" if is_pdf else detected_mime)
            if is_pdf:
                norm_mime = "application/pdf"
            doc_kind = "pdf" if is_pdf else classify_doc_kind(fname, norm_mime)

            page_count, preview_text = 1, ""
            if doc_kind == "pdf":
                pdf_meta = extract_pdf_metadata_and_text(raw)
                page_count, preview_text = int(pdf_meta["pageCount"]), str(pdf_meta["previewText"])
            else:
                with contextlib.suppress(Exception):
                    parsed = parse_office_bytes(raw, file_name=fname, mime=norm_mime)
                    if parsed.get("editableText"):
                        preview_text = str(parsed["editableText"])[:8000]
                    elif parsed.get("slides"):
                        page_count = max(1, len(parsed["slides"]))
                        preview_text = "\n".join(f"{s.get('title', '')} {s.get('body', '')}".strip() for s in parsed["slides"])[:8000]
                    elif parsed.get("sheets"):
                        page_count = max(1, len(parsed["sheets"]))
                        preview_text = "\n".join(" ".join(str(c) for c in r if c) for sh in parsed["sheets"] for r in (sh.get("rows") or [])[:80])[:8000]

            with self._lock:
                aid, saved_mime = self._vault.save_asset_bytes(raw, mime=norm_mime)
                if note_id and preview_text and self._vault.has_note(str(note_id)):
                    self._vault.update_note_ocr_text(str(note_id), preview_text, append=True)
            diag_logger.record("DOC", "DOC-IMPORT", "office_import_attachment", ok=True, detail=f"kind={doc_kind}")
            return {
                "ok": True,
                "kind": doc_kind,
                "docKind": doc_kind,
                "pageCount": page_count,
                "fileName": fname,
                "fileSize": len(raw),
                "sizeBytes": len(raw),
                "mime": saved_mime,
                "assetId": aid,
                "previewText": preview_text,
            }
        except Exception as exc:
            diag_logger.record("DOC", "DOC-IMPORT_ERR", "office_import_attachment", ok=False, detail=str(exc))
            return self._map_exception(exc)

    def pdf_attachment_render_page(self, asset_id: str, page_index: int = 0, scale: float = 1.8) -> dict[str, Any]:
        import pypdfium2 as pdfium

        def _run() -> dict[str, Any]:
            raw, _ = self._vault.get_asset_bytes(str(asset_id or "").strip().lower())
            if not raw or not bytes(raw[:5]).startswith(b"%PDF-"):
                raise ValueError("无效的 PDF 资源")
            idx = int(page_index)
            eff_scale = max(0.5, min(4.0, float(scale or 1.8)))
            doc = pdfium.PdfDocument(raw)
            try:
                page_count = len(doc)
                if page_count <= 0 or idx < 0 or idx >= page_count:
                    raise ValueError("页码超出范围")
                w_pt, h_pt = doc.get_page_size(idx)
                eff_scale = min(eff_scale, 3600.0 / max(float(w_pt), float(h_pt), 1.0))
                page = doc[idx]
                try:
                    bmp = page.render(scale=eff_scale)
                    try:
                        pil_img = bmp.to_pil().convert("RGB")
                    finally:
                        with contextlib.suppress(Exception):
                            bmp.close()
                finally:
                    page.close()
            finally:
                doc.close()
            buf = io.BytesIO()
            pil_img.save(buf, format="PNG", compress_level=3)
            return {
                "ok": True,
                "dataUrl": f"data:image/png;base64,{base64.b64encode(buf.getvalue()).decode('ascii')}",
                "width": pil_img.width,
                "height": pil_img.height,
                "pageCount": page_count,
                "pageIndex": idx,
            }

        return self._safe_call(_run)

    def pdf_attachment_export_annotated(self, asset_id: str, page_annotations: Any = None, output_filename: str = "") -> dict[str, Any]:
        import pypdfium2 as pdfium

        try:
            with self._lock:
                raw, _ = self._vault.get_asset_bytes(str(asset_id or "").strip().lower())
            if not raw or not bytes(raw[:5]).startswith(b"%PDF-"):
                raise ValueError("无效的 PDF 资源")
            anns_map = normalize_pdf_page_annotations(page_annotations)
            rendered_pages: list[Any] = []
            doc = pdfium.PdfDocument(raw)
            try:
                page_count = len(doc)
                if page_count <= 0:
                    raise ValueError("PDF 无有效页面")
                for idx in range(page_count):
                    w_pt, h_pt = doc.get_page_size(idx)
                    eff_scale = min(A4_DPI / 72.0, 3200.0 / max(float(w_pt), float(h_pt), 1.0))
                    page = doc[idx]
                    try:
                        bmp = page.render(scale=eff_scale)
                        try:
                            pil_page = bmp.to_pil().convert("RGB")
                        finally:
                            with contextlib.suppress(Exception):
                                bmp.close()
                    finally:
                        page.close()
                    rendered_pages.append(composite_strokes_on_image(pil_page, anns_map[idx]) if idx in anns_map else pil_page)
            finally:
                doc.close()
            buf = io.BytesIO()
            rendered_pages[0].save(buf, format="PDF", save_all=True, append_images=rendered_pages[1:], resolution=A4_DPI)
            pdf_bytes = buf.getvalue()
        except Exception as exc:
            return self._map_exception(exc)

        clean_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", os.path.basename((output_filename or "").strip())).rstrip(". ") or "批注文档.pdf"
        if not clean_name.lower().endswith(".pdf"):
            clean_name = f"{Path(clean_name).stem}.pdf"
        return self._finish_binary_export(
            pdf_bytes,
            clean_name,
            ("PDF 文档 (*.pdf)", "所有文件 (*.*)"),
            {"pdfBytesB64": base64.b64encode(pdf_bytes).decode("ascii")},
            {"pageCount": page_count},
        )

    def _prepare_note_long_image(self, note_id: str, rendered_png_data_url: str = "") -> tuple[dict[str, Any], Any]:
        from PIL import Image

        with self._lock:
            note = self._vault.get_note(str(note_id or "").strip())
        if (rendered_png_data_url or "").strip():
            raw_png, _ = _decode_data_url(rendered_png_data_url)
            src = Image.open(io.BytesIO(raw_png)).convert("RGB")
            if src.width < 960:
                framed = Image.new("RGB", (max(A4_WIDTH_PX, src.width + 72), src.height + 72), WARM_PAPER_RGB)
                framed.paste(src, ((framed.width - src.width) // 2, 36))
                return note, framed
            return note, src
        with self._lock:
            if not self._vault.is_unlocked:
                raise VaultLockedError("尚未解锁")
            return note, render_note_long_pil(note, vault=self._vault)

    def export_note_long_image(self, note_id: str, rendered_png_data_url: str = "") -> dict[str, Any]:
        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")
            if self._vault.is_note_locked_effective(str(note_id or "").strip()):
                return _err("请先解锁该笔记", code="NOTE_LOCKED")
        try:
            note, img = self._prepare_note_long_image(note_id, rendered_png_data_url)
            buf = io.BytesIO()
            img.save(buf, format="PNG", compress_level=4)
            png_bytes = buf.getvalue()
        except Exception as exc:
            return self._map_exception(exc)
        safe_title = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(note.get("title") or "润记长图").strip()) or "润记长图"
        return self._finish_binary_export(
            png_bytes,
            f"{safe_title}.png",
            ("PNG 图片 (*.png)", "所有文件 (*.*)"),
            {"pngBase64": base64.b64encode(png_bytes).decode("ascii")},
            {"width": img.width, "height": img.height},
        )

    def export_note_image(self, note_id: str, rendered_png_data_url: str = "") -> dict[str, Any]:
        return self.export_note_long_image(note_id, rendered_png_data_url)

    def export_note_pdf(self, note_id: str, rendered_png_data_url: str = "") -> dict[str, Any]:
        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")
            if self._vault.is_note_locked_effective(str(note_id or "").strip()):
                return _err("请先解锁该笔记", code="NOTE_LOCKED")
        try:
            note, img = self._prepare_note_long_image(note_id, rendered_png_data_url)
            pages = slice_long_image_to_a4_pages(img)
            buf = io.BytesIO()
            pages[0].save(buf, format="PDF", save_all=True, append_images=pages[1:], resolution=A4_DPI)
            pdf_bytes = buf.getvalue()
        except Exception as exc:
            return self._map_exception(exc)
        safe_title = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(note.get("title") or "润记导出").strip()) or "润记导出"
        return self._finish_binary_export(
            pdf_bytes,
            f"{safe_title}.pdf",
            ("PDF 文档 (*.pdf)", "所有文件 (*.*)"),
            {"pdfBytesB64": base64.b64encode(pdf_bytes).decode("ascii")},
            {"pageCount": len(pages)},
        )
