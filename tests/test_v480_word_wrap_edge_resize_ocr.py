"""Regression suite for RunNote Desktop v4.8.0: Word-style live image drag & text wrap, edge/corner drag resizing, and right-click long-press OCR."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import runnote

EXPECTED_IOS_VENDORED_SHA256: dict[str, str] = {
    "web/styles/tokens.css": "73290488460499FEABB361829D066C7000217310FC4E12934F3835027A5C5A05",
    "web/styles/editors.css": "B751C3B7C7BA9ABF137A1D313AFB6F745612A24BA3BBEF87E26439A55167B9CC",
    "web/js/icons.js": "FD66F14C81A3A7666D3E6B008AF7D1AFD1F474EDE07F0ED4135C187718E18087",
    "web/js/editors/sketch-editor.js": "650175874C9D33BB70B3618948DCCF58034E39E7FE4F9E531C29E0B528802BAA",
    "web/js/editors/mindmap-editor.js": "BC4A09B65DB153A33649C3C6DDBA37F8D3D69214CB73A9284C731D84811ED44B",
    "web/js/editors/topology-editor.js": "F3F5C5C6112EAFC2EDF1577F09EFEF1AD95735EF0E579ABA5AD9F8C1FDD8E7E9",
}


def _detect_figure_resize_edge_ref(
    fig_rect: dict[str, float],
    client_x: float,
    client_y: float,
    band_px: float = 12.0,
) -> str:
    left = float(fig_rect["left"])
    top = float(fig_rect["top"])
    width = float(fig_rect.get("width", fig_rect.get("right", left) - left))
    height = float(fig_rect.get("height", fig_rect.get("bottom", top) - top))
    if width <= 0 or height <= 0:
        return ""
    right = float(fig_rect.get("right", left + width))
    bottom = float(fig_rect.get("bottom", top + height))
    if client_x < left or client_x > right or client_y < top or client_y > bottom:
        return ""

    band_x = max(4.0, min(float(band_px), width * 0.3))
    band_y = max(4.0, min(float(band_px), height * 0.3))
    near_w = (client_x - left) <= band_x
    near_e = (right - client_x) <= band_x
    near_n = (client_y - top) <= band_y
    near_s = (bottom - client_y) <= band_y

    if near_n and near_w:
        return "nw"
    if near_n and near_e:
        return "ne"
    if near_s and near_w:
        return "sw"
    if near_s and near_e:
        return "se"
    if near_w:
        return "w"
    if near_e:
        return "e"
    if near_n:
        return "n"
    if near_s:
        return "s"
    return ""


def _compute_edge_drag_resize_pct_ref(
    *,
    start_pct: float,
    dx_px: float = 0.0,
    dy_px: float = 0.0,
    host_width_px: float = 716.0,
    aspect_ratio: float = 1.5,
    edge: str = "e",
    is_centered: bool | None = None,
    is_wrapped: bool = False,
) -> float:
    wrapped = bool(is_wrapped)
    centered = (not wrapped) if is_centered is None else bool(is_centered)
    max_pct = 65.0 if wrapped else 100.0
    safe_host = max(240.0, float(host_width_px or 0.0))
    base_pct = max(20.0, min(max_pct, float(start_pct)))
    ar = float(aspect_ratio) if float(aspect_ratio or 0.0) > 0.05 else 1.5
    h_scale = 2.0 if centered else 1.0
    norm_edge = edge.lower()

    if norm_edge == "e":
        delta_w = dx_px * h_scale
    elif norm_edge == "w":
        delta_w = -dx_px * h_scale
    elif norm_edge == "s":
        delta_w = dy_px * ar
    elif norm_edge == "n":
        delta_w = -dy_px * ar
    elif norm_edge in ("nw", "ne", "sw", "se"):
        signed_dx = (-dx_px if "w" in norm_edge else dx_px) * h_scale
        signed_dy = (-dy_px if "n" in norm_edge else dy_px) * ar
        delta_w = 0.5 * (signed_dx + signed_dy)
    else:
        delta_w = dx_px * h_scale

    return max(20.0, min(max_pct, base_pct + (delta_w / safe_host) * 100.0))


def _resolve_wrap_mode_ref(rel_x: float, prev_wrap: str | None = None) -> str:
    r = max(0.0, min(1.0, float(rel_x)))
    if prev_wrap == "left":
        if r <= 0.375:
            return "left"
        if r > 0.69:
            return "right"
        return "none"
    if prev_wrap == "right":
        if r >= 0.625:
            return "right"
        if r < 0.31:
            return "left"
        return "none"
    if prev_wrap == "none":
        if r < 0.31:
            return "left"
        if r > 0.69:
            return "right"
        return "none"
    if r < 0.33:
        return "left"
    if r > 0.67:
        return "right"
    return "none"


def _extract_js_block(src: str, signature_prefix: str) -> str:
    idx = src.find(signature_prefix)
    if idx < 0:
        raise AssertionError(f"Missing JS block: {signature_prefix}")
    brace = src.find("{", idx)
    if brace < 0:
        raise AssertionError(f"Missing opening brace for: {signature_prefix}")
    depth = 0
    pos = brace
    while pos < len(src):
        ch = src[pos]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return src[idx : pos + 1]
        pos += 1
    raise AssertionError(f"Unbalanced braces in: {signature_prefix}")


class TestV480WordWrapEdgeResizeOcr(unittest.TestCase):
    def test_01_edge_and_corner_hit_detection_across_all_zones(self) -> None:
        rect = {"left": 100.0, "top": 200.0, "right": 400.0, "bottom": 400.0, "width": 300.0, "height": 200.0}
        # 4 corners (within 12px band)
        self.assertEqual(_detect_figure_resize_edge_ref(rect, 105.0, 206.0), "nw")
        self.assertEqual(_detect_figure_resize_edge_ref(rect, 394.0, 206.0), "ne")
        self.assertEqual(_detect_figure_resize_edge_ref(rect, 105.0, 395.0), "sw")
        self.assertEqual(_detect_figure_resize_edge_ref(rect, 394.0, 395.0), "se")
        # 4 edges
        self.assertEqual(_detect_figure_resize_edge_ref(rect, 108.0, 300.0), "w")
        self.assertEqual(_detect_figure_resize_edge_ref(rect, 392.0, 300.0), "e")
        self.assertEqual(_detect_figure_resize_edge_ref(rect, 250.0, 210.0), "n")
        self.assertEqual(_detect_figure_resize_edge_ref(rect, 250.0, 390.0), "s")
        # Interior grab zone (outside 12px band)
        self.assertEqual(_detect_figure_resize_edge_ref(rect, 113.0, 213.0), "")
        self.assertEqual(_detect_figure_resize_edge_ref(rect, 250.0, 300.0), "")
        self.assertEqual(_detect_figure_resize_edge_ref(rect, 387.0, 387.0), "")
        # Outside figure bounds
        self.assertEqual(_detect_figure_resize_edge_ref(rect, 90.0, 300.0), "")
        self.assertEqual(_detect_figure_resize_edge_ref(rect, 250.0, 410.0), "")
        # Small image still preserves center 40% interior grab zone
        tiny = {"left": 0.0, "top": 0.0, "width": 30.0, "height": 30.0}
        self.assertEqual(_detect_figure_resize_edge_ref(tiny, 15.0, 15.0), "")
        self.assertEqual(_detect_figure_resize_edge_ref(tiny, 2.0, 2.0), "nw")

    def test_02_edge_drag_resize_1to1_tracking_centered_vs_wrapped_and_aspect_ratio(self) -> None:
        host_w = 720.0
        # Zero deadzone jump
        self.assertAlmostEqual(
            _compute_edge_drag_resize_pct_ref(start_pct=50.0, dx_px=0.0, dy_px=0.0, host_width_px=host_w, edge="se"),
            50.0,
            places=6,
        )
        # Centered ('none' wrap, margin: 12px auto): moving right edge +36px grows total width by +72px (+10%) so right edge moves +36px (1:1!)
        self.assertAlmostEqual(
            _compute_edge_drag_resize_pct_ref(
                start_pct=50.0, dx_px=36.0, dy_px=0.0, host_width_px=host_w, edge="e", is_wrapped=False
            ),
            60.0,
            places=6,
        )
        # Centered left edge ('w'): moving -36px left grows total width by +72px (+10%)
        self.assertAlmostEqual(
            _compute_edge_drag_resize_pct_ref(
                start_pct=50.0, dx_px=-36.0, dy_px=0.0, host_width_px=host_w, edge="w", is_wrapped=False
            ),
            60.0,
            places=6,
        )
        # Wrapped ('left' or 'right'): anchored on float side, so +72px grows width by +72px (+10%), clamped to 65%
        self.assertAlmostEqual(
            _compute_edge_drag_resize_pct_ref(
                start_pct=45.0, dx_px=72.0, dy_px=0.0, host_width_px=host_w, edge="e", is_wrapped=True
            ),
            55.0,
            places=6,
        )
        self.assertAlmostEqual(
            _compute_edge_drag_resize_pct_ref(
                start_pct=60.0, dx_px=120.0, dy_px=0.0, host_width_px=host_w, edge="e", is_wrapped=True
            ),
            65.0,
            places=6,
        )
        # Vertical bottom ('s') & top ('n') aspect-ratio resize (aspectRatio=1.5 -> +48px dy = +72px width = +10%)
        self.assertAlmostEqual(
            _compute_edge_drag_resize_pct_ref(
                start_pct=50.0, dx_px=0.0, dy_px=48.0, host_width_px=host_w, aspect_ratio=1.5, edge="s"
            ),
            60.0,
            places=6,
        )
        self.assertAlmostEqual(
            _compute_edge_drag_resize_pct_ref(
                start_pct=50.0, dx_px=0.0, dy_px=-48.0, host_width_px=host_w, aspect_ratio=1.5, edge="n"
            ),
            60.0,
            places=6,
        )
        # Corner diagonal ('se' centered: dx=+36, dy=+48, ar=1.5 -> 0.5*(72+72)=72 -> +10%)
        self.assertAlmostEqual(
            _compute_edge_drag_resize_pct_ref(
                start_pct=50.0, dx_px=36.0, dy_px=48.0, host_width_px=host_w, aspect_ratio=1.5, edge="se", is_wrapped=False
            ),
            60.0,
            places=6,
        )
        # Corner diagonal ('nw' wrapped: dx=-72, dy=-48, ar=1.5 -> 0.5*(72+72)=72 -> +10%)
        self.assertAlmostEqual(
            _compute_edge_drag_resize_pct_ref(
                start_pct=45.0, dx_px=-72.0, dy_px=-48.0, host_width_px=host_w, aspect_ratio=1.5, edge="nw", is_wrapped=True
            ),
            55.0,
            places=6,
        )
        # Minimum clamp at 20%
        self.assertAlmostEqual(
            _compute_edge_drag_resize_pct_ref(
                start_pct=30.0, dx_px=-300.0, dy_px=0.0, host_width_px=host_w, edge="e", is_wrapped=False
            ),
            20.0,
            places=6,
        )

    def test_03_wrap_mode_hysteresis_and_1arg_backward_compat(self) -> None:
        # Backward-compatible 1-arg zones
        self.assertEqual(_resolve_wrap_mode_ref(0.329), "left")
        self.assertEqual(_resolve_wrap_mode_ref(0.33), "none")
        self.assertEqual(_resolve_wrap_mode_ref(0.67), "none")
        self.assertEqual(_resolve_wrap_mode_ref(0.671), "right")

        # Hysteresis from 'left': stays 'left' up to 0.375
        self.assertEqual(_resolve_wrap_mode_ref(0.36, "left"), "left")
        self.assertEqual(_resolve_wrap_mode_ref(0.375, "left"), "left")
        self.assertEqual(_resolve_wrap_mode_ref(0.376, "left"), "none")
        self.assertEqual(_resolve_wrap_mode_ref(0.70, "left"), "right")

        # Hysteresis from 'right': stays 'right' down to 0.625
        self.assertEqual(_resolve_wrap_mode_ref(0.64, "right"), "right")
        self.assertEqual(_resolve_wrap_mode_ref(0.625, "right"), "right")
        self.assertEqual(_resolve_wrap_mode_ref(0.624, "right"), "none")
        self.assertEqual(_resolve_wrap_mode_ref(0.30, "right"), "left")

        # Hysteresis from 'none': requires < 0.31 for 'left' and > 0.69 for 'right'
        self.assertEqual(_resolve_wrap_mode_ref(0.315, "none"), "none")
        self.assertEqual(_resolve_wrap_mode_ref(0.309, "none"), "left")
        self.assertEqual(_resolve_wrap_mode_ref(0.685, "none"), "none")
        self.assertEqual(_resolve_wrap_mode_ref(0.691, "none"), "right")

    def test_04_node_esm_execution_and_js_dom_css_contracts(self) -> None:
        img_layout_path = REPO_ROOT / "web" / "js" / "editors" / "text" / "image-layout.js"
        tmt_path = REPO_ROOT / "web" / "js" / "editors" / "text-media-table.js"
        app_css_path = REPO_ROOT / "web" / "styles" / "app.css"

        img_layout_js = img_layout_path.read_text(encoding="utf-8")
        tmt_js = tmt_path.read_text(encoding="utf-8")
        app_css = app_css_path.read_text(encoding="utf-8")

        # 1. Verify 100% synchronized exports & behavioral contracts in both image-layout.js and text-media-table.js
        for src in (img_layout_js, tmt_js):
            self.assertIn("export const IMAGE_DRAG_DEADZONE_PX = 3;", src)
            self.assertIn("export const IMAGE_EDGE_RESIZE_BAND_PX = 12;", src)
            self.assertIn("export const RIGHT_LONG_PRESS_OCR_MS = 420;", src)
            self.assertIn("export const TOUCH_LONG_PRESS_OCR_MS = 460;", src)
            self.assertIn("export function resolveImageDragWrapMode(relXRatio, prevWrap = null)", src)
            self.assertIn("export function detectFigureResizeEdge(figRect, clientX, clientY, bandPx = IMAGE_EDGE_RESIZE_BAND_PX)", src)
            self.assertIn("export function computeEdgeDragImageResizePct(", src)
            self.assertIn("export function computeLinearImageResizePct(startPct, dxPx, hostWidthPx, dir = 1)", src)
            self.assertIn("text-img-drag-ghost", src)
            self.assertIn("is-live-reflow-slot", src)
            self.assertIn("is-ocr-holding", src)
            self.assertIn("resizeSession.anchorX = e.clientX;", src)
            self.assertIn("resizeSession.anchorY = e.clientY;", src)
            # Redundant ⋮⋮ move handle creation removed from decorateFigureControls, but still stripped in stripTransientMediaDom
            self.assertNotIn("⋮⋮", src)
            decorate_fn = _extract_js_block(src, "export function decorateFigureControls")
            self.assertNotIn("createElement('span');\n      mh.className = 'text-img-move-handle'", decorate_fn)
            self.assertIn(".text-img-move-handle", _extract_js_block(src, "export function stripTransientMediaDom"))

            # Short right-click (contextmenu alone) MUST NOT fire onContextOcrFigure directly!
            ctx_menu_fn = _extract_js_block(src, "const onContextMenu = (e) =>")
            self.assertIn("e.preventDefault();", ctx_menu_fn)
            self.assertIn("e.stopPropagation();", ctx_menu_fn)
            self.assertNotIn("onContextOcrFigure", ctx_menu_fn)

            # Right-click long-press timer uses RIGHT_LONG_PRESS_OCR_MS and cancels on > 10px move
            right_lp_fn = _extract_js_block(src, "const startRightClickLongPress = (fig, e) =>")
            self.assertIn("is-ocr-holding", right_lp_fn)
            self.assertIn("RIGHT_LONG_PRESS_OCR_MS", right_lp_fn)
            self.assertIn("onContextOcrFigure", right_lp_fn)
            self.assertIn("> 10", src)

        # Verify shared core controller & pure helper bodies match 100% between image-layout.js and text-media-table.js
        for sig in (
            "export function resolveImageDragWrapMode",
            "export function detectFigureResizeEdge",
            "export function computeEdgeDragImageResizePct",
            "export function decorateFigureControls",
            "export function stripTransientMediaDom",
            "export function bindImageLayoutController",
        ):
            self.assertEqual(_extract_js_block(img_layout_js, sig), _extract_js_block(tmt_js, sig), f"Desynced {sig}")

        # 2. CSS contracts: centered Top-and-Bottom wrap, interior grab cursor, ghost, live reflow slot, 8-edge handles, OCR hold
        self.assertIn(".text-content figure.text-image-wrap:not([data-wrap])", app_css)
        not_wrap_rule = _extract_js_block(app_css, ".text-content figure.text-image-wrap:not([data-wrap])")
        self.assertIn("margin: 12px auto;", not_wrap_rule)
        self.assertIn("clear: both;", not_wrap_rule)

        img_rule = _extract_js_block(app_css, ".text-content figure.text-image-wrap img")
        self.assertNotIn("cursor: ew-resize;", img_rule)
        fig_rule = _extract_js_block(app_css, ".text-content figure.text-image-wrap {")
        self.assertIn("cursor: pointer;", fig_rule)
        sel_fig_rule = _extract_js_block(app_css, ".text-content figure.text-image-wrap.is-selected {")
        self.assertIn("cursor: grab;", sel_fig_rule)

        for selector in (
            ".text-img-drag-ghost",
            ".text-content figure.text-image-wrap.is-live-reflow-slot",
            ".text-content figure.text-image-wrap.is-ocr-holding",
            ".text-img-resize-handle.is-edge-nw",
            ".text-img-resize-handle.is-edge-se",
            ".text-img-resize-handle.is-edge-e",
            ".text-img-resize-handle.is-edge-n",
        ):
            self.assertIn(selector, app_css)

        # 3. If Node.js is present, execute the real ES module exports directly and assert exact parity!
        node_bin = shutil.which("node")
        if node_bin:
            mod_url = img_layout_path.as_uri()
            tmt_url = tmt_path.as_uri()
            js_probe = f"""
