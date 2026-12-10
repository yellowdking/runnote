"""Regression suite for RunNote Desktop v4.9.1: Windows WebView2 STA/GIL deadlock fix, multi-DPI icon redesign, and Inno Setup upgrade polish."""

from __future__ import annotations

import struct
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import runnote
from runnote.voice_client import enable_windows_webview2_microphone
from runnote.win_dwm import apply_webview_window_theme, call_on_winforms_ui, get_webview_hwnd
from scripts import build_portable


class _FakeStaControl:
    """Simulates a WinForms BrowserForm whose properties throw/deadlock if read off-STA (`InvokeRequired=True`)."""

    def __init__(self, hwnd_val: int = 0x123456) -> None:
        self.InvokeRequired = True
        self._hwnd_val = hwnd_val
        self.queued_delegates: list[object] = []
        self.cross_thread_handle_reads = 0
        self.webview = _FakeWebViewControl(self)

    @property
    def Handle(self) -> int:
        if self.InvokeRequired:
            self.cross_thread_handle_reads += 1
            raise RuntimeError("Cross-thread Control.Handle access while InvokeRequired=True")
        return self._hwnd_val

    def BeginInvoke(self, delegate: object) -> None:
        self.queued_delegates.append(delegate)

    def pump_sta_queue(self) -> None:
        self.InvokeRequired = False
        try:
            while self.queued_delegates:
                fn = self.queued_delegates.pop(0)
                fn()
        finally:
            self.InvokeRequired = True


class _FakeCoreWebView2:
    def __init__(self) -> None:
        self.handlers: list[object] = []

        class _Event:
            def __init__(self, outer: _FakeCoreWebView2) -> None:
                self._outer = outer

            def __iadd__(self, cb: object) -> _Event:
                self._outer.handlers.append(cb)
                return self

        self.PermissionRequested = _Event(self)


class _FakeWebViewControl:
    def __init__(self, form: _FakeStaControl) -> None:
        self._form = form
        self._core = _FakeCoreWebView2()
        self.cross_thread_core_reads = 0

    @property
    def CoreWebView2(self) -> _FakeCoreWebView2:
        if self._form.InvokeRequired:
            self.cross_thread_core_reads += 1
            raise RuntimeError("Cross-thread COM STA CoreWebView2 access while holding GIL")
        return self._core


