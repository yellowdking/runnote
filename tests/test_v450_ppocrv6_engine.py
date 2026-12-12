"""Real-inference regression suite for RunNote Desktop v4.5.0 PP-OCRv6 + Orientation + PP-Layout + SLANet-Plus engine."""

from __future__ import annotations

import base64
import hashlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pypdfium2 as pdfium
from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import runnote
from runnote.api import RunNoteApi
from runnote.domains import offline_ai
from runnote.domains.note_export_render import _load_cjk_font
from runnote.domains.ocr_orient_order import (
    OCR_FILES,
    OCR_URL_MODELS,
    ORIENTATION_MODEL_FILENAME,
    ORIENTATION_SHA256,
    deskew_bgr_image,
    verify_file_sha256,
)
from runnote.domains.ocr_ppocr import is_ppocr_loaded, try_extract_pdf_native_page
from runnote.domains.ocr_preprocess import enhance_shadowed_document_photo, pil_to_bgr
from runnote.ocr_client import ocr_recognize_bytes, recognize_pdf_zones
from runnote.vault import VaultManager

FAST_KDF = {
    "algorithm": "argon2id",
    "memory_cost": 8192,
    "iterations": 1,
    "lanes": 1,
    "key_len": 32,
}

EXPECTED_IOS_VENDORED_SHA256: dict[str, str] = {
    "web/styles/tokens.css": "73290488460499FEABB361829D066C7000217310FC4E12934F3835027A5C5A05",
    "web/styles/editors.css": "B751C3B7C7BA9ABF137A1D313AFB6F745612A24BA3BBEF87E26439A55167B9CC",
    "web/js/icons.js": "FD66F14C81A3A7666D3E6B008AF7D1AFD1F474EDE07F0ED4135C187718E18087",
    "web/js/editors/sketch-editor.js": "650175874C9D33BB70B3618948DCCF58034E39E7FE4F9E531C29E0B528802BAA",
    "web/js/editors/mindmap-editor.js": "BC4A09B65DB153A33649C3C6DDBA37F8D3D69214CB73A9284C731D84811ED44B",
    "web/js/editors/topology-editor.js": "F3F5C5C6112EAFC2EDF1577F09EFEF1AD95735EF0E579ABA5AD9F8C1FDD8E7E9",
}


def _pil_to_png_and_url(img: Image.Image) -> tuple[bytes, str]:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    raw = buf.getvalue()
    return raw, "data:image/png;base64," + base64.b64encode(raw).decode("ascii")


def _build_minimal_vector_pdf(lines: list[str]) -> bytes:
    """Construct a valid PDF 1.4 document with embedded Type1 Helvetica vector text streams."""
    ops = ["BT", "/F1 18 Tf", "54 730 Td"]
    for idx, ln in enumerate(lines):
        esc = ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        if idx > 0:
            ops.append("0 -32 Td")
        ops.append(f"({esc}) Tj")
    ops.append("ET")
    stream_bytes = "\n".join(ops).encode("latin-1")

    objs: list[bytes] = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n",
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        f"5 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("latin-1") + stream_bytes + b"\nendstream\nendobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("latin-1"))
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("latin-1"))
    out.extend(f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("latin-1"))
    return bytes(out)


