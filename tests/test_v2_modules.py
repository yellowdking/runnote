"""Automated tests for RunNote v2 Windows native modules: lan_scan.py & tray.py."""

from __future__ import annotations

import ipaddress
import sys
import time
import unittest
from pathlib import Path

from runnote.lan_scan import (
    VALID_DEVICE_TYPES,
    _score_interface,
    build_topology_from_devices,
    classify_device,
    detect_local_network,
    lookup_mac_vendor,
    normalize_mac,
    parse_arp_output,
    scan_lan_topology,
)
from runnote.tray import MOD_ALT, MOD_CONTROL, MOD_NOREPEAT, MOD_SHIFT, RunNoteTray, parse_hotkey

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestLanScanPrimitives(unittest.TestCase):
    def test_mac_normalization_and_oui_lookup(self):
        self.assertEqual(normalize_mac("00-11-32-ec-da-e7"), "00:11:32:EC:DA:E7")
        self.assertEqual(normalize_mac("ff-ff-ff-ff-ff-ff"), "")
        self.assertEqual(normalize_mac("00:00:00:00:00:00"), "")
        self.assertEqual(normalize_mac("invalid"), "")

        vendor, hint = lookup_mac_vendor("00-11-32-ec-da-e7")
        self.assertEqual(vendor, "Synology")
        self.assertEqual(hint, "nas")

        vendor2, hint2 = lookup_mac_vendor("B8:27:EB:12:34:56")
        self.assertEqual(vendor2, "Raspberry Pi")
        self.assertEqual(hint2, "server")

        vendor3, hint3 = lookup_mac_vendor("24:0A:C4:AA:BB:CC")
        self.assertEqual(vendor3, "Espressif")
        self.assertEqual(hint3, "iot")

    def test_parse_arp_output_filters_multicast_and_broadcast(self):
        sample = """
Interface: 192.168.5.9 --- 0x14
  Internet Address      Physical Address      Type
  192.168.5.1           dc-51-93-b8-c4-74     dynamic
  192.168.5.14          00-11-32-ec-da-e7     dynamic
  192.168.5.38          e4-b9-7a-f9-a1-17     dynamic
  192.168.5.255         ff-ff-ff-ff-ff-ff     static
  224.0.0.22            01-00-5e-00-00-16     static
  239.255.255.250       01-00-5e-7f-ff-fa     static
  255.255.255.255       ff-ff-ff-ff-ff-ff     static
"""
        parsed = parse_arp_output(sample)
        self.assertEqual(
            parsed,
            {
                "192.168.5.1": "DC:51:93:B8:C4:74",
                "192.168.5.14": "00:11:32:EC:DA:E7",
                "192.168.5.38": "E4:B9:7A:F9:A1:17",
            },
        )

    def test_interface_scoring_prefers_physical_lan_over_vpn_tun(self):
        score_tun = _score_interface(
            "172.18.0.1",
            30,
            {"ifType": 53, "operStatus": 5, "description": "singbox_tun Wintun Userspace Tunnel"},
            "172.18.0.2",
        )
        score_eth = _score_interface(
            "192.168.5.9",
            24,
            {"ifType": 6, "operStatus": 5, "description": "Realtek PCIe 2.5GbE Family Controller"},
            "192.168.5.1",
        )
        score_hyperv = _score_interface(
            "172.25.16.1",
            20,
            {"ifType": 6, "operStatus": 5, "description": "Hyper-V Virtual Ethernet Adapter"},
            "",
        )
        self.assertGreater(score_eth, score_tun)
        self.assertGreater(score_eth, score_hyperv)

    def test_device_classification_all_valid_types(self):
        cases = [
            (dict(ip="192.168.1.1", is_gateway=True), "router"),
            (dict(ip="192.168.1.10", is_local=True), "pc"),
            (dict(ip="192.168.1.20", vendor="Synology", vendor_hint="nas", open_ports=[5000, 445]), "nas"),
            (dict(ip="192.168.1.21", open_ports=[8006, 22]), "server"),
            (dict(ip="192.168.1.22", open_ports=[9100]), "printer"),
            (dict(ip="192.168.1.23", vendor="Ubiquiti", vendor_hint="ap", open_ports=[443]), "ap"),
            (dict(ip="192.168.1.24", vendor="Cisco", vendor_hint="switch"), "switch"),
            (dict(ip="192.168.1.25", vendor="Fortinet", vendor_hint="firewall", is_gateway=True), "firewall"),
            (dict(ip="192.168.1.26", vendor="Espressif", vendor_hint="iot"), "iot"),
            (dict(ip="192.168.1.27", vendor="ZTE", vendor_hint="modem"), "modem"),
            (dict(ip="192.168.1.28", open_ports=[3389, 445]), "pc"),
        ]
        for kwargs, expected in cases:
            got = classify_device(**kwargs)
            self.assertIn(got, VALID_DEVICE_TYPES)
            self.assertEqual(got, expected, f"Failed for {kwargs}")

    def test_topology_generation_schema_grid_and_zero_overlap(self):
        devices = [
            {"ip": "192.168.1.1", "mac": "DC:51:93:00:00:01", "vendor": "Huawei", "deviceType": "router", "isGateway": True, "openPorts": [53, 80]},
            {"ip": "192.168.1.1", "mac": "DC:51:93:00:00:01", "vendor": "Huawei", "deviceType": "router", "isGateway": True},  # duplicate IP
            {"ip": "192.168.1.10", "mac": "D8:BB:C1:00:00:10", "hostname": "WORKSTATION", "deviceType": "pc", "isLocal": True, "openPorts": [445]},
            {"ip": "192.168.1.20", "mac": "00:11:32:00:00:20", "vendor": "Synology", "deviceType": "nas", "openPorts": [5000, 445]},
            {"ip": "192.168.1.21", "mac": "B8:27:EB:00:00:21", "hostname": "pve-node1", "deviceType": "server", "openPorts": [8006, 22]},
            {"ip": "192.168.1.30", "mac": "74:DA:88:00:00:30", "vendor": "TP-Link", "deviceType": "ap", "openPorts": [80]},
            {"ip": "192.168.1.40", "mac": "00:00:48:00:00:40", "vendor": "Epson", "deviceType": "printer", "openPorts": [9100]},
            {"ip": "192.168.1.50", "mac": "24:0A:C4:00:00:50", "vendor": "Espressif", "deviceType": "iot"},
        ]
        topo = build_topology_from_devices("192.168.1.0/24", devices, gateway_ip="192.168.1.1")

        self.assertTrue(topo["gridSnap"])
        self.assertIn("viewport", topo)
        self.assertEqual(len(topo["groups"]), 1)
        # Duplicate gateway IP must be deduplicated -> 7 nodes
        self.assertEqual(len(topo["nodes"]), 7)
        self.assertEqual(len(topo["links"]), 6)

        grp = topo["groups"][0]
        for k in ("id", "title", "subnet", "x", "y", "w", "h", "color"):
            self.assertIn(k, grp)
        self.assertEqual(grp["x"] % 16, 0)
        self.assertEqual(grp["y"] % 16, 0)
        self.assertEqual(grp["w"] % 16, 0)
        self.assertEqual(grp["h"] % 16, 0)

        node_ids = set()
        rects = []
        for n in topo["nodes"]:
            for k in ("id", "deviceType", "name", "ip", "mac", "role", "status", "notes", "x", "y", "color"):
                self.assertIn(k, n)
            self.assertIn(n["deviceType"], VALID_DEVICE_TYPES)
            self.assertEqual(n["x"] % 16, 0)
            self.assertEqual(n["y"] % 16, 0)
            # Inside subnet group bounds
            self.assertGreaterEqual(n["x"], grp["x"])
            self.assertGreaterEqual(n["y"], grp["y"])
            self.assertLessEqual(n["x"] + 156, grp["x"] + grp["w"])
            self.assertLessEqual(n["y"] + 64, grp["y"] + grp["h"])
            node_ids.add(n["id"])
            rects.append((n["x"], n["y"], n["x"] + 156, n["y"] + 64, n["id"]))

        # Verify zero pairwise bounding-box overlap
        for i in range(len(rects)):
            x1, y1, x2, y2, id1 = rects[i]
            for j in range(i + 1, len(rects)):
                ax1, ay1, ax2, ay2, id2 = rects[j]
                overlaps = not (x2 <= ax1 or ax2 <= x1 or y2 <= ay1 or ay2 <= y1)
                self.assertFalse(overlaps, f"Nodes {id1} and {id2} overlap!")

        for lnk in topo["links"]:
            for k in ("id", "from", "fromPort", "to", "toPort", "style", "label", "vlan", "bandwidth", "dashed", "color"):
                self.assertIn(k, lnk)
            self.assertIn(lnk["from"], node_ids)
            self.assertIn(lnk["to"], node_ids)

    def test_cidr_validation_rejects_invalid_and_oversized(self):
        bad_fmt = scan_lan_topology("not-a-cidr")
        self.assertFalse(bad_fmt["ok"])
        self.assertIn("error", bad_fmt)

        too_wide = scan_lan_topology("10.0.0.0/16")
        self.assertFalse(too_wide["ok"])
        self.assertIn("/24", too_wide["error"])

    def test_detect_and_live_scan_fast_and_valid(self):
        net = detect_local_network()
        self.assertTrue(net["ok"])
        ipaddress.IPv4Address(net["localIp"])
        ipaddress.IPv4Network(net["cidr"], strict=False)
        self.assertTrue(net["hostname"])

        t0 = time.monotonic()
        res = scan_lan_topology(timeout_sec=3.5)
        elapsed = time.monotonic() - t0
        self.assertTrue(res["ok"], f"Scan failed: {res}")
        self.assertLess(elapsed, 12.0, f"Scan took too long: {elapsed:.2f}s")
        self.assertGreaterEqual(res["deviceCount"], 1)
        self.assertEqual(res["deviceCount"], len(res["devices"]))
        self.assertEqual(res["deviceCount"], len(res["topology"]["nodes"]))

        ips = [d["ip"] for d in res["devices"]]
        self.assertEqual(len(ips), len(set(ips)), "Duplicate IPs in scan result")
        # Local IP must be included when scanning default detected subnet
        self.assertIn(res["localIp"], ips)
        if res["gateway"]:
            self.assertIn(res["gateway"], ips)