class TestV491WinStartupAndIcon(unittest.TestCase):
    def test_01_winforms_sta_begin_invoke_prevents_gil_sta_deadlock(self) -> None:
        fake_sys_mod = SimpleNamespace(Action=lambda fn: fn)
        fake_form = _FakeStaControl(hwnd_val=0x787766)
        fake_window = SimpleNamespace(native=fake_form)

        with mock.patch.dict(sys.modules, {"System": fake_sys_mod}):
            # Off-STA background thread: must NOT read Handle or CoreWebView2 synchronously!
            self.assertIsNone(get_webview_hwnd(fake_window))
            self.assertEqual(fake_form.cross_thread_handle_reads, 0)

            enable_windows_webview2_microphone(fake_window)
            self.assertEqual(fake_form.webview.cross_thread_core_reads, 0)
            self.assertEqual(len(fake_form.queued_delegates), 1)

            with (
                mock.patch("runnote.win_dwm.sys.platform", "win32"),
                mock.patch("runnote.win_dwm.apply_window_theme", return_value=True) as m_theme,
            ):
                apply_webview_window_theme(fake_window, "dark")
                self.assertEqual(fake_form.cross_thread_handle_reads, 0)
                m_theme.assert_not_called()
                self.assertEqual(len(fake_form.queued_delegates), 2)

                # Pump STA message loop: delegates run on STA thread cleanly
                fake_form.pump_sta_queue()
                m_theme.assert_called_once_with(0x787766, "dark")

            # After STA execution, HWND is cached as a plain Python int (readable off-STA with 0 CLR calls)
            self.assertEqual(get_webview_hwnd(fake_window), 0x787766)
            self.assertEqual(fake_form.cross_thread_handle_reads, 0)
            self.assertTrue(getattr(fake_form.webview._core, "_runnote_mic_hooked", False))
            self.assertEqual(len(fake_form.webview._core.handlers), 1)

            # Verify microphone permission auto-grant callback works
            perm_args = SimpleNamespace(PermissionKind=1, State=0)
            fake_form.webview._core.handlers[0](None, perm_args)
            self.assertEqual(perm_args.State, 1)

    def test_02_direct_fallback_when_not_invoke_required(self) -> None:
        ran = []
        win = SimpleNamespace(native=SimpleNamespace(Handle=98765))
        self.assertTrue(call_on_winforms_ui(win, lambda: ran.append(get_webview_hwnd(win))))
        self.assertEqual(ran, [98765])

    def test_03_multi_dpi_ico_bmp_dib_and_png_frames_and_inno_setup_upgrade_directives(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            td_p = Path(td)
            ico_path = build_portable.generate_ico(td_p / "runnote.ico")
            self.assertTrue(ico_path.is_file())
            raw = ico_path.read_bytes()
            reserved, ico_type, count = struct.unpack("<HHH", raw[:6])
            self.assertEqual((reserved, ico_type, count), (0, 1, 7))

            seen_dims: list[int] = []
            for idx in range(count):
                off = 6 + idx * 16
                w_b, h_b, _pal, _res, planes, bpp, size_bytes, data_off = struct.unpack(
                    "<BBBBHHII", raw[off : off + 16]
                )
                dim = 256 if w_b == 0 else w_b
                self.assertEqual(dim, 256 if h_b == 0 else h_b)
                self.assertEqual((planes, bpp), (1, 32))
                blob = raw[data_off : data_off + size_bytes]
                if dim < 256:
                    # Must be standard Win32 BITMAPINFOHEADER (40-byte header) for GDI/Explorer crispness
                    bih_size, bw, bh = struct.unpack("<III", blob[:12])
                    self.assertEqual((bih_size, bw, bh), (40, dim, dim * 2))
                else:
                    self.assertTrue(blob.startswith(b"\x89PNG\r\n\x1a\n"))
                seen_dims.append(dim)
            self.assertEqual(seen_dims, [16, 24, 32, 48, 64, 128, 256])

            with Image.open(ico_path) as im:
                im256 = im.convert("RGBA")
                self.assertEqual(im256.size, (256, 256))
                # Outer corner (0, 0) is transparent; plate is glacial-jade; center crossbar is bright ice-white
                self.assertEqual(im256.getpixel((0, 0))[3], 0)
                plate_px = im256.getpixel((84, 84))
                self.assertEqual(plate_px[3], 255)
                self.assertGreater(plate_px[1], plate_px[0])
                self.assertGreater(plate_px[2], plate_px[0])
                stroke_px = im256.getpixel((128, 128))
                self.assertEqual(stroke_px[3], 255)
                self.assertGreater(stroke_px[0], 220)
                self.assertGreater(stroke_px[1], 235)
                self.assertGreater(stroke_px[2], 235)

            ver_file = build_portable.write_windows_version_info(td_p / "ver.txt", "4.9.7")
            ver_txt = ver_file.read_text(encoding="utf-8")
            self.assertIn("filevers=(4, 9, 6, 0)", ver_txt)
            self.assertIn("StringStruct('ProductName', '润记')", ver_txt)

            iss = build_portable.render_windows_inno_setup_iss(
                td_p / "RunNote.exe", None, ico_path, "4.9.7", output_dir=td_p
            )
            self.assertIn("CloseApplications=yes", iss)
            self.assertIn("RestartApplications=no", iss)
            self.assertIn('WorkingDir: "{app}"', iss)
            self.assertEqual(runnote.__version__, "4.9.7")


if __name__ == "__main__":
    unittest.main()
