"""Regression suite for RunNote v3.8.0 Inline PDF Preview & Ink Annotation + Note Export to PDF & Long Image."""

from __future__ import annotations

import base64
import io
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import runnote
from runnote.api import PdfExportApiMixin, RunNoteApi
from runnote.domains.pdf_export_api import (
    A4_HEIGHT_PX,
    A4_WIDTH_PX,
    WARM_PAPER_RGB,
    slice_long_image_to_a4_pages,
)
from runnote.vault import VaultManager

FAST_KDF = {
    "algorithm": "argon2id",
    "memory_cost": 8192,
    "iterations": 1,
    "lanes": 1,
    "key_len": 32,
}


def _build_searchable_multipage_pdf(page_texts: list[str]) -> bytes:
    """Build a valid multi-page PDF 1.4 with Type1 Helvetica text streams for pypdfium2 extraction."""
    objects: list[bytes] = []

    def add_obj(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    font_id = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    pages_placeholder_id = add_obj(b"")
    page_ids: list[int] = []

    for txt in page_texts:
        safe_txt = (
            txt.encode("latin-1", errors="replace")
            .replace(b"\\", b"\\\\")
            .replace(b"(", b"\\(")
            .replace(b")", b"\\)")
        )
        stream = (
            b"1 1 1 rg 0 0 595 842 re f "
            b"0 0 0 rg BT /F1 18 Tf 72 740 Td (" + safe_txt + b") Tj ET"
        )
        content_id = add_obj(f"<< /Length {len(stream)} >>\nstream\n".encode("ascii") + stream + b"\nendstream")
        page_body = (
            f"<< /Type /Page /Parent {pages_placeholder_id} 0 R "
            f"/MediaBox [0 0 595 842] "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> "
            f"/Contents {content_id} 0 R >>"
        ).encode("ascii")
        page_ids.append(add_obj(page_body))

    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects[pages_placeholder_id - 1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("ascii")
    catalog_id = add_obj(f"<< /Type /Catalog /Pages {pages_placeholder_id} 0 R >>".encode("ascii"))

    buf = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for idx, obj_bytes in enumerate(objects, start=1):
        offsets.append(len(buf))
        buf.extend(f"{idx} 0 obj\n".encode("ascii"))
        buf.extend(obj_bytes)
        buf.extend(b"\nendobj\n")

    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    buf.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.extend(
        (
            f"trailer\n<< /Size {len(objects) + 1} /Root {catalog_id} 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(buf)


class V380PdfAndExportTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.vm = VaultManager(self.root / "RunNoteConfig", kdf_params=FAST_KDF)
        self.vm.init_vault("password", "PdfPass380")
        self.api = RunNoteApi(self.vm)

    def tearDown(self) -> None:
        self.api.shutdown()
        self._tmp.cleanup()

    def test_01_pdf_attachment_import_render_and_search_indexing(self) -> None:
        pdf_bytes = _build_searchable_multipage_pdf([
            "RUNNOTE_PDF_ALPHA_PAGE_ONE_7788",
            "RUNNOTE_PDF_OMEGA_PAGE_TWO_9900",
        ])
        src_pdf = self.root / "architecture_spec.pdf"
        src_pdf.write_bytes(pdf_bytes)

        imp = self.api.office_import_attachment(str(src_pdf))
        self.assertTrue(imp["ok"])
        self.assertEqual(imp["kind"], "pdf")
        self.assertEqual(imp["docKind"], "pdf")
        self.assertEqual(imp["pageCount"], 2)
        self.assertEqual(imp["fileName"], "architecture_spec.pdf")
        self.assertEqual(imp["fileSize"], len(pdf_bytes))
        self.assertIn("RUNNOTE_PDF_ALPHA_PAGE_ONE_7788", imp["previewText"])
        self.assertIn("RUNNOTE_PDF_OMEGA_PAGE_TWO_9900", imp["previewText"])
        aid = imp["assetId"]

        # Render 0-based page 0 and page 1 via pdf_attachment_render_page
        r0 = self.api.pdf_attachment_render_page(aid, page_index=0, scale=1.8)
        self.assertTrue(r0["ok"])
        self.assertEqual(r0["pageCount"], 2)
        self.assertEqual(r0["pageIndex"], 0)
        self.assertTrue(r0["dataUrl"].startswith("data:image/png;base64,"))
        self.assertGreater(r0["width"], 900)
        self.assertGreater(r0["height"], 1300)

        r1 = self.api.pdf_attachment_render_page(aid, page_index=1, scale=1.8)
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["pageIndex"], 1)
        self.assertEqual((r0["width"], r0["height"]), (r1["width"], r1["height"]))

        bad_page = self.api.pdf_attachment_render_page(aid, page_index=5, scale=1.8)
        self.assertFalse(bad_page["ok"])
        self.assertEqual(bad_page["code"], "INVALID_ARGUMENT")

        # Attach inline PDF card to a text note & verify search_notes indexes PDF text
        created = self.api.create_note({
            "type": "text",
            "title": "设计评审记录",
            "content": {
                "html": '<p>正文引言</p><div class="rn-doc-block" contenteditable="false" data-doc-id="doc-pdf-1"></div>',
                "markdown": "正文引言\n\n![文档](doc://doc-pdf-1)",
                "docAttachments": [
                    {
                        "id": "doc-pdf-1",
                        "assetId": aid,
                        "fileName": imp["fileName"],
                        "mime": "application/pdf",
                        "docKind": "pdf",
                        "sizeBytes": imp["fileSize"],
                        "pageCount": imp["pageCount"],
                        "previewText": imp["previewText"],
                    }
                ],
            },
        })
        self.assertTrue(created["ok"])
        note_id = created["note"]["id"]

        hits_p1 = self.api.search_notes("RUNNOTE_PDF_ALPHA_PAGE_ONE_7788")
        self.assertTrue(hits_p1["ok"])
        self.assertEqual([h["id"] for h in hits_p1["results"]], [note_id])

        hits_p2 = self.api.search_notes("RUNNOTE_PDF_OMEGA_PAGE_TWO_9900")
        self.assertTrue(hits_p2["ok"])
        self.assertEqual([h["id"] for h in hits_p2["results"]], [note_id])

        # Verify zero plaintext leakage in RunNoteConfig/ on disk
        for fpath in (self.root / "RunNoteConfig").rglob("*"):
            if fpath.is_file():
                disk_bytes = fpath.read_bytes()
                self.assertNotIn(b"RUNNOTE_PDF_ALPHA_PAGE_ONE_7788", disk_bytes)
                self.assertNotIn(b"RUNNOTE_PDF_OMEGA_PAGE_TWO_9900", disk_bytes)

    def test_02_export_annotated_pdf_with_pen_and_alpha_highlighter(self) -> None:
        pdf_bytes = _build_searchable_multipage_pdf(["Page One Clean", "Page Two Highlight"])
        data_url = "data:application/pdf;base64," + base64.b64encode(pdf_bytes).decode("ascii")
        imp = self.api.office_import_attachment(data_url, file_name="review.pdf")
        self.assertTrue(imp["ok"])
        aid = imp["assetId"]

        annotations = {
            "0": [
                {
                    "tool": "pen",
                    "color": "#D94B4B",
                    "width": 12,
                    "points": [[0.2, 0.5], [0.8, 0.5]],
                }
            ],
            "1": [
                {
                    "tool": "highlighter",
                    "color": "#F2C438",
                    "width": 28,
                    "points": [[0.2, 0.5], [0.8, 0.5]],
                }
            ],
        }

        # Headless export returns base64 multi-page PDF
        exp = self.api.pdf_attachment_export_annotated(aid, annotations, "review-annotated.pdf")
        self.assertTrue(exp["ok"])
        self.assertEqual(exp["pageCount"], 2)
        out_bytes = base64.b64decode(exp["pdfBytesB64"])
        self.assertTrue(out_bytes.startswith(b"%PDF-"))

        doc = pdfium.PdfDocument(out_bytes)
        try:
            self.assertEqual(len(doc), 2)
            p0_pil = doc[0].render(scale=1.0).to_pil().convert("RGB")
            p1_pil = doc[1].render(scale=1.0).to_pil().convert("RGB")
        finally:
            doc.close()

        # Page 0 center has crisp red pen stroke (R >> G, R >> B)
        r0, g0, b0 = p0_pil.getpixel((p0_pil.width // 2, p0_pil.height // 2))
        self.assertGreater(r0, 180)
        self.assertLess(g0, 110)
        self.assertLess(b0, 110)

        # Page 1 center has alpha-blended amber/yellow highlighter over white (high R/G, reduced B, > 120)
        r1, g1, b1 = p1_pil.getpixel((p1_pil.width // 2, p1_pil.height // 2))
        self.assertGreater(r1, 220)
        self.assertGreater(g1, 200)
        self.assertLess(b1, 225)
        self.assertGreater(b1, 120)

        # Windowed export writes via SAVE dialog
        out_disk = self.root / "saved_annotated"
        self.api.attach_window(types.SimpleNamespace(create_file_dialog=lambda *_a, **_kw: str(out_disk)))
        win_res = self.api.pdf_attachment_export_annotated(aid, json.dumps(annotations), "annotated")
        self.assertTrue(win_res["ok"])
        self.assertTrue(win_res["path"].endswith(".pdf"))
        self.assertTrue(Path(win_res["path"]).read_bytes().startswith(b"%PDF-"))
        self.api.attach_window(None)

    def test_03_export_note_long_image_and_smart_whitespace_pdf_slicing(self) -> None:
        # 1. Construct a tall 1240 x 3920 px image (> 3600px) with dark "text line" bars every 44px
        tall_h = 3920
        synth = Image.new("RGB", (A4_WIDTH_PX, tall_h), WARM_PAPER_RGB)
        sdraw = ImageDraw.Draw(synth)
        for row_top in range(60, tall_h - 60, 44):
            # 18px tall dark text bar + 26px clean warm-paper whitespace gap
            sdraw.rectangle((80, row_top, A4_WIDTH_PX - 80, row_top + 17), fill=(35, 43, 39))

        png_buf = io.BytesIO()
        synth.save(png_buf, format="PNG")
        tall_data_url = "data:image/png;base64," + base64.b64encode(png_buf.getvalue()).decode("ascii")

        created = self.api.create_note({
            "type": "text",
            "title": "超长架构笔记导出测试",
            "tags": ["导出", "长图"],
            "content": {
                "html": "".join(f"<h2>章节 {i}</h2><p>{'温润清晰的分页排版测试段落内容。' * 14}</p>" for i in range(1, 36)),
                "embeds": [],
            },
        })
        self.assertTrue(created["ok"])
        note_id = created["note"]["id"]

        # Frontend-captured 2x HiDPI long image export
        long_res = self.api.export_note_long_image(note_id, tall_data_url)
        self.assertTrue(long_res["ok"])
        self.assertEqual(long_res["width"], A4_WIDTH_PX)
        self.assertEqual(long_res["height"], tall_h)
        self.assertGreater(long_res["height"], 3600)
        decoded_png = Image.open(io.BytesIO(base64.b64decode(long_res["pngBase64"])))
        self.assertEqual(decoded_png.size, (A4_WIDTH_PX, tall_h))

        # Smart whitespace slicer directly: verify zero dark text bars are sliced at page boundaries!
        sliced_pages = slice_long_image_to_a4_pages(synth)
        self.assertGreaterEqual(len(sliced_pages), 3)
        for pg in sliced_pages:
            self.assertEqual(pg.size, (A4_WIDTH_PX, A4_HEIGHT_PX))

        pdf_res = self.api.export_note_pdf(note_id, tall_data_url)
        self.assertTrue(pdf_res["ok"])
        self.assertGreaterEqual(pdf_res["pageCount"], 3)
        pdf_bytes = base64.b64decode(pdf_res["pdfBytesB64"])
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))
        doc = pdfium.PdfDocument(pdf_bytes)
        try:
            self.assertEqual(len(doc), pdf_res["pageCount"])
            self.assertGreaterEqual(len(doc), 3)
        finally:
            doc.close()

        # Pure-backend Pillow fallback (no rendered_png_data_url!) on tall multi-page text note & other note types
        headless_long = self.api.export_note_long_image(note_id)
        self.assertTrue(headless_long["ok"])
        self.assertEqual(headless_long["width"], A4_WIDTH_PX)
        self.assertGreater(headless_long["height"], 3600)

        headless_pdf = self.api.export_note_pdf(note_id)
        self.assertTrue(headless_pdf["ok"])
        self.assertGreaterEqual(headless_pdf["pageCount"], 2)

        for ntype in ("sketch", "mindmap", "topology", "voice"):
            n_other = self.api.create_note({"type": ntype, "title": f"Mode-{ntype}"})["note"]
            self.assertTrue(self.api.export_note_long_image(n_other["id"])["ok"])
            self.assertTrue(self.api.export_note_pdf(n_other["id"])["ok"])

    def test_04_line_counts_pure_lf_and_minimalist_frontend_copy(self) -> None:
        self.assertEqual(runnote.__version__, "3.8.0")
        self.assertEqual((REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip(), "3.8.0")
        self.assertTrue(issubclass(RunNoteApi, PdfExportApiMixin))

        pdf_domain = REPO_ROOT / "runnote" / "domains" / "pdf_export_api.py"
        self.assertLess(len(pdf_domain.read_text(encoding="utf-8").splitlines()), 460)

        for df in sorted((REPO_ROOT / "runnote" / "domains").glob("*.py")):
            raw = df.read_bytes()
            self.assertEqual(raw, raw.replace(b"\r\n", b"\n"), f"CRLF found in {df.name}")
            self.assertNotIn(b"\r", raw, f"Bare CR found in {df.name}")
            n_lines = len(raw.decode("utf-8").splitlines())
            self.assertLess(n_lines, 500, f"runnote/domains/{df.name} must be < 500 lines, got {n_lines}")

        checked_files = [
            REPO_ROOT / "VERSION",
            REPO_ROOT / "runnote" / "__init__.py",
            REPO_ROOT / "runnote" / "api.py",
            REPO_ROOT / "runnote" / "office_codec.py",
            REPO_ROOT / "web" / "js" / "editors" / "text" / "pdf-viewer.js",
            REPO_ROOT / "web" / "js" / "editors" / "doc-attachment.js",
            REPO_ROOT / "web" / "js" / "editors" / "text-editor.js",
            REPO_ROOT / "web" / "js" / "modals.js",
            REPO_ROOT / "web" / "js" / "bridge.js",
            REPO_ROOT / "web" / "js" / "app.js",
            REPO_ROOT / "web" / "styles" / "doc.css",
            Path(__file__).resolve(),
        ]
        for fp in checked_files:
            self.assertTrue(fp.is_file(), f"Missing {fp}")
            raw = fp.read_bytes()
            self.assertEqual(raw, raw.replace(b"\r\n", b"\n"), f"CRLF found in {fp.name}")
            self.assertNotIn(b"\r", raw, f"Bare CR found in {fp.name}")
            self.assertTrue(raw.endswith(b"\n"), f"Missing trailing LF in {fp.name}")

        viewer_src = (REPO_ROOT / "web" / "js" / "editors" / "text" / "pdf-viewer.js").read_text(encoding="utf-8")
        for label in ("上一页", "下一页", "阅读", "画笔", "荧光笔", "橡皮", "清空", "导出带批注 PDF", "保存批注", "data-pdf-annotations"):
            self.assertIn(label, viewer_src)

        modals_src = (REPO_ROOT / "web" / "js" / "modals.js").read_text(encoding="utf-8")
        self.assertIn("导出 PDF", modals_src)
        self.assertIn("导出长图", modals_src)
        self.assertIn("exportNotePdf", modals_src)
        self.assertIn("exportNoteLongImage", modals_src)

        te_src = (REPO_ROOT / "web" / "js" / "editors" / "text-editor.js").read_text(encoding="utf-8")
        self.assertIn(".pdf", te_src)
        self.assertIn("data-pdf-annotations", te_src)


if __name__ == "__main__":
    unittest.main()
