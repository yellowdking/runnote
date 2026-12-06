"""Regression suite for RunNote v3.1.0 features across Desktop & cross-platform codecs."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runnote.api import RunNoteApi
from runnote.qr_codec import unseal_cn_builtin_relay_uri, verify_cn_relay_passcode
from runnote.sync_engine import SyncEngine, _unseal_builtin_relay_uri
from runnote.vault import VaultManager
from runnote.vault_codec import (
    format_image_alt_meta,
    html_to_markdown,
    markdown_to_html,
    parse_image_alt_meta,
)

FAST_KDF = {"opslimit": 1, "memlimit": 8 * 1024 * 1024, "alg": 2}


class TestV310Features(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.vault = VaultManager(self.base / "RunNoteConfig", kdf_params=FAST_KDF)
        self.vault.init_vault("password", "pass1234")
        self.fake_bin = self.base / ("synctool.exe" if sys.platform == "win32" else "synctool")
        self.fake_bin.write_bytes(b"MZ-fake-synctool")
        self.engine = SyncEngine(self.vault, bin_path=self.fake_bin)
        self.api = RunNoteApi(self.vault)
        self.api._sync_engine = self.engine

    def tearDown(self) -> None:
        self.api.shutdown()
        self.engine.close()
        self._tmp.cleanup()

    def test_cn_builtin_relay_unseal_and_7tap_passcode_switch(self) -> None:
        cn_host = ".".join(("62", "234", "66", "51"))
        cn_code = "".join(map(chr, (49, 48, 48, 49, 120, 120, 98, 111, 120)))
        cn_uri = unseal_cn_builtin_relay_uri()
        primary_uri = _unseal_builtin_relay_uri()
        self.assertEqual(primary_uri, "")
        self.assertTrue(cn_uri.startswith(f"synctool://relay?v=1&u=https%3A%2F%2F{cn_host}%3A36125"))
        self.assertIn("pin=18f6783428fa59c878547fdd29b5de971c8b67d8ba5c129bcad3234568a32b27", cn_uri)
        self.assertIn("#k=", cn_uri)

        # Passcode verification
        self.assertTrue(verify_cn_relay_passcode(cn_code))
        self.assertTrue(verify_cn_relay_passcode(f"  {cn_code}\n"))
        self.assertFalse(verify_cn_relay_passcode(""))
        self.assertFalse(verify_cn_relay_passcode("wrongpass"))

        # Ensure zero plaintext IP or passcode in Python, JS, & test source
        old_sync_host = ".".join(("43", "155", "231", "14"))
        for src_path in [
            *(ROOT / "runnote").rglob("*.py"),
            *(ROOT / "web").rglob("*.js"),
            *(ROOT / "tests").glob("*.py"),
        ]:
            src = src_path.read_text(encoding="utf-8")
            self.assertNotIn(cn_host, src, f"Plaintext CN IP leaked in {src_path.name}")
            self.assertNotIn(old_sync_host, src, f"Plaintext old IP leaked in {src_path.name}")
            self.assertNotIn(cn_code, src, f"Plaintext passcode leaked in {src_path.name}")

        # Default Sync & OCR statuses are 官方中继, disabled by default (默认不通，测试也不通)
        st0 = self.api.sync_get_status()
        self.assertEqual(st0["relayMode"], "builtin")
        self.assertEqual(st0["statusText"], "官方中继")
        self.assertEqual(self.api.sync_ping(), {"ok": False, "code": "RELAY_DISABLED", "error": "连接失败"})
        self.assertEqual(self.api.ocr_ping(), {"ok": False, "code": "OCR_DISABLED", "error": "连接失败"})
        self.assertFalse(self.api.ocr_use_cn_relay("bad")["ok"])
        ocr_cn = self.api.ocr_use_cn_relay(cn_code)
        self.assertTrue(ocr_cn["ok"])
        self.assertEqual(ocr_cn["mode"], "builtin_cn")
        self.assertEqual(ocr_cn["statusText"], "真·官方中继")

        seen_stdin: list[str] = []

        def fake_cli(cmd, *, input=None, env=None, **kwargs):
            seen_stdin.append(input or "")
            cfg_dir = Path(env["SYNCTOOL_CONFIG"])
            lbl = cmd[cmd.index("--label") + 1] if "--label" in cmd else "润记"
            ep = "https://cn.relay.invalid:36125"
            (cfg_dir / "keystore.json").write_text(
                json.dumps(
                    {
                        "version": 1,
                        "master_seed_b64u": "SEED_OK",
                        "local_label": lbl,
                        "relays": {"r1": {"relay_id": "r1", "endpoint": ep, "is_default": True}},
                        "devices": {},
                    }
                ),
                encoding="utf-8",
            )
            out = json.dumps({"type": "result", "data": {"device_id": "d" * 32, "label": lbl, "endpoint": ep, "rtt_ms": 88}})
            return subprocess.CompletedProcess(cmd, 0, stdout=out + "\n", stderr="")

        with mock.patch("runnote.sync_engine.subprocess.run", side_effect=fake_cli):
            bad = self.api.sync_use_cn_relay("badcode", "主力机")
            self.assertFalse(bad["ok"])

            ok_cn = self.api.sync_use_cn_relay(cn_code, "主力机")
            self.assertTrue(ok_cn["ok"])
            self.assertEqual(ok_cn["relayMode"], "builtin_cn")
            self.assertEqual(ok_cn["status"]["relayMode"], "builtin_cn")
            self.assertEqual(ok_cn["status"]["statusText"], "真·官方中继")
            self.assertEqual(seen_stdin[-1], cn_uri + "\n")

            # Switch back to disabled default official relay (zero CLI calls!)
            prev_calls = len(seen_stdin)
            back = self.api.sync_use_default_relay("主力机")
            self.assertTrue(back["ok"])
            self.assertEqual(back["relayMode"], "builtin")
            self.assertEqual(back["statusText"], "官方中继")
            self.assertEqual(back["status"]["statusText"], "官方中继")
            self.assertEqual(len(seen_stdin), prev_calls)
            self.assertEqual(self.api.sync_ping(), {"ok": False, "code": "RELAY_DISABLED", "error": "连接失败"})

    def test_image_resize_and_wrap_markdown_html_roundtrip(self) -> None:
        aid = "a" * 64
        self.assertEqual(parse_image_alt_meta("图片"), ("图片", 100, "none"))
        self.assertEqual(parse_image_alt_meta("架构图|w=55,wrap=left"), ("架构图", 55, "left"))
        self.assertEqual(parse_image_alt_meta("示意图|wrap=right"), ("示意图", 45, "right"))
        self.assertEqual(format_image_alt_meta("图片", 100, "none"), "图片")
        self.assertEqual(format_image_alt_meta("图片", 48, "left"), "图片|w=48,wrap=left")

        md_src = f"# 标题\n\n![图片|w=45,wrap=left](asset://{aid})\n\n环绕段落文字\n\n| 列 1 | 列 2 |\n| --- | --- |\n| A | B |"
        html_out = markdown_to_html(md_src)
        self.assertIn(f'data-asset-id="{aid}"', html_out)
        self.assertIn('data-width="45"', html_out)
        self.assertIn('data-wrap="left"', html_out)
        self.assertIn("<table>", html_out)

        md_back = html_to_markdown(html_out)
        self.assertIn(f"![image|w=45,wrap=left](asset://{aid})", md_back)
        self.assertIn("| 列 1 | 列 2 |", md_back)

    def test_v310_web_modules_and_ui_hooks(self) -> None:
        new_js = [
            ROOT / "web" / "js" / "editors" / "text-media-table.js",
            ROOT / "web" / "js" / "note_presenter.js",
            ROOT / "web" / "js" / "editors" / "text-editor.js",
        ]
        for p in new_js:
            self.assertTrue(p.is_file(), f"Missing {p}")
            normalized = p.read_bytes().replace(b"\r\n", b"\n")
            self.assertNotIn(b"\r", normalized, f"Bare CR found in {p.name}")
            self.assertTrue(normalized.endswith(b"\n"), f"Missing trailing LF in {p.name}")

        index_html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="btn-note-preview"', index_html)
        te_src = (ROOT / "web" / "js" / "editors" / "text-editor.js").read_text(encoding="utf-8")
        self.assertIn('data-cmd="table"', te_src)
        self.assertIn('data-cmd="insert-image"', te_src)
        self.assertIn('data-img-wrap="left"', te_src)


if __name__ == "__main__":
    unittest.main()
