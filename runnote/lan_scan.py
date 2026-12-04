"""LAN Discovery & Automatic RunNote Network Topology Generator.

Pure Python stdlib + Windows built-in IP Helper / ICMP APIs (zero admin rights,
zero Npcap, zero console window flash). Automatically skips virtual/TUN VPN
adapters when detecting the active physical LAN subnet.
"""

from __future__ import annotations

import ctypes
import errno
import ipaddress
import os
import queue
import re
import socket
import struct
import subprocess
import sys
import threading
import time
from typing import Any, Callable, TypeVar

_T = TypeVar("_T")
_R = TypeVar("_R")

# Common LAN probe ports for fast fingerprinting
PROBE_PORTS: tuple[int, ...] = (22, 53, 80, 443, 445, 548, 3389, 5000, 8006, 8080, 9100)

# Exact 11 RunNote topology device types & Morandi jade default colors (matches topology-editor.js)
VALID_DEVICE_TYPES: frozenset[str] = frozenset(
    {
        "router",
        "switch",
        "firewall",
        "server",
        "nas",
        "pc",
        "ap",
        "modem",
        "cloud",
        "iot",
        "printer",
    }
)

DEVICE_COLORS: dict[str, str] = {
    "router": "#4B8B78",
    "switch": "#4E7FA8",
    "firewall": "#C4686D",
    "server": "#8772A8",
    "nas": "#C88A52",
    "pc": "#6C9A5E",
    "ap": "#4B8B78",
    "modem": "#6C9A5E",
    "cloud": "#4E7FA8",
    "iot": "#C88A52",
    "printer": "#8F9994",
}

DEVICE_ROLE_LABELS: dict[str, str] = {
    "router": "核心路由 / 网关",
    "switch": "交换机",
    "firewall": "防火墙",
    "server": "服务器",
    "nas": "NAS 存储",
    "pc": "电脑终端",
    "ap": "无线 AP",
    "modem": "光猫 / 调制解调器",
    "cloud": "外网",
    "iot": "智能设备",
    "printer": "网络打印机",
}

# Compact MAC OUI (first 6 hex chars, uppercase) -> (Vendor Name, category hint or None)
MAC_OUI_DB: dict[str, tuple[str, str | None]] = {
    # NAS & Storage
    "001132": ("Synology", "nas"),
    "9009D0": ("Synology", "nas"),
    "00089B": ("QNAP", "nas"),
    "245EBE": ("QNAP", "nas"),
    "10BF48": ("Asustor", "nas"),
    "001075": ("Seagate", "nas"),
    "0090A9": ("Western Digital", "nas"),
    "000D0B": ("Buffalo", "nas"),
    "0024A5": ("Buffalo", "nas"),
    "B8D61A": ("UGREEN", "nas"),
    # Routers / Switches / APs / Network Gear
    "DC5193": ("Huawei", "router"),
    "00E0FC": ("Huawei", "router"),
    "4846FB": ("Huawei", "router"),
    "C8D15E": ("Huawei", "router"),
    "D46A6A": ("Huawei", "router"),
    "548998": ("Huawei", "router"),
    "38F889": ("Huawei", "router"),
    "001D0F": ("TP-Link", "router"),
    "14CC20": ("TP-Link", "router"),
    "50C7BF": ("TP-Link", "router"),
    "60E327": ("TP-Link", "router"),
    "74DA88": ("TP-Link", "ap"),
    "98DAC4": ("TP-Link", "router"),
    "B0BE76": ("TP-Link", "router"),
    "C025E9": ("TP-Link", "router"),
    "E894F6": ("TP-Link", "router"),
    "F4EC38": ("TP-Link", "router"),
    "049226": ("Asus", "router"),
    "1C872C": ("Asus", "router"),
    "2CFDA1": ("Asus", "router"),
    "38D547": ("Asus", "router"),
    "50465D": ("Asus", "router"),
    "AC9E17": ("Asus", "router"),
    "F02F74": ("Asus", "router"),
    "286C07": ("Xiaomi", "router"),
    "34CE00": ("Xiaomi", "router"),
    "640980": ("Xiaomi", "router"),
    "7811DC": ("Xiaomi", "iot"),
    "8CBEBE": ("Xiaomi", "router"),
    "9C99A0": ("Xiaomi", "router"),
    "F0B429": ("Xiaomi", "router"),
    "00156D": ("Ubiquiti", "ap"),
    "0418D6": ("Ubiquiti", "ap"),
    "18E829": ("Ubiquiti", "ap"),
    "24A43C": ("Ubiquiti", "ap"),
    "44D9E7": ("Ubiquiti", "ap"),
    "687251": ("Ubiquiti", "ap"),
    "7483C2": ("Ubiquiti", "ap"),
    "788A20": ("Ubiquiti", "ap"),
    "802AA8": ("Ubiquiti", "ap"),
    "B4FBE4": ("Ubiquiti", "ap"),
    "DC9FDB": ("Ubiquiti", "ap"),
    "F09FC2": ("Ubiquiti", "ap"),
    "000C42": ("MikroTik", "router"),
    "4C5E0C": ("MikroTik", "router"),
    "6C3B6B": ("MikroTik", "router"),
    "744D28": ("MikroTik", "router"),
    "B869F4": ("MikroTik", "router"),
    "CC2DE0": ("MikroTik", "router"),
    "D4CA6D": ("MikroTik", "router"),
    "E48D8C": ("MikroTik", "router"),
    "00000C": ("Cisco", "switch"),
    "001B0D": ("Cisco", "switch"),
    "002584": ("Cisco", "switch"),
    "58971E": ("Cisco", "switch"),
    "000B86": ("Aruba", "ap"),
    "24DE9A": ("Aruba", "ap"),
    "000F3D": ("D-Link", "router"),
    "1C7EE5": ("D-Link", "router"),
    "00095B": ("Netgear", "router"),
    "20E52A": ("Netgear", "router"),
    "A42B8C": ("Netgear", "router"),
    "0018F8": ("Linksys", "router"),
    "C83A35": ("Tenda", "router"),
    "001478": ("H3C", "switch"),
    "3822D6": ("H3C", "switch"),
    "58696C": ("Ruijie", "ap"),
    "001E73": ("ZTE", "modem"),
    "5422F8": ("ZTE", "modem"),
    "000AC2": ("FiberHome", "modem"),
    "00090F": ("Fortinet", "firewall"),
    "704CA5": ("Fortinet", "firewall"),
    "001B17": ("Palo Alto", "firewall"),
    # PCs / Motherboards / NICs / Apple
    "000393": ("Apple", "pc"),
    "001CB3": ("Apple", "pc"),
    "28CFE9": ("Apple", "pc"),
    "3C15C2": ("Apple", "pc"),
    "5C969D": ("Apple", "pc"),
    "8C8590": ("Apple", "pc"),
    "A483E7": ("Apple", "pc"),
    "ACBC32": ("Apple", "pc"),
    "D0E140": ("Apple", "pc"),
    "F01898": ("Apple", "pc"),
    "001B21": ("Intel", "pc"),
    "001E67": ("Intel", "server"),
    "3C970E": ("Intel", "pc"),
    "6805CA": ("Intel", "pc"),
    "A0369F": ("Intel", "server"),
    "B49691": ("Intel", "pc"),
    "D8BBC1": ("Micro-Star (MSI)", "pc"),
    "4CCC6A": ("Micro-Star (MSI)", "pc"),
    "00E04C": ("Realtek", "pc"),
    "525400": ("QEMU/KVM", "server"),
    "000C29": ("VMware", "server"),
    "005056": ("VMware", "server"),
    "00155D": ("Microsoft Hyper-V", "server"),
    "080027": ("VirtualBox", "server"),
    "001422": ("Dell", "pc"),
    "18A99B": ("Dell", "pc"),
    "E4B97A": ("Dell", "pc"),
    "F8BC12": ("Dell", "pc"),
    "00215A": ("HP", "pc"),
    "3C5282": ("HP", "pc"),
    "9457A5": ("HP", "pc"),
    "0021CC": ("Lenovo", "pc"),
    "54EE75": ("Lenovo", "pc"),
    "98FA9B": ("Lenovo", "pc"),
    "C85B76": ("Lenovo", "pc"),
    "D45D64": ("Asus", "pc"),
    "18C04D": ("Gigabyte", "pc"),
    "74D435": ("Gigabyte", "pc"),
    "7085C2": ("ASRock", "pc"),
    "002590": ("Supermicro", "server"),
    "AC1F6B": ("Supermicro", "server"),
    # Single-Board Computers / Servers
    "B827EB": ("Raspberry Pi", "server"),
    "DCA632": ("Raspberry Pi", "server"),
    "E45F01": ("Raspberry Pi", "server"),
    "28CDC1": ("Raspberry Pi", "server"),
    "D83ADD": ("Raspberry Pi", "server"),
    # IoT / Cameras / Smart Home
    "240AC4": ("Espressif", "iot"),
    "30AEA4": ("Espressif", "iot"),
    "5CCF7F": ("Espressif", "iot"),
    "84CCA8": ("Espressif", "iot"),
    "A4CF12": ("Espressif", "iot"),
    "C44F33": ("Espressif", "iot"),
    "ECFA0B": ("Espressif", "iot"),
    "5448E6": ("Aqara", "iot"),
    "68ABBC": ("Hikvision", "iot"),
    "BCAD28": ("Hikvision", "iot"),
    "C056E3": ("Hikvision", "iot"),
    "4419B6": ("Hikvision", "iot"),
    "3CEFB4": ("Dahua", "iot"),
    "9002A9": ("Dahua", "iot"),
    "001788": ("Philips Hue", "iot"),
    "D8F15B": ("Tuya", "iot"),
    "10D561": ("Tuya", "iot"),
    "649E31": ("Xiaomi", "iot"),
    "7C49EB": ("Xiaomi", "iot"),
    "B4E62D": ("Espressif", "iot"),
    # Printers
    "000048": ("Epson", "printer"),
    "0026AB": ("Epson", "printer"),
    "64EB8C": ("Epson", "printer"),
    "000085": ("Canon", "printer"),
    "180CAC": ("Canon", "printer"),
    "D8492F": ("Canon", "printer"),
    "001BA9": ("Brother", "printer"),
    "30055C": ("Brother", "printer"),
    "000074": ("Ricoh", "printer"),
    "0000AA": ("Xerox", "printer"),
}

