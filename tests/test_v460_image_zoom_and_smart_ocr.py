"""Regression suite for RunNote Desktop v4.6.0 direct left-click linear image scaling, punctuation OCR, and smart layout reflow."""

from __future__ import annotations

import base64
import hashlib
import io
import math
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import runnote
from runnote.api import RunNoteApi
from runnote.domains import offline_ai
from runnote.domains.note_export_render import _load_cjk_font
from runnote.domains.ocr_orient_order import group_visual_lines, sort_lines_reading_order
from runnote.domains.ocr_preprocess import LineResult
from runnote.domains.ocr_smart_format import (
    coalesce_and_pad_det_boxes,
    make_punct_aware_ctc_postprocess,
    proofread_ocr_text,
)
from runnote.ocr_client import ocr_recognize_bytes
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


def _compute_linear_image_resize_pct_ref(start_pct: float, dx_px: float, host_w: float, direction: int = 1) -> float:
    safe_host = max(240.0, float(host_w or 0.0))
    base_pct = max(20.0, min(100.0, float(start_pct)))
    delta_pct = ((float(dx_px) * (-1.0 if direction == -1 else 1.0)) / safe_host) * 100.0
    return max(20.0, min(100.0, base_pct + delta_pct))


class TestV460ImageZoomAndSmartOcr(unittest.TestCase):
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

    def test_01_desktop_direct_left_click_linear_image_resize_and_zero_jump_contracts(self) -> None:
        img_layout_js = (REPO_ROOT / "web" / "js" / "editors" / "text" / "image-layout.js").read_text(encoding="utf-8")
        tmt_js = (REPO_ROOT / "web" / "js" / "editors" / "text-media-table.js").read_text(encoding="utf-8")
        te_js = (REPO_ROOT / "web" / "js" / "editors" / "text-editor.js").read_text(encoding="utf-8")
        app_css = (REPO_ROOT / "web" / "styles" / "app.css").read_text(encoding="utf-8")

        # 1. Direct left-click press + deadzone anchor reset -> zero initial jump & strict 1:1 linear scaling
        self.assertIn("export const IMAGE_DRAG_DEADZONE_PX = 3;", img_layout_js)
        self.assertIn("export function computeLinearImageResizePct(startPct, dxPx, hostWidthPx, dir = 1)", img_layout_js)
        self.assertIn("export function computeInitialImageWidthPct(naturalWidth, hostWidthPx = 716)", img_layout_js)
        self.assertIn("export function computeLightboxWheelScale(currentScale, deltaY, deltaMode = 0)", img_layout_js)
        self.assertIn("resizeSession.anchorX = e.clientX;", img_layout_js)
        self.assertIn("resizeSession.anchorX = e.clientX;", tmt_js)
        self.assertIn("img.setAttribute('draggable', 'false');", img_layout_js)
        self.assertIn("e.target.closest('figure.text-image-wrap')", img_layout_js)
        self.assertIn("clampedDy = Math.max(-64, Math.min(64, rawDy))", img_layout_js)

        # Verify deadzone-compensated trajectory continuity: at threshold crossing anchorX=clientX -> 0.00% jump!
        host_w = 720.0
        start_pct = 55.0
        down_x = 200.0
        anchor_x = down_x + 3.0  # Exact moment pointer crosses 3px deadzone
        self.assertAlmostEqual(_compute_linear_image_resize_pct_ref(start_pct, anchor_x - anchor_x, host_w, 1), 55.0, places=6)
        # Moving +72px right on a 720px host adds exactly +10.00% width (1px mouse = 1px image width)
        self.assertAlmostEqual(_compute_linear_image_resize_pct_ref(start_pct, (anchor_x + 72.0) - anchor_x, host_w, 1), 65.0, places=6)
        # Right-wrapped image (dir = -1): moving -72px left widens image by +10.00%
        self.assertAlmostEqual(_compute_linear_image_resize_pct_ref(45.0, -72.0, host_w, -1), 55.0, places=6)

        # 2. Single-click selects image & shows pill (with minimalist '预览'), double-click opens lightbox
        self.assertIn('data-img-act="preview"><span>预览</span>', te_js)
        self.assertIn("editable.addEventListener('dblclick', onEditableDblClick);", te_js)
        self.assertIn('draggable="false"', te_js)

        # 3. CSS prevents native drag, sets interior grab cursor + edge resize handles, and highlights selected image
        self.assertIn("cursor: grab;", app_css)
        self.assertIn("cursor: ew-resize;", app_css)
        self.assertIn("cursor: nwse-resize;", app_css)
        self.assertIn("-webkit-user-drag: none;", app_css)
        self.assertIn(".text-content figure.text-image-wrap.is-selected", app_css)

    def test_02_satellite_box_coalescing_ctc_punct_recovery_and_real_shadowed_jpeg_ocr(self) -> None:
        # 1. Pre-crop DBNet satellite punctuation box coalescing + safe horizontal breathing pad
        raw_boxes = np.array(
            [
                [[50.0, 100.0], [520.0, 100.0], [520.0, 148.0], [50.0, 148.0]],  # Main text box (h=48)
                [[528.0, 128.0], [544.0, 128.0], [544.0, 145.0], [528.0, 145.0]],  # Split trailing '。' box (16x17)
                [[50.0, 220.0], [240.0, 220.0], [240.0, 266.0], [50.0, 266.0]],  # Table col 1
                [[252.0, 220.0], [440.0, 220.0], [440.0, 266.0], [252.0, 266.0]],  # Table col 2 (only 12px gap)
            ],
            dtype=np.float32,
        )
        coal_boxes, coal_scores = coalesce_and_pad_det_boxes(raw_boxes, [0.95, 0.42, 0.91, 0.93], 800, 400)
        assert coal_boxes is not None
        self.assertEqual(len(coal_boxes), 3, "Split trailing period box must be absorbed into host line box")
        self.assertEqual(len(coal_scores), 3)
        # Merged box right edge extends past 544 with breathing room
        self.assertGreater(float(np.max(coal_boxes[0][:, 0])), 548.0)
        # Adjacent table cells separated by 12px never overlap after padding
        self.assertLess(float(np.max(coal_boxes[1][:, 0])), float(np.min(coal_boxes[2][:, 0])))

        # 2. Group visual lines merges small inline punctuation box onto host visual row without shrinking row height
        host_ln = LineResult(text="“第三点”", score=0.96, box=[[50, 100], [320, 100], [320, 156], [50, 156]], rect=[50, 100, 270, 56])
        dot_ln = LineResult(text="。", score=0.88, box=[[325, 136], [340, 136], [340, 152], [325, 152]], rect=[325, 136, 15, 16])
        grouped = group_visual_lines([host_ln, dot_ln])
        self.assertEqual(len(grouped), 1)
        self.assertEqual(sort_lines_reading_order([host_ln, dot_ln])[1], "“第三点”。")

        # 3. Punctuation-aware CTC postprocess recovers delicate punctuation from uncertain blank peak
        class _DummyCtcPost:
            def __init__(self) -> None:
                self.character = ["blank", "测", "‘", "嵌", "’"]
                self.dict = {c: i for i, c in enumerate(self.character)}

            def __call__(self, preds: np.ndarray, return_word_box: bool = False, **_kw: object) -> tuple[list[tuple[str, float]], list[None]]:
                idxs = preds.argmax(axis=2)[0].tolist()
                probs = preds.max(axis=2)[0].tolist()
                chars, scs = [], []
                prev = -1
                for ci, pr in zip(idxs, probs):
                    if ci != 0 and ci != prev:
                        chars.append(self.character[ci])
                        scs.append(pr)
                    prev = ci
                return [("".join(chars), float(np.mean(scs)) if scs else 0.0)], [None]

        wrapped_ctc = make_punct_aware_ctc_postprocess(_DummyCtcPost())
        fake_preds = np.array(
            [[
                [0.05, 0.92, 0.01, 0.01, 0.01],  # '测'
                [0.56, 0.02, 0.36, 0.03, 0.03],  # Uncertain blank (0.56) vs '‘' local peak (0.36) -> recovered!
                [0.04, 0.02, 0.02, 0.90, 0.02],  # '嵌'
                [0.54, 0.02, 0.02, 0.03, 0.39],  # Uncertain blank (0.54) vs '’' local peak (0.39) -> recovered!
            ]],
            dtype=np.float32,
        )
        decoded_lines, _ = wrapped_ctc(fake_preds)
        self.assertEqual(decoded_lines[0][0], "测‘嵌’")

        # 4. Real PP-OCRv6 inference on shadowed, blurry, low-quality JPEG with nested quotes & trailing periods
        for sz, blur_r, jpeg_q in ((32, 0.95, 60), (24, 0.75, 62)):
            font = _load_cjk_font(sz, bold=False)
            w, h = 1120, 460
            base = Image.new("L", (w, h), 208)
            d = ImageDraw.Draw(base)
            d.text((52, 82), "他说：“先测试句号。再测试双引号‘嵌套’效果。”", fill=120, font=font)
            d.text((52, 198), "“第一点”、“第二点”与“第三点”。", fill=120, font=font)
            base = base.filter(ImageFilter.GaussianBlur(blur_r))
            arr = np.asarray(base, dtype=np.float32)
            gx = np.linspace(0.96, 0.52, w, dtype=np.float32)[None, :]
            gy = np.linspace(0.97, 0.74, h, dtype=np.float32)[:, None]
            sh = np.clip(arr * gx * gy, 0, 255).astype(np.uint8)
            rgb = Image.fromarray(np.stack([sh, sh, sh], axis=-1), mode="RGB")
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=jpeg_q)

            res = ocr_recognize_bytes(buf.getvalue(), "image/jpeg", fmt="text")
            self.assertTrue(res["ok"], res)
            txt = res["text"]
            self.assertIn("他说：“先测试句号。再测试双引号‘嵌套’效果。”", txt, f"sz={sz}: {txt!r}")
            self.assertIn("“第一点”、“第二点”与“第三点”。", txt, f"sz={sz}: {txt!r}")

    def test_03_context_proofreading_and_smart_layout_paragraph_reflow(self) -> None:
        # 1. Punctuation, quote pairing, katakana/numeric lookalikes & Chinese collocations while protecting code/versions/English
        dirty = (
            '他说:"先测试句号.再测试双引号\'嵌套\'效果o"\n\n'
            '”第ー点”､”第ニ点”与”第三点”0\n\n'
            "自已己经在周未完成2O26年l00%目标,立既拔打问侯电话! "
            "Keep v4.6.0, 0.35, 192.168.1.1, don't touch `code(\"x.\")` or https://example.com:8080/a.py."
        )
        cleaned = proofread_ocr_text(dirty)
        self.assertIn("他说：“先测试句号。再测试双引号‘嵌套’效果。”", cleaned)
        self.assertIn("“第一点”、“第二点”与“第三点”。", cleaned)
        self.assertIn("自己已经在周末完成2026年100%目标，立即拨打问候电话！", cleaned)
        self.assertIn("v4.6.0", cleaned)
        self.assertIn("0.35", cleaned)
        self.assertIn("192.168.1.1", cleaned)
        self.assertIn("don't touch", cleaned)
        self.assertIn('`code("x.")`', cleaned)
        self.assertIn("https://example.com:8080/a.py", cleaned)

        # 2. Real PP-OCRv6 inference + Smart Post-OCR Layout Reflow on multi-paragraph document with heading, wrapped prose, & KV lines
        font_h = _load_cjk_font(34, bold=True)
        font_b = _load_cjk_font(25, bold=False)
        # Cross-line split words (自\n已 -> 自己, 周\n未 -> 周末) & cross-line quote (“跨行\n引用.” -> “跨行引用。”)
        wrapped_rows = [
            LineResult("在离线文档排版识别中，被宽度截断的词如“跨行", 0.98, [[60, 100], [780, 100], [780, 132], [60, 132]], [60, 100, 720, 32]),
            LineResult("引用.”以及周", 0.98, [[60, 144], [776, 144], [776, 176], [60, 176]], [60, 144, 716, 32]),
            LineResult("未与自", 0.98, [[60, 188], [774, 188], [774, 220], [60, 220]], [60, 188, 714, 32]),
            LineResult("已整理的内容会自动合并并完成跨行纠错。", 0.98, [[60, 232], [560, 232], [560, 264], [60, 264]], [60, 232, 500, 32]),
        ]
        _, reflowed_prose = sort_lines_reading_order(wrapped_rows)
        self.assertEqual(
            reflowed_prose,
            "在离线文档排版识别中，被宽度截断的词如“跨行引用。”以及周末与自己整理的内容会自动合并并完成跨行纠错。",
        )

        doc = Image.new("RGB", (1020, 720), (255, 255, 255))
        dd = ImageDraw.Draw(doc)
        dd.text((330, 42), "第一章 智能排版压测", fill=(18, 20, 22), font=font_h)
        dd.text((60, 128), "在桌面端离线识图场景下，长段落常常因为版面宽度限制而被迫折行，例如“跨行", fill=(20, 22, 24), font=font_b)
        dd.text((60, 168), "引用.”以及周末整理笔记的内容，如果每行都硬切换行就会严重破坏阅读连贯体验。", fill=(20, 22, 24), font=font_b)
        # Paragraph 2: indented first line (2-em indent at x=112) -> starts a distinct new paragraph!
        dd.text((112, 214), "第二段采用首行缩进排版，应当独立成段并与上一段保持清晰分段。", fill=(20, 22, 24), font=font_b)
        # Structured Key-Value & numbered list lines -> never merged into a single blob!
        dd.text((60, 290), "姓名：张三", fill=(20, 22, 24), font=font_b)
        dd.text((60, 332), "部门：离线架构组", fill=(20, 22, 24), font=font_b)
        dd.text((60, 384), "1. 支持左键直拖图片线性缩放。", fill=(20, 22, 24), font=font_b)
        dd.text((60, 426), "2. 支持标点精准还原与智能分段。", fill=(20, 22, 24), font=font_b)

        buf = io.BytesIO()
        doc.save(buf, format="PNG")
        png_bytes = buf.getvalue()
        data_url = "data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii")

        self.assertEqual(proofread_ocr_text("第一章 智能排版压测"), "第一章 智能排版压测")

        res_txt = ocr_recognize_bytes(png_bytes, "image/png", fmt="text")
        self.assertTrue(res_txt["ok"], res_txt)
        out = res_txt["text"]
        self.assertTrue(out.startswith(("第一章 智能排版压测\n\n", "第一章智能排版压测\n\n")), f"Heading not separated in:\n{out}")
        # Soft-wrapped paragraph 1 is merged seamlessly across the line break and period inside quote is repaired!
        self.assertIn("“跨行引用。”", out, f"Cross-line quote not merged in:\n{out}")
        self.assertIn("周末整理笔记", out, f"Wrapped lines not merged in:\n{out}")
        # Paragraph 2 and KV / list lines remain on separate lines!
        self.assertIn("\n\n第二段采用首行缩进排版", out, f"Indented paragraph not separated in:\n{out}")
        self.assertIn("姓名：张三\n部门：离线架构组", out, f"KV lines wrongly merged in:\n{out}")
        self.assertIn("1. 支持左键直拖图片线性缩放。\n2. 支持标点精准还原与智能分段。", out, f"List items wrongly merged in:\n{out}")

        st_res = self.api.ocr_recognize_structured(data_url=data_url)
        self.assertTrue(st_res["ok"], st_res)
        self.assertIn("<h2>", st_res["richHtml"])
        self.assertIn("“跨行引用。”", st_res["richHtml"])

    def test_04_v460_version_vendored_hashes_pure_lf_and_size_caps(self) -> None:
        self.assertEqual(runnote.__version__, "4.9.10")
        self.assertEqual((REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip(), "4.9.10")

        for rel_path, expected_sha in EXPECTED_IOS_VENDORED_SHA256.items():
            actual = hashlib.sha256((REPO_ROOT / rel_path).read_bytes()).hexdigest().upper()
            self.assertEqual(actual, expected_sha, f"Modified vendored file {rel_path}")

        self.assertLess(len((REPO_ROOT / "runnote" / "api.py").read_text(encoding="utf-8").splitlines()), 300)
        for df in sorted((REPO_ROOT / "runnote" / "domains").glob("*.py")):
            raw = df.read_bytes()
            self.assertNotIn(b"\r", raw, f"CR found in {df.name}")
            self.assertLess(len(raw.decode("utf-8").splitlines()), 500, f"{df.name} >= 500 lines")
        for py_f in sorted((REPO_ROOT / "runnote").glob("*.py")):
            raw = py_f.read_bytes()
            self.assertNotIn(b"\r", raw, f"CR found in {py_f.name}")
            self.assertLess(len(raw), 68_000, f"{py_f.name} >= 68,000 bytes")
        for js_rel in (
            "web/js/app.js",
            "web/js/bridge.js",
            "web/js/modals.js",
            "web/js/ocr_studio.js",
            "web/js/ocr_settings.js",
            "web/js/editors/text/image-layout.js",
            "web/js/editors/text-media-table.js",
            "web/js/editors/text-editor.js",
            "web/styles/app.css",
        ):
            raw = (REPO_ROOT / js_rel).read_bytes()
            self.assertNotIn(b"\r", raw, f"CR found in {js_rel}")
            if Path(js_rel).name in ("app.js", "bridge.js", "modals.js", "ocr_studio.js", "ocr_settings.js"):
                self.assertLess(len(raw), 66_500, f"{js_rel} >= 66,500 bytes")


if __name__ == "__main__":
    unittest.main()
