"""Regression suite for v3.0.2 smart quad region auto-matching on Windows & macOS."""

from __future__ import annotations

from pathlib import Path
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]


class V302QuadDetectionContractTests(unittest.TestCase):
    def test_quad_detect_and_ocr_studio_smart_matching_contracts(self) -> None:
        quad_js_path = REPO_ROOT / "web" / "js" / "quad_detect.js"
        studio_js_path = REPO_ROOT / "web" / "js" / "ocr_studio.js"

        self.assertTrue(quad_js_path.is_file(), "web/js/quad_detect.js must exist")
        quad_bytes = quad_js_path.read_bytes()
        studio_bytes = studio_js_path.read_bytes()

        for name, raw in (("quad_detect.js", quad_bytes), ("ocr_studio.js", studio_bytes)):
            norm = raw.replace(b"\r\n", b"\n")
            self.assertNotIn(b"\r", norm, f"Bare CR in {name}")
            self.assertLess(len(norm), 66_500, f"{name} exceeds 66.5KB cap")

        quad_js = quad_js_path.read_text(encoding="utf-8")
        studio_js = studio_js_path.read_text(encoding="utf-8")

        # Multi-cue smart quadrilateral pipeline contracts
        for required_symbol in (
            "export function defaultInsetQuad(",
            "export function orderQuadClockwise(",
            "export function isQuadConvex(",
            "export function quadAreaNormalized(",
            "export function detectQuadFromRgba(",
            "export function detectDocumentQuad(",
            "function morphClose3x3(",
            "function convexHull2D(",
            "function fitMaxAreaQuadOnHull(",
            "function extractQuadsFromMask(",
            "function detectHoughBorderQuads(",
            "function refineQuadWithLocalEdges(",
        ):
            self.assertIn(required_symbol, quad_js)

        # Verify ocr_studio.js wires autoQuad on open/rotate, reset -> autoQuad, and full -> [0..1]
        self.assertIn("from './quad_detect.js';", studio_js)
        self.assertIn("autoQuad = detectDocumentQuad(stageImgCanvas);", studio_js)
        self.assertIn("quad = autoQuad.map((p) => ({ ...p }));", studio_js)
        self.assertIn("{ x: 0, y: 0 }", studio_js)
        self.assertIn("{ x: 1, y: 1 }", studio_js)


if __name__ == "__main__":
    unittest.main()