_VIRTUAL_ADAPTER_KEYWORDS: tuple[str, ...] = (
    "singbox",
    "wintun",
    "wireguard",
    "tailscale",
    "clash",
    "mihomo",
    "zerotier",
    "openvpn",
    "tap-windows",
    "tun",
    "vethernet",
    "hyper-v",
    "vmware",
    "virtualbox",
    "docker",
    "wsl",
    "npcap",
    "loopback",
    "bluetooth",
    "teredo",
    "isatap",
    "vpn",
    "hamachi",
    "radmin",
)

_RE_ARP_LINE = re.compile(
    r"^\s*(\d{1,3}(?:\.\d{1,3}){3})\s+([0-9a-fA-F]{2}(?:[:-][0-9a-fA-F]{2}){5})\s+(\S+)",
    re.MULTILINE,
)

# BSD / macOS `arp -an` output: `? (192.168.1.1) at 0:11:32:a:bc:fe on en0 ifscope [ethernet]`
_RE_BSD_ARP_LINE = re.compile(
    r"^\s*\S+\s+\((\d{1,3}(?:\.\d{1,3}){3})\)\s+at\s+"
    r"([0-9a-fA-F]{1,2}(?:[:-][0-9a-fA-F]{1,2}){5})\s+on\s+(\S+)",
    re.MULTILINE,
)

_FAKE_IP_NET = ipaddress.IPv4Network("198.18.0.0/15")
_CGNAT_NET = ipaddress.IPv4Network("100.64.0.0/10")

_DARWIN_VIRTUAL_IFACE_PREFIXES: tuple[str, ...] = (
    "utun",
    "tun",
    "tap",
    "ppp",
    "ipsec",
    "gif",
    "stf",
    "lo",
    "awdl",
    "llw",
    "anpi",
    "ap",
    "vmenet",
    "vmnet",
    "vboxnet",
    "wg",
    "tailscale",
)


def _is_ignored_virtual_ip(ip_obj: ipaddress.IPv4Address) -> bool:
    """Return True if `ip_obj` belongs to loopback, link-local, multicast, Fake-IP (198.18/15), or CGNAT (100.64/10)."""
    return bool(
        ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_unspecified
        or ip_obj in _FAKE_IP_NET
        or ip_obj in _CGNAT_NET
    )


def _is_darwin_virtual_iface(ifname: str) -> bool:
    low = (ifname or "").strip().lower()
    if not low:
        return True
    return any(low.startswith(pref) for pref in _DARWIN_VIRTUAL_IFACE_PREFIXES)


def normalize_mac(mac: str) -> str:
    """Normalize MAC address to uppercase XX:XX:XX:XX:XX:XX (padding BSD single-digit hex octets)."""
    raw = (mac or "").strip()
    if not raw or "incomplete" in raw.lower():
        return ""
    if ":" in raw or "-" in raw:
        parts = re.split(r"[:-]", raw)
        if len(parts) == 6 and all(1 <= len(p) <= 2 and all(c in "0123456789abcdefABCDEF" for c in p) for p in parts):
            cleaned = "".join(p.zfill(2) for p in parts).upper()
        else:
            return ""
    else:
        cleaned = re.sub(r"[^0-9a-fA-F]", "", raw).upper()
    if len(cleaned) != 12:
        return ""
    if cleaned in ("000000000000", "FFFFFFFFFFFF"):
        return ""
    return ":".join(cleaned[i : i + 2] for i in range(0, 12, 2))


def lookup_mac_vendor(mac: str) -> tuple[str, str | None]:
    """Return `(vendor_name, device_type_hint)` from built-in MAC OUI dictionary."""
    norm = normalize_mac(mac)
    if not norm:
        return ("", None)
    oui = norm.replace(":", "")[:6]
    return MAC_OUI_DB.get(oui, ("", None))


def _is_locally_administered_mac(mac: str) -> bool:
    norm = normalize_mac(mac)
    if not norm:
        return False
    try:
        first_byte = int(norm[:2], 16)
        return bool(first_byte & 0x02)
    except ValueError:
        return False


def parse_arp_output(text: str) -> dict[str, str]:
    """Parse Windows `arp -a` or macOS BSD `arp -an` output into `{ipv4: normalized_mac}`."""
    entries: dict[str, str] = {}
    if not text:
        return entries
    for match in _RE_ARP_LINE.finditer(text):
        ip_str, raw_mac, _kind = match.groups()
        try:
            ip_obj = ipaddress.IPv4Address(ip_str)
        except ValueError:
            continue
        if _is_ignored_virtual_ip(ip_obj) or ip_str == "255.255.255.255":
            continue
        norm_mac = normalize_mac(raw_mac)
        if norm_mac:
            entries[ip_str] = norm_mac

    for match in _RE_BSD_ARP_LINE.finditer(text):
        ip_str, raw_mac, ifname = match.groups()
        if _is_darwin_virtual_iface(ifname):
            continue
        try:
            ip_obj = ipaddress.IPv4Address(ip_str)
        except ValueError:
            continue
        if _is_ignored_virtual_ip(ip_obj) or ip_str == "255.255.255.255":
            continue
        norm_mac = normalize_mac(raw_mac)
        if norm_mac:
            entries[ip_str] = norm_mac
    return entries