import * as IL from {json.dumps(mod_url)};
import * as TMT from {json.dumps(tmt_url)};

const rect = {{ left: 100, top: 200, right: 400, bottom: 400, width: 300, height: 200 }};
const results = {{
  deadzone: IL.IMAGE_DRAG_DEADZONE_PX,
  band: IL.IMAGE_EDGE_RESIZE_BAND_PX,
  rightMs: IL.RIGHT_LONG_PRESS_OCR_MS,
  touchMs: IL.TOUCH_LONG_PRESS_OCR_MS,
  tmtRightMs: TMT.RIGHT_LONG_PRESS_OCR_MS,
  edges: {{
    nw: IL.detectFigureResizeEdge(rect, 104, 205),
    ne: IL.detectFigureResizeEdge(rect, 395, 205),
    sw: IL.detectFigureResizeEdge(rect, 104, 396),
    se: IL.detectFigureResizeEdge(rect, 395, 396),
    w: IL.detectFigureResizeEdge(rect, 108, 300),
    e: IL.detectFigureResizeEdge(rect, 392, 300),
    n: IL.detectFigureResizeEdge(rect, 250, 208),
    s: IL.detectFigureResizeEdge(rect, 250, 392),
    interior: IL.detectFigureResizeEdge(rect, 250, 300),
  }},
  resize: {{
    centeredE: IL.computeEdgeDragImageResizePct({{ startPct: 50, dxPx: 36, dyPx: 0, hostWidthPx: 720, edge: 'e', isWrapped: false }}),
    wrappedE: IL.computeEdgeDragImageResizePct({{ startPct: 45, dxPx: 72, dyPx: 0, hostWidthPx: 720, edge: 'e', isWrapped: true }}),
    southAr: IL.computeEdgeDragImageResizePct({{ startPct: 50, dxPx: 0, dyPx: 48, hostWidthPx: 720, aspectRatio: 1.5, edge: 's' }}),
    cornerSeCentered: IL.computeEdgeDragImageResizePct({{ startPct: 50, dxPx: 36, dyPx: 48, hostWidthPx: 720, aspectRatio: 1.5, edge: 'se', isWrapped: false }}),
    zeroJump: IL.computeEdgeDragImageResizePct({{ startPct: 55, dxPx: 0, dyPx: 0, hostWidthPx: 720, edge: 'nw' }}),
    linearCompat: IL.computeLinearImageResizePct(55, 72, 720, 1),
  }},
  wrap: {{
    oneArgL: IL.resolveImageDragWrapMode(0.32),
    oneArgC: IL.resolveImageDragWrapMode(0.33),
    oneArgR: IL.resolveImageDragWrapMode(0.68),
    hystStayL: IL.resolveImageDragWrapMode(0.37, 'left'),
    hystExitL: IL.resolveImageDragWrapMode(0.38, 'left'),
    hystStayR: IL.resolveImageDragWrapMode(0.63, 'right'),
    hystExitR: IL.resolveImageDragWrapMode(0.62, 'right'),
    hystNoneStay: IL.resolveImageDragWrapMode(0.32, 'none'),
    hystNoneEnterL: IL.resolveImageDragWrapMode(0.30, 'none'),
  }},
}};
console.log(JSON.stringify(results));
"""
            proc = subprocess.run(
                [node_bin, "--input-type=module", "-e", js_probe],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                check=True,
            )
            out = json.loads(proc.stdout.strip())
            self.assertEqual(out["deadzone"], 3)
            self.assertEqual(out["band"], 12)
            self.assertEqual(out["rightMs"], 420)
            self.assertEqual(out["touchMs"], 460)
            self.assertEqual(out["tmtRightMs"], 420)
            self.assertEqual(
                out["edges"],
                {"nw": "nw", "ne": "ne", "sw": "sw", "se": "se", "w": "w", "e": "e", "n": "n", "s": "s", "interior": ""},
            )
            self.assertAlmostEqual(out["resize"]["centeredE"], 60.0, places=6)
            self.assertAlmostEqual(out["resize"]["wrappedE"], 55.0, places=6)
            self.assertAlmostEqual(out["resize"]["southAr"], 60.0, places=6)
            self.assertAlmostEqual(out["resize"]["cornerSeCentered"], 60.0, places=6)
            self.assertAlmostEqual(out["resize"]["zeroJump"], 55.0, places=6)
            self.assertAlmostEqual(out["resize"]["linearCompat"], 65.0, places=6)
            self.assertEqual(
                out["wrap"],
                {
                    "oneArgL": "left",
                    "oneArgC": "none",
                    "oneArgR": "right",
                    "hystStayL": "left",
                    "hystExitL": "none",
                    "hystStayR": "right",
                    "hystExitR": "none",
                    "hystNoneStay": "none",
                    "hystNoneEnterL": "left",
                },
            )

    def test_05_v480_version_vendored_hashes_pure_lf_and_macos_arm64_only(self) -> None:
        self.assertEqual(runnote.__version__, "4.9.10")
        self.assertEqual((REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip(), "4.9.10")

        for rel_path, expected_sha in EXPECTED_IOS_VENDORED_SHA256.items():
            actual = hashlib.sha256((REPO_ROOT / rel_path).read_bytes()).hexdigest().upper()
            self.assertEqual(actual, expected_sha, f"Modified iOS-vendored file {rel_path}")

        wf_yml = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        self.assertNotRegex(wf_yml, re.compile(r"macos-.*intel|x86_64-apple", re.IGNORECASE))

        for ext in ("*.py", "*.js", "*.css", "*.html", "*.yml"):
            for fp in sorted(REPO_ROOT.rglob(ext)):
                if any(part in fp.parts for part in (".venv", "build", "dist", "vendor", "__pycache__")):
                    continue
                raw = fp.read_bytes()
                self.assertNotIn(b"\r", raw, f"CR found in {fp.relative_to(REPO_ROOT)}")


if __name__ == "__main__":
    unittest.main()
