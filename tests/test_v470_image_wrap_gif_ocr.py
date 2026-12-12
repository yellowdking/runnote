"""Regression suite for RunNote Desktop v4.7.0: 2D drag auto-wrap, pinch zoom, right-click OCR, GIF multi-frame OCR, and Windows Inno Setup installer."""

from __future__ import annotations

import base64
import hashlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import runnote
from runnote.api import RunNoteApi
from runnote.domains import offline_ai
from runnote.domains.note_export_render import _load_cjk_font
from runnote.domains.ocr_layout_api import reconstruct_table_and_formulas
from runnote.domains.ocr_nn_layout import html_table_to_rn_and_markdown
from runnote.domains.ocr_preprocess import decode_image_bytes, format_fallback_ocr_output, sniff_supported_magic
from runnote.domains.ocr_smart_format import proofread_ocr_text
from runnote.ocr_client import ocr_recognize_bytes
from runnote.vault import VaultManager
from scripts import build_portable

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


def _resolve_image_drag_wrap_mode_ref(rel_x: float) -> str:
    r = max(0.0, min(1.0, float(rel_x)))
    if r < 0.33:
        return "left"
    if r > 0.67:
        return "right"
    return "none"


def _apply_figure_wrap_mode_ref(width: int, next_wrap: str) -> tuple[str | None, int]:
    mode = next_wrap if next_wrap in ("left", "right") else "none"
    if mode in ("left", "right"):
        eff_w = 45 if (int(width or 100) > 65) else int(width or 100)
        return mode, eff_w
    return None, int(width or 100)