# ---- Windows IP Helper & ICMP ctypes bindings ----


def _dword_to_ipv4(val: int) -> str:
    return socket.inet_ntoa(struct.pack("<I", val & 0xFFFFFFFF))


def _ipv4_to_dword(ip_str: str) -> int:
    return struct.unpack("<I", socket.inet_aton(ip_str))[0]


def _win32_get_if_table() -> dict[int, dict[str, Any]]:
    """Query Windows MIB_IFTABLE via iphlpapi.GetIfTable."""
    result: dict[int, dict[str, Any]] = {}
    if sys.platform != "win32":
        return result

    class MIB_IFROW(ctypes.Structure):
        _fields_ = [
            ("wszName", ctypes.c_wchar * 256),
            ("dwIndex", ctypes.c_uint32),
            ("dwType", ctypes.c_uint32),
            ("dwMtu", ctypes.c_uint32),
            ("dwSpeed", ctypes.c_uint32),
            ("dwPhysAddrLen", ctypes.c_uint32),
            ("bPhysAddr", ctypes.c_ubyte * 8),
            ("dwAdminStatus", ctypes.c_uint32),
            ("dwOperStatus", ctypes.c_uint32),
            ("dwLastChange", ctypes.c_uint32),
            ("dwInOctets", ctypes.c_uint32),
            ("dwInUcastPkts", ctypes.c_uint32),
            ("dwInNUcastPkts", ctypes.c_uint32),
            ("dwInDiscards", ctypes.c_uint32),
            ("dwInErrors", ctypes.c_uint32),
            ("dwInUnknownProtos", ctypes.c_uint32),
            ("dwOutOctets", ctypes.c_uint32),
            ("dwOutUcastPkts", ctypes.c_uint32),
            ("dwOutNUcastPkts", ctypes.c_uint32),
            ("dwOutDiscards", ctypes.c_uint32),
            ("dwOutErrors", ctypes.c_uint32),
            ("dwOutQLen", ctypes.c_uint32),
            ("dwDescrLen", ctypes.c_uint32),
            ("bDescr", ctypes.c_char * 256),
        ]

    try:
        iphlpapi = ctypes.windll.iphlpapi
        size = ctypes.c_uint32(0)
        iphlpapi.GetIfTable(None, ctypes.byref(size), False)
        if size.value <= 4:
            return result
        buf = (ctypes.c_ubyte * size.value)()
        ret = iphlpapi.GetIfTable(ctypes.byref(buf), ctypes.byref(size), False)
        if ret != 0:
            return result
        num_entries = ctypes.c_uint32.from_buffer(buf, 0).value
        row_size = ctypes.sizeof(MIB_IFROW)
        offset = 4
        for _ in range(num_entries):
            if offset + row_size > size.value:
                break
            row = MIB_IFROW.from_buffer(buf, offset)
            offset += row_size
            mac_len = min(int(row.dwPhysAddrLen), 8)
            mac_raw = ":".join(f"{row.bPhysAddr[i]:02X}" for i in range(mac_len)) if mac_len == 6 else ""
            descr_len = min(int(row.dwDescrLen), 256)
            descr = bytes(row.bDescr[:descr_len]).split(b"\x00", 1)[0].decode("mbcs", errors="replace").strip()
            result[int(row.dwIndex)] = {
                "ifIndex": int(row.dwIndex),
                "ifType": int(row.dwType),
                "operStatus": int(row.dwOperStatus),
                "mac": normalize_mac(mac_raw),
                "description": descr,
            }
    except Exception:
        pass
    return result


def _win32_get_ip_addr_table() -> list[dict[str, Any]]:
    """Query Windows MIB_IPADDRTABLE via iphlpapi.GetIpAddrTable."""
    rows: list[dict[str, Any]] = []
    if sys.platform != "win32":
        return rows

    class MIB_IPADDRROW(ctypes.Structure):
        _fields_ = [
            ("dwAddr", ctypes.c_uint32),
            ("dwIndex", ctypes.c_uint32),
            ("dwMask", ctypes.c_uint32),
            ("dwBCastAddr", ctypes.c_uint32),
            ("dwReasmSize", ctypes.c_uint32),
            ("unused1", ctypes.c_uint16),
            ("wType", ctypes.c_uint16),
        ]

    try:
        iphlpapi = ctypes.windll.iphlpapi
        size = ctypes.c_uint32(0)
        iphlpapi.GetIpAddrTable(None, ctypes.byref(size), False)
        if size.value <= 4:
            return rows
        buf = (ctypes.c_ubyte * size.value)()
        if iphlpapi.GetIpAddrTable(ctypes.byref(buf), ctypes.byref(size), False) != 0:
            return rows
        num_entries = ctypes.c_uint32.from_buffer(buf, 0).value
        row_size = ctypes.sizeof(MIB_IPADDRROW)
        offset = 4
        for _ in range(num_entries):
            if offset + row_size > size.value:
                break
            row = MIB_IPADDRROW.from_buffer(buf, offset)
            offset += row_size
            ip_str = _dword_to_ipv4(row.dwAddr)
            mask_str = _dword_to_ipv4(row.dwMask)
            rows.append(
                {
                    "ip": ip_str,
                    "mask": mask_str,
                    "ifIndex": int(row.dwIndex),
                }
            )
    except Exception:
        pass
    return rows


def _win32_get_default_gateways() -> dict[int, tuple[str, int]]:
    """Return `{ifIndex: (gateway_ipv4, metric)}` for all IPv4 default routes."""
    gateways: dict[int, tuple[str, int]] = {}
    if sys.platform != "win32":
        return gateways

    class MIB_IPFORWARDROW(ctypes.Structure):
        _fields_ = [
            ("dwForwardDest", ctypes.c_uint32),
            ("dwForwardMask", ctypes.c_uint32),
            ("dwForwardPolicy", ctypes.c_uint32),
            ("dwForwardNextHop", ctypes.c_uint32),
            ("dwForwardIfIndex", ctypes.c_uint32),
            ("dwForwardType", ctypes.c_uint32),
            ("dwForwardProto", ctypes.c_uint32),
            ("dwForwardAge", ctypes.c_uint32),
            ("dwForwardNextHopAS", ctypes.c_uint32),
            ("dwForwardMetric1", ctypes.c_uint32),
            ("dwForwardMetric2", ctypes.c_uint32),
            ("dwForwardMetric3", ctypes.c_uint32),
            ("dwForwardMetric4", ctypes.c_uint32),
            ("dwForwardMetric5", ctypes.c_uint32),
        ]

    try:
        iphlpapi = ctypes.windll.iphlpapi
        size = ctypes.c_uint32(0)
        iphlpapi.GetIpForwardTable(None, ctypes.byref(size), False)
        if size.value <= 4:
            return gateways
        buf = (ctypes.c_ubyte * size.value)()
        if iphlpapi.GetIpForwardTable(ctypes.byref(buf), ctypes.byref(size), False) != 0:
            return gateways
        num_entries = ctypes.c_uint32.from_buffer(buf, 0).value
        row_size = ctypes.sizeof(MIB_IPFORWARDROW)
        offset = 4
        for _ in range(num_entries):
            if offset + row_size > size.value:
                break
            row = MIB_IPFORWARDROW.from_buffer(buf, offset)
            offset += row_size
            if row.dwForwardDest == 0 and row.dwForwardMask == 0:
                gw = _dword_to_ipv4(row.dwForwardNextHop)
                if gw != "0.0.0.0":
                    idx = int(row.dwForwardIfIndex)
                    metric = int(row.dwForwardMetric1)
                    if idx not in gateways or metric < gateways[idx][1]:
                        gateways[idx] = (gw, metric)
    except Exception:
        pass
    return gateways


