"""Unit tests for RunNote macOS desktop port (BSD ARP/ifconfig/Fake-IP filtering, Carbon hotkeys, NSWindow, DMG plist, self-test)."""

from __future__ import annotations

import io
import plistlib
import struct
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from runnote.api import RunNoteApi
from runnote.app import main as app_main, run_self_test
from runnote.lan_scan import (
    _icmp_checksum,
    lookup_mac_vendor,
    normalize_mac,
    parse_arp_output,
    parse_darwin_ifconfig,
    parse_darwin_routes,
    select_best_darwin_network,
)
from runnote.mac_window import (
    _apply_nswindow_theme_now,
    apply_macos_window_theme,
    hex_to_srgb_tuple,
)
from runnote.tray import (
    CARBON_CMD_KEY,
    CARBON_CONTROL_KEY,
    CARBON_OPTION_KEY,
    CARBON_SHIFT_KEY,
    RunNoteTray,
    make_template_tray_png,
    parse_hotkey,
    parse_macos_carbon_hotkey,
)
from runnote.vault import VaultManager
from scripts.build_portable import (
    BUNDLE_ID,
    SYNCTOOL_FALLBACK_TAG,
    generate_icns,
    patch_macos_info_plist,
    resolve_synctool_target,
)


class TestMacOsLanScan(unittest.TestCase):
    def test_bsd_short_hex_mac_zero_padding_and_oui(self):
        self.assertEqual(normalize_mac("0:11:32:a:bc:fe"), "00:11:32:0A:BC:FE")
        self.assertEqual(normalize_mac("a4:83:e7:1:2:3"), "A4:83:E7:01:02:03")
        self.assertEqual(normalize_mac("(incomplete)"), "")
        self.assertEqual(normalize_mac("ff:ff:ff:ff:ff:ff"), "")

        vendor, hint = lookup_mac_vendor("0:11:32:a:bc:fe")
        self.assertEqual(vendor, "Synology")
        self.assertEqual(hint, "nas")

        vendor_mac, hint_mac = lookup_mac_vendor("a4:83:e7:1:2:3")
        self.assertEqual(vendor_mac, "Apple")
        self.assertEqual(hint_mac, "pc")

    def test_parse_bsd_arp_an_skips_incomplete_utun_fakeip_and_multicast(self):
        bsd_arp = """
? (192.168.31.1) at dc:51:93:8:4:74 on en0 ifscope [ethernet]
? (192.168.31.14) at 0:11:32:a:bc:fe on en0 ifscope [ethernet]
? (192.168.31.55) at (incomplete) on en0 ifscope [ethernet]
? (198.18.0.1) at aa:bb:cc:dd:ee:ff on utun4 ifscope [ethernet]
? (100.101.2.3) at aa:bb:cc:11:22:33 on utun6 ifscope [ethernet]
? (169.254.10.20) at a4:83:e7:9:8:7 on awdl0 ifscope [ethernet]
? (224.0.0.251) at 1:0:5e:0:0:fb on en0 ifscope permanent [ethernet]
? (192.168.31.255) at ff:ff:ff:ff:ff:ff on en0 ifscope [ethernet]
"""
        parsed = parse_arp_output(bsd_arp)
        self.assertEqual(
            parsed,
            {
                "192.168.31.1": "DC:51:93:08:04:74",
                "192.168.31.14": "00:11:32:0A:BC:FE",
            },
        )

    def test_darwin_ifconfig_and_route_bypass_clash_surge_utun_fake_ip(self):
        ifconfig_sample = """
lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384
\tinet 127.0.0.1 netmask 0xff000000
en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tether a4:83:e7:9:a:b
\tinet 192.168.31.88 netmask 0xffffff00 broadcast 192.168.31.255
\tstatus: active
en1: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tether a4:83:e7:11:22:33
\tstatus: inactive
awdl0: flags=8843<UP,BROADCAST,RUNNING,SIMPLEX,MULTICAST> mtu 1484
\tether 36:12:98:aa:bb:cc
\tstatus: active
utun3: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 9000
\tinet 198.18.0.1 --> 198.18.0.1 netmask 0xfffffe00
utun5: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1280
\tinet 100.100.10.20 --> 100.100.10.20 netmask 0xffffffff
"""
        # Simulate Clash/Surge TUN hijacking default route while physical default remains on en0 in netstat
        route_hijacked = """
   route to: default
destination: default
       mask: default
    gateway: 198.18.0.1
  interface: utun3
"""
        netstat_sample = """
Routing tables

Internet:
Destination        Gateway            Flags               Netif Expire
0/1                198.18.0.1         UGScg               utun3
default            192.168.31.1       UGScIg              en0
127                127.0.0.1          UCS                 lo0
"""
        ifaces = parse_darwin_ifconfig(ifconfig_sample)
        def_if, gws = parse_darwin_routes(route_hijacked, netstat_sample)
        self.assertEqual(gws.get("en0"), "192.168.31.1")

        chosen = select_best_darwin_network(ifaces, def_if, gws, "MacBook-Pro.local")
        self.assertIsNotNone(chosen)
        assert chosen is not None
        self.assertEqual(chosen["interface"], "en0")
        self.assertEqual(chosen["localIp"], "192.168.31.88")
        self.assertEqual(chosen["prefixLen"], 24)
        self.assertEqual(chosen["cidr"], "192.168.31.0/24")
        self.assertEqual(chosen["gateway"], "192.168.31.1")
        self.assertEqual(chosen["mac"], "A4:83:E7:09:0A:0B")

    def test_icmp_checksum_computation(self):
        hdr = struct.pack("!BBHHH", 8, 0, 0, 0x1234, 1) + b"RunNote!"
        csum = _icmp_checksum(hdr)
        verified = struct.pack("!BBHHH", 8, 0, csum, 0x1234, 1) + b"RunNote!"
        self.assertEqual(_icmp_checksum(verified), 0)


