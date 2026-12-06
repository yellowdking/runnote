"""Regression suite for RunNote v3.7.0 Global Quick Capture Floating Popup & Clipboard Capture."""

from __future__ import annotations

import base64
import re
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import runnote
from runnote.api import QuickCaptureApiMixin, QuickCaptureWindowController, RunNoteApi
from runnote.domains import (
    QC_WINDOW_HEIGHT,
    QC_WINDOW_WIDTH,
    extract_inline_tags,
)
from runnote.tray import (
    CARBON_OPTION_KEY,
    MOD_ALT,
    MOD_NOREPEAT,
    parse_hotkey,
    parse_macos_carbon_hotkey,
)
from runnote.vault import VaultManager

FAST_KDF = {
    "algorithm": "argon2id",
    "memory_cost": 8192,
    "iterations": 1,
    "lanes": 1,
    "key_len": 32,
}

# Minimal valid 1x1 transparent PNG
SAMPLE_PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)
SAMPLE_PNG_DATA_URL = "data:image/png;base64," + base64.b64encode(SAMPLE_PNG_BYTES).decode("ascii")
SAMPLE_AUDIO_BYTES = b"OggS\x00\x02\x00\x00\x00\x00\x00\x00\x00\x00quick_capture_voice_sample"
SAMPLE_AUDIO_DATA_URL = "data:audio/ogg;base64," + base64.b64encode(SAMPLE_AUDIO_BYTES).decode("ascii")


class _FakeEventHook:
    def __init__(self) -> None:
        self.handlers: list = []

    def __iadd__(self, fn):
        self.handlers.append(fn)
        return self

    
class _FakeEvents:
    def __init__(self) -> None:
        self.closing = _FakeEventHook()
        self.shown = _FakeEventHook()
        self.loaded = _FakeEventHook()


class _FakeWebviewWindow:
    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs
        self.events = _FakeEvents()
        self.shown_count = 0
        self.hidden_count = 0
        self.destroyed = False
        self.js_calls: list[str] = []

    def show(self) -> None:
        self.shown_count += 1

    def restore(self) -> None:
        pass

    def hide(self) -> None:
        self.hidden_count += 1

    def destroy(self) -> None:
        self.destroyed = True

    def evaluate_js(self, script: str, callback=None):
        self.js_calls.append(script)
        if callback is not None:
            callback(True)
        return True