def _win32_get_arp_table() -> dict[str, str]:
    """Read Windows live ARP cache directly via iphlpapi.GetIpNetTable."""
    entries: dict[str, str] = {}
    if sys.platform != "win32":
        return entries

    class MIB_IPNETROW(ctypes.Structure):
        _fields_ = [
            ("dwIndex", ctypes.c_uint32),
            ("dwPhysAddrLen", ctypes.c_uint32),
            ("bPhysAddr", ctypes.c_ubyte * 8),
            ("dwAddr", ctypes.c_uint32),
            ("dwType", ctypes.c_uint32),
        ]

    try:
        iphlpapi = ctypes.windll.iphlpapi
        size = ctypes.c_uint32(0)
        iphlpapi.GetIpNetTable(None, ctypes.byref(size), False)
        if size.value <= 4:
            return entries
        buf = (ctypes.c_ubyte * size.value)()
        if iphlpapi.GetIpNetTable(ctypes.byref(buf), ctypes.byref(size), False) != 0:
            return entries
        num_entries = ctypes.c_uint32.from_buffer(buf, 0).value
        row_size = ctypes.sizeof(MIB_IPNETROW)
        offset = 4
        for _ in range(num_entries):
            if offset + row_size > size.value:
                break
            row = MIB_IPNETROW.from_buffer(buf, offset)
            offset += row_size
            # dwType: 3=dynamic, 4=static, 2=invalid, 1=other
            if row.dwType not in (3, 4):
                continue
            if row.dwPhysAddrLen != 6:
                continue
            ip_str = _dword_to_ipv4(row.dwAddr)
            try:
                ip_obj = ipaddress.IPv4Address(ip_str)
            except ValueError:
                continue
            if ip_obj.is_multicast or ip_obj.is_loopback or ip_obj.is_unspecified or ip_str == "255.255.255.255":
                continue
            mac_raw = ":".join(f"{row.bPhysAddr[i]:02X}" for i in range(6))
            norm = normalize_mac(mac_raw)
            if norm:
                entries[ip_str] = norm
    except Exception:
        pass
    return entries


def _read_arp_cache() -> dict[str, str]:
    """Read ARP cache via Windows GetIpNetTable, macOS `/usr/sbin/arp -an`, or `arp -a` fallback."""
    entries = _win32_get_arp_table()
    if entries:
        return entries
    cmds = [["/usr/sbin/arp", "-an"], ["arp", "-an"]] if sys.platform == "darwin" else [["arp", "-a"]]
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if sys.platform == "win32" else 0
    for cmd in cmds:
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="mbcs" if sys.platform == "win32" else "utf-8",
                errors="replace",
                timeout=3.0,
                creationflags=creationflags,
            )
            parsed = parse_arp_output(proc.stdout or "")
            if parsed or proc.returncode == 0:
                return parsed
        except Exception:
            continue
    return {}


_WIN32_IPHLPAPI = None
if sys.platform == "win32":
    try:
        _WIN32_IPHLPAPI = ctypes.windll.iphlpapi
        _WIN32_IPHLPAPI.IcmpCreateFile.restype = ctypes.c_void_p
        _WIN32_IPHLPAPI.IcmpCloseHandle.argtypes = [ctypes.c_void_p]
        _WIN32_IPHLPAPI.IcmpCloseHandle.restype = ctypes.c_bool
        _WIN32_IPHLPAPI.IcmpSendEcho.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint16,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
        ]
        _WIN32_IPHLPAPI.IcmpSendEcho.restype = ctypes.c_uint32
    except Exception:
        _WIN32_IPHLPAPI = None


def _icmp_ping_win32(ip_str: str, timeout_ms: int = 260) -> bool:
    """Fast unprivileged ICMP echo via Windows iphlpapi.IcmpSendEcho."""
    if sys.platform != "win32" or _WIN32_IPHLPAPI is None:
        return False
    iphlpapi = _WIN32_IPHLPAPI
    handle = iphlpapi.IcmpCreateFile()
    if not handle or handle == ctypes.c_void_p(-1).value:
        return False
    try:
        dest = _ipv4_to_dword(ip_str)
        payload = b"RunNote"
        reply_buf = ctypes.create_string_buffer(128)
        count = iphlpapi.IcmpSendEcho(
            handle,
            dest,
            payload,
            len(payload),
            None,
            reply_buf,
            len(reply_buf),
            int(timeout_ms),
        )
        if count == 0:
            return False
        # First 8 bytes of ICMP_ECHO_REPLY: Address (u32), Status (u32 == 0 means IP_SUCCESS)
        status = struct.unpack_from("<I", reply_buf.raw, 4)[0]
        return status == 0
    except Exception:
        return False
    finally:
        try:
            iphlpapi.IcmpCloseHandle(handle)
        except Exception:
            pass


# ---- macOS BSD ifconfig / route / unprivileged ICMP helpers ----

_RE_IFCONFIG_HEADER = re.compile(r"^([A-Za-z0-9_.-]+):\s+flags=\d+<([^>]*)>")
_RE_IFCONFIG_ETHER = re.compile(r"^\s*ether\s+([0-9a-fA-F:.-]+)")
_RE_IFCONFIG_STATUS = re.compile(r"^\s*status:\s*(\S+)")
_RE_IFCONFIG_INET = re.compile(r"^\s*inet\s+(\d{1,3}(?:\.\d{1,3}){3})\s+(?:-->\s*\S+\s+)?netmask\s+(\S+)")


def _netmask_token_to_dotted(token: str) -> str:
    raw = (token or "").strip()
    if raw.lower().startswith("0x"):
        val = int(raw, 16) & 0xFFFFFFFF
        return socket.inet_ntoa(struct.pack(">I", val))
    ipaddress.IPv4Address(raw)
    return raw


def parse_darwin_ifconfig(text: str) -> list[dict[str, Any]]:
    """Parse `/sbin/ifconfig` output into candidate IPv4 interface records."""
    records: list[dict[str, Any]] = []
    if not text:
        return records

    cur: dict[str, Any] | None = None
    for line in text.splitlines():
        m_hdr = _RE_IFCONFIG_HEADER.match(line)
        if m_hdr:
            cur = {
                "name": m_hdr.group(1),
                "flags": {f.strip().upper() for f in m_hdr.group(2).split(",") if f.strip()},
                "mac": "",
                "status": "",
                "addrs": [],
            }
            records.append(cur)
            continue
        if cur is None:
            continue
        m_eth = _RE_IFCONFIG_ETHER.match(line)
        if m_eth:
            cur["mac"] = normalize_mac(m_eth.group(1))
            continue
        m_st = _RE_IFCONFIG_STATUS.match(line)
        if m_st:
            cur["status"] = m_st.group(1).strip().lower()
            continue
        m_in = _RE_IFCONFIG_INET.match(line)
        if m_in:
            ip_str, mask_tok = m_in.groups()
            try:
                dotted = _netmask_token_to_dotted(mask_tok)
                iface = ipaddress.IPv4Interface(f"{ip_str}/{dotted}")
                cur["addrs"].append((ip_str, iface.network.prefixlen, str(iface.network)))
            except ValueError:
                continue
    return records


