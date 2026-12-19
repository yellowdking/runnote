"""Regression suite for RunNote Desktop v4.9.14:
- PyInstaller --onedir (--contents-directory _internal) + --noupx instead of --onefile.
- Complete dual-locale VSVersionInfo (080404B0 & 040904B0) & standard Windows RT_MANIFEST.
- Inno Setup _internal bundling, [InstallDelete] cleanup, and VersionInfo* PE metadata.
- Pure LF line endings across all modified files.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import runnote
from PyInstaller.utils.win32 import versioninfo, winmanifest
from scripts import build_portable


class TestV4914AntivirusOnedirPackaging(unittest.TestCase):
    def test_01_build_portable_uses_onedir_and_noupx(self) -> None:
        bp_src = (REPO_ROOT / "scripts" / "build_portable.py").read_text(encoding="utf-8")
        self.assertIn('"--onedir"', bp_src)
        self.assertIn('"--contents-directory"', bp_src)
        self.assertIn('"_internal"', bp_src)
        self.assertIn('"--noupx"', bp_src)
        self.assertIn('"--version-file"', bp_src)
        self.assertIn('"--manifest"', bp_src)
        self.assertNotIn('"--onefile"', bp_src)

    def test_02_windows_version_info_dual_locale_and_parseable(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            ver_path = build_portable.write_windows_version_info(Path(td) / "file_version_info.txt", "4.9.14")
            ver_txt = ver_path.read_text(encoding="utf-8")

        self.assertIn("filevers=(4, 9, 14, 0)", ver_txt)
        self.assertIn("prodvers=(4, 9, 14, 0)", ver_txt)
        self.assertIn("StringTable('080404B0'", ver_txt)
        self.assertIn("StringTable('040904B0'", ver_txt)
        self.assertIn("StringStruct('ProductName', '润记')", ver_txt)
        self.assertIn("StringStruct('ProductName', 'RunNote')", ver_txt)
        self.assertIn("StringStruct('FileDescription', '润记桌面笔记本')", ver_txt)
        self.assertIn("StringStruct('FileDescription', 'RunNote Desktop Notebook')", ver_txt)
        self.assertIn("StringStruct('FileVersion', '4.9.14.0')", ver_txt)
        self.assertIn("StringStruct('ProductVersion', '4.9.14.0')", ver_txt)
        self.assertIn("StringStruct('LegalCopyright'", ver_txt)
        self.assertIn("StringStruct('InternalName', 'RunNote')", ver_txt)
        self.assertIn("StringStruct('OriginalFilename', 'RunNote.exe')", ver_txt)

        vs = eval(ver_txt, vars(versioninfo))
        raw = vs.toRaw()
        self.assertGreater(len(raw), 512)

    def test_03_windows_manifest_valid_xml_and_settings(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            man_path = build_portable.write_windows_manifest(Path(td) / "runnote.exe.manifest", "4.9.14")
            man_bytes = man_path.read_bytes()

        man_txt = man_bytes.decode("utf-8")
        root = ET.fromstring(man_txt)
        self.assertTrue(root.tag.endswith("assembly"))
        self.assertIn('name="RunNote.Desktop.App"', man_txt)
        self.assertIn('version="4.9.14.0"', man_txt)
        self.assertIn('level="asInvoker" uiAccess="false"', man_txt)
        self.assertIn("<dpiAware", man_txt)
        self.assertIn(">System</dpiAwareness>", man_txt)
        self.assertIn(">true</longPathAware>", man_txt)
        self.assertIn('name="Microsoft.Windows.Common-Controls" version="6.0.0.0"', man_txt)

        compiled = winmanifest.create_application_manifest(man_bytes, uac_admin=False, uac_uiaccess=False)
        self.assertIn(b"RunNote.Desktop.App", compiled)

    def test_04_inno_setup_bundles_internal_and_version_info(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            td_p = Path(td)
            app_dir = td_p / "RunNote"
            (app_dir / "_internal").mkdir(parents=True)
            (app_dir / "_internal" / "python312.dll").write_bytes(b"MZ")
            fake_exe = app_dir / "RunNote.exe"
            fake_ico = td_p / "runnote.ico"
            fake_exe.write_bytes(b"MZ")
            fake_ico.write_bytes(b"\x00\x00\x01\x00")
            iss = build_portable.render_windows_inno_setup_iss(
                fake_exe, None, fake_ico, "4.9.14", output_dir=td_p
            )

        self.assertIn("VersionInfoVersion=4.9.14.0", iss)
        self.assertIn("VersionInfoProductName=润记", iss)
        self.assertIn("VersionInfoProductVersion=4.9.14.0", iss)
        self.assertIn(r'DestDir: "{app}\_internal"', iss)
        self.assertIn(r'Type: filesandordirs; Name: "{app}\_internal"', iss)
        self.assertNotIn("RunNoteConfig", iss)
        self.assertNotIn("[UninstallDelete]", iss)

    def test_05_workflow_and_lf_invariants(self) -> None:
        self.assertEqual(runnote.__version__, "4.9.17")
        self.assertEqual((REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip(), "4.9.17")
        self.assertEqual(build_portable.read_app_version(), "4.9.17")

        wf_yml = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        self.assertIn("dist/RunNote/RunNote.exe", wf_yml)
        self.assertIn("dist/RunNote/_internal", wf_yml)
        self.assertNotIn("test -f RunNote.exe", wf_yml)

        for rel in (
            "VERSION",
            "runnote/__init__.py",
            "runnote/app.py",
            "scripts/build_portable.py",
            ".github/workflows/release.yml",
            "tests/test_v4914_antivirus_onedir_packaging.py",
        ):
            raw = (REPO_ROOT / rel).read_bytes()
            self.assertNotIn(b"\r", raw, f"CR found in {rel}")


if __name__ == "__main__":
    unittest.main()