class V370QuickCaptureTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self._tmp.name)
        self.vm = VaultManager(self.root / "RunNoteConfig", kdf_params=FAST_KDF)
        self.vm.init_vault("password", "QuickPass370")
        self.api = RunNoteApi(self.vm)
        self.main_win = _FakeWebviewWindow(title="润记")
        self.api.attach_window(self.main_win)

    def tearDown(self) -> None:
        self.api.shutdown()
        self.vm.force_clear_memory()
        self._tmp.cleanup()

    def test_01_alt_space_hotkey_and_inline_tag_extraction(self) -> None:
        win_mods, win_vk = parse_hotkey("Alt+Space")
        self.assertEqual(win_mods, MOD_ALT | MOD_NOREPEAT)
        self.assertEqual(win_vk, 0x20)

        mac_mods, mac_kc = parse_macos_carbon_hotkey("Alt+Space")
        self.assertEqual(mac_mods, CARBON_OPTION_KEY)
        self.assertEqual(mac_kc, 0x31)

        text_sample = (
            "# 一级标题不应识别为标签\n"
            "## 二级标题\n"
            "今天处理服务器告警 #运维 #HomeLab_v3 以及紧贴中文#灵感！\n"
            "链接锚点 https://example.com/docs/guide#section-2 与 http://localhost:8080/#route 忽略\n"
            "行内代码 `#not_a_tag` 与代码块：\n"
            "```\n#代码块注释也不识别\n```\n"
            "重复标签去重 #运维 #todo-list"
        )
        tags = extract_inline_tags(text_sample)
        self.assertEqual(tags, ["运维", "HomeLab_v3", "灵感", "todo-list"])
        self.assertEqual(extract_inline_tags("# 纯标题\nhttps://a.b/#frag"), [])

    def test_02_standalone_quick_capture_text_image_and_pure_voice_notes(self) -> None:
        # 1. Text + inline #标签 + pasted PNG screenshot
        res = self.api.quick_capture_submit(
            {
                "text": "修复核心路由器 BGP 会话闪断 #网络 #排障\n检查 MTU 配置",
                "tags": ["紧急"],
                "images": [SAMPLE_PNG_DATA_URL],
                "appendToDaily": False,
            }
        )
        self.assertTrue(res["ok"])
        self.assertFalse(res["appended"])
        note = res["note"]
        self.assertEqual(note["type"], "text")
        self.assertEqual(note["title"], "修复核心路由器 BGP 会话闪断")
        for expected_tag in ("紧急", "网络", "排障", "速记"):
            self.assertIn(expected_tag, note["tags"])

        html = note["content"]["html"]
        m_asset = re.search(r'data-asset-id="([a-f0-9]{64})"', html)
        self.assertIsNotNone(m_asset, f"Expected encrypted image asset in HTML: {html}")
        asset_id = m_asset.group(1)
        got_asset = self.api.get_asset(asset_id)
        self.assertTrue(got_asset["ok"])
        self.assertEqual(got_asset["mime"], "image/png")
        self.assertTrue(got_asset["dataUrl"].startswith("data:image/png;base64,"))

        # Wait briefly for async main-window notification thread
        deadline = time.monotonic() + 1.0
        while not any("__runnoteOnExternalVaultChange" in c for c in self.main_win.js_calls) and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(any("__runnoteOnExternalVaultChange" in c for c in self.main_win.js_calls))

        # 2. Pure audio -> creates standalone `voice` note
        v_res = self.api.quick_capture_submit(
            {
                "text": "",
                "images": [],
                "audioDataUrl": SAMPLE_AUDIO_DATA_URL,
                "audioMime": "audio/ogg",
                "audioDurationMs": 4200,
                "appendToDaily": False,
            }
        )
        self.assertTrue(v_res["ok"])
        v_note = v_res["note"]
        self.assertEqual(v_note["type"], "voice")
        self.assertEqual(v_note["content"]["durationMs"], 4200)
        segs = v_note["content"]["segments"]
        self.assertEqual(len(segs), 1)
        self.assertEqual(segs[0]["durationMs"], 4200)
        v_asset = self.api.get_asset(segs[0]["assetId"])
        self.assertTrue(v_asset["ok"])
        self.assertIn("base64,", v_asset["dataUrl"])

    def test_03_append_to_daily_creates_and_appends_timestamped_entries_with_merged_tags(self) -> None:
        today_title = f"速记 · {datetime.now().strftime('%Y-%m-%d')}"

        first = self.api.quick_capture_submit(
            {
                "text": "晨会确认 v3.7 发布窗口 #计划",
                "appendToDaily": True,
            }
        )
        self.assertTrue(first["ok"])
        self.assertFalse(first["appended"])
        daily_id = first["note"]["id"]
        self.assertEqual(first["note"]["title"], today_title)
        self.assertIn("计划", first["note"]["tags"])
        self.assertRegex(first["note"]["content"]["html"], r"<p><strong>\d{2}:\d{2}</strong> 晨会确认 v3\.7 发布窗口 #计划</p>")

        second = self.api.quick_capture_submit(
            {
                "text": "补充剪贴板截图回归用例 #测试",
                "tags": ["桌面端"],
                "images": [SAMPLE_PNG_DATA_URL],
                "appendToDaily": True,
            }
        )
        self.assertTrue(second["ok"])
        self.assertTrue(second["appended"])
        self.assertEqual(second["note"]["id"], daily_id)

        reloaded = self.vm.get_note(daily_id)
        for tag in ("计划", "测试", "桌面端", "速记"):
            self.assertIn(tag, reloaded["tags"])
        html = reloaded["content"]["html"]
        self.assertGreaterEqual(len(re.findall(r"<strong>\d{2}:\d{2}</strong>", html)), 2)
        self.assertIn("晨会确认 v3.7 发布窗口", html)
        self.assertIn("补充剪贴板截图回归用例", html)
        self.assertIn('class="text-image-wrap rn-image-block"', html)

    def test_04_clipboard_reader_providers_and_floating_window_controller_lifecycle(self) -> None:
        # 1. Mocked text, image, and empty clipboard providers
        self.api._clipboard_provider_override = lambda: {"kind": "text", "text": "来自系统剪贴板的速记内容"}
        cb_txt = self.api.quick_capture_read_clipboard()
        self.assertEqual(cb_txt, {"ok": True, "kind": "text", "text": "来自系统剪贴板的速记内容", "dataUrl": ""})

        self.api._clipboard_provider_override = lambda: {"kind": "image", "dataUrl": SAMPLE_PNG_DATA_URL}
        cb_img = self.api.quick_capture_read_clipboard()
        self.assertEqual(cb_img["ok"], True)
        self.assertEqual(cb_img["kind"], "image")
        self.assertEqual(cb_img["dataUrl"], SAMPLE_PNG_DATA_URL)

        self.api._clipboard_provider_override = lambda: {"kind": "empty"}
        cb_empty = self.api.quick_capture_read_clipboard()
        self.assertEqual(cb_empty, {"ok": True, "kind": "empty", "text": "", "dataUrl": ""})

        # 2. Floating window controller toggle / hide / lock / shutdown without forcing main window to front
        created_windows: list[_FakeWebviewWindow] = []

        def _factory(**kwargs):
            w = _FakeWebviewWindow(**kwargs)
            created_windows.append(w)
            return w

        self.api._qc_controller = QuickCaptureWindowController(
            self.api,
            window_factory=_factory,
            web_dir_resolver=lambda: REPO_ROOT / "web",
        )
        main_brought_front = 0

        def _bring_main():
            nonlocal main_brought_front
            main_brought_front += 1

        # Unlocked: opens compact 520x300 on_top floating popup without bringing main window to front
        t1 = self.api.trigger_global_quick_capture(bring_main_front_fn=_bring_main)
        self.assertEqual(t1, {"ok": True, "visible": True, "action": "shown"})
        self.assertEqual(main_brought_front, 0)
        self.assertEqual(len(created_windows), 1)
        qc_win = created_windows[0]
        self.assertEqual(qc_win.kwargs["width"], QC_WINDOW_WIDTH)
        self.assertEqual(qc_win.kwargs["height"], QC_WINDOW_HEIGHT)
        self.assertTrue(qc_win.kwargs["on_top"])
        self.assertTrue(str(qc_win.kwargs["url"]).endswith("quick_capture.html"))

        # Pressing hotkey again while visible hides floating popup cleanly
        t2 = self.api.trigger_global_quick_capture(bring_main_front_fn=_bring_main)
        self.assertEqual(t2, {"ok": True, "visible": False, "action": "hidden"})
        self.assertGreaterEqual(qc_win.hidden_count, 1)

        # Pressing hotkey again re-shows same popup instance
        t3 = self.api.trigger_global_quick_capture(bring_main_front_fn=_bring_main)
        self.assertEqual(t3, {"ok": True, "visible": True, "action": "shown"})
        self.assertEqual(len(created_windows), 1)

        # Locking vault hides & resets popup; triggering hotkey while locked brings main window to front
        self.assertTrue(self.api.lock_vault()["ok"])
        self.assertFalse(self.api._qc_controller.is_visible)
        cb_locked = self.api.quick_capture_read_clipboard()
        self.assertFalse(cb_locked["ok"])
        self.assertEqual(cb_locked["code"], "VAULT_LOCKED")

        t_locked = self.api.trigger_global_quick_capture(bring_main_front_fn=_bring_main)
        self.assertEqual(t_locked["action"], "unlock_required")
        self.assertEqual(main_brought_front, 1)

        # Shutdown destroys floating window cleanly
        self.api.shutdown()
        self.assertTrue(qc_win.destroyed)

    def test_05_v370_version_line_counts_pure_lf_and_frontend_files(self) -> None:
        self.assertEqual(runnote.__version__, "3.7.0")
        self.assertEqual((REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip(), "3.7.0")
        self.assertTrue(issubclass(RunNoteApi, QuickCaptureApiMixin))

        qc_py = REPO_ROOT / "runnote" / "domains" / "quick_capture.py"
        self.assertTrue(qc_py.is_file())
        qc_lines = len(qc_py.read_text(encoding="utf-8").splitlines())
        self.assertLess(qc_lines, 420, f"quick_capture.py must be < 420 lines, got {qc_lines}")

        for df in sorted((REPO_ROOT / "runnote" / "domains").glob("*.py")):
            raw = df.read_bytes().replace(b"\r\n", b"\n")
            self.assertNotIn(b"\r", raw, f"Bare CR in {df.name}")
            n_lines = len(raw.decode("utf-8").splitlines())
            self.assertLess(n_lines, 500, f"runnote/domains/{df.name} must be < 500 lines, got {n_lines}")

        qc_html = REPO_ROOT / "web" / "quick_capture.html"
        qc_js = REPO_ROOT / "web" / "js" / "quick_capture.js"
        for fpath in (qc_html, qc_js, qc_py):
            self.assertTrue(fpath.is_file(), f"Missing {fpath}")
            norm = fpath.read_bytes().replace(b"\r\n", b"\n")
            self.assertNotIn(b"\r", norm, f"Bare CR found in {fpath.name}")
            self.assertTrue(norm.endswith(b"\n"), f"Missing trailing LF in {fpath.name}")

        html_src = qc_html.read_text(encoding="utf-8")
        for concise_label in ("随手记…", "剪贴板", "录音", "今日汇总", "保存"):
            self.assertIn(concise_label, html_src)

        modals_src = (REPO_ROOT / "web" / "js" / "modals.js").read_text(encoding="utf-8")
        self.assertIn("Alt+Space", modals_src)
        self.assertIn("今日汇总", modals_src)

        app_src = (REPO_ROOT / "web" / "js" / "app.js").read_text(encoding="utf-8")
        self.assertIn("__runnoteOnExternalVaultChange", app_src)
        self.assertIn("btn-quick-capture", app_src)


if __name__ == "__main__":
    unittest.main()