class TestMacOsWindowAndTray(unittest.TestCase):
    def test_carbon_hotkey_parser_and_win32_cmd_alias(self):
        mods, kc = parse_macos_carbon_hotkey("Ctrl+Alt+N")
        self.assertEqual(mods, CARBON_CONTROL_KEY | CARBON_OPTION_KEY)
        self.assertEqual(kc, 0x2D)

        mods2, kc2 = parse_macos_carbon_hotkey("Cmd+Shift+Space")
        self.assertEqual(mods2, CARBON_CMD_KEY | CARBON_SHIFT_KEY)
        self.assertEqual(kc2, 0x31)

        w_mods, w_vk = parse_hotkey("Cmd+Shift+Space")
        self.assertTrue(w_mods > 0)
        self.assertEqual(w_vk, 0x20)

        for invalid in ("", "N", "Cmd+", "Ctrl+Cmd+UnknownKey", "Cmd+A+B"):
            with self.assertRaises(ValueError):
                parse_macos_carbon_hotkey(invalid)

    def test_template_tray_png_header_and_dimensions(self):
        png = make_template_tray_png(36)
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        w, h = struct.unpack(">II", png[16:24])
        self.assertEqual((w, h), (36, 36))

    def test_mac_window_theme_guards_and_nswindow_calls(self):
        r, g, b, a = hex_to_srgb_tuple("#F4F2EC")
        self.assertAlmostEqual(r, 244 / 255.0, places=4)
        self.assertAlmostEqual(g, 242 / 255.0, places=4)
        self.assertAlmostEqual(b, 236 / 255.0, places=4)
        self.assertEqual(a, 1.0)

        if sys.platform != "darwin":
            self.assertFalse(apply_macos_window_theme(object(), "dark"))

        fake_nswin = mock.MagicMock()
        self.assertTrue(_apply_nswindow_theme_now(fake_nswin, "dark"))
        fake_nswin.setTitlebarAppearsTransparent_.assert_called_once_with(True)
        fake_nswin.setTitlebarSeparatorStyle_.assert_called_once_with(0)

    def test_tray_non_started_safe_hotkey_update(self):
        tray = RunNoteTray(hotkey="Ctrl+Alt+N", auto_start=False)
        self.assertFalse(tray.is_running)
        res = tray.update_hotkey("Cmd+Shift+Space")
        self.assertTrue(res["ok"])
        self.assertEqual(tray.hotkey, "Cmd+Shift+Space")
        bad = tray.update_hotkey("BadKey")
        self.assertFalse(bad["ok"])
        tray.stop()

    def test_api_open_data_dir_uses_open_on_darwin(self):
        with tempfile.TemporaryDirectory() as tmp:
            vm = VaultManager(data_dir=Path(tmp) / "vault")
            api = RunNoteApi(vm)
            with mock.patch.object(sys, "platform", "darwin"), mock.patch("subprocess.Popen") as popen_mock:
                res = api.open_data_dir()
                self.assertTrue(res["ok"])
                popen_mock.assert_called_once_with(["open", str(vm.data_dir)])


class TestMacOsPackagingAndSelfTest(unittest.TestCase):
    def test_synctool_target_resolution_and_version_tag(self):
        self.assertEqual(SYNCTOOL_FALLBACK_TAG, "v0.5.0")
        self.assertEqual(
            resolve_synctool_target("darwin", "arm64"),
            ("synctool_darwin_arm64", "synctool", "arm64"),
        )
        self.assertEqual(
            resolve_synctool_target("darwin", "x86_64"),
            ("synctool_darwin_amd64", "synctool", "x64"),
        )
        self.assertEqual(
            resolve_synctool_target("win32", "AMD64"),
            ("synctool_windows_amd64.exe", "synctool.exe", "x64"),
        )

    def test_generate_icns_and_patch_info_plist(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            icns_path = generate_icns(tmp_path / "runnote.icns")
            self.assertTrue(icns_path.is_file())
            raw = icns_path.read_bytes()
            self.assertEqual(raw[:4], b"icns")
            total_len = struct.unpack(">I", raw[4:8])[0]
            self.assertEqual(total_len, len(raw))

            plist_path = tmp_path / "RunNote.app" / "Contents" / "Info.plist"
            patch_macos_info_plist(plist_path, "1.4.0")
            with open(plist_path, "rb") as f:
                data = plistlib.load(f)
            self.assertEqual(data["CFBundleIdentifier"], BUNDLE_ID)
            self.assertEqual(data["CFBundleDisplayName"], "润记")
            self.assertEqual(data["CFBundleShortVersionString"], "1.4.0")
            self.assertTrue(data["NSHighResolutionCapable"])
            self.assertFalse(data["NSRequiresAquaSystemAppearance"])
            self.assertIn("NSLocalNetworkUsageDescription", data)
            self.assertTrue(data["NSAppTransportSecurity"]["NSAllowsArbitraryLoads"])

    def test_headless_self_test_flag(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = app_main(["--self-test"])
        self.assertEqual(rc, 0)
        self.assertIn("SELF_TEST_OK", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
