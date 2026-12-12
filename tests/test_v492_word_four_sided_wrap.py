"""Regression suite for RunNote Desktop v4.9.2: Word-style continuous 2D image drag into text & 4-sided (top/left/right/bottom) live text wrap."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import runnote
import runnote.api  # noqa: F401
from runnote.vault_codec import (
    format_image_alt_meta,
    html_to_markdown,
    markdown_to_html,
    parse_image_alt_meta,
    parse_image_alt_meta_full,
)


class TestV492WordFourSidedWrap(unittest.TestCase):
    def test_01_vault_codec_2d_wrap_coords_backward_compat_and_markdown_roundtrip(self) -> None:
        aid = "a" * 64
        # 1. Classic flush-left / flush-right / none remain 100% byte-for-byte unchanged
        self.assertEqual(parse_image_alt_meta("图片|w=45,wrap=left"), ("图片", 45, "left"))
        self.assertEqual(format_image_alt_meta("图片", 45, "left"), "图片|w=45,wrap=left")
        self.assertEqual(format_image_alt_meta("图片", 45, "left", 0.0, 0), "图片|w=45,wrap=left")
        self.assertEqual(format_image_alt_meta("图片", 45, "right", 55.0, 0), "图片|w=45,wrap=right")

        # 2. Continuous 2D interior & vertical offset coordinates roundtrip through Markdown <-> HTML
        self.assertEqual(
            parse_image_alt_meta_full("示意图|w=40,wrap=left,x=28.5,y=92"),
            ("示意图", 40, "left", 28.5, 92),
        )
        self.assertEqual(
            format_image_alt_meta("示意图", 40, "left", 28.5, 92),
            "示意图|w=40,wrap=left,x=28.5,y=92",
        )
        md_in = f"第一段导语\n\n![示意图|w=40,wrap=left,x=28.5,y=92](asset://{aid})\n\n正文围绕图片四周自然排布"
        html = markdown_to_html(md_in)
        self.assertIn('data-width="40"', html)
        self.assertIn('data-wrap="left"', html)
        self.assertIn('data-x="28.5"', html)
        self.assertIn('data-y="92"', html)

        # Transient .rn-wrap-strut spans are stripped cleanly during html_to_markdown
        html_with_strut = html.replace(
            "正文围绕",
            '正文<span class="rn-wrap-strut" contenteditable="false" style="width:240px"></span>围绕',
        )
        md_out = html_to_markdown(html_with_strut)
        self.assertIn(f"![image|w=40,wrap=left,x=28.5,y=92](asset://{aid})", md_out)
        self.assertIn("正文围绕图片四周自然排布", md_out)
        self.assertNotIn("rn-wrap-strut", md_out)

    def test_02_continuous_2d_placement_no_center_dead_zone_and_node_esm_contracts(self) -> None:
        img_layout_path = REPO_ROOT / "web" / "js" / "editors" / "text" / "image-layout.js"
        tmt_path = REPO_ROOT / "web" / "js" / "editors" / "text-media-table.js"
        te_path = REPO_ROOT / "web" / "js" / "editors" / "text-editor.js"
        app_css_path = REPO_ROOT / "web" / "styles" / "app.css"

        il_js = img_layout_path.read_text(encoding="utf-8")
        tmt_js = tmt_path.read_text(encoding="utf-8")
        te_js = te_path.read_text(encoding="utf-8")
        app_css = app_css_path.read_text(encoding="utf-8")

        self.assertIn(".text-content figure.text-image-wrap.is-free-wrap", app_css)
        self.assertIn(".text-content .rn-wrap-strut", app_css)
        self.assertIn('data-img-act="preview"><span>预览</span></button>', te_js)
        self.assertIn("export function reflowFourSidedWrap(", il_js)
        self.assertIn("export function computeContinuousWrapPlacement(", il_js)
        self.assertIn("export function reflowFourSidedWrap(", tmt_js)

        node_bin = shutil.which("node")
        if node_bin:
            js_probe = f"""
import * as IL from {json.dumps(img_layout_path.as_uri())};

// Simulate dragging a 280px-wide image smoothly across a 700px paragraph (firstTextTop=100, lastTextBottom=500)
const xs = [0, 6, 40, 120, 210, 300, 380, 415, 420];
const placements = xs.map((gx) =>
  IL.computeContinuousWrapPlacement({{
    ghostLeft: 50 + gx,
    ghostTop: 220,
    previewW: 280,
    previewH: 160,
    clientX: 50 + gx + 140,
    contentLeft: 50,
    contentTop: 100,
    contentWidth: 700,
    firstTextTop: 100,
    lastTextBottom: 500,
  }})
);

const parsed = IL.parseImageAltMeta('图例|w=42,wrap=left,x=29.5,y=118');
const formatted = IL.formatImageAltMeta('图例', 42, 'left', 29.5, 118);
const formattedFlush = IL.formatImageAltMeta('图例', 45, 'left', 0, 0);

console.log(JSON.stringify({{ placements, parsed, formatted, formattedFlush }}));
"""
            proc = subprocess.run(
                [node_bin, "--input-type=module", "-"],
                input=js_probe,
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=True,
            )
            out = json.loads(proc.stdout.strip())
            pls = out["placements"]
            # Every single horizontal position inside the text (including dead center gx=210!) stays in 'free' wrap mode — NEVER kicks out to 'none'!
            for p in pls:
                self.assertEqual(p["mode"], "free", p)
                self.assertEqual(p["yInContent"], 120)
            # Edge magnetism within 10px snaps cleanly to 0 and 420; interior positions track 1:1 continuously!
            self.assertEqual([p["leftPx"] for p in pls], [0, 0, 40, 120, 210, 300, 380, 420, 420])
            self.assertEqual(pls[0]["badgeLabel"], "左环绕")
            self.assertEqual(pls[4]["badgeLabel"], "四周环绕")
            self.assertEqual(pls[-1]["badgeLabel"], "右环绕")

            self.assertEqual(out["parsed"], {"alt": "图例", "width": 42, "wrap": "left", "x": 29.5, "y": 118})
            self.assertEqual(out["formatted"], "图例|w=42,wrap=left,x=29.5,y=118")
            self.assertEqual(out["formattedFlush"], "图例|w=45,wrap=left")

        self.assertEqual(runnote.__version__, "4.9.10")


if __name__ == "__main__":
    unittest.main()
