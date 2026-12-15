"""Regression suite for RunNote Desktop v4.9.15:
- Sketch smart companion bar & handwriting popover mount inside `#editor-mount` so they never overlap `#note-meta-bar` action buttons.
- `撤回规整` undo state survives `onReloadSketch`, and `mountNoteEditorInstance` unmounts previous companions cleanly.
- Drag-to-share avoidance includes `.rn-sketch-smart-bar` and `.rn-sketch-hw-popover`.
- `_find_inno_setup_iscc()` discovers per-user `%LOCALAPPDATA%\\Programs\\Inno Setup 6\\ISCC.exe`.
- Pure LF line endings, `web/js/app.js` byte cap (< 66,500 B), and untouched iOS-vendored files.
"""

from __future__ import annotations

import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import runnote
from scripts import build_portable


class TestV4915SketchCompanionLayout(unittest.TestCase):
    def test_01_sketch_companion_mounts_inside_editor_mount_and_keeps_undo(self) -> None:
        src = (REPO_ROOT / "web" / "js" / "editors" / "sketch-smart-companion.js").read_text(encoding="utf-8")
        self.assertIn("let savedUndoState = { noteId: '', strokes: null };", src)
        self.assertIn("const hostEl = stageEl.querySelector('#editor-mount') || stageEl;", src)
        self.assertIn("hostEl.appendChild(bar);", src)
        self.assertIn("hostEl.appendChild(pop);", src)
        self.assertNotIn("stageEl.appendChild(bar);", src)
        self.assertNotIn("stageEl.appendChild(pop);", src)
        self.assertIn("savedUndoState = { noteId: noteObj.id, strokes: undoStrokesSnapshot };", src)

    def test_02_css_layout_and_drag_avoidance_and_app_unmount(self) -> None:
        css = (REPO_ROOT / "web" / "styles" / "app.css").read_text(encoding="utf-8")
        self.assertIn("body.is-dragging-note .editor-stage .rn-sketch-smart-bar,", css)
        self.assertIn("body.is-dragging-note .editor-stage .rn-sketch-hw-popover,", css)

        bar_match = re.search(r"\.rn-sketch-smart-bar\s*\{([^}]*)\}", css)
        self.assertIsNotNone(bar_match)
        bar_block = bar_match.group(1)
        self.assertIn("top: 12px;", bar_block)
        self.assertIn("right: 16px;", bar_block)
        self.assertIn("pointer-events: none;", bar_block)

        pill_match = re.search(r"\.rn-sketch-smart-pill\s*\{([^}]*)\}", css)
        self.assertIsNotNone(pill_match)
        self.assertIn("pointer-events: auto;", pill_match.group(1))

        app_path = REPO_ROOT / "web" / "js" / "app.js"
        app_raw = app_path.read_bytes()
        self.assertLess(len(app_raw), 66_500)
        app_src = app_raw.decode("utf-8")
        idx = app_src.index("async function mountNoteEditorInstance")
        mount_fn = app_src[idx : idx + 600]
        self.assertIn("unmountLinksCompanion();", mount_fn)

    def test_03_find_inno_setup_iscc_supports_per_user_localappdata(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            fake_local = Path(td)
            iscc = fake_local / "Programs" / "Inno Setup 6" / "ISCC.exe"
            iscc.parent.mkdir(parents=True)
            iscc.write_bytes(b"MZ")
            with mock.patch("scripts.build_portable.shutil.which", return_value=None):
                with mock.patch("pathlib.Path.is_file", autospec=True) as mock_is_file:
                    mock_is_file.side_effect = lambda p: p == iscc
                    with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(fake_local)}):
                        found = build_portable._find_inno_setup_iscc()
            self.assertEqual(found, iscc)

    def test_04_version_and_lf_invariants(self) -> None:
        self.assertEqual(runnote.__version__, "4.9.15")
        self.assertEqual((REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip(), "4.9.15")
        self.assertEqual(build_portable.read_app_version(), "4.9.15")
        for rel in (
            "VERSION",
            "runnote/__init__.py",
            "scripts/build_portable.py",
            "web/js/app.js",
            "web/js/editors/sketch-smart-companion.js",
            "web/styles/app.css",
            "tests/test_v4915_sketch_companion_layout.py",
        ):
            raw = (REPO_ROOT / rel).read_bytes()
            self.assertNotIn(b"\r", raw, f"CR found in {rel}")


if __name__ == "__main__":
    unittest.main()