def parse_darwin_routes(route_text: str, netstat_text: str = "") -> tuple[str, dict[str, str]]:
    """Parse `route -n get default` + `netstat -rn -f inet` into `(default_iface, {iface: gateway_ip})`."""
    default_iface = ""
    route_gw = ""
    gateways: dict[str, str] = {}

    for line in (route_text or "").splitlines():
        s = line.strip()
        if s.startswith("gateway:"):
            cand = s.split(":", 1)[1].strip()
            try:
                ipaddress.IPv4Address(cand)
                route_gw = cand
            except ValueError:
                pass
        elif s.startswith("interface:"):
            default_iface = s.split(":", 1)[1].strip()

    if default_iface and route_gw:
        gateways[default_iface] = route_gw

    for line in (netstat_text or "").splitlines():
        parts = line.split()
        if len(parts) >= 4 and parts[0] in ("default", "0.0.0.0", "0.0.0.0/0"):
            gw_cand = parts[1]
            if_cand = parts[-1]
            # Handle scoped interface suffixes if any
            if "%" in gw_cand:
                gw_cand = gw_cand.split("%", 1)[0]
            try:
                gw_ip = ipaddress.IPv4Address(gw_cand)
            except ValueError:
                continue
            if not _is_ignored_virtual_ip(gw_ip) and if_cand not in gateways:
                gateways[if_cand] = str(gw_ip)
                if not default_iface or _is_darwin_virtual_iface(default_iface):
                    default_iface = if_cand

    return default_iface, gateways


def select_best_darwin_network(
    interfaces: list[dict[str, Any]],
    default_iface: str,
    gateways: dict[str, str],
    hostname: str,
) -> dict[str, Any] | None:
    """Choose the primary physical macOS LAN interface (`en0`/`en1`), skipping `utun`/Fake-IP/VPN."""
    best: tuple[int, dict[str, Any]] | None = None
    for rec in interfaces:
        ifname = str(rec.get("name") or "")
        flags: set[str] = set(rec.get("flags") or set())
        status = str(rec.get("status") or "")
        mac = str(rec.get("mac") or "")

        if _is_darwin_virtual_iface(ifname):
            continue
        if "LOOPBACK" in flags or "POINTOPOINT" in flags or "UP" not in flags:
            continue
        if status == "inactive":
            continue

        for ip_str, prefix_len, cidr in rec.get("addrs") or []:
            try:
                ip_obj = ipaddress.IPv4Address(ip_str)
            except ValueError:
                continue
            if _is_ignored_virtual_ip(ip_obj):
                continue

            score = 0
            if ifname == "en0":
                score += 160
            elif ifname == "en1":
                score += 150
            elif ifname.startswith("en"):
                score += 130
            elif ifname.startswith("bridge"):
                score -= 30
            else:
                score += 40

            if status == "active":
                score += 60
            if "RUNNING" in flags:
                score += 30
            if mac:
                score += 25

            gw_ip = gateways.get(ifname, "")
            if gw_ip:
                score += 80
            if ifname == default_iface:
                score += 40

            if 16 <= prefix_len <= 24:
                score += 40
            elif prefix_len >= 30:
                score -= 120

            if ip_obj.is_private:
                score += 30
                if ip_str.startswith("192.168.") or ip_str.startswith("10."):
                    score += 15

            cand = {
                "ok": True,
                "localIp": ip_str,
                "prefixLen": int(prefix_len),
                "cidr": cidr,
                "gateway": gw_ip,
                "hostname": hostname,
                "mac": mac,
                "interface": ifname,
            }
            if best is None or score > best[0]:
                best = (score, cand)

    if best is None:
        return None
    chosen = best[1]
    if not chosen["gateway"]:
        try:
            net = ipaddress.IPv4Network(chosen["cidr"], strict=False)
            if net.num_addresses >= 4:
                chosen["gateway"] = str(next(net.hosts()))
        except Exception:
            pass
    return chosen


def _darwin_detect_local_network(hostname: str) -> dict[str, Any] | None:
    if sys.platform != "darwin":
        return None
    ifconfig_out = ""
    route_out = ""
    netstat_out = ""
    for cmd, attr in (
        (["/sbin/ifconfig"], "ifconfig"),
        (["/sbin/route", "-n", "get", "default"], "route"),
        (["/usr/sbin/netstat", "-rn", "-f", "inet"], "netstat"),
    ):
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=2.0)
            if attr == "ifconfig":
                ifconfig_out = proc.stdout or ""
            elif attr == "route":
                route_out = proc.stdout or ""
            else:
                netstat_out = proc.stdout or ""
        except Exception:
            continue

    interfaces = parse_darwin_ifconfig(ifconfig_out)
    default_iface, gateways = parse_darwin_routes(route_out, netstat_out)
    chosen = select_best_darwin_network(interfaces, default_iface, gateways, hostname)
    if chosen and chosen.get("interface") and not gateways.get(chosen["interface"]):
        try:
            proc = subprocess.run(
                ["/sbin/route", "-n", "get", "-ifscope", chosen["interface"], "default"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=1.5,
            )
            _, scoped_gws = parse_darwin_routes(proc.stdout or "", "")
            if scoped_gws.get(chosen["interface"]):
                chosen["gateway"] = scoped_gws[chosen["interface"]]
        except Exception:
            pass
    return chosen


def _icmp_checksum(data: bytes) -> int:
    if len(data) % 2 == 1:
        data += b"\x00"
    total = sum(struct.unpack(f"!{len(data) // 2}H", data))
    total = (total >> 16) + (total & 0xFFFF)
    total += total >> 16
    return (~total) & 0xFFFF


def _probe_alive_darwin(ip_str: str, timeout_ms: int = 150) -> bool:
    """Probe LAN host on macOS via deadline-bounded SOCK_DGRAM ICMP (`100ms`) + quick TCP 80 (`50ms`)."""
    ident = os.getpid() & 0xFFFF
    seq = int(ip_str.rsplit(".", 1)[-1]) & 0xFFFF
    payload = b"RunNote!"
    header = struct.pack("!BBHHH", 8, 0, 0, ident, seq)
    csum = _icmp_checksum(header + payload)
    pkt = struct.pack("!BBHHH", 8, 0, csum, ident, seq) + payload

    icmp_budget_sec = min(0.10, max(0.05, (timeout_ms * 0.67) / 1000.0))
    deadline = time.monotonic() + icmp_budget_sec
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_ICMP) as sock:
            sock.settimeout(icmp_budget_sec)
            sock.sendto(pkt, (ip_str, 0))
            while True:
                rem = deadline - time.monotonic()
                if rem <= 0.005:
                    break
                sock.settimeout(rem)
                reply, addr = sock.recvfrom(512)
                if addr and addr[0] == ip_str and reply:
                    icmp_offset = ((reply[0] & 0x0F) * 4) if (reply[0] >> 4) == 4 and len(reply) >= 28 else 0
                    if len(reply) > icmp_offset and reply[icmp_offset] == 0:
                        return True
    except OSError:
        pass

    # Quick TCP SYN touch on port 80: both 0 (open) and ECONNREFUSED (RST) prove host is online & populate ARP
    tcp_timeout = min(0.05, max(0.03, (timeout_ms * 0.33) / 1000.0))
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as tsock:
            tsock.settimeout(tcp_timeout)
            rc = tsock.connect_ex((ip_str, 80))
            if rc in (0, errno.ECONNREFUSED):
                return True
    except OSError:
        pass
    return False


# ---- Local Network Detection ----


def _score_interface(
    ip_str: str,
    prefix_len: int,
    if_info: dict[str, Any],
    gateway: str,
) -> int:
    try:
        ip_obj = ipaddress.IPv4Address(ip_str)
    except ValueError:
        return -10000
    if ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_unspecified:
        return -10000

    score = 0
    if_type = int(if_info.get("ifType", 0))
    oper = int(if_info.get("operStatus", 0))
    descr = str(if_info.get("description") or "").lower()

    # Operational up (4=OPERATIONAL, 5=CONNECTED)
    if oper in (4, 5):
        score += 40
    # Physical Ethernet (6) or Wi-Fi (71)
    if if_type in (6, 71):
        score += 120
    elif if_type in (24, 53, 131):
        score -= 220

    if any(kw in descr for kw in _VIRTUAL_ADAPTER_KEYWORDS):
        score -= 250

    if gateway:
        score += 60
    if 16 <= prefix_len <= 24:
        score += 40
    elif prefix_len >= 30:
        score -= 120

    if ip_obj.is_private:
        score += 30
        # Common home/office LAN ranges
        if ip_str.startswith("192.168.") or ip_str.startswith("10."):
            score += 15

    return score


