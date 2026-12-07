"""Unit tests for RunNote macOS desktop port (BSD ARP/ifconfig/Fake-IP filtering, Carbon hotkeys, NSWindow, DMG plist, self-test)."""

from __future__ import annotations

import errno
import io
import os
import plistlib
import struct
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from runnote.api import RunNoteApi
from runnote.app import (
    _raise_posix_nofile_limit,
    main as app_main,
    resolve_icon_path,
    run_self_test,
    sweep_stale_webview_temps,
)
from runnote.lan_scan import (
    _icmp_checksum,
    _probe_alive_darwin,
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
    ensure_macos_edit_menu,
    hex_to_srgb_tuple,
)
from runnote.tray import (
    CARBON_CMD_KEY,
    CARBON_CONTROL_KEY,
    CARBON_OPTION_KEY,
    CARBON_SHIFT_KEY,
    NIM_ADD,
    NIM_MODIFY,
    RunNoteTray,
    make_template_tray_png,
    parse_hotkey,
    parse_macos_carbon_hotkey,
)
from runnote.vault import VaultManager
from scripts.build_portable import (
    BUNDLE_ID,
    MACOS_ENTITLEMENTS,
    SYNCTOOL_FALLBACK_TAG,
    generate_icns,
    patch_macos_info_plist,
    resolve_synctool_target,
    sign_macos_app_bundle,
    write_macos_entitlements,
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

    def test_darwin_bridge_iface_kept_but_deprioritized_below_en0(self):
        bsd_arp = "? (192.168.31.77) at a4:83:e7:4:5:6 on bridge0 ifscope [bridge]\n"
        self.assertEqual(parse_arp_output(bsd_arp), {"192.168.31.77": "A4:83:E7:04:05:06"})

        ifconfig_both = """
en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tether a4:83:e7:9:a:b
\tinet 192.168.31.88 netmask 0xffffff00 broadcast 192.168.31.255
\tstatus: active
bridge0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tether a6:83:e7:0:1:2
\tinet 192.168.31.89 netmask 0xffffff00 broadcast 192.168.31.255
\tstatus: active
"""
        ifaces = parse_darwin_ifconfig(ifconfig_both)
        chosen = select_best_darwin_network(ifaces, "en0", {"en0": "192.168.31.1", "bridge0": "192.168.31.1"}, "Mac")
        self.assertIsNotNone(chosen)
        assert chosen is not None
        self.assertEqual(chosen["interface"], "en0")

        # When bridge0 is the sole active LAN interface (e.g. Mac Studio bridged Ethernet), it is still selected
        bridge_only = [i for i in ifaces if i["name"] == "bridge0"]
        chosen_bridge = select_best_darwin_network(bridge_only, "bridge0", {"bridge0": "192.168.31.1"}, "Mac")
        self.assertIsNotNone(chosen_bridge)
        assert chosen_bridge is not None
        self.assertEqual(chosen_bridge["interface"], "bridge0")

    def test_probe_alive_darwin_ignores_router_icmp_noise_and_tcp80_fallback(self):
        fake_icmp_sock = mock.MagicMock()
        fake_icmp_sock.__enter__.return_value = fake_icmp_sock
        # First packet is ICMP Redirect (type 5) from gateway; second is Echo Reply (type 0) from target
        ip_hdr = b"\x45" + b"\x00" * 19
        router_pkt = ip_hdr + struct.pack("!BBHHH", 5, 0, 0, 1, 1)
        target_pkt = ip_hdr + struct.pack("!BBHHH", 0, 0, 0, 1, 42)
        fake_icmp_sock.recvfrom.side_effect = [
            (router_pkt, ("192.168.31.1", 0)),
            (target_pkt, ("192.168.31.42", 0)),
        ]
        with mock.patch("socket.socket", return_value=fake_icmp_sock):
            self.assertTrue(_probe_alive_darwin("192.168.31.42", 150))
        self.assertEqual(fake_icmp_sock.recvfrom.call_count, 2)

        # Fallback to TCP 80 ECONNREFUSED when ICMP socket raises PermissionError / OSError
        fake_tcp_sock = mock.MagicMock()
        fake_tcp_sock.__enter__.return_value = fake_tcp_sock
        fake_tcp_sock.connect_ex.return_value = errno.ECONNREFUSED

        def _sock_factory(family, sock_type, proto=0):
            if sock_type == 2:  # SOCK_DGRAM
                raise OSError("icmp blocked")
            return fake_tcp_sock

        with mock.patch("socket.socket", side_effect=_sock_factory):
            self.assertTrue(_probe_alive_darwin("192.168.31.43", 150))
        fake_tcp_sock.connect_ex.assert_called_once_with(("192.168.31.43", 80))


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
        fake_webview = mock.MagicMock()
        fake_content_view = mock.MagicMock()
        fake_content_view.subviews.return_value = [fake_webview]
        fake_nswin.contentView.return_value = fake_content_view
        fake_appkit = types.SimpleNamespace(
            NSAppearance=mock.MagicMock(),
            NSColor=mock.MagicMock(),
        )
        fake_color = object()
        fake_appkit.NSColor.colorWithSRGBRed_green_blue_alpha_.return_value = fake_color
        with mock.patch.dict(sys.modules, {"AppKit": fake_appkit}):
            self.assertTrue(_apply_nswindow_theme_now(fake_nswin, "dark"))
        fake_nswin.setTitlebarAppearsTransparent_.assert_called_once_with(True)
        fake_nswin.setTitlebarSeparatorStyle_.assert_called_once_with(0)
        fake_nswin.setBackgroundColor_.assert_called_once_with(fake_color)
        fake_webview.setUnderPageBackgroundColor_.assert_called_once_with(fake_color)

    def test_ensure_macos_edit_menu_completes_missing_undo_and_redo(self):
        class _FakeMenuItem:
            def __init__(self, title="", action="", key=""):
                self._title = title
                self._action = action
                self._key = key
                self._submenu = None
                self._target = "unset"

            @classmethod
            def alloc(cls):
                return cls()

            def init(self):
                return self

            def initWithTitle_action_keyEquivalent_(self, title, action, key):
                self._title, self._action, self._key = title, action, key
                return self

            @classmethod
            def separatorItem(cls):
                return cls("-", "", "")

            def action(self):
                return self._action

            def submenu(self):
                return self._submenu

            def setSubmenu_(self, sub):
                self._submenu = sub

            def setTarget_(self, tgt):
                self._target = tgt

        class _FakeMenu:
            def __init__(self, title=""):
                self._title = title
                self.items: list[_FakeMenuItem] = []

            @classmethod
            def alloc(cls):
                return cls()

            def init(self):
                return self

            def initWithTitle_(self, title):
                self._title = title
                return self

            def title(self):
                return self._title

            def numberOfItems(self):
                return len(self.items)

            def itemAtIndex_(self, idx):
                return self.items[idx]

            def addItem_(self, mi):
                self.items.append(mi)

            def insertItem_atIndex_(self, mi, idx):
                self.items.insert(idx, mi)

        # Simulate pywebview 6.2 partial Edit menu (cut/copy/paste/selectAll without undo/redo)
        main_menu = _FakeMenu("Main")
        edit_sub = _FakeMenu("Edit")
        for t, a, k in (("Cut", "cut:", "x"), ("Copy", "copy:", "c"), ("Paste", "paste:", "v"), ("All", "selectAll:", "a")):
            edit_sub.addItem_(_FakeMenuItem(t, a, k))
        edit_root = _FakeMenuItem("Edit")
        edit_root.setSubmenu_(edit_sub)
        main_menu.addItem_(edit_root)

        fake_app = mock.MagicMock()
        fake_app.mainMenu.return_value = main_menu
        fake_nsapp = mock.MagicMock()
        fake_nsapp.sharedApplication.return_value = fake_app
        fake_ns_thread = mock.MagicMock()
        fake_ns_thread.isMainThread.return_value = True
        fake_appkit = types.SimpleNamespace(
            NSApplication=fake_nsapp,
            NSMenu=_FakeMenu,
            NSMenuItem=_FakeMenuItem,
            NSThread=fake_ns_thread,
        )
        fake_pyobjc = types.SimpleNamespace(AppHelper=mock.MagicMock())
        with (
            mock.patch.object(sys, "platform", "darwin"),
            mock.patch.dict(sys.modules, {"AppKit": fake_appkit, "PyObjCTools": fake_pyobjc}),
        ):
            self.assertTrue(ensure_macos_edit_menu())
            actions = {it.action() for it in edit_sub.items if it.action()}
            self.assertEqual(actions, {"undo:", "redo:", "cut:", "copy:", "paste:", "selectAll:"})
            # Second call is idempotent
            count_after_first = edit_sub.numberOfItems()
            self.assertTrue(ensure_macos_edit_menu())
            self.assertEqual(edit_sub.numberOfItems(), count_after_first)

    def test_win32_tray_nim_add_falls_back_to_nim_modify(self):
        if sys.platform != "win32":
            return
        tray = RunNoteTray(hotkey="Ctrl+Alt+N", auto_start=False)
        tray._tray_added = True
        calls: list[int] = []

        def _fake_notify(msg, _ptr):
            calls.append(msg)
            return 0 if msg == NIM_ADD else 1

        with mock.patch("runnote.tray._shell32.Shell_NotifyIconW", side_effect=_fake_notify):
            self.assertTrue(tray._add_tray_icon(12345))
        self.assertEqual(calls, [NIM_ADD, NIM_MODIFY])
        self.assertTrue(tray._tray_added)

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
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            vm = VaultManager(data_dir=Path(tmp) / "vault")
            api = RunNoteApi(vm)
            with mock.patch.object(sys, "platform", "darwin"), mock.patch("subprocess.Popen") as popen_mock:
                res = api.open_data_dir()
                self.assertTrue(res["ok"])
                popen_mock.assert_called_once_with(["open", str(vm.data_dir)])

    def test_vault_status_has_password_and_tray_lock_integration(self):
        fast_kdf = {"time_cost": 1, "memory_cost": 8192, "parallelism": 1, "hash_len": 32}
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            vm = VaultManager(data_dir=Path(tmp) / "vault", kdf_params=fast_kdf)
            vm.init_vault(mode="password", password="secret123")
            st = vm.status()
            self.assertEqual(st.get("authMode"), "password")
            self.assertTrue(st.get("authMode") == "password" or bool(st.get("hasPassword")))
            api = RunNoteApi(vm)
            try:
                self.assertTrue(vm.is_unlocked)
                lock_res = api.lock_vault()
                self.assertTrue(lock_res["ok"])
                self.assertFalse(vm.is_unlocked)
            finally:
                api.shutdown()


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
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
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
            self.assertEqual(data["CFBundleLocalizations"], ["zh_CN", "zh-Hans"])
            self.assertTrue(data["LSMultipleInstancesProhibited"])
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

    def test_sweep_stale_temps_securely_wipes_all_dead_pid_prefixes(self):
        dead_pid = 99999991
        my_pid = os.getpid()
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            for prefix in (
                "RunNote_wv2_",
                "RunNote_sync_",
                "RunNote_send_",
                "RunNote_recv_",
                "RunNote_pull_",
                "RunNote_prof_",
                "RunNote_burn_",
                "RunNote_doc_",
            ):
                d = root / f"{prefix}{dead_pid}_abc"
                d.mkdir()
                (d / "secret.json").write_bytes(b"SENSITIVE_PLAINTEXT_SEED_12345")

            pdf_tmp = root / f"RunNote_pdf_{dead_pid}_doc.pdf"
            pdf_tmp.write_bytes(b"%PDF-1.7 SECRET_CONTENT")

            live_dir = root / f"RunNote_sync_{my_pid}_live"
            live_dir.mkdir()
            (live_dir / "keystore.json").write_text("{}", encoding="utf-8")

            with mock.patch("runnote.app._pid_is_alive", side_effect=lambda p: p == my_pid):
                sweep_stale_webview_temps(root)

            remaining = [p.name for p in root.iterdir()]
            self.assertEqual(remaining, [live_dir.name])

    def test_posix_nofile_raise_and_darwin_icon_excludes_icns(self):
        fake_res = types.SimpleNamespace(
            RLIMIT_NOFILE=8,
            RLIM_INFINITY=-1,
            getrlimit=mock.MagicMock(return_value=(256, 10240)),
            setrlimit=mock.MagicMock(),
        )
        with (
            mock.patch.object(sys, "platform", "darwin"),
            mock.patch.dict(sys.modules, {"resource": fake_res}),
        ):
            raised = _raise_posix_nofile_limit(4096)
        self.assertEqual(raised, 4096)
        fake_res.setrlimit.assert_called_once_with(8, (4096, 10240))

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            app_dir = Path(tmp)
            (app_dir / "runnote.icns").write_bytes(b"icns\x00\x00\x00\x08")
            with (
                mock.patch.object(sys, "platform", "darwin"),
                mock.patch("runnote.app.resolve_app_dir", return_value=app_dir),
                mock.patch.object(sys, "_MEIPASS", None, create=True),
            ):
                self.assertIsNone(resolve_icon_path())
                png_file = app_dir / "runnote_tray.png"
                png_file.write_bytes(make_template_tray_png(36))
                self.assertEqual(resolve_icon_path(), png_file)

    def test_macos_inside_out_codesign_order_and_entitlements(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            ent_path = write_macos_entitlements(base / "entitlements.plist")
            with open(ent_path, "rb") as f:
                ent_data = plistlib.load(f)
            self.assertEqual(ent_data, MACOS_ENTITLEMENTS)

            app_bundle = base / "RunNote.app"
            contents = app_bundle / "Contents"
            main_bin = contents / "MacOS" / "RunNote"
            synctool_bin = contents / "Frameworks" / "bin" / "synctool"
            dylib_file = contents / "Frameworks" / "libpdfium.dylib"
            so_file = contents / "Frameworks" / "_cffi_backend.so"
            py_fw = contents / "Frameworks" / "Python.framework"
            py_fw_bin = py_fw / "Versions" / "3.12" / "Python"

            for fpath in (main_bin, synctool_bin, dylib_file, so_file, py_fw_bin):
                fpath.parent.mkdir(parents=True, exist_ok=True)
                fpath.write_bytes(b"\xcf\xfa\xed\xfe")

            with mock.patch("subprocess.run") as run_mock:
                cmds = sign_macos_app_bundle(app_bundle, ent_path)
            self.assertEqual(len(cmds), run_mock.call_count)
            self.assertEqual(cmds[0][:2], ["xattr", "-cr"])

            signed_targets = [c[-1] for c in cmds if c[0] == "codesign" and "--verify" not in c]
            # Every leaf Mach-O (including extensionless Python.framework/Versions/3.12/Python) precedes Python.framework
            idx_py_bin = signed_targets.index(str(py_fw_bin))
            idx_py_fw = signed_targets.index(str(py_fw))
            idx_main = signed_targets.index(str(main_bin))
            idx_app = signed_targets.index(str(app_bundle))
            self.assertIn(str(synctool_bin), signed_targets[:idx_py_fw])
            self.assertIn(str(dylib_file), signed_targets[:idx_py_fw])
            self.assertIn(str(so_file), signed_targets[:idx_py_fw])
            self.assertLess(idx_py_bin, idx_py_fw)
            self.assertLess(idx_py_fw, idx_main)
            self.assertLess(idx_main, idx_app)

            # Verify --deep is never used for signing (only for final --verify)
            for c in cmds:
                if c[0] == "codesign" and "--sign" in c:
                    self.assertNotIn("--deep", c)
            self.assertEqual(cmds[-1], ["codesign", "--verify", "--deep", "--strict", str(app_bundle)])


if __name__ == "__main__":
    unittest.main()