class TestWindowsTray(unittest.TestCase):
    def test_parse_hotkey_valid_and_invalid(self):
        mods, vk = parse_hotkey("Ctrl+Alt+N")
        self.assertEqual(mods, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT)
        self.assertEqual(vk, ord("N"))

        mods2, vk2 = parse_hotkey("ctrl + shift + space")
        self.assertEqual(mods2, MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT)
        self.assertEqual(vk2, 0x20)

        mods3, vk3 = parse_hotkey("Alt+Shift+F9")
        self.assertEqual(mods3, MOD_ALT | MOD_SHIFT | MOD_NOREPEAT)
        self.assertEqual(vk3, 0x78)

        for bad in ("", "N", "Ctrl+", "Ctrl+Alt+BadKeyName", "Ctrl+A+B"):
            with self.assertRaises(ValueError):
                parse_hotkey(bad)

    @unittest.skipUnless(sys.platform == "win32", "Win32 tray test runs on Windows only")
    def test_tray_start_update_hotkey_and_clean_stop(self):
        ico_path = REPO_ROOT / "build" / "runnote.ico"
        tray = RunNoteTray(
            icon_path=ico_path if ico_path.is_file() else None,
            on_show=lambda: None,
            on_quick_capture=lambda: None,
            on_lock=lambda: None,
            on_quit=lambda: None,
            hotkey="Ctrl+Alt+Shift+F9",
            auto_start=True,
        )
        try:
            self.assertTrue(tray.is_running)
            self.assertTrue(tray.hotkey_registered)
            self.assertEqual(tray.hotkey, "Ctrl+Alt+Shift+F9")

            # Runtime hotkey update
            upd = tray.update_hotkey("Ctrl+Alt+Shift+F10")
            self.assertTrue(upd["ok"], f"update_hotkey failed: {upd}")
            self.assertEqual(tray.hotkey, "Ctrl+Alt+Shift+F10")
            self.assertTrue(tray.hotkey_registered)

            # Invalid hotkey rejected cleanly without dropping existing hotkey
            bad = tray.update_hotkey("NotAValidHotkey")
            self.assertFalse(bad["ok"])
            self.assertEqual(tray.hotkey, "Ctrl+Alt+Shift+F10")
            self.assertTrue(tray.hotkey_registered)
        finally:
            t0 = time.monotonic()
            tray.stop()
            stop_elapsed = time.monotonic() - t0
            self.assertLess(stop_elapsed, 2.5, f"Tray stop hung: {stop_elapsed:.2f}s")
            self.assertFalse(tray.is_running)
            self.assertFalse(tray.hotkey_registered)
            # Idempotent second stop
            tray.stop()

    @unittest.skipUnless(sys.platform == "win32", "Win32 tray test runs on Windows only")
    def test_tray_fallback_icon_and_manual_start(self):
        tray = RunNoteTray(
            icon_path=REPO_ROOT / "nonexistent_icon.ico",
            hotkey="Ctrl+Alt+Shift+F11",
            auto_start=False,
        )
        self.assertFalse(tray.is_running)
        try:
            self.assertTrue(tray.start())
            self.assertTrue(tray.is_running)
            # Idempotent second start
            self.assertTrue(tray.start())
        finally:
            tray.stop()
            self.assertFalse(tray.is_running)

    def test_v300_api_window_size_restore_once_on_password_unlock(self):
        import tempfile
        from runnote.api import RunNoteApi
        from runnote.vault import VaultManager

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
            vm = VaultManager(data_dir=Path(tmpdir) / "RunNoteConfig", kdf_params={"algorithm": "argon2id", "memory_cost": 8192, "iterations": 1, "lanes": 1, "key_len": 32})
            vm.init_vault("password", "WinSizePass!")
            vm.save_config({"windowWidth": 1440, "windowHeight": 900})
            vm.lock()

            resized_calls = []

            class _FakeWin:
                def resize(self, w, h):
                    resized_calls.append((w, h))

            api = RunNoteApi(vm)
            api.attach_window(_FakeWin())
            self.assertTrue(api.unlock_vault("WinSizePass!")["ok"])
            self.assertEqual(resized_calls, [(1440, 900)])
            self.assertTrue(api.lock_vault()["ok"])
            self.assertTrue(api.unlock_vault("WinSizePass!")["ok"])
            self.assertEqual(resized_calls, [(1440, 900)], "Window resize must only run once on initial unlock")


if __name__ == "__main__":
    unittest.main()