def detect_local_network() -> dict[str, Any]:
    """Detect active LAN IPv4, CIDR, default gateway, MAC, and local hostname.

    Deprioritizes virtual/TUN VPN adapters so the real LAN subnet is chosen.
    """
    hostname = socket.gethostname()

    if sys.platform == "win32":
        if_table = _win32_get_if_table()
        ip_rows = _win32_get_ip_addr_table()
        gateways = _win32_get_default_gateways()

        best: tuple[int, dict[str, Any]] | None = None
        for row in ip_rows:
            ip_str = row["ip"]
            mask_str = row["mask"]
            idx = row["ifIndex"]
            try:
                iface = ipaddress.IPv4Interface(f"{ip_str}/{mask_str}")
            except ValueError:
                continue
            if iface.ip.is_loopback or iface.ip.is_link_local or iface.ip.is_unspecified:
                continue
            if_info = if_table.get(idx, {})
            gw_ip = gateways[idx][0] if idx in gateways else ""
            score = _score_interface(ip_str, iface.network.prefixlen, if_info, gw_ip)
            candidate = {
                "ok": True,
                "localIp": ip_str,
                "prefixLen": iface.network.prefixlen,
                "cidr": str(iface.network),
                "gateway": gw_ip,
                "hostname": hostname,
                "mac": if_info.get("mac", ""),
                "interface": if_info.get("description", ""),
            }
            if best is None or score > best[0]:
                best = (score, candidate)

        if best is not None:
            cand = best[1]
            # If gateway wasn't bound on exact same ifIndex (e.g. split route), try inferring .1 if in subnet
            if not cand["gateway"]:
                try:
                    net = ipaddress.IPv4Network(cand["cidr"], strict=False)
                    if net.num_addresses >= 4:
                        cand["gateway"] = str(next(net.hosts()))
                except Exception:
                    pass
            return cand

    if sys.platform == "darwin":
        darwin_cand = _darwin_detect_local_network(hostname)
        if darwin_cand is not None:
            return darwin_cand

    # Cross-platform fallback via UDP socket routing
    local_ip = "127.0.0.1"
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 80))
            local_ip = s.getsockname()[0]
    except Exception:
        try:
            local_ip = socket.gethostbyname(hostname)
        except Exception:
            local_ip = "127.0.0.1"

    net = ipaddress.IPv4Network(f"{local_ip}/24", strict=False)
    gw = str(next(net.hosts())) if net.num_addresses >= 4 else ""
    return {
        "ok": True,
        "localIp": local_ip,
        "prefixLen": 24,
        "cidr": str(net),
        "gateway": gw,
        "hostname": hostname,
        "mac": "",
        "interface": "",
    }


# ---- Device Classification & Topology Generation ----


def classify_device(
    ip: str,
    mac: str = "",
    hostname: str = "",
    open_ports: list[int] | None = None,
    vendor: str = "",
    vendor_hint: str | None = None,
    is_gateway: bool = False,
    is_local: bool = False,
) -> str:
    """Classify a discovered LAN host into one of RunNote's 11 topology device types."""
    ports = set(open_ports or [])
    host_l = (hostname or "").lower()
    vendor_l = (vendor or "").lower()

    if is_gateway:
        if any(k in host_l or k in vendor_l for k in ("forti", "palo", "pfsense", "opnsense", "firewall", "sangfor")):
            return "firewall"
        return "router"

    if is_local:
        return "pc"

    # High-confidence port fingerprints
    if 9100 in ports:
        return "printer"
    if 8006 in ports:
        return "server"
    if 5000 in ports and any(k in vendor_l or k in host_l for k in ("synology", "nas", "dsm", "qnap", "ugreen")):
        return "nas"
    if 548 in ports and any(k in vendor_l or k in host_l for k in ("synology", "qnap", "nas", "asustor", "ugreen", "truenas")):
        return "nas"

    # Hostname keyword hints
    if any(k in host_l for k in ("printer", "print", "epson", "canon", "brother", "laserjet", "officejet")):
        return "printer"
    if any(k in host_l for k in ("nas", "synology", "qnap", "truenas", "freenas", "unraid", "dsm", "ugreen")):
        return "nas"
    if any(k in host_l for k in ("pve", "proxmox", "esxi", "server", "srv", "ubuntu", "debian", "centos", "linux", "docker", "k8s")):
        return "server"
    if any(k in host_l for k in ("firewall", "opnsense", "pfsense", "ikuai-fw")):
        return "firewall"
    if any(k in host_l for k in ("router", "openwrt", "mikrotik", "gateway", "ikuai", "asus-rt")):
        return "router"
    if any(k in host_l for k in ("switch", "sw-", "-sw")):
        return "switch"
    if any(k in host_l for k in ("ap-", "-ap", "unifi", "wifi", "mesh", "deco", "orbi", "eap")):
        return "ap"
    if any(k in host_l for k in ("modem", "ont", "gpon", "epon")):
        return "modem"
    if any(k in host_l for k in ("esp", "tuya", "aqara", "miio", "lumi", "hikvision", "dahua", "ipc", "cam", "homekit", "yeelight", "roborock")):
        return "iot"
    if any(k in host_l for k in ("desktop", "laptop", "macbook", "imac", "thinkpad", "win-", "pc-", "workstation")):
        return "pc"

    # Vendor hints from OUI table
    if vendor_hint in VALID_DEVICE_TYPES:
        # Refine router vendors when they aren't the gateway: often AP or mesh node
        if vendor_hint == "router" and not is_gateway and 53 not in ports:
            return "ap" if 80 in ports or 443 in ports else "router"
        return vendor_hint

    # Remaining port-based heuristics
    if 3389 in ports:
        return "pc"
    if 5000 in ports and 445 in ports:
        return "nas"
    if 22 in ports and (80 in ports or 443 in ports or 8080 in ports):
        return "server"
    if 445 in ports:
        return "pc"
    if 53 in ports and (80 in ports or 443 in ports):
        return "router"

    # Locally-administered MACs without desktop ports are often phones/IoT
    if not ports and _is_locally_administered_mac(mac):
        return "iot"

    return "pc"


def _snap16(value: float) -> int:
    return int(round(value / 16.0) * 16)


def _format_device_name(dev: dict[str, Any]) -> str:
    hostname = str(dev.get("hostname") or "").strip()
    vendor = str(dev.get("vendor") or "").strip()
    dtype = str(dev.get("deviceType") or "pc")
    ip = str(dev.get("ip") or "")

    if dev.get("isGateway"):
        base = hostname or (f"{vendor} 路由器" if vendor else "默认网关")
        return base[:28]
    if dev.get("isLocal"):
        return (f"{hostname} (本机)" if hostname else "本机电脑")[:28]
    if hostname:
        return hostname[:28]
    if vendor:
        suffix = {
            "nas": "NAS",
            "router": "路由",
            "ap": "AP",
            "switch": "交换机",
            "printer": "打印机",
            "server": "主机",
            "iot": "设备",
            "firewall": "防火墙",
            "modem": "光猫",
            "pc": "终端",
        }.get(dtype, "设备")
        return f"{vendor} {suffix}"[:28]
    last_octet = ip.rsplit(".", 1)[-1] if "." in ip else ip
    label = {
        "router": "路由器",
        "switch": "交换机",
        "firewall": "防火墙",
        "server": "服务器",
        "nas": "NAS",
        "pc": "终端",
        "ap": "无线 AP",
        "modem": "光猫",
        "iot": "智能设备",
        "printer": "打印机",
    }.get(dtype, "设备")
    return f"{label} .{last_octet}"


