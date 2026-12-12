"""Regression suite for RunNote Desktop v4.9.3: desktop-native type filter popover, 4-item image action menu, and Windows installer auto-uninstall upgrade."""

from __future__ import annotations

import re
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import runnote
import runnote.api  # noqa: F401
from runnote.voice_client import voice_ping
from scripts import build_portable


class TestV493DesktopUiAndInstaller(unittest.TestCase):
    def test_01_desktop_type_filter_popover_replaces_clipped_mobile_pill_bar(self) -> None:
        index_html = (REPO_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        app_js = (REPO_ROOT / "web" / "js" / "app.js").read_text(encoding="utf-8")
        modals_js = (REPO_ROOT / "web" / "js" / "modals.js").read_text(encoding="utf-8")
        app_css = (REPO_ROOT / "web" / "styles" / "app.css").read_text(encoding="utf-8")

        # Clipped mobile horizontal scroll bar is removed from desktop sidebar
        self.assertNotIn('id="type-filter-bar"', index_html)
        self.assertNotIn("typeFilterBar", app_js)
        self.assertNotIn(".type-filter-bar", app_css)

        # Desktop popover type filter chip is integrated into #nav-section with all 6 options
        self.assertIn('id="nav-section"', index_html)
        self.assertIn("export function openTypeFilterPopover(anchorEl, onPicked)", modals_js)
        self.assertIn('data-action="pick-type"', app_js)
        for t_key, t_label in (
            ("all", "全部"),
            ("text", "图文"),
            ("sketch", "涂鸦"),
            ("mindmap", "导图"),
            ("topology", "拓扑"),
            ("voice", "语音"),
        ):
            self.assertIn(f"type: '{t_key}', label: '{t_label}'", modals_js)
        self.assertIn(".menu-item.active", app_css)

    def test_02_desktop_image_menu_keeps_only_four_items_and_ocr_card_keeps_rectify(self) -> None:
        te_js = (REPO_ROOT / "web" / "js" / "editors" / "text-editor.js").read_text(encoding="utf-8")
        m = re.search(r"imgActionsPill\.innerHTML\s*=\s*`([^`]*)`", te_js)
        self.assertIsNotNone(m, "Could not locate imgActionsPill.innerHTML in text-editor.js")
        pill_html = m.group(1)

        btns = re.findall(r"<button\b[^>]*>[\s\S]*?</button>", pill_html)
        self.assertEqual(len(btns), 5, f"Expected 5 buttons in imgActionsPill, got {len(btns)}: {pill_html}")
        self.assertIn('data-img-act="preview"', btns[0])
        self.assertIn("预览", btns[0])
        self.assertIn('data-img-act="download"', btns[1])
        self.assertIn("下载", btns[1])
        self.assertIn('data-img-act="ocr-table"', btns[2])
        self.assertIn("识表", btns[2])
        self.assertIn('data-img-act="ocr"', btns[3])
        self.assertIn("识图", btns[3])
        self.assertIn('data-img-act="delete"', btns[4])
        self.assertIn("删除", btns[4])

        # Wrap modes & crop button are NOT duplicated in imgActionsPill, while 区域矫正 remains inside showOcrResultCard
        self.assertNotIn("data-img-wrap=", pill_html)
        self.assertNotIn('data-img-act="crop"', pill_html)
        self.assertIn('data-ocr-act="rectify">区域矫正</button>', te_js)

    def test_03_windows_inno_setup_auto_uninstalls_old_version_and_builtin_voice_ready(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            td_path = Path(td)
            fake_exe = td_path / "RunNote.exe"
            fake_ico = td_path / "runnote.ico"
            fake_exe.write_bytes(b"MZ")
            fake_ico.write_bytes(b"\x00\x00\x01\x00")
            iss = build_portable.render_windows_inno_setup_iss(
                fake_exe,
                None,
                fake_ico,
                "4.9.10",
                output_dir=td_path,
            )
        self.assertIn("UsePreviousAppDir=yes", iss)
        self.assertIn("DisableDirPage=auto", iss)
        self.assertIn("[Code]", iss)
        self.assertIn("function GetPreviousUninstaller(): String;", iss)
        self.assertIn("procedure CurStepChanged(CurStep: TSetupStep);", iss)
        self.assertIn("if CurStep = ssInstall then", iss)
        self.assertIn("'/VERYSILENT /SUPPRESSMSGBOXES /NORESTART'", iss)
        # Never wipe user vault data directory RunNoteConfig on uninstall!
        self.assertNotIn("RunNoteConfig", iss)
        self.assertNotIn("[UninstallDelete]", iss)

        vp = voice_ping()
        self.assertIsInstance(vp.get("ok"), bool)
        self.assertEqual(runnote.__version__, "4.9.10")


if __name__ == "__main__":
    unittest.main()