class TestV470ImageWrapGifOcr(unittest.TestCase):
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

    def test_01_image_2d_drag_wrap_pinch_zoom_context_ocr_and_inno_setup_contracts(self) -> None:
        img_layout_js = (REPO_ROOT / "web" / "js" / "editors" / "text" / "image-layout.js").read_text(encoding="utf-8")
        tmt_js = (REPO_ROOT / "web" / "js" / "editors" / "text-media-table.js").read_text(encoding="utf-8")
        te_js = (REPO_ROOT / "web" / "js" / "editors" / "text-editor.js").read_text(encoding="utf-8")
        app_css = (REPO_ROOT / "web" / "styles" / "app.css").read_text(encoding="utf-8")
        wf_yml = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")

        # 1. 2D drag auto-wrap helpers & DOM controller contracts
        for src in (img_layout_js, tmt_js):
            self.assertIn("export function resolveImageDragWrapMode(relXRatio, prevWrap = null)", src)
            self.assertIn("export function applyFigureWrapMode(fig, nextWrap)", src)
            self.assertIn("export function computePinchImageWidthPct(startPct, scaleRatio, isWrapped = false)", src)
        self.assertIn("WRAP_PREVIEW_LABELS = { left: '左环绕', right: '右环绕', none: '上下包裹' }", img_layout_js)
        self.assertIn("note-drop-wrap-badge", img_layout_js)
        self.assertIn(".note-drop-wrap-badge", app_css)
        self.assertIn("text-img-drag-ghost", img_layout_js)
        self.assertIn("is-live-reflow-slot", img_layout_js)
        self.assertIn("targetBlock.before(fig);", img_layout_js)

        self.assertEqual(_resolve_image_drag_wrap_mode_ref(0.12), "left")
        self.assertEqual(_resolve_image_drag_wrap_mode_ref(0.329), "left")
        self.assertEqual(_resolve_image_drag_wrap_mode_ref(0.33), "none")
        self.assertEqual(_resolve_image_drag_wrap_mode_ref(0.50), "none")
        self.assertEqual(_resolve_image_drag_wrap_mode_ref(0.67), "none")
        self.assertEqual(_resolve_image_drag_wrap_mode_ref(0.671), "right")
        self.assertEqual(_resolve_image_drag_wrap_mode_ref(0.92), "right")

        self.assertEqual(_apply_figure_wrap_mode_ref(100, "left"), ("left", 45))
        self.assertEqual(_apply_figure_wrap_mode_ref(50, "right"), ("right", 50))
        self.assertEqual(_apply_figure_wrap_mode_ref(45, "none"), (None, 45))

        # 2. Trackpad & touch two-finger pinch zoom + right-click / touch long-press direct OCR
        self.assertIn("editable.addEventListener('wheel', onWheel, { passive: false });", img_layout_js)
        self.assertIn("editable.addEventListener('contextmenu', onContextMenu);", img_layout_js)
        self.assertIn("RIGHT_LONG_PRESS_OCR_MS = 420", img_layout_js)
        self.assertIn("TOUCH_LONG_PRESS_OCR_MS = 460", img_layout_js)
        self.assertIn("onContextOcrFigure: (fig, anchorRect) => runOcrOnFigure(fig, anchorRect)", te_js)
        self.assertIn("onRectify: isGif ? null : (curFmt) => runCropOnFigure(fig, curFmt)", te_js)
        self.assertIn('data-img-act="preview"><span>预览</span></button>', te_js)
        self.assertIn('data-img-act="ocr-table"><span>识表</span></button>', te_js)
        self.assertIn('data-img-act="delete"><span>删除</span></button>', te_js)

        # 3. Windows Inno Setup .iss generation & release.yml dual Windows assets contract
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            td_path = Path(td)
            fake_build = td_path / "build"
            fake_dist = td_path / "dist"
            fake_exe = fake_dist / "RunNote.exe"
            fake_ico = fake_build / "runnote.ico"
            fake_models = td_path / "models"
            (fake_models / "ocr").mkdir(parents=True)
            (fake_models / "ocr" / "PP-OCRv6_det_medium.onnx").write_bytes(b"onnx")
            fake_dist.mkdir(parents=True)
            fake_build.mkdir(parents=True)
            fake_exe.write_bytes(b"MZ")
            fake_ico.write_bytes(b"\x00\x00\x01\x00")

            with (
                mock.patch.object(build_portable, "BUILD_DIR", fake_build),
                mock.patch.object(build_portable, "DIST_DIR", fake_dist),
                mock.patch.dict(os.environ, {"RUNNOTE_SKIP_INNO_SETUP": "1"}),
            ):
                skipped = build_portable.build_windows_inno_setup_exe(fake_exe, fake_models, fake_ico, "4.7.0")
                self.assertIsNone(skipped)
                iss_raw = (fake_build / "runnote_setup.iss").read_bytes()
                self.assertTrue(iss_raw.startswith(b"\xef\xbb\xbf"), "ISS script must start with UTF-8 BOM")
                self.assertNotIn(b"\r", iss_raw)
                iss_txt = iss_raw.decode("utf-8-sig")
                self.assertIn("AppId={{8E6A52C1-49B2-4F55-9A7D-3C1E8B42D901}", iss_txt)
                self.assertIn("AppName=润记", iss_txt)
                self.assertIn("AppVersion=4.7.0", iss_txt)
                self.assertIn(r"DefaultDirName={localappdata}\Programs\RunNote", iss_txt)
                self.assertIn("PrivilegesRequired=lowest", iss_txt)
                self.assertIn("OutputBaseFilename=RunNote-windows-x64-setup", iss_txt)
                self.assertIn("Compression=zip", iss_txt)
                self.assertIn("SolidCompression=no", iss_txt)
                self.assertIn(r'DestDir: "{app}\models"', iss_txt)
                self.assertIn(r'Name: "{autoprograms}\润记"; Filename: "{app}\RunNote.exe"', iss_txt)
                self.assertIn(r'Name: "{autodesktop}\润记"; Filename: "{app}\RunNote.exe"', iss_txt)

            fake_iscc = td_path / "Inno" / "ISCC.exe"
            (fake_iscc.parent / "Languages").mkdir(parents=True)
            (fake_iscc.parent / "Languages" / "ChineseSimplified.isl").write_text("", encoding="utf-8")
            fake_iscc.write_bytes(b"MZ")

            def _fake_iscc_run(cmd: list[str], **_kw: object) -> mock.MagicMock:
                self.assertEqual(Path(cmd[0]), fake_iscc)
                (fake_dist / "RunNote-windows-x64-setup.exe").write_bytes(b"MZ_INNO_SETUP")
                return mock.MagicMock(returncode=0, stdout="", stderr="")

            with (
                mock.patch.object(build_portable, "BUILD_DIR", fake_build),
                mock.patch.object(build_portable, "DIST_DIR", fake_dist),
                mock.patch.object(build_portable, "_find_inno_setup_iscc", return_value=fake_iscc),
                mock.patch.object(build_portable.subprocess, "run", side_effect=_fake_iscc_run),
                mock.patch.dict(os.environ, {"RUNNOTE_SKIP_INNO_SETUP": "0"}),
            ):
                built_setup = build_portable.build_windows_inno_setup_exe(fake_exe, fake_models, fake_ico, "4.7.0")
                self.assertEqual(built_setup, fake_dist / "RunNote-windows-x64-setup.exe")
                iss_zh = (fake_build / "runnote_setup.iss").read_text(encoding="utf-8-sig")
                self.assertIn(r"compiler:Languages\ChineseSimplified.isl", iss_zh)

        self.assertIn("path: dist/RunNote-windows-x64.zip", wf_yml)
        self.assertIn("path: dist/RunNote-windows-x64-setup.exe", wf_yml)
        self.assertIn("test -f RunNote-windows-x64-setup.exe", wf_yml)
        self.assertNotIn("test -f RunNote.exe", wf_yml)

    def test_02_animated_multiframe_gif_sharpest_frame_ocr_and_avif_magic(self) -> None:
        # 1. ISO-BMFF (AVIF / HEIC / HEIF) ftyp magic sniffing
        self.assertTrue(sniff_supported_magic(b"\x00\x00\x00\x1cftypavif\x00\x00\x00\x00"))
        self.assertTrue(sniff_supported_magic(b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00"))
        self.assertFalse(sniff_supported_magic(b"NOT_AN_IMAGE_HEADER"))

        # 2. Animated 3-frame GIF: Frame 0 is completely blank white, Frame 1 is blank, Frame 2 has crisp Chinese text + punctuation
        w, h = 760, 220
        font = _load_cjk_font(36, bold=False)
        f0 = Image.new("RGB", (w, h), (255, 255, 255))
        f1 = Image.new("RGB", (w, h), (252, 252, 252))
        f2 = Image.new("RGB", (w, h), (255, 255, 255))
        draw = ImageDraw.Draw(f2)
        draw.text((64, 84), "“动图识图测试。”", fill=(20, 24, 22), font=font)

        gif_buf = io.BytesIO()
        f0.save(
            gif_buf,
            format="GIF",
            save_all=True,
            append_images=[f1, f2],
            duration=[120, 120, 600],
            loop=0,
        )
        gif_bytes = gif_buf.getvalue()

        # Verify decode_image_bytes picks the high-energy text frame (not blank frame 0)
        selected = decode_image_bytes(gif_bytes)
        self.assertEqual(selected.size, (w, h))
        # Blank frame has minimum pixel >= 252; text frame has dark ink pixels < 80
        self.assertLess(int(np.min(np.asarray(selected.convert("L"), dtype=np.uint8))), 80)

        # Real PP-OCRv6 recognition on animated GIF bytes & encrypted vault GIF asset
        res = ocr_recognize_bytes(gif_bytes, "image/gif", fmt="text")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["text"].strip(), "“动图识图测试。”")

        gif_b64 = "data:image/gif;base64," + base64.b64encode(gif_bytes).decode("ascii")
        created = self.api.create_note({"type": "text", "title": "GIF识图笔记"})
        nid = created["note"]["id"]
        saved_asset = self.api.save_asset(gif_b64, "image/gif")
        self.assertTrue(saved_asset["ok"], saved_asset)
        asset_ocr = self.api.ocr_recognize_asset(saved_asset["assetId"], nid, True, "text")
        self.assertTrue(asset_ocr["ok"], asset_ocr)
        self.assertEqual(asset_ocr["text"].strip(), "“动图识图测试。”")

    def test_03_cjk_paren_comma_pass_order_table_cell_proofread_and_fallback_reflow(self) -> None:
        # 1. Parentheses / square brackets + comma / period pass ordering & numeric comma after %/digits before Hanzi
        self.assertEqual(
            proofread_ocr_text("润记(离线版), 支持识图."),
            "润记（离线版），支持识图。",
        )
        self.assertEqual(
            proofread_ocr_text("润记(离线版), 100%,立即完成."),
            "润记（离线版），100%，立即完成。",
        )
        self.assertEqual(
            proofread_ocr_text("润记[离线版], 销量1,000台, 2026年100%,立即完成."),
            "润记【离线版】，销量1,000台，2026年100%，立即完成。",
        )

        # 2. Table cell proofreading in SLANet HTML parser & heuristic 2D box table reconstructor
        rn_html, md_tbl, n_cells = html_table_to_rn_and_markdown(
            "<table><tr><td>模块(核心)</td><td>状态</td></tr>"
            "<tr><td>离线识图.</td><td>2O26年100%,立即完成.</td></tr></table>"
        )
        self.assertEqual(n_cells, 4)
        self.assertIn("模块（核心）", rn_html)
        self.assertIn("离线识图。", md_tbl)
        self.assertIn("2026年100%，立即完成。", md_tbl)

        heur_tbl = reconstruct_table_and_formulas(
            [
                {"text": "项目(名称)", "x": 0.08, "y": 0.12, "w": 0.25, "h": 0.06},
                {"text": "进度", "x": 0.55, "y": 0.12, "w": 0.25, "h": 0.06},
                {"text": "动图识图.", "x": 0.08, "y": 0.26, "w": 0.25, "h": 0.06},
                {"text": "100%,己就绪.", "x": 0.55, "y": 0.26, "w": 0.25, "h": 0.06},
            ]
        )
        self.assertTrue(heur_tbl["hasTable"])
        self.assertIn("项目（名称）", heur_tbl["tableMarkdown"])
        self.assertIn("动图识图。", heur_tbl["tableMarkdown"])
        self.assertIn("100%，已就绪。", heur_tbl["tableMarkdown"])

        # 3. Fallback OCR path (WinRT/Vision when PP-OCRv6 models are absent) runs reading-order reflow + proofreading
        fb_txt, fb_lines, _ = format_fallback_ocr_output(
            ["在离线文档排版中，被截断的词如“跨行", "引用.”与润记(离线版), 100%,立即完成."],
            [
                {"text": "在离线文档排版中，被截断的词如“跨行", "x": 0.06, "y": 0.10, "w": 0.78, "h": 0.06},
                {"text": "引用.”与润记(离线版), 100%,立即完成.", "x": 0.06, "y": 0.18, "w": 0.72, "h": 0.06},
            ],
            1000,
            500,
        )
        self.assertEqual(fb_txt, "在离线文档排版中，被截断的词如“跨行引用。”与润记（离线版），100%，立即完成。")
        self.assertEqual(len(fb_lines), 1)

        with (
            mock.patch.object(offline_ai, "ocr_models_ready", return_value=False),
            mock.patch.object(
                offline_ai,
                "_ocr_single_image_detailed",
                return_value=(
                    True,
                    ["润记(离线版), 100%,立即完成."],
                    [{"text": "润记(离线版), 100%,立即完成.", "x": 0.1, "y": 0.2, "w": 0.6, "h": 0.08}],
                    800,
                    400,
                    "",
                ),
            ),
        ):
            fb_res = offline_ai.offline_ocr_recognize_bytes(b"\x89PNG\r\n\x1a\nfake", "image/png")
            self.assertTrue(fb_res["ok"], fb_res)
            self.assertEqual(fb_res["text"], "润记（离线版），100%，立即完成。")

    def test_04_v470_version_vendored_hashes_pure_lf_and_size_caps(self) -> None:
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
        self.assertLess(
            len((REPO_ROOT / "runnote" / "domains" / "offline_ai.py").read_bytes().splitlines()),
            480,
            "offline_ai.py must remain < 480 lines",
        )
        for py_f in sorted((REPO_ROOT / "runnote").glob("*.py")):
            raw = py_f.read_bytes()
            self.assertNotIn(b"\r", raw, f"CR found in {py_f.name}")
            self.assertLess(len(raw), 68_000, f"{py_f.name} >= 68,000 bytes")
        for top_js in sorted((REPO_ROOT / "web" / "js").glob("*.js")):
            raw = top_js.read_bytes()
            self.assertNotIn(b"\r", raw, f"CR found in {top_js.name}")
            self.assertLess(len(raw), 66_500, f"{top_js.name} >= 66,500 bytes")
        for ext in ("*.py", "*.js", "*.css", "*.html", "*.yml"):
            for fp in sorted(REPO_ROOT.rglob(ext)):
                if ".venv" in fp.parts or "build" in fp.parts or "dist" in fp.parts or "vendor" in fp.parts:
                    continue
                self.assertNotIn(b"\r", fp.read_bytes(), f"CR found in {fp.relative_to(REPO_ROOT)}")


if __name__ == "__main__":
    unittest.main()