def build_topology_from_devices(
    cidr: str,
    devices: list[dict[str, Any]],
    gateway_ip: str = "",
) -> dict[str, Any]:
    """Generate clean, non-overlapping RunNote topology JSON on a 16px grid."""
    # Deduplicate by IP while preserving order
    seen: set[str] = set()
    unique_devices: list[dict[str, Any]] = []
    for d in devices:
        ip = str(d.get("ip") or "").strip()
        if not ip or ip in seen:
            continue
        seen.add(ip)
        unique_devices.append(d)

    # Sort: gateway first, then servers/nas/switch/ap/firewall, then local pc, then others by IP
    type_priority = {
        "firewall": 1,
        "switch": 2,
        "ap": 3,
        "nas": 4,
        "server": 5,
        "pc": 6,
        "printer": 7,
        "iot": 8,
        "modem": 9,
        "router": 10,
        "cloud": 11,
    }

    def _ip_key(ip_s: str) -> tuple[int, ...]:
        try:
            return tuple(int(p) for p in ip_s.split("."))
        except Exception:
            return (999, 999, 999, 999)

    gw_dev = None
    others: list[dict[str, Any]] = []
    for d in unique_devices:
        if d.get("isGateway") or (gateway_ip and d.get("ip") == gateway_ip):
            if gw_dev is None:
                gw_dev = d
                continue
        others.append(d)

    others.sort(
        key=lambda d: (
            0 if d.get("isLocal") else 1,
            type_priority.get(str(d.get("deviceType") or "pc"), 9),
            _ip_key(str(d.get("ip") or "")),
        )
    )

    # Layout constants (all multiples of 16px; NODE_W=156, NODE_H=64 in topology-editor.js)
    node_w = 160
    node_h = 64
    col_step = 208  # 48px horizontal gap between cards
    row_step = 128  # 64px vertical gap for clean orthogonal routing
    pad_x = 48
    pad_top = 64
    pad_bottom = 48
    group_x = 48
    group_y = 48

    max_cols = 4 if len(others) >= 4 else max(1, len(others))
    if len(others) > 12:
        max_cols = 5

    content_w = max_cols * node_w + (max_cols - 1) * (col_step - node_w)
    group_w = _snap16(max(416, content_w + pad_x * 2))

    nodes: list[dict[str, Any]] = []
    links: list[dict[str, Any]] = []

    def _make_node(d: dict[str, Any], node_id: str, x: int, y: int) -> dict[str, Any]:
        dtype = str(d.get("deviceType") or "pc")
        if dtype not in VALID_DEVICE_TYPES:
            dtype = "pc"
        open_ports = d.get("openPorts") or []
        notes_parts: list[str] = []
        if d.get("vendor"):
            notes_parts.append(str(d["vendor"]))
        if open_ports:
            notes_parts.append("端口 " + ",".join(str(p) for p in open_ports[:6]))
        role = str(d.get("role") or DEVICE_ROLE_LABELS.get(dtype, "设备"))
        if d.get("isLocal"):
            role = "本机工作站"
        return {
            "id": node_id,
            "deviceType": dtype,
            "name": _format_device_name(d),
            "ip": str(d.get("ip") or ""),
            "mac": str(d.get("mac") or ""),
            "role": role,
            "status": "online",
            "notes": " · ".join(notes_parts),
            "x": _snap16(x),
            "y": _snap16(y),
            "color": DEVICE_COLORS.get(dtype, "#4B8B78"),
        }

    gw_node_id = ""
    start_row_y = group_y + pad_top
    if gw_dev is not None:
        gw_node_id = "dev-lan-gw"
        gw_x = _snap16(group_x + (group_w - node_w) / 2)
        gw_y = _snap16(start_row_y)
        nodes.append(_make_node(gw_dev, gw_node_id, gw_x, gw_y))
        start_row_y = gw_y + row_step

    num_rows = (len(others) + max_cols - 1) // max_cols if others else 0
    for idx, dev in enumerate(others):
        row = idx // max_cols
        col = idx % max_cols
        items_in_row = min(max_cols, len(others) - row * max_cols)
        row_width = items_in_row * node_w + (items_in_row - 1) * (col_step - node_w)
        row_left = group_x + (group_w - row_width) / 2
        x = _snap16(row_left + col * col_step)
        y = _snap16(start_row_y + row * row_step)
        nid = f"dev-lan-{idx + 1}"
        node = _make_node(dev, nid, x, y)
        nodes.append(node)

        if gw_node_id:
            links.append(
                {
                    "id": f"lnk-lan-{idx + 1}",
                    "from": gw_node_id,
                    "fromPort": "bottom",
                    "to": nid,
                    "toPort": "top",
                    "style": "orthogonal",
                    "label": "",
                    "vlan": "",
                    "bandwidth": "",
                    "dashed": node["deviceType"] in ("iot",),
                    "color": node["color"],
                }
            )

    last_y = start_row_y + max(0, num_rows - 1) * row_step + node_h if others else (start_row_y + node_h)
    group_h = _snap16(max(208, (last_y - group_y) + pad_bottom))

    groups = [
        {
            "id": "grp-lan-1",
            "title": f"局域网 {cidr}",
            "subnet": cidr,
            "x": group_x,
            "y": group_y,
            "w": group_w,
            "h": group_h,
            "color": "#4B8B78",
        }
    ]

    return {
        "gridSnap": True,
        "viewport": {"x": 32, "y": 24, "zoom": 0.92},
        "groups": groups,
        "nodes": nodes,
        "links": links,
    }


# ---- Network Probing Helpers ----


def _probe_tcp_port(ip_str: str, port: int, timeout: float = 0.28) -> int | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            if sock.connect_ex((ip_str, port)) == 0:
                return port
    except Exception:
        pass
    return None


def _probe_host_ports(ip_str: str, ports: tuple[int, ...] = PROBE_PORTS, timeout: float = 0.28) -> list[int]:
    open_ports: list[int] = []
    for port in ports:
        if _probe_tcp_port(ip_str, port, timeout=timeout) is not None:
            open_ports.append(port)
    return open_ports


def _run_daemon_batch(
    items: list[_T],
    fn: Callable[[_T], _R],
    max_workers: int,
    budget_sec: float,
) -> list[tuple[_T, _R]]:
    """Run `fn(item)` across daemon worker threads within a strict wall-clock budget.

    Uses daemon threads so slow OS calls (such as Windows reverse DNS timeouts)
    never delay process exit or RunNote shutdown.
    """
    if not items:
        return []
    work_q: queue.Queue[_T] = queue.Queue()
    for item in items:
        work_q.put(item)

    results: list[tuple[_T, _R]] = []
    res_lock = threading.Lock()
    stop_flag = threading.Event()
    done_count = [0]
    all_done = threading.Event()
    total = len(items)

    def _worker() -> None:
        while not stop_flag.is_set():
            try:
                item = work_q.get_nowait()
            except queue.Empty:
                return
            try:
                val = fn(item)
                if not stop_flag.is_set():
                    with res_lock:
                        results.append((item, val))
            except Exception:
                pass
            finally:
                with res_lock:
                    done_count[0] += 1
                    if done_count[0] >= total:
                        all_done.set()

    worker_count = max(1, min(max_workers, total))
    for i in range(worker_count):
        t = threading.Thread(target=_worker, name=f"lan-scan-{i}", daemon=True)
        t.start()

    all_done.wait(timeout=max(0.15, budget_sec))
    stop_flag.set()
    with res_lock:
        return list(results)


