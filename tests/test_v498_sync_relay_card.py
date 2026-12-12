"""Regression suite for RunNote Desktop v4.9.8:
- Redesign Sync Relay card without 官方默认 / 自定义中继 segmented tabs.
- Show 未配置中继 by default; silent 7-tap unlocks 官方默认中继 (builtin_cn) via passcode modal.
- Provide 连接测试 / 配置中继 buttons, inline 修改名称, and collapsed 自建中继 guide.
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import runnote
from runnote.domains.relay_gate import RelayGate
from scripts import build_portable


class TestV498SyncRelayCard(unittest.TestCase):
    def test_01_relay_gate_status_labels_and_passcode(self) -> None:
        self.assertEqual(RelayGate.status_label("builtin"), "未配置中继")
        self.assertEqual(RelayGate.status_label("builtin_cn"), "官方默认中继")
        self.assertEqual(RelayGate.status_label("custom", ""), "未配置中继")
        self.assertEqual(RelayGate.status_label("custom", "", configured=True), "自定义中继")
        cn_code = "".join(map(chr, (49, 48, 48, 49, 120, 120, 98, 111, 120)))
        self.assertTrue(RelayGate.verify_passcode(cn_code))

    def test_02_sync_modal_and_settings_use_silent_7tap_card_and_folded_guide(self) -> None:
        relay_card_js = (REPO_ROOT / "web" / "js" / "core" / "relay-card.js").read_text(encoding="utf-8")
        sync_modal_js = (REPO_ROOT / "web" / "js" / "sync_modal.js").read_text(encoding="utf-8")
        ocr_js = (REPO_ROOT / "web" / "js" / "ocr_settings.js").read_text(encoding="utf-8")
        app_css = (REPO_ROOT / "web" / "styles" / "app.css").read_text(encoding="utf-8")

        cn_plain = "".join(map(chr, (49, 48, 48, 49, 120, 120, 98, 111, 120)))
        for src_name, src in (
            ("relay-card.js", relay_card_js),
            ("sync_modal.js", sync_modal_js),
            ("ocr_settings.js", ocr_js),
        ):
            self.assertNotIn(cn_plain, src, f"Plaintext passcode must not appear in {src_name}")

        for src in (sync_modal_js, ocr_js):
            self.assertIn("renderRelayConfigCardHtml", src)
            self.assertIn("wireRelayConfigCard", src)
            self.assertNotIn("btn-relay-mode-builtin", src)
            self.assertNotIn("btn-relay-mode-custom", src)
            self.assertNotIn("btn-set-relay-builtin", src)
            self.assertNotIn("btn-set-relay-custom", src)
            self.assertNotIn(">官方默认</button>", src)

        for tok in (
            "未配置中继",
            "官方默认中继",
            "连接测试",
            "配置中继",
            "修改名称",
            "relay-guide-fold",
            "自建中继",
            "-status-badge",
        ):
            self.assertIn(tok, relay_card_js)

        self.assertIn(".relay-status-badge", app_css)
        self.assertIn("cursor: default;", app_css)
        self.assertIn(".relay-guide-summary", app_css)

    def test_03_version_498_lf_and_js_size_caps(self) -> None:
        self.assertEqual(runnote.__version__, "4.9.10")
        self.assertEqual((REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip(), "4.9.10")
        self.assertEqual(build_portable.read_app_version(), "4.9.10")

        for rel in (
            "VERSION",
            "runnote/__init__.py",
            "runnote/domains/relay_gate.py",
            "runnote/sync_engine.py",
            "web/js/bridge.js",
            "web/js/core/relay-card.js",
            "web/js/modals.js",
            "web/js/ocr_settings.js",
            "web/js/sync_modal.js",
            "web/styles/app.css",
        ):
            raw = (REPO_ROOT / rel).read_bytes()
            self.assertNotIn(b"\r", raw, f"CR found in {rel}")

        for rel in ("web/js/bridge.js", "web/js/modals.js", "web/js/ocr_settings.js"):
            self.assertLess((REPO_ROOT / rel).stat().st_size, 66_500)


if __name__ == "__main__":
    unittest.main()