class TestV450PpOcrV6Engine(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        offline_ai._ocr_provider_override = None
        cls._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.root = Path(cls._tmp.name)
        cls.vm = VaultManager(cls.root / "RunNoteConfig", kdf_params=FAST_KDF)
        cls.vm.init_vault("local", "")
        cls.api = RunNoteApi(cls.vm)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.api.shutdown()
        offline_ai.unload_offline_models()
        cls._tmp.cleanup()

    def setUp(self) -> None:
        offline_ai._ocr_provider_override = None

    def test_01_mixed_cjk_english_numbers_small_crop_and_fine_deskew(self) -> None:
        font_lg = _load_cjk_font(30, bold=False)
        img = Image.new("RGB", (920, 220), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        draw.text((36, 38), "润记 RunNote v4.5.0 离线识图准确率 99.8%", fill=(20, 24, 22), font=font_lg)
        draw.text((36, 118), "架构评审：Latency 18ms，零网络外发！", fill=(20, 24, 22), font=font_lg)
        png_raw, _ = _pil_to_png_and_url(img)

        res = ocr_recognize_bytes(png_raw, "image/png", fmt="text")
        self.assertTrue(res["ok"], res)
        txt = res["text"]
        self.assertIn("润记", txt)
        self.assertIn("RunNote", txt)
        self.assertIn("4.5.0", txt)
        self.assertIn("99.8", txt)
        self.assertIn("Latency", txt)
        self.assertIn("零网络外发", txt)
        self.assertGreaterEqual(len(res["boxes"]), 2)
        for bx in res["boxes"]:
            self.assertTrue(0.0 <= bx["x"] <= 1.0 and 0.0 <= bx["y"] <= 1.0)
            self.assertTrue(0.0 < bx["w"] <= 1.0 and 0.0 < bx["h"] <= 1.0)

        # Small crop (< 64px height) -> 2.5x INTER_CUBIC upscaling + 16px white padding
        font_sm = _load_cjk_font(18, bold=False)
        tiny_crop = Image.new("RGB", (460, 42), (255, 255, 255))
        ImageDraw.Draw(tiny_crop).text((14, 9), "微缩字号放大验证 Small64px", fill=(18, 20, 18), font=font_sm)
        tiny_png, _ = _pil_to_png_and_url(tiny_crop)
        res_tiny = ocr_recognize_bytes(tiny_png, "image/png")
        self.assertTrue(res_tiny["ok"], res_tiny)
        self.assertIn("微缩字号放大验证", res_tiny["text"])
        self.assertIn("Small", res_tiny["text"])

        # Fine-angle deskew (-18°..+18°) verification on tilted document
        base_doc = Image.new("RGB", (900, 420), (255, 255, 255))
        bd = ImageDraw.Draw(base_doc)
        bd.text((90, 110), "倾斜拍摄自动微角纠偏 Deskew 8.5 deg", fill=(20, 20, 20), font=font_lg)
        bd.text((90, 185), "第二行基线对齐验证 Baseline Alignment", fill=(20, 20, 20), font=font_lg)
        bd.text((90, 260), "第三行坐标逆映射准确度测试 2026", fill=(20, 20, 20), font=font_lg)
        tilted = base_doc.rotate(-8.5, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=(255, 255, 255))
        _, est_deg, inv_m = deskew_bgr_image(pil_to_bgr(tilted))
        self.assertAlmostEqual(abs(est_deg), 8.5, delta=2.5)
        self.assertIsNotNone(inv_m)
        tilted_png, _ = _pil_to_png_and_url(tilted)
        res_tilt = ocr_recognize_bytes(tilted_png, "image/png")
        self.assertTrue(res_tilt["ok"], res_tilt)
        self.assertIn("倾斜拍摄自动微角纠偏", res_tilt["text"])
        self.assertIn("Deskew", res_tilt["text"])

    def test_02_dark_mode_ui_screenshot_and_transparent_light_ink_canvas(self) -> None:
        font = _load_cjk_font(28, bold=False)
        dark_im = Image.new("RGB", (860, 240), (20, 22, 26))  # #14161a dark background
        dd = ImageDraw.Draw(dark_im)
        dd.text((40, 46), "深色模式界面截图自动反色识别", fill=(234, 238, 244), font=font)
        dd.text((40, 126), "Dark Mode Screenshot Token 4096", fill=(192, 200, 212), font=font)
        _, dark_url = _pil_to_png_and_url(dark_im)

        res_dark = self.api.ocr_recognize_data_url(dark_url, fmt="text")
        self.assertTrue(res_dark["ok"], res_dark)
        self.assertIn("深色模式界面截图自动反色识别", res_dark["text"])
        self.assertIn("Dark Mode Screenshot Token 4096", res_dark["text"])

        # Transparent dark-mode sketch with pure light/white strokes
        rgba_im = Image.new("RGBA", (760, 180), (0, 0, 0, 0))
        ImageDraw.Draw(rgba_im).text((36, 56), "透明画布浅色笔迹识别 WhiteInk", fill=(248, 250, 252, 255), font=font)
        rgba_png, _ = _pil_to_png_and_url(rgba_im)
        res_rgba = ocr_recognize_bytes(rgba_png, "image/png")
        self.assertTrue(res_rgba["ok"], res_rgba)
        self.assertIn("透明画布浅色笔迹识别", res_rgba["text"])

    def test_03_low_contrast_shadowed_photo_and_90_180_orientation_auto_rotation(self) -> None:
        font = _load_cjk_font(30, bold=False)
        # 1. Crisp digital UI screenshot is NOT touched by shadow photo enhancer
        crisp = Image.new("RGB", (700, 200), (255, 255, 255))
        ImageDraw.Draw(crisp).text((30, 60), "高对比数字截图 Crisp UI", fill=(15, 15, 15), font=font)
        _, did_enhance_crisp = enhance_shadowed_document_photo(pil_to_bgr(crisp))
        self.assertFalse(did_enhance_crisp)

        # 2. Low-contrast grayish shadowed document photo IS enhanced and recognized cleanly
        w, h = 860, 260
        base = Image.new("L", (w, h), 205)
        ImageDraw.Draw(base).text((42, 62), "阴影低对比纸质拍照增强验证", fill=118, font=font)
        ImageDraw.Draw(base).text((42, 146), "Shadowed Document Photo CLAHE 2026", fill=118, font=font)
        arr = np.asarray(base, dtype=np.float32)
        # Apply strong diagonal shadow gradient (illumination factor 0.98 -> 0.52)
        gx = np.linspace(0.98, 0.54, w, dtype=np.float32)[None, :]
        gy = np.linspace(0.98, 0.78, h, dtype=np.float32)[:, None]
        shadowed_u8 = np.clip(arr * gx * gy, 0, 255).astype(np.uint8)
        shadow_rgb = Image.fromarray(np.stack([shadowed_u8, shadowed_u8, shadowed_u8], axis=-1), mode="RGB")

        _, did_enhance_shadow = enhance_shadowed_document_photo(pil_to_bgr(shadow_rgb))
        self.assertTrue(did_enhance_shadow)
        shadow_png, _ = _pil_to_png_and_url(shadow_rgb)
        res_shadow = ocr_recognize_bytes(shadow_png, "image/png")
        self.assertTrue(res_shadow["ok"], res_shadow)
        self.assertIn("阴影低对比纸质拍照增强验证", res_shadow["text"])
        self.assertIn("Shadowed Document Photo", res_shadow["text"])

        # 3. 90° and 180° rotated document images auto-rotate upright via rapid_orientation.onnx
        upright = Image.new("RGB", (880, 560), (255, 255, 255))
        ud = ImageDraw.Draw(upright)
        ud.text((60, 90), "第一行：方向自动矫正测试 Orientation 90 & 180", fill=(18, 20, 22), font=font)
        ud.text((60, 180), "第二行：横竖颠倒文档依然精准还原段落顺序", fill=(18, 20, 22), font=font)
        ud.text((60, 270), "第三行：Desktop Neural Engine Local Compute", fill=(18, 20, 22), font=font)
        ud.text((60, 360), "第四行：本地端侧加密笔记识图全链路闭环", fill=(18, 20, 22), font=font)

        for rot_op, label in ((Image.Transpose.ROTATE_90, "rot90"), (Image.Transpose.ROTATE_180, "rot180")):
            rot_im = upright.transpose(rot_op)
            rot_png, _ = _pil_to_png_and_url(rot_im)
            res_rot = ocr_recognize_bytes(rot_png, "image/png")
            self.assertTrue(res_rot["ok"], f"{label} failed: {res_rot}")
            self.assertIn("方向自动矫正测试", res_rot["text"], f"{label}: {res_rot['text']}")
            self.assertIn("横竖颠倒文档依然精准还原", res_rot["text"], f"{label}: {res_rot['text']}")
            self.assertIn("本地端侧加密笔记", res_rot["text"], f"{label}: {res_rot['text']}")

    def test_04_tall_4600px_long_screenshot_seam_at_y2048_deduplication(self) -> None:
        font = _load_cjk_font(30, bold=False)
        tall = Image.new("RGB", (900, 4600), (255, 255, 255))
        td = ImageDraw.Draw(tall)
        td.text((48, 220), "长截图顶部锚点 TOP_ANCHOR_01", fill=(20, 20, 20), font=font)
        # Place text directly across y = 2048 (first 2048px slice boundary!)
        td.text((48, 2030), "跨切片接缝唯一定位行 SEAM_2048_UNIQUE", fill=(20, 20, 20), font=font)
        td.text((48, 3250), "长截图腹部段落 MID_SECTION_02", fill=(20, 20, 20), font=font)
        td.text((48, 4380), "长截图底部收尾 TAIL_ANCHOR_03", fill=(20, 20, 20), font=font)

        tall_png, _ = _pil_to_png_and_url(tall)
        res_tall = ocr_recognize_bytes(tall_png, "image/png", fmt="text")
        self.assertTrue(res_tall["ok"], res_tall)
        txt = res_tall["text"]
        self.assertIn("TOP_ANCHOR_01", txt)
        self.assertIn("SEAM_2048_UNIQUE", txt)
        self.assertIn("MID_SECTION_02", txt)
        self.assertIn("TAIL_ANCHOR_03", txt)
        # Seam deduplication neither drops nor duplicates the line straddling y=2048
        self.assertEqual(txt.count("SEAM_2048_UNIQUE"), 1, f"Seam line duplicated in:\n{txt}")
        self.assertLess(txt.index("TOP_ANCHOR_01"), txt.index("SEAM_2048_UNIQUE"))
        self.assertLess(txt.index("SEAM_2048_UNIQUE"), txt.index("TAIL_ANCHOR_03"))

    def test_05_two_column_xy_cut_reading_order_and_neural_slanet_table_markdown(self) -> None:
        font = _load_cjk_font(26, bold=False)
        # 1. Two-column prose document -> Recursive Vertical-Gutter XY-Cut orders Column 1 before Column 2
        twocol = Image.new("RGB", (1200, 560), (255, 255, 255))
        cd = ImageDraw.Draw(twocol)
        left_lines = [
            "左栏第一行：双栏排版阅读顺序",
            "左栏第二行：垂直空白沟槽切分",
            "左栏第三行：完整读完左侧段落",
            "左栏第四行：左栏末尾收束标记",
        ]
        right_lines = [
            "右栏第一行：再继续阅读右侧栏",
            "右栏第二行：避免左右同行串行",
            "右栏第三行：保持学术论文连贯",
            "右栏第四行：右栏最终结束语句",
        ]
        for idx, ltxt in enumerate(left_lines):
            cd.text((56, 80 + idx * 95), ltxt, fill=(18, 20, 22), font=font)
        for idx, rtxt in enumerate(right_lines):
            cd.text((660, 80 + idx * 95), rtxt, fill=(18, 20, 22), font=font)

        twocol_png, _ = _pil_to_png_and_url(twocol)
        res_col = ocr_recognize_bytes(twocol_png, "image/png", fmt="text")
        self.assertTrue(res_col["ok"], res_col)
        col_txt = res_col["text"]
        self.assertIn("左栏第四行", col_txt)
        self.assertIn("右栏第一行", col_txt)
        self.assertLess(
            col_txt.index("左栏第四行"),
            col_txt.index("右栏第一行"),
            f"XY-Cut failed to order Column 1 before Column 2:\n{col_txt}",
        )

        # 2. Bordered table + math formula -> neural SLANet-Plus + PP-Layout Markdown & rn-table HTML
        tbl_im = Image.new("RGB", (920, 520), (255, 255, 255))
        gd = ImageDraw.Draw(tbl_im)
        col_xs = [50, 340, 610, 870]
        row_ys = [40, 120, 200, 280, 360]
        for x in col_xs:
            gd.line([(x, row_ys[0]), (x, row_ys[-1])], fill=(25, 25, 25), width=3)
        for y in row_ys:
            gd.line([(col_xs[0], y), (col_xs[-1], y)], fill=(25, 25, 25), width=3)
        cells = [
            ["模块名称", "处理耗时", "运行状态"],
            ["离线识图", "24ms", "已就绪"],
            ["版面分析", "15ms", "高精度"],
            ["语音转写", "32ms", "零外发"],
        ]
        for r_i, row in enumerate(cells):
            for c_i, val in enumerate(row):
                gd.text((col_xs[c_i] + 24, row_ys[r_i] + 24), val, fill=(18, 20, 22), font=font)
        gd.text((54, 420), "E = mc²", fill=(18, 20, 22), font=_load_cjk_font(28, bold=False))

        tbl_png, tbl_url = _pil_to_png_and_url(tbl_im)

        # Test ocr_recognize_bytes(..., fmt="markdown") & RunNoteApi.ocr_recognize_data_url(..., fmt="markdown")
        md_res = ocr_recognize_bytes(tbl_png, "image/png", fmt="markdown")
        self.assertTrue(md_res["ok"], md_res)
        self.assertEqual(md_res["format"], "markdown")
        self.assertIn("|", md_res["text"])
        self.assertIn("---", md_res["text"])
        self.assertIn("模块名称", md_res["text"])
        self.assertIn("离线识图", md_res["text"])

        api_md = self.api.ocr_recognize_data_url(tbl_url, fmt="markdown")
        self.assertTrue(api_md["ok"], api_md)
        self.assertIn("|", api_md["text"])
        self.assertIn("---", api_md["text"])

        # Test RunNoteApi.ocr_recognize_structured ("识表")
        st_res = self.api.ocr_recognize_structured(data_url=tbl_url)
        self.assertTrue(st_res["ok"], st_res)
        self.assertTrue(st_res["hasTable"], st_res)
        self.assertIn('<table class="rn-table">', st_res["tableHtml"])
        self.assertIn("离线识图", st_res["tableHtml"])
        self.assertIn("|", st_res["tableMarkdown"])

    def test_06_digital_vector_pdf_fastpath_raster_pdf_300dpi_and_multizone_pdf_ocr(self) -> None:
        # 1. Digital vector PDF fast-path
        vec_pdf = _build_minimal_vector_pdf([
            "RunNote Vector FastPath 2026",
            "Native PDF Text Extraction Verified",
        ])
        doc = pdfium.PdfDocument(vec_pdf)
        try:
            page = doc[0]
            try:
                used_native, n_lines, n_txt, _pw, _ph = try_extract_pdf_native_page(page)
            finally:
                page.close()
        finally:
            doc.close()
        self.assertTrue(used_native)
        self.assertGreaterEqual(len(n_lines), 2)
        self.assertIn("RunNote Vector FastPath 2026", n_txt)

        res_vec = ocr_recognize_bytes(vec_pdf, "application/pdf", fmt="text")
        self.assertTrue(res_vec["ok"], res_vec)
        self.assertIn("RunNote Vector FastPath 2026", res_vec["text"])
        self.assertIn("Native PDF Text Extraction Verified", res_vec["text"])

        # 2. Raster 2-page PDF with header, main (including a bordered table on page 2), and footer zones
        font = _load_cjk_font(28, bold=False)
        p1 = Image.new("RGB", (1200, 1600), (255, 255, 255))
        d1 = ImageDraw.Draw(p1)
        d1.text((100, 48), "1", fill=(40, 40, 40), font=font)
        d1.text((220, 48), "第四章 分布式存储引擎", fill=(40, 40, 40), font=font)
        d1.text((100, 240), "第一页正文：高分辨率扫描文档本地识别稳定清晰。", fill=(18, 20, 22), font=font)
        d1.text((580, 1480), "1", fill=(60, 60, 60), font=font)

        p2 = Image.new("RGB", (1200, 1600), (255, 255, 255))
        d2 = ImageDraw.Draw(p2)
        d2.text((100, 48), "2", fill=(40, 40, 40), font=font)
        d2.text((220, 48), "第四章 分布式存储引擎", fill=(40, 40, 40), font=font)
        cx = [100, 460, 780, 1080]
        ry = [240, 330, 420, 510]
        for x in cx:
            d2.line([(x, ry[0]), (x, ry[-1])], fill=(20, 20, 20), width=3)
        for y in ry:
            d2.line([(cx[0], y), (cx[-1], y)], fill=(20, 20, 20), width=3)
        p2_cells = [
            ["指标项", "吞吐量", "持久性"],
            ["顺序写", "920MB", "强一致"],
            ["随机读", "640MB", "零丢失"],
        ]
        for r_i, row in enumerate(p2_cells):
            for c_i, val in enumerate(row):
                d2.text((cx[c_i] + 24, ry[r_i] + 26), val, fill=(18, 20, 22), font=font)
        d2.text((100, 1480), "注1：多选区页眉去重与表格还原验证", fill=(40, 40, 40), font=font)

        pdf_buf = io.BytesIO()
        p1.save(pdf_buf, format="PDF", save_all=True, append_images=[p2], resolution=150.0)
        raster_pdf = pdf_buf.getvalue()

        res_raster = ocr_recognize_bytes(raster_pdf, "application/pdf", fmt="text")
        self.assertTrue(res_raster["ok"], res_raster)
        self.assertIn("高分辨率扫描文档", res_raster["text"])
        self.assertIn("顺序写", res_raster["text"])

        z_res = recognize_pdf_zones(
            raster_pdf,
            pages="1-2",
            z_main=(0.05, 0.10, 0.90, 0.78),
            z_header=(0.05, 0.01, 0.90, 0.08),
            z_footer=(0.05, 0.89, 0.90, 0.09),
            include_markdown=True,
        )
        self.assertTrue(z_res["ok"], z_res)
        self.assertIn("分布式存储引擎", z_res["header"]["text"])
        self.assertIn("P1-2", z_res["header"]["text"])
        self.assertIn("多选区页眉去重", z_res["footer"]["text"])
        self.assertNotIn("[P1]", z_res["footer"]["text"])
        self.assertIn("|", z_res["main"]["markdown"])
        self.assertIn("顺序写", z_res["main"]["markdown"])

    def test_07_v450_models_sha256_warmup_unload_lossless_png_and_architecture_caps(self) -> None:
        self.assertEqual(runnote.__version__, "4.9.10")
        self.assertEqual((REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip(), "4.9.10")

        # 1. All 6 ONNX models verified by exact SHA-256
        mdir = REPO_ROOT / "vendor" / "offline_models"
        self.assertTrue(offline_ai.ocr_models_ready(mdir))
        ocr_dir = mdir / "ocr"
        self.assertEqual(len(OCR_FILES), 6)
        for fname, (_url, expected_sha) in OCR_URL_MODELS.items():
            self.assertTrue(verify_file_sha256(ocr_dir / fname, expected_sha), f"SHA256 mismatch: {fname}")
        self.assertTrue(verify_file_sha256(ocr_dir / ORIENTATION_MODEL_FILENAME, ORIENTATION_SHA256))

        # 2. Resident async warmup + clean unload lifecycle
        offline_ai.unload_offline_models()
        self.assertFalse(is_ppocr_loaded(mdir))
        started = offline_ai.warmup_offline_voice_async(mdir, force=True)
        self.assertTrue(started)
        if offline_ai._warmup_thread is not None:
            offline_ai._warmup_thread.join(timeout=20.0)
        self.assertTrue(is_ppocr_loaded(mdir))
        offline_ai.unload_offline_models()
        self.assertFalse(is_ppocr_loaded(mdir))

        # 3. Lossless PNG handoff in ocr_studio.js & text-editor.js
        studio_js = (REPO_ROOT / "web" / "js" / "ocr_studio.js").read_text(encoding="utf-8")
        self.assertIn("toDataURL('image/png')", studio_js)
        self.assertNotIn("image/jpeg", studio_js)

        # 4. All 6 iOS-vendored files 100% untouched
        for rel_path, expected_sha in EXPECTED_IOS_VENDORED_SHA256.items():
            actual = hashlib.sha256((REPO_ROOT / rel_path).read_bytes()).hexdigest().upper()
            self.assertEqual(actual, expected_sha, f"Modified vendored file {rel_path}")

        # 5. Architectural line/byte caps, pure LF endings, and minimalist UI copy
        self.assertLess(len((REPO_ROOT / "runnote" / "api.py").read_text(encoding="utf-8").splitlines()), 300)
        for df in sorted((REPO_ROOT / "runnote" / "domains").glob("*.py")):
            raw = df.read_bytes()
            self.assertNotIn(b"\r", raw, f"CR found in {df.name}")
            self.assertLess(len(raw.decode("utf-8").splitlines()), 500, f"{df.name} >= 500 lines")
        for py_f in sorted((REPO_ROOT / "runnote").glob("*.py")):
            raw = py_f.read_bytes()
            self.assertNotIn(b"\r", raw, f"CR found in {py_f.name}")
            self.assertLess(len(raw), 68_000, f"{py_f.name} >= 68,000 bytes")
        for js_name in ("app.js", "bridge.js", "modals.js", "ocr_studio.js", "ocr_settings.js"):
            raw = (REPO_ROOT / "web" / "js" / js_name).read_bytes()
            self.assertNotIn(b"\r", raw, f"CR found in {js_name}")
            self.assertLess(len(raw), 66_500, f"{js_name} >= 66,500 bytes")

        forbidden_ui_terms = ("PP-OCR", "RapidOCR", "ONNX", "SLANet", "PicoDet", "CLAHE")
        for ui_rel in ("web/index.html", "web/js/modals.js", "web/js/ocr_settings.js", "web/js/ocr_studio.js", "web/js/editors/text-editor.js"):
            ui_src = (REPO_ROOT / ui_rel).read_text(encoding="utf-8")
            for term in forbidden_ui_terms:
                self.assertNotIn(term, ui_src, f"Forbidden tech term {term!r} found in {ui_rel}")


if __name__ == "__main__":
    unittest.main()
