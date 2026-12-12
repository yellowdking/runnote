"""Regression suite for RunNote Desktop v4.9.6:
1. Windows-only CI release workflow (no macOS packaging job/DMG).
2. Media download (`export_media_asset`) for local images, video-converted GIFs, and cross-device synced notes.
3. Non-overlapping image preview lightbox (no close 'x' button, single-click close, dblclick zoom, download).
4. Unified glacial-jade ('如玉似冰') theme tokens, DWM colors, and beautified sketch monogram icon.
"""

from __future__ import annotations

import base64
import hashlib
import io
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import runnote
from runnote.api import RunNoteApi
from runnote.domains.incremental_sync import import_pulled_parcel_impl, stage_parcel_files_for_send_impl
from runnote.qr_codec import _EXT_TO_MIME, _MIME_TO_EXT
from runnote.vault import VaultManager
from runnote.win_dwm import THEME_DWM_COLORS
from scripts import build_portable

FAST_KDF = {
    "algorithm": "argon2id",
    "memory_cost": 8192,
    "iterations": 1,
    "lanes": 1,
    "key_len": 32,
}


def _make_sample_png_bytes() -> bytes:
    im = Image.new("RGBA", (48, 32), (46, 139, 138, 255))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _make_sample_gif_bytes() -> bytes:
    f1 = Image.new("RGB", (32, 24), (46, 139, 138))
    f2 = Image.new("RGB", (32, 24), (92, 198, 196))
    buf = io.BytesIO()
    f1.save(buf, format="GIF", save_all=True, append_images=[f2], duration=120, loop=0)
    return buf.getvalue()