def _reverse_dns_batch(ips: list[str], budget_sec: float = 0.85) -> dict[str, str]:
    """Best-effort concurrent reverse DNS with strict total time budget."""
    results: dict[str, str] = {}
    if not ips:
        return results

    def _lookup(ip: str) -> str:
        host, _aliases, _addrs = socket.gethostbyaddr(ip)
        if host and host != ip:
            return host.split(".", 1)[0]
        return ""

    for ip, host in _run_daemon_batch(ips, _lookup, max_workers=24, budget_sec=budget_sec):
        if host:
            results[ip] = host
    return results


def _normalize_target_network(cidr: str | None, local_info: dict[str, Any]) -> tuple[ipaddress.IPv4Network | None, str]:
    """Validate and bound scan network to at most /24 (254 hosts)."""
    raw = (cidr or "").strip()
    if not raw:
        local_ip = str(local_info.get("localIp") or "")
        detected_cidr = str(local_info.get("cidr") or "")
        try:
            net = ipaddress.IPv4Network(detected_cidr, strict=False)
            if net.prefixlen < 24 and local_ip:
                net = ipaddress.IPv4Network(f"{local_ip}/24", strict=False)
            return net, ""
        except ValueError:
            return None, "无法识别当前局域网网段"

    if "/" not in raw:
        try:
            ipaddress.IPv4Address(raw)
            raw = f"{raw}/24"
        except ValueError:
            return None, "网段格式无效，请输入如 192.168.1.0/24"

    try:
        net = ipaddress.IPv4Network(raw, strict=False)
    except ValueError:
        return None, "网段格式无效，请输入如 192.168.1.0/24"

    if net.prefixlen < 24:
        return None, "网段范围过大，最大支持 /24"
    return net, ""


def scan_lan_topology(cidr: str | None = None, timeout_sec: float = 4.0) -> dict[str, Any]:
    """Scan local LAN subnet and return discovered devices + RunNote topology JSON."""
    start_ts = time.monotonic()
    budget = max(1.5, min(float(timeout_sec or 4.0), 10.0))

    local_info = detect_local_network()
    target_net, err = _normalize_target_network(cidr, local_info)
    if target_net is None:
        return {"ok": False, "error": err or "网段格式无效"}

    local_ip = str(local_info.get("localIp") or "")
    local_mac = str(local_info.get("mac") or "")
    local_hostname = str(local_info.get("hostname") or socket.gethostname())
    gateway_ip = str(local_info.get("gateway") or "")

    # Only treat detected gateway as gateway for this scan if it belongs to target_net (or infer .1 if alive)
    gw_in_net = False
    if gateway_ip:
        try:
            gw_in_net = ipaddress.IPv4Address(gateway_ip) in target_net
        except ValueError:
            gw_in_net = False

    hosts = [str(h) for h in target_net.hosts()]
    alive_icmp: set[str] = set()

    # Step 1: Fast concurrent Windows ICMP sweep to discover live hosts & populate ARP cache
    icmp_budget = max(0.8, budget * 0.42)
    if hosts:
        if sys.platform == "win32":
            for ip, alive in _run_daemon_batch(
                hosts,
                lambda ip_s: _icmp_ping_win32(ip_s, 220),
                max_workers=64,
                budget_sec=icmp_budget,
            ):
                if alive:
                    alive_icmp.add(ip)
        elif sys.platform == "darwin":
            for ip, alive in _run_daemon_batch(
                hosts,
                lambda ip_s: _probe_alive_darwin(ip_s, 150),
                max_workers=48,
                budget_sec=icmp_budget,
            ):
                if alive:
                    alive_icmp.add(ip)
        else:
            for ip, port_ok in _run_daemon_batch(
                hosts,
                lambda ip_s: _probe_tcp_port(ip_s, 80, 0.2),
                max_workers=48,
                budget_sec=icmp_budget,
            ):
                if port_ok is not None:
                    alive_icmp.add(ip)

    # Step 2: Read Windows ARP cache and filter to target subnet
    arp_all = _read_arp_cache()
    arp_in_net: dict[str, str] = {}
    for ip_str, mac_str in arp_all.items():
        try:
            ip_obj = ipaddress.IPv4Address(ip_str)
        except ValueError:
            continue
        if ip_obj in target_net and ip_obj != target_net.network_address and ip_obj != target_net.broadcast_address:
            arp_in_net[ip_str] = mac_str

    # Combine all live IPs + always ensure local IP (if in net) and gateway (if in net) are included
    live_ips: set[str] = set(alive_icmp) | set(arp_in_net.keys())
    local_in_net = False
    if local_ip:
        try:
            local_in_net = ipaddress.IPv4Address(local_ip) in target_net
        except ValueError:
            local_in_net = False
    if local_in_net:
        live_ips.add(local_ip)
    if gw_in_net:
        live_ips.add(gateway_ip)
    elif hosts and hosts[0] in live_ips and not gateway_ip:
        gateway_ip = hosts[0]
        gw_in_net = True

    # If user explicitly scanned current network or empty result, always guarantee local + gateway presence
    if not live_ips:
        if local_ip:
            live_ips.add(local_ip)
        if gateway_ip:
            live_ips.add(gateway_ip)

    # Step 3: Concurrent TCP port probe on live hosts within remaining time budget
    remaining = max(0.4, budget - (time.monotonic() - start_ts))
    port_budget = min(1.1, remaining * 0.65)
    host_ports: dict[str, list[int]] = {ip: [] for ip in live_ips}

    if live_ips:
        jobs = [(ip, p) for ip in live_ips for p in PROBE_PORTS]
        port_workers = 48 if sys.platform == "darwin" else 96
        for (ip, _port), found_port in _run_daemon_batch(
            jobs,
            lambda pair: _probe_tcp_port(pair[0], pair[1], 0.25),
            max_workers=port_workers,
            budget_sec=port_budget,
        ):
            if found_port is not None:
                host_ports[ip].append(found_port)

    for ip in host_ports:
        host_ports[ip].sort()

    # Step 4: Fast best-effort reverse DNS within remaining budget
    remaining = max(0.2, budget - (time.monotonic() - start_ts))
    rdns_targets = [ip for ip in live_ips if ip != local_ip]
    hostnames = _reverse_dns_batch(rdns_targets, budget_sec=min(0.8, remaining))
    if local_ip in live_ips:
        hostnames[local_ip] = local_hostname

    # Step 5: Assemble deduplicated device records
    devices: list[dict[str, Any]] = []
    for ip in sorted(live_ips, key=lambda s: tuple(int(p) for p in s.split("."))):
        is_local = ip == local_ip
        is_gw = bool(gateway_ip and ip == gateway_ip)
        mac = local_mac if (is_local and local_mac) else arp_in_net.get(ip, arp_all.get(ip, ""))
        vendor, vendor_hint = lookup_mac_vendor(mac)
        hostname = hostnames.get(ip, "")
        ports = host_ports.get(ip, [])
        dtype = classify_device(
            ip=ip,
            mac=mac,
            hostname=hostname,
            open_ports=ports,
            vendor=vendor,
            vendor_hint=vendor_hint,
            is_gateway=is_gw,
            is_local=is_local,
        )
        dev = {
            "ip": ip,
            "mac": mac,
            "hostname": hostname,
            "vendor": vendor,
            "deviceType": dtype,
            "openPorts": ports,
            "isGateway": is_gw,
            "isLocal": is_local,
            "role": DEVICE_ROLE_LABELS.get(dtype, "设备"),
        }
        dev["name"] = _format_device_name(dev)
        devices.append(dev)

    effective_gw = gateway_ip if (gateway_ip in live_ips) else (hosts[0] if hosts and hosts[0] in live_ips else "")
    topology = build_topology_from_devices(str(target_net), devices, gateway_ip=effective_gw)

    return {
        "ok": True,
        "cidr": str(target_net),
        "gateway": effective_gw,
        "localIp": local_ip,
        "deviceCount": len(devices),
        "devices": devices,
        "topology": topology,
    }