class TestV496MediaDownloadPreviewJadeTheme(unittest.TestCase):
    def test_01_export_media_asset_local_and_after_cross_device_sync(self) -> None:
        png_bytes = _make_sample_png_bytes()
        gif_bytes = _make_sample_gif_bytes()
        png_url = "data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii")
        gif_url = "data:image/gif;base64," + base64.b64encode(gif_bytes).decode("ascii")

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = Path(td)
            vm_a = VaultManager(root / "VaultA", kdf_params=FAST_KDF)
            vm_a.init_vault("local", "")
            api_a = RunNoteApi(vm_a)

            vm_b = VaultManager(root / "VaultB", kdf_params=FAST_KDF)
            vm_b.init_vault("local", "")
            api_b = RunNoteApi(vm_b)

            try:
                res_png = api_a.save_asset(png_url, "image/png")
                res_gif = api_a.insert_video_as_gif(gif_url)
                self.assertTrue(res_png["ok"] and res_gif["ok"])
                png_aid = res_png["assetId"]
                gif_aid = res_gif["assetId"]

                note_res = api_a.create_note(
                    {
                        "type": "text",
                        "title": "Media Sync Note",
                        "content": {
                            "html": (
                                f'<figure class="text-image-wrap rn-image-block" data-asset-id="{png_aid}">'
                                f'<img data-asset-id="{png_aid}" alt="图片" /></figure>'
                                f'<figure class="text-image-wrap rn-image-block" data-asset-id="{gif_aid}">'
                                f'<img data-asset-id="{gif_aid}" alt="动图" /></figure>'
                            ),
                            "markdown": f"![图片](asset://{png_aid})\n\n![动图](asset://{gif_aid})",
                            "embeds": [],
                        },
                    }
                )
                self.assertTrue(note_res["ok"])
                note_id = note_res["note"]["id"]

                # Local export from Vault A (GIF sniffed from magic bytes even if filename lacks suffix)
                local_gif_out = root / "local_export.gif"
                with mock.patch.object(api_a, "_pick_save_path", return_value=str(local_gif_out)):
                    exp_local = api_a.export_media_asset(gif_aid, "clip")
                self.assertTrue(exp_local["ok"], exp_local)
                self.assertEqual(exp_local["ext"], ".gif")
                self.assertEqual(exp_local["mime"], "image/gif")
                self.assertEqual(local_gif_out.read_bytes(), gif_bytes)

                # Cross-device send/receive staging -> import into Vault B
                stage_dir, _meta_file, file_specs, inline_meta = stage_parcel_files_for_send_impl(
                    vm_a,
                    note_id,
                    mime_to_ext=_MIME_TO_EXT,
                    origin_device_id="dev-a",
                    origin_platform="windows",
                )
                manifest = {
                    "inline_payload": inline_meta,
                    "sender": {"device_id": "dev-a", "label": "WinA", "platform": "windows"},
                    "blobs": [],
                }
                pulled_files = [str(p) for p, _kind in file_specs]
                imported = import_pulled_parcel_impl(vm_b, manifest, pulled_files, ext_to_mime=_EXT_TO_MIME)
                self.assertEqual(len(imported), 1)
                self.assertTrue(vm_b.has_asset(png_aid))
                self.assertTrue(vm_b.has_asset(gif_aid))

                # Export both synced PNG & GIF on receiving device Vault B
                recv_png_out = root / "recv_img.png"
                recv_gif_out = root / "recv_gif.gif"
                with mock.patch.object(api_b, "_pick_save_path", return_value=str(recv_png_out)):
                    exp_b_png = api_b.export_media_asset(png_aid, "")
                with mock.patch.object(api_b, "_pick_save_path", return_value=str(recv_gif_out)):
                    exp_b_gif = api_b.export_media_asset(gif_aid, "")
                self.assertTrue(exp_b_png["ok"] and exp_b_gif["ok"])
                self.assertEqual(recv_png_out.read_bytes(), png_bytes)
                self.assertEqual(recv_gif_out.read_bytes(), gif_bytes)
            finally:
                api_a.shutdown()
                api_b.shutdown()

    def test_02_lightbox_has_no_close_x_supports_click_close_dblclick_zoom_and_download(self) -> None:
        for rel in ("web/js/editors/text/image-layout.js", "web/js/editors/text-media-table.js"):
            src = (REPO_ROOT / rel).read_text(encoding="utf-8")
            m = re.search(r"export function openZoomLightbox[\s\S]*?\n\}", src)
            self.assertIsNotNone(m, f"openZoomLightbox not found in {rel}")
            fn_src = m.group(0)
            self.assertNotIn("lightbox-close", fn_src)
            self.assertNotIn('data-lb="close"', fn_src)
            self.assertIn('data-lb="download"', fn_src)
            self.assertIn("addEventListener('dblclick'", fn_src)
            self.assertIn("clickCloseTimer = setTimeout", fn_src)

        te_js = (REPO_ROOT / "web" / "js" / "editors" / "text-editor.js").read_text(encoding="utf-8")
        self.assertIn('data-img-act="download"', te_js)
        self.assertIn("downloadFigureMedia", te_js)

        bridge_js = (REPO_ROOT / "web" / "js" / "bridge.js").read_text(encoding="utf-8")
        self.assertIn("export_media_asset:", bridge_js)
        self.assertIn("exportMediaAsset:", bridge_js)

    def test_03_glacial_jade_theme_unified_icon_and_windows_only_ci(self) -> None:
        tokens = (REPO_ROOT / "web" / "styles" / "tokens.css").read_text(encoding="utf-8")
        for tok in ("#DCE5E6", "#E8EFEF", "#2E8B8A"):
            self.assertIn(tok, tokens)
        self.assertNotIn('[data-theme="dark"]', tokens)
        self.assertEqual(THEME_DWM_COLORS["light"]["caption"], "#DCE5E6")
        self.assertNotIn("dark", THEME_DWM_COLORS)

        self.assertFalse((REPO_ROOT / "web" / "js" / "core" / "theme-transition.js").exists())
        self.assertNotIn("btn-theme-toggle", (REPO_ROOT / "web" / "index.html").read_text(encoding="utf-8"))
        self.assertNotIn("set-theme", (REPO_ROOT / "web" / "js" / "modals.js").read_text(encoding="utf-8"))
        self.assertNotIn("set_window_theme", (REPO_ROOT / "web" / "js" / "bridge.js").read_text(encoding="utf-8"))
        self.assertNotIn("set_window_theme", (REPO_ROOT / "runnote" / "domains" / "notes_api.py").read_text(encoding="utf-8"))
        self.assertNotIn("theme-switching", (REPO_ROOT / "web" / "styles" / "app.css").read_text(encoding="utf-8"))
        self.assertNotIn("theme-switching", (REPO_ROOT / "web" / "quick_capture.html").read_text(encoding="utf-8"))

        icons_js = (REPO_ROOT / "web" / "js" / "icons.js").read_text(encoding="utf-8")
        self.assertIn('viewBox="0 0 108 108"', icons_js)
        self.assertIn("M44.5 26.5V81.5", icons_js)

        bp_src = (REPO_ROOT / "scripts" / "build_portable.py").read_text(encoding="utf-8")
        self.assertNotIn('joint="curve"', bp_src)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            td_p = Path(td)
            fake_exe = td_p / "RunNote.exe"
            fake_ico = td_p / "runnote.ico"
            fake_exe.write_bytes(b"MZ")
            fake_ico.write_bytes(b"\x00\x00\x01\x00")
            iss = build_portable.render_windows_inno_setup_iss(
                fake_exe, None, fake_ico, "4.9.10", output_dir=td_p
            )
        self.assertIn("[InstallDelete]", iss)
        self.assertIn("runnote_icon_4.9.10.ico", iss)
        self.assertIn('IconFilename: "{app}\\runnote_icon_4.9.10.ico"', iss)
        self.assertIn("ChangesAssociations=yes", iss)
        self.assertIn("SHChangeNotify", iss)

        app_src = (REPO_ROOT / "runnote" / "app.py").read_text(encoding="utf-8")
        self.assertIn("SetCurrentProcessExplicitAppUserModelID", app_src)

        release_yml = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        self.assertNotIn("build-macos-arm64", release_yml)
        self.assertNotIn("RunNote-macos-arm64.dmg", release_yml)
        self.assertIn("RunNote-windows-x64.zip", release_yml)
        self.assertIn("RunNote-windows-x64-setup.exe", release_yml)

    def test_04_version_497_and_pure_lf_and_caps(self) -> None:
        self.assertEqual(runnote.__version__, "4.9.10")
        self.assertEqual((REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip(), "4.9.10")
        self.assertEqual(build_portable.read_app_version(), "4.9.10")

        for rel in (
            "VERSION",
            "runnote/__init__.py",
            "runnote/app.py",
            "runnote/win_dwm.py",
            "runnote/domains/media_office_api.py",
            "scripts/build_portable.py",
            "web/js/bridge.js",
            "web/js/editors/text-editor.js",
            "web/js/editors/text/image-layout.js",
            "web/js/editors/text-media-table.js",
            "web/styles/tokens.css",
            "web/styles/app.css",
            "web/styles/editors.css",
            "web/styles/voice.css",
            "web/js/icons.js",
            ".github/workflows/release.yml",
        ):
            raw = (REPO_ROOT / rel).read_bytes()
            self.assertNotIn(b"\r", raw, f"CR found in {rel}")

        self.assertLess(len((REPO_ROOT / "runnote" / "domains" / "media_office_api.py").read_text(encoding="utf-8").splitlines()), 500)
        self.assertLess((REPO_ROOT / "web" / "js" / "bridge.js").stat().st_size, 66_500)


if __name__ == "__main__":
    unittest.main()
