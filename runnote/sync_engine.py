"""Encrypted multi-device sync engine powered by `yellowdking/synctool` CLI.

Key design guarantees:
- Zero-plaintext-at-rest: `synctool` keystore is persisted inside RunNote's
  encrypted vault via `vault.save_sync_state(bytes)` / `vault.load_sync_state()`.
  While unlocked, it is hydrated into a private ephemeral temp directory and
  wiped + deleted on `lock()` / `close()` / process exit.
- Secret hygiene: secret URIs carrying `#k=` or `#s=` are NEVER passed in argv
  (always passed via stdin or env) and NEVER logged or echoed in errors.
- Non-blocking UX: `pair offer`, `pair accept`, `send --oneshot`, and `recv`
  run as managed background sessions that stream NDJSON events and can be polled,
  confirmed (6-digit SAS), or cancelled from the UI.
- Offline rounded QR SVG: pure-Python ISO/IEC 18004 QR encoder (Versions 1..16,
  ECC-M, Byte mode) renders crisp rounded SVG with zero external dependencies.
"""

from __future__ import annotations

import atexit
import base64
import hashlib
import hmac
import html as html_lib
import io
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import uuid
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SYNCTOOL_VERSION = "v0.3.1"
SYNCTOOL_RELEASE_URL = (
    f"https://github.com/yellowdking/synctool/releases/download/"
    f"{SYNCTOOL_VERSION}/synctool_windows_amd64.exe"
)
SYNCTOOL_APP_ID = "com.yellowdking.runnote"
SYNCTOOL_SCHEMA = "runnote.note.v2"
DEFAULT_DEVICE_LABEL = "润记 Windows"
_SYNC_META_FILENAME = "runnote_sync_meta.json"
_BUILTIN_RELAY_DOMAIN = b"runnote:builtin-relay:v1"
_BUILTIN_RELAY_SEALED_HEX = (
    "cfedaa5c6277ab54cfead09855a52b7dbcc45216bf7fdf988928a66125594e0c"
    "bbdb79883aec9abe9efdc876452a7ddf537d06d34f5365aefa3445b08319c140"
    "5f7755e0f2e62fbd7a5d9fc620173a8076c9a9c15d08d58bfee3a1cf98ca7852"
    "e16314805413dd191564cadcf16d8ea9a8f7bfedf697e91ae87500cd7bce132f"
    "7a8088ec4c2ec62290a460d24beeda6b8a7cc2bcb897c41b5178e766e8e11b89"
    "a880d834432e5e13efdc7996eb"
)


def _unseal_builtin_relay_uri() -> str:
    """Unseal the built-in official relay URI strictly in memory."""
    sealed_hex = (_BUILTIN_RELAY_SEALED_HEX or "").strip()
    if not sealed_hex:
        return ""
    try:
        raw = bytes.fromhex(sealed_hex)
        key = SYNCTOOL_APP_ID.encode("utf-8")
        stream = bytearray()
        ctr = 0
        while len(stream) < len(raw):
            stream.extend(hmac.new(key, _BUILTIN_RELAY_DOMAIN + ctr.to_bytes(4, "big"), hashlib.sha256).digest())
            ctr += 1
        uri = bytes(a ^ b for a, b in zip(raw, stream[: len(raw)])).decode("utf-8").strip()
        if not uri.lower().startswith("synctool://relay"):
            return ""
        return uri
    except Exception:
        return ""


def _has_builtin_relay() -> bool:
    return bool(_unseal_builtin_relay_uri())


def _extract_uri_endpoint(relay_uri: str) -> str:
    if not relay_uri:
        return ""
    try:
        parsed = urllib.parse.urlparse(relay_uri)
        qs = urllib.parse.parse_qs(parsed.query)
        raw_ep = (qs.get("u") or qs.get("url") or [""])[0]
        return raw_ep.strip().rstrip("/").lower()
    except Exception:
        return ""

_ASSET_ID_RE = re.compile(r"^[a-f0-9]{64}$")
_HTML_ASSET_RE = re.compile(r'data-asset-id=["\']([a-f0-9]{64})["\']', re.IGNORECASE)
_SECRET_URI_RE = re.compile(r"synctool://[^\s\"'<>]+", re.IGNORECASE)
_RELAY_URI_EXTRACT_RE = re.compile(r"synctool://relay[^\s\"'`<>|;]+", re.IGNORECASE)
_PAIR_URI_EXTRACT_RE = re.compile(r"synctool://pair[^\s\"'`<>|;]+", re.IGNORECASE)
_SECRET_FRAG_RE = re.compile(r"([#?&](?:k|s)=)[^&\s\"'<>#]+", re.IGNORECASE)
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if sys.platform == "win32" else 0
_URI_TRIM_CHARS = " \t\r\n'\"`<>.,;)]}"


def extract_relay_uri(raw: str) -> str:
    """Extract a clean `synctool://relay...` URI from pasted quotes, whitespace, or shell commands."""
    text = (raw or "").strip()
    if not text:
        return ""
    m = _RELAY_URI_EXTRACT_RE.search(text)
    if not m:
        return ""
    candidate = m.group(0).strip(_URI_TRIM_CHARS)
    if not candidate.lower().startswith("synctool://relay"):
        return ""
    return candidate


def extract_pair_input(raw: str) -> str:
    """Extract a clean `synctool://pair...` URI or pairing code from pasted quotes/shell text."""
    text = (raw or "").strip()
    if not text:
        return ""
    m = _PAIR_URI_EXTRACT_RE.search(text)
    if m:
        return m.group(0).strip(_URI_TRIM_CHARS)
    return text.strip(" \t\r\n'\"`<>")

_MIME_TO_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/svg+xml": ".svg",
    "application/pdf": ".pdf",
}

_EXT_TO_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
    ".pdf": "application/pdf",
}


# ---------------------------------------------------------------------------
# Minimalist error mapping & secret redaction
# ---------------------------------------------------------------------------


def redact_secrets(text: str) -> str:
    """Scrub any synctool:// URI fragments or k=/s= secrets before surfacing text."""
    if not text:
        return ""
    s = _SECRET_URI_RE.sub(
        lambda m: (m.group(0).split("#", 1)[0] + "#[REDACTED]") if "#" in m.group(0) else m.group(0),
        text,
    )
    return _SECRET_FRAG_RE.sub(r"\1[REDACTED]", s)


_ERROR_CODE_MAP: dict[str, str] = {
    "ERR_BAD_REQUEST": "请求参数无效",
    "ERR_URI_INVALID": "链接格式不正确",
    "ERR_RELAY_UNREACHABLE": "无法连接中继服务",
    "ERR_TLS_PIN_MISMATCH": "中继证书校验未通过",
    "ERR_TLS_CERT_INVALID": "中继证书无效",
    "ERR_AUTH_FAILED": "中继认证失败",
    "ERR_UNAUTHORIZED_TOKEN": "设备授权已失效，请重新配对",
    "ERR_DEVICE_UNTRUSTED": "设备未配对或已被移除",
    "ERR_HANDSHAKE_TIMEOUT": "等待对方响应超时",
    "ERR_PIPE_PEER_TIMEOUT": "等待接收方超时",
    "ERR_SAS_MISMATCH": "核验码不匹配，已取消",
    "ERR_ROOM_BURNED": "配对会话已失效，请重试",
    "ERR_ROOM_BUSY": "房间已被占用，请重试",
    "ERR_NOT_FOUND": "未找到对应记录或已过期",
    "ERR_SPOOL_DISABLED": "中继未开启离线暂存",
    "ERR_OFFLINE_QUOTA_EXCEEDED": "暂存空间不足",
    "ERR_RATE_LIMITED": "操作过于频繁，请稍后再试",
    "ERR_CLOCK_SKEW": "本机系统时间偏差过大",
    "ERR_KEYSTORE_ERROR": "同步配置异常，请重新配置中继",
    "ERR_CANCELLED": "已取消",
    "ERR_CRYPTO_DECRYPT_FAILED": "数据校验失败",
    "ERR_CRYPTO_SIGNATURE_INVALID": "签名校验失败",
    "ERR_CRYPTO_HANDSHAKE_FAILED": "连接建立失败，请重试",
    "ERR_HASH_MISMATCH": "文件完整性校验失败",
    "ERR_MSG_REPLAY_DETECTED": "重复消息已忽略",
    "ERR_MANIFEST_INVALID": "同步数据格式异常",
    "ERR_STORAGE_IO": "本地读写失败",
}


def _map_sync_error(err_obj: dict[str, Any] | None, fallback: str = "同步操作失败") -> str:
    if isinstance(err_obj, dict):
        code = str(err_obj.get("code") or "").strip()
        if code in _ERROR_CODE_MAP:
            return _ERROR_CODE_MAP[code]
    return fallback


def _ts_to_iso(ts: Any) -> str:
    try:
        val = int(ts)
        if val <= 0:
            return ""
        return datetime.fromtimestamp(val, tz=timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    except (TypeError, ValueError, OSError):
        return str(ts or "")


def _extract_relay_host(endpoint: str) -> str:
    if not endpoint:
        return ""
    try:
        parsed = urllib.parse.urlparse(endpoint if "://" in endpoint else f"https://{endpoint}")
        return parsed.netloc or parsed.path.split("/")[0]
    except Exception:
        return ""


def _secure_delete_dir(path: Path | None) -> None:
    """Best-effort overwrite files with zeros before removing directory."""
    if path is None or not path.exists():
        return
    try:
        for root, _, files in os.walk(path):
            for fname in files:
                fpath = Path(root) / fname
                try:
                    size = fpath.stat().st_size
                    if size > 0:
                        with open(fpath, "r+b") as f:
                            f.seek(0)
                            f.write(b"\x00" * min(size, 1024 * 1024))
                            f.flush()
                except OSError:
                    pass
    except OSError:
        pass
    shutil.rmtree(path, ignore_errors=True)


# ---------------------------------------------------------------------------
# Pure-Python ISO/IEC 18004 QR Code SVG Generator (Versions 1..16, ECC-M)
# ---------------------------------------------------------------------------

# (total_codewords, ec_per_block, g1_blocks, g1_data, g2_blocks, g2_data)
_QR_M_SPECS: dict[int, tuple[int, int, int, int, int, int]] = {
    1: (26, 10, 1, 16, 0, 0),
    2: (44, 16, 1, 28, 0, 0),
    3: (70, 26, 1, 44, 0, 0),
    4: (100, 18, 2, 32, 0, 0),
    5: (134, 24, 2, 43, 0, 0),
    6: (172, 16, 4, 27, 0, 0),
    7: (196, 18, 4, 31, 0, 0),
    8: (242, 22, 2, 38, 2, 39),
    9: (292, 22, 3, 36, 2, 37),
    10: (346, 26, 4, 43, 1, 44),
    11: (404, 30, 1, 50, 4, 51),
    12: (466, 22, 6, 36, 2, 37),
    13: (532, 22, 8, 37, 1, 38),
    14: (581, 24, 4, 40, 5, 41),
    15: (655, 24, 5, 41, 5, 42),
    16: (733, 28, 7, 45, 3, 46),
}

_QR_ALIGN_COORDS: dict[int, tuple[int, ...]] = {
    1: (),
    2: (6, 18),
    3: (6, 22),
    4: (6, 26),
    5: (6, 30),
    6: (6, 34),
    7: (6, 22, 38),
    8: (6, 24, 42),
    9: (6, 26, 46),
    10: (6, 28, 50),
    11: (6, 30, 54),
    12: (6, 32, 58),
    13: (6, 34, 62),
    14: (6, 26, 46, 66),
    15: (6, 26, 48, 70),
    16: (6, 26, 50, 74),
}

# GF(256) exp/log tables with primitive polynomial 0x11D
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator_poly(degree: int) -> list[int]:
    poly = [1]
    for i in range(degree):
        root = _GF_EXP[i]
        nxt = [0] * (len(poly) + 1)
        for j, coef in enumerate(poly):
            nxt[j] ^= coef
            nxt[j + 1] ^= _gf_mul(coef, root)
        poly = nxt
    return poly


def _rs_remainder(data: list[int], degree: int) -> list[int]:
    gen = _rs_generator_poly(degree)
    rem = [0] * degree
    for b in data:
        factor = b ^ rem[0]
        rem = rem[1:] + [0]
        if factor:
            for i in range(degree):
                rem[i] ^= _gf_mul(gen[i + 1], factor)
    return rem


def _qr_format_bits(mask: int) -> int:
    # ECC Level M = 0b00
    data = (0b00 << 3) | (mask & 0x07)
    rem = data << 10
    for i in range(4, -1, -1):
        if rem & (1 << (i + 10)):
            rem ^= 0x537 << i
    return ((data << 10) | rem) ^ 0x5412


def _qr_version_bits(version: int) -> int:
    rem = version << 12
    for i in range(5, -1, -1):
        if rem & (1 << (i + 12)):
            rem ^= 0x1F25 << i
    return (version << 12) | rem


def encode_qr_matrix(data: str) -> list[list[bool]]:
    """Encode UTF-8 string into an ISO/IEC 18004 QR Code boolean matrix (ECC-M)."""
    payload = data.encode("utf-8")
    version = None
    for v in range(1, 17):
        _, _, g1_b, g1_d, g2_b, g2_d = _QR_M_SPECS[v]
        data_cap_bytes = g1_b * g1_d + g2_b * g2_d
        cc_bits = 8 if v <= 9 else 16
        needed_bits = 4 + cc_bits + len(payload) * 8
        if needed_bits <= data_cap_bytes * 8:
            version = v
            break
    if version is None:
        raise ValueError("QR 内容过长")

    _, ec_len, g1_b, g1_d, g2_b, g2_d = _QR_M_SPECS[version]
    data_cap_bytes = g1_b * g1_d + g2_b * g2_d

    # Build bit stream: Byte mode (0100) + length + payload + terminator + pad
    bits: list[int] = []

    def push_bits(val: int, length: int) -> None:
        for shift in range(length - 1, -1, -1):
            bits.append((val >> shift) & 1)

    push_bits(0b0100, 4)
    push_bits(len(payload), 8 if version <= 9 else 16)
    for b in payload:
        push_bits(b, 8)

    cap_bits = data_cap_bytes * 8
    term = min(4, cap_bits - len(bits))
    push_bits(0, term)
    while len(bits) % 8 != 0:
        bits.append(0)

    data_bytes = [
        sum(bits[i + k] << (7 - k) for k in range(8))
        for i in range(0, len(bits), 8)
    ]
    pad_toggle = 0
    while len(data_bytes) < data_cap_bytes:
        data_bytes.append(0xEC if pad_toggle == 0 else 0x11)
        pad_toggle ^= 1

    # Split into RS blocks & interleave
    data_blocks: list[list[int]] = []
    ec_blocks: list[list[int]] = []
    offset = 0
    for count, size in ((g1_b, g1_d), (g2_b, g2_d)):
        for _ in range(count):
            blk = data_bytes[offset : offset + size]
            offset += size
            data_blocks.append(blk)
            ec_blocks.append(_rs_remainder(blk, ec_len))

    codewords: list[int] = []
    max_d = max(len(b) for b in data_blocks)
    for i in range(max_d):
        for blk in data_blocks:
            if i < len(blk):
                codewords.append(blk[i])
    for i in range(ec_len):
        for blk in ec_blocks:
            codewords.append(blk[i])

    # Place function patterns on N x N matrix
    n = 17 + 4 * version
    modules: list[list[bool]] = [[False] * n for _ in range(n)]
    is_func: list[list[bool]] = [[False] * n for _ in range(n)]

    def set_func(r: int, c: int, val: bool) -> None:
        if 0 <= r < n and 0 <= c < n:
            modules[r][c] = val
            is_func[r][c] = True

    # Timing patterns
    for i in range(n):
        set_func(6, i, i % 2 == 0)
        set_func(i, 6, i % 2 == 0)

    # 3 Finder patterns + separators
    for fr, fc in ((0, 0), (0, n - 7), (n - 7, 0)):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = fr + dr, fc + dc
                if 0 <= r < n and 0 <= c < n:
                    in_outer = 0 <= dr <= 6 and 0 <= dc <= 6
                    dark = in_outer and (
                        dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4)
                    )
                    set_func(r, c, dark)

    # Alignment patterns
    coords = _QR_ALIGN_COORDS[version]
    for r0 in coords:
        for c0 in coords:
            if is_func[r0][c0]:
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    dark = max(abs(dr), abs(dc)) != 1
                    set_func(r0 + dr, c0 + dc, dark)

    # Reserve format info & dark module
    for i in range(9):
        if i != 6:
            set_func(8, i, False)
            set_func(i, 8, False)
    for i in range(8):
        set_func(8, n - 1 - i, False)
    for i in range(7):
        set_func(n - 1 - i, 8, False)
    set_func(4 * version + 9, 8, True)

    # Version info (v >= 7)
    if version >= 7:
        vbits = _qr_version_bits(version)
        for i in range(18):
            bit = bool((vbits >> i) & 1)
            a = n - 11 + (i % 3)
            b = i // 3
            set_func(a, b, bit)
            set_func(b, a, bit)

    # Place data bits in upward/downward zigzag
    cw_bits: list[bool] = [bool((cw >> s) & 1) for cw in codewords for s in range(7, -1, -1)]
    bit_idx = 0
    upward = True
    col = n - 1
    while col >= 1:
        if col == 6:
            col -= 1
        rows = range(n - 1, -1, -1) if upward else range(n)
        for row in rows:
            for dc in (0, -1):
                c = col + dc
                if not is_func[row][c]:
                    modules[row][c] = cw_bits[bit_idx] if bit_idx < len(cw_bits) else False
                    bit_idx += 1
        upward = not upward
        col -= 2

    # Evaluate all 8 mask patterns and choose lowest penalty
    def mask_cond(m: int, r: int, c: int) -> bool:
        if m == 0:
            return (r + c) % 2 == 0
        if m == 1:
            return r % 2 == 0
        if m == 2:
            return c % 3 == 0
        if m == 3:
            return (r + c) % 3 == 0
        if m == 4:
            return (r // 2 + c // 3) % 2 == 0
        if m == 5:
            return (r * c) % 2 + (r * c) % 3 == 0
        if m == 6:
            return ((r * c) % 2 + (r * c) % 3) % 2 == 0
        return ((r + c) % 2 + (r * c) % 3) % 2 == 0

    def apply_format(grid: list[list[bool]], m: int) -> None:
        fb = _qr_format_bits(m)
        for i in range(6):
            grid[8][i] = bool((fb >> (14 - i)) & 1)
        grid[8][7] = bool((fb >> 8) & 1)
        grid[8][8] = bool((fb >> 7) & 1)
        grid[7][8] = bool((fb >> 6) & 1)
        for i in range(6):
            grid[5 - i][8] = bool((fb >> (5 - i)) & 1)
        for i in range(8):
            grid[8][n - 1 - i] = bool((fb >> i) & 1)
        for i in range(7):
            grid[n - 7 + i][8] = bool((fb >> (14 - i)) & 1)

    def penalty(grid: list[list[bool]]) -> int:
        score = 0
        # Rule 1: adjacent same-color runs >= 5
        for r in range(n):
            run = 1
            for c in range(1, n):
                if grid[r][c] == grid[r][c - 1]:
                    run += 1
                    if run == 5:
                        score += 3
                    elif run > 5:
                        score += 1
                else:
                    run = 1
        for c in range(n):
            run = 1
            for r in range(1, n):
                if grid[r][c] == grid[r - 1][c]:
                    run += 1
                    if run == 5:
                        score += 3
                    elif run > 5:
                        score += 1
                else:
                    run = 1
        # Rule 2: 2x2 blocks
        for r in range(n - 1):
            row0, row1 = grid[r], grid[r + 1]
            for c in range(n - 1):
                v = row0[c]
                if v == row0[c + 1] == row1[c] == row1[c + 1]:
                    score += 3
        # Rule 4: dark ratio balance
        dark = sum(1 for row in grid for cell in row if cell)
        k = abs(dark * 20 - n * n * 10) // (n * n)
        score += k * 10
        return score

    best_grid: list[list[bool]] | None = None
    best_score = 10**9
    for m in range(8):
        cand = [
            [
                (not modules[r][c]) if (not is_func[r][c] and mask_cond(m, r, c)) else modules[r][c]
                for c in range(n)
            ]
            for r in range(n)
        ]
        apply_format(cand, m)
        sc = penalty(cand)
        if sc < best_score:
            best_score = sc
            best_grid = cand

    assert best_grid is not None
    return best_grid


def generate_qr_svg(
    data: str,
    *,
    dark_color: str = "#22302C",
    light_color: str = "#FCFBF8",
    quiet_zone: int = 3,
) -> str:
    """Render a rounded '润'-styled offline QR Code SVG string for `data`."""
    if not data:
        return ""
    grid = encode_qr_matrix(data)
    n = len(grid)
    total = n + quiet_zone * 2

    def _in_finder(r: int, c: int) -> bool:
        return (r < 7 and c < 7) or (r < 7 and c >= n - 7) or (r >= n - 7 and c < 7)

    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total} {total}" '
        f'width="100%" height="100%" shape-rendering="geometricPrecision" role="img" aria-label="QR">',
        f'<rect x="0" y="0" width="{total}" height="{total}" rx="2.4" fill="{light_color}"/>',
    ]

    # Render rounded finder eyes cleanly
    for fr, fc in ((0, 0), (0, n - 7), (n - 7, 0)):
        ox, oy = fc + quiet_zone, fr + quiet_zone
        parts.append(
            f'<rect x="{ox + 0.5}" y="{oy + 0.5}" width="6" height="6" rx="1.4" '
            f'fill="none" stroke="{dark_color}" stroke-width="1"/>'
        )
        parts.append(
            f'<rect x="{ox + 2}" y="{oy + 2}" width="3" height="3" rx="0.85" fill="{dark_color}"/>'
        )

    # Render remaining dark modules with soft rounded corners
    for r in range(n):
        row = grid[r]
        y = r + quiet_zone + 0.06
        for c in range(n):
            if row[c] and not _in_finder(r, c):
                x = c + quiet_zone + 0.06
                parts.append(f'<rect x="{x:.2f}" y="{y:.2f}" width="0.88" height="0.88" rx="0.28" fill="{dark_color}"/>')

    parts.append("</svg>")
    return "".join(parts)


# ---------------------------------------------------------------------------
# Binary discovery & auto-download helper
# ---------------------------------------------------------------------------


def _app_root_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def find_synctool_binary(custom_path: str | Path | None = None) -> Path | None:
    """Locate `synctool.exe` (or `synctool` on POSIX) across portable/dev/PATH locations."""
    exe_name = "synctool.exe" if sys.platform == "win32" else "synctool"
    candidates: list[Path] = []
    if custom_path:
        candidates.append(Path(custom_path))
    env_bin = os.environ.get("RUNNOTE_SYNCTOOL_BIN")
    if env_bin:
        candidates.append(Path(env_bin))

    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "bin" / exe_name)

    root = _app_root_dir()
    candidates.extend(
        [
            root / "bin" / exe_name,
            root / "_internal" / "bin" / exe_name,
            root / "vendor" / exe_name,
            root / exe_name,
        ]
    )
    for cand in candidates:
        if cand.is_file():
            return cand.resolve()

    on_path = shutil.which(exe_name) or shutil.which("synctool")
    if on_path:
        return Path(on_path).resolve()
    return None


def download_synctool_binary(dest_path: str | Path | None = None, timeout: float = 45.0) -> Path:
    """Download `synctool_windows_amd64.exe` from GitHub Release into `vendor/synctool.exe` (or `dest_path`)."""
    target = Path(dest_path) if dest_path else (_app_root_dir() / "vendor" / "synctool.exe")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + f".{secrets.token_hex(4)}.tmp")
    req = urllib.request.Request(SYNCTOOL_RELEASE_URL, headers={"User-Agent": "RunNote-Sync/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp, open(tmp, "wb") as out:
            shutil.copyfileobj(resp, out)
        os.replace(tmp, target)
        return target.resolve()
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise


# ---------------------------------------------------------------------------
# NDJSON parser & async CLI session
# ---------------------------------------------------------------------------


def parse_ndjson_output(raw_stdout: str) -> tuple[list[dict[str, Any]], Any, dict[str, Any] | None]:
    """Parse NDJSON stdout lines from `synctool --json` into (events, result_data, error_obj)."""
    events: list[dict[str, Any]] = []
    result_data: Any = None
    error_obj: dict[str, Any] | None = None
    for raw_line in (raw_stdout or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(msg, dict):
            continue
        mtype = msg.get("type")
        if mtype == "event":
            events.append(msg)
        elif mtype == "result":
            result_data = msg.get("data")
        elif mtype == "error":
            error_obj = msg.get("error") if isinstance(msg.get("error"), dict) else {"message": str(msg.get("error"))}
    return events, result_data, error_obj


@dataclass
class _SyncSession:
    session_id: str
    kind: str  # "pair_offer" | "pair_accept" | "oneshot" | "recv"
    mode: str  # "qr" | "sas"
    proc: subprocess.Popen[str]
    state: str = "starting"  # starting | waiting | awaiting_sas | paired | sent | received | failed | cancelled
    uri: str = ""
    code: str = ""
    qr_svg: str = ""
    expires_at: int = 0
    sas: str = ""
    role: str = ""
    device: dict[str, Any] | None = None
    result: Any = None
    imported: list[dict[str, Any]] = field(default_factory=list)
    error: str = ""
    cleanup_dir: Path | None = None
    pending_note_id: str = ""
    phase: str = ""
    sent_summary: dict[str, Any] | None = None
    epoch: int = 0
    created_at: float = field(default_factory=time.monotonic)
    finished_at: float = 0.0
    ready_event: threading.Event = field(default_factory=threading.Event)
    lock: threading.Lock = field(default_factory=threading.Lock)


# ---------------------------------------------------------------------------
# SyncEngine
# ---------------------------------------------------------------------------


class SyncEngine:
    """High-level encrypted multi-device sync engine backed by `synctool` CLI."""

    def __init__(self, vault: Any, bin_path: str | Path | None = None):
        self._vault = vault
        self._custom_bin_path = Path(bin_path) if bin_path else None
        self._lock = threading.RLock()
        self._init_lock = threading.Lock()
        self._ephemeral_dir: Path | None = None
        self._hydrated: bool = False
        self._closed_epoch: int = 0
        self._sessions: dict[str, _SyncSession] = {}
        atexit.register(self._atexit_cleanup)

    @property
    def bin_path(self) -> Path | None:
        return find_synctool_binary(self._custom_bin_path)

    def _atexit_cleanup(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    # ---- Ephemeral state hydration / persistence ----

    def _ensure_ephemeral_dir(self) -> Path:
        if self._ephemeral_dir is None or not self._ephemeral_dir.exists():
            prefix = f"RunNote_sync_{os.getpid()}_{secrets.token_hex(4)}_"
            base = Path(tempfile.mkdtemp(prefix=prefix))
            try:
                os.chmod(base, 0o700)
            except OSError:
                pass
            self._ephemeral_dir = base
        return self._ephemeral_dir

    def _ensure_hydrated(self) -> Path:
        with self._lock:
            if not getattr(self._vault, "is_unlocked", False):
                raise PermissionError("请先解锁润记")
            cfg_dir = self._ensure_ephemeral_dir()
            if not self._hydrated:
                blob = None
                if hasattr(self._vault, "load_sync_state"):
                    blob = self._vault.load_sync_state()
                if blob:
                    self._unpack_state_zip(blob, cfg_dir)
                self._hydrated = True
            return cfg_dir

    @staticmethod
    def _unpack_state_zip(blob: bytes, dest_dir: Path) -> None:
        dest_resolved = dest_dir.resolve()
        with zipfile.ZipFile(io.BytesIO(blob), "r") as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                rel = Path(info.filename)
                if rel.is_absolute() or ".." in rel.parts:
                    continue
                target = (dest_dir / rel).resolve()
                if dest_resolved not in target.parents and target != dest_resolved:
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(zf.read(info.filename))

    def _persist_state(self) -> None:
        with self._lock:
            if not self._hydrated or self._ephemeral_dir is None or not self._ephemeral_dir.exists():
                return
            if not getattr(self._vault, "is_unlocked", False):
                return
            if not hasattr(self._vault, "save_sync_state"):
                return
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for root, dirs, files in os.walk(self._ephemeral_dir):
                    # Never persist synctool's scratch tmp/ staging directory
                    dirs[:] = [d for d in dirs if d != "tmp"]
                    for fname in files:
                        fpath = Path(root) / fname
                        rel = fpath.relative_to(self._ephemeral_dir).as_posix()
                        zf.write(fpath, arcname=rel)
            self._vault.save_sync_state(buf.getvalue())

    def lock(self) -> None:
        """Terminate active sync sessions and wipe ephemeral decrypted state."""
        with self._lock:
            self._closed_epoch += 1
            for sid in list(self._sessions.keys()):
                self._terminate_session(self._sessions.pop(sid))
            _secure_delete_dir(self._ephemeral_dir)
            self._ephemeral_dir = None
            self._hydrated = False

    def _prune_stale_sessions(self, max_age_sec: float = 120.0) -> None:
        now = time.monotonic()
        with self._lock:
            stale_ids = [
                sid
                for sid, s in self._sessions.items()
                if s.finished_at > 0.0 and (now - s.finished_at) > max_age_sec
            ]
            for sid in stale_ids:
                self._sessions.pop(sid, None)

    def close(self) -> None:
        self.lock()

    def _read_keystore_dict(self, cfg_dir: Path) -> dict[str, Any]:
        ks_path = cfg_dir / "keystore.json"
        if not ks_path.is_file():
            return {}
        try:
            return json.loads(ks_path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _extract_status_from_keystore(self, ks: dict[str, Any]) -> dict[str, Any]:
        relays = ks.get("relays") if isinstance(ks.get("relays"), dict) else {}
        devices = ks.get("devices") if isinstance(ks.get("devices"), dict) else {}
        active_devices = [
            d for d in devices.values() if isinstance(d, dict) and not d.get("revoked", False)
        ]
        default_relay = None
        for prof in relays.values():
            if isinstance(prof, dict):
                if prof.get("is_default") or default_relay is None:
                    default_relay = prof
        endpoint = str((default_relay or {}).get("endpoint") or "")
        return {
            "configured": bool(relays),
            "deviceLabel": str(ks.get("local_label") or ""),
            "deviceCount": len(active_devices),
            "endpoint": endpoint,
            "relayHost": _extract_relay_host(endpoint),
        }

    def _read_sync_meta(self, cfg_dir: Path) -> dict[str, Any]:
        meta_path = cfg_dir / _SYNC_META_FILENAME
        if not meta_path.is_file():
            return {}
        try:
            data = json.loads(meta_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _write_sync_meta(self, cfg_dir: Path, updates: dict[str, Any]) -> dict[str, Any]:
        meta = self._read_sync_meta(cfg_dir)
        meta.update(updates)
        meta_path = cfg_dir / _SYNC_META_FILENAME
        tmp = cfg_dir / f"{_SYNC_META_FILENAME}.{secrets.token_hex(4)}.tmp"
        tmp.write_text(json.dumps(meta, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, meta_path)
        return meta

    def _resolve_relay_mode(self, ks: dict[str, Any], meta: dict[str, Any]) -> str:
        saved_mode = str(meta.get("relayMode") or "").strip().lower()
        if saved_mode in ("builtin", "custom"):
            return saved_mode
        info = self._extract_status_from_keystore(ks)
        if info["configured"]:
            builtin_ep = _extract_uri_endpoint(_unseal_builtin_relay_uri())
            cur_ep = str(info.get("endpoint") or "").strip().rstrip("/").lower()
            if builtin_ep and cur_ep and cur_ep == builtin_ep:
                return "builtin"
            return "custom"
        return "builtin" if _has_builtin_relay() else "custom"

    def _resolve_device_label(self, cfg_dir: Path, requested: str = "") -> str:
        req = (requested or "").strip()
        if req:
            return req
        ks = self._read_keystore_dict(cfg_dir)
        ks_label = str(ks.get("local_label") or "").strip()
        if ks_label:
            return ks_label
        meta = self._read_sync_meta(cfg_dir)
        meta_label = str(meta.get("deviceLabel") or "").strip()
        if meta_label:
            return meta_label
        return DEFAULT_DEVICE_LABEL

    def _update_keystore_local_label(self, cfg_dir: Path, label: str) -> bool:
        ks_path = cfg_dir / "keystore.json"
        if not ks_path.is_file():
            return False
        ks = self._read_keystore_dict(cfg_dir)
        if not ks:
            return False
        ks["local_label"] = label
        tmp = cfg_dir / f"keystore.{secrets.token_hex(4)}.tmp"
        tmp.write_text(json.dumps(ks, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, ks_path)
        return True

    def _init_with_relay_uri(self, uri: str, label: str, *, relay_mode: str) -> dict[str, Any]:
        clean_uri = extract_relay_uri(uri)
        if not clean_uri:
            return {"ok": False, "error": "请粘贴有效的中继链接"}
        if self.bin_path is None:
            return {"ok": False, "error": "未检测到同步组件"}
        eff_label = (label or "").strip() or DEFAULT_DEVICE_LABEL
        try:
            # Secret URI passed strictly via stdin (--stdin), NEVER argv!
            rc, _, data, err_obj = self._run_cli(
                ["init", "--stdin", "--label", eff_label],
                stdin_text=clean_uri + "\n",
                timeout=25.0,
            )
            if rc != 0 or err_obj is not None or not isinstance(data, dict):
                return {"ok": False, "error": _map_sync_error(err_obj, "中继配置失败")}
            cfg_dir = self._ensure_hydrated()
            ms = int(data.get("rtt_ms") or 0)
            dev_id = str(data.get("device_id") or "")
            dev_label = str(data.get("label") or eff_label)
            self._write_sync_meta(
                cfg_dir,
                {
                    "relayMode": relay_mode,
                    "deviceLabel": dev_label,
                    "deviceId": dev_id,
                },
            )
            self._persist_state()
            status_obj = self.get_status()
            return {
                "ok": True,
                "relayMode": relay_mode,
                "hasBuiltinRelay": _has_builtin_relay(),
                "deviceId": dev_id,
                "deviceLabel": dev_label,
                "relayHost": "",
                "latencyMs": ms,
                "statusText": f"已连通 {ms}ms",
                "status": status_obj,
            }
        except PermissionError as exc:
            return {"ok": False, "error": str(exc)}
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "连接中继超时"}
        except Exception:
            return {"ok": False, "error": "中继配置失败"}

    def _ensure_relay_initialized(self, label: str = "") -> dict[str, Any]:
        """Silently initialize the keystore with the built-in official relay on first use."""
        if self.bin_path is None:
            return {"ok": False, "error": "未检测到同步组件"}
        with self._init_lock:
            try:
                cfg_dir = self._ensure_hydrated()
            except PermissionError as exc:
                return {"ok": False, "error": str(exc)}
            ks = self._read_keystore_dict(cfg_dir)
            info = self._extract_status_from_keystore(ks)
            if info["configured"]:
                return {"ok": True, "alreadyConfigured": True}
            builtin_uri = _unseal_builtin_relay_uri()
            if not builtin_uri:
                return {"ok": False, "code": "RELAY_NOT_CONFIGURED", "error": "请先配置同步中继"}
            eff_label = self._resolve_device_label(cfg_dir, label)
            res = self._init_with_relay_uri(builtin_uri, eff_label, relay_mode="builtin")
            if res.get("ok"):
                res["alreadyConfigured"] = False
            return res

    # ---- Subprocess invocation helpers ----

    def _build_env(self, cfg_dir: Path, extra_env: dict[str, str] | None = None) -> dict[str, str]:
        env = dict(os.environ)
        env["SYNCTOOL_CONFIG"] = str(cfg_dir)
        env["SYNCTOOL_APP"] = SYNCTOOL_APP_ID
        if extra_env:
            env.update(extra_env)
        return env

    def _build_cmd(self, binary: Path, cfg_dir: Path, sub_args: list[str]) -> list[str]:
        return [
            str(binary),
            "--json",
            "--quiet",
            "--config",
            str(cfg_dir),
            "--app",
            SYNCTOOL_APP_ID,
            *sub_args,
        ]

    def _run_cli(
        self,
        sub_args: list[str],
        *,
        stdin_text: str | None = None,
        extra_env: dict[str, str] | None = None,
        timeout: float = 30.0,
    ) -> tuple[int, list[dict[str, Any]], Any, dict[str, Any] | None]:
        binary = self.bin_path
        if binary is None:
            raise FileNotFoundError("未检测到同步组件")
        cfg_dir = self._ensure_hydrated()
        cmd = self._build_cmd(binary, cfg_dir, sub_args)
        env = self._build_env(cfg_dir, extra_env)

        proc = subprocess.run(
            cmd,
            input=stdin_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=timeout,
            creationflags=_CREATE_NO_WINDOW,
        )
        events, result_data, error_obj = parse_ndjson_output(proc.stdout)
        return proc.returncode, events, result_data, error_obj

    @staticmethod
    def _close_proc_pipes(proc: subprocess.Popen[str]) -> None:
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None and not stream.closed:
                try:
                    stream.close()
                except Exception:
                    pass

    def _terminate_session(self, sess: _SyncSession) -> None:
        try:
            if sess.proc.poll() is None:
                sess.proc.terminate()
                try:
                    sess.proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    sess.proc.kill()
        except Exception:
            pass
        self._close_proc_pipes(sess.proc)
        if sess.cleanup_dir:
            _secure_delete_dir(sess.cleanup_dir)
            sess.cleanup_dir = None

    # ---- Public API ----

    def get_status(self) -> dict[str, Any]:
        binary = self.bin_path
        available = binary is not None
        has_builtin = _has_builtin_relay()
        if not available:
            return {
                "ok": True,
                "available": False,
                "configured": False,
                "relayMode": "builtin" if has_builtin else "custom",
                "hasBuiltinRelay": has_builtin,
                "deviceLabel": DEFAULT_DEVICE_LABEL,
                "deviceId": "",
                "deviceCount": 0,
                "relayHost": "",
                "statusText": "未检测到同步组件",
            }
        if not getattr(self._vault, "is_unlocked", False):
            return {
                "ok": True,
                "available": True,
                "configured": False,
                "relayMode": "builtin" if has_builtin else "custom",
                "hasBuiltinRelay": has_builtin,
                "deviceLabel": DEFAULT_DEVICE_LABEL,
                "deviceId": "",
                "deviceCount": 0,
                "relayHost": "",
                "statusText": "未解锁",
            }
        try:
            cfg_dir = self._ensure_hydrated()
            ks = self._read_keystore_dict(cfg_dir)
            meta = self._read_sync_meta(cfg_dir)
            info = self._extract_status_from_keystore(ks)
            relay_mode = self._resolve_relay_mode(ks, meta)
            configured = bool(info["configured"] or has_builtin)
            device_label = (
                info["deviceLabel"]
                or str(meta.get("deviceLabel") or "").strip()
                or DEFAULT_DEVICE_LABEL
            )
            device_id = str(meta.get("deviceId") or ks.get("device_id") or "")
            if not configured:
                status_text = "未配置中继"
            elif relay_mode == "builtin":
                status_text = "官方默认中继"
            else:
                status_text = "自定义中继"
            return {
                "ok": True,
                "available": True,
                "configured": configured,
                "relayMode": relay_mode,
                "hasBuiltinRelay": has_builtin,
                "deviceLabel": device_label,
                "deviceId": device_id,
                "deviceCount": info["deviceCount"],
                "relayHost": "",
                "statusText": status_text,
            }
        except Exception as exc:
            return {"ok": False, "error": redact_secrets(str(exc)) or "获取同步状态失败"}

    def configure_relay(self, relay_uri: str = "", device_label: str = "") -> dict[str, Any]:
        if self.bin_path is None:
            return {"ok": False, "error": "未检测到同步组件"}
        raw_uri = (relay_uri or "").strip()
        try:
            cfg_dir = self._ensure_hydrated()
        except PermissionError as exc:
            return {"ok": False, "error": str(exc)}

        label = self._resolve_device_label(cfg_dir, device_label)
        if raw_uri:
            clean_uri = extract_relay_uri(raw_uri)
            if not clean_uri:
                return {"ok": False, "error": "请粘贴有效的中继链接"}
            return self._init_with_relay_uri(clean_uri, label, relay_mode="custom")

        # Empty URI: keep current relay mode and update only the local device label
        ks = self._read_keystore_dict(cfg_dir)
        meta = self._read_sync_meta(cfg_dir)
        info = self._extract_status_from_keystore(ks)
        if not info["configured"]:
            builtin_uri = _unseal_builtin_relay_uri()
            if builtin_uri:
                init_res = self._init_with_relay_uri(builtin_uri, label, relay_mode="builtin")
                if init_res.get("ok"):
                    return init_res
            # Offline fallback: still persist label locally for next lazy init
            self._write_sync_meta(
                cfg_dir,
                {
                    "relayMode": "builtin" if _has_builtin_relay() else "custom",
                    "deviceLabel": label,
                },
            )
            self._persist_state()
            st = self.get_status()
            return {
                "ok": True,
                "relayMode": st["relayMode"],
                "hasBuiltinRelay": st["hasBuiltinRelay"],
                "deviceId": st["deviceId"],
                "deviceLabel": label,
                "relayHost": "",
                "status": st,
            }

        relay_mode = self._resolve_relay_mode(ks, meta)
        self._update_keystore_local_label(cfg_dir, label)
        self._write_sync_meta(
            cfg_dir,
            {
                "relayMode": relay_mode,
                "deviceLabel": label,
            },
        )
        self._persist_state()
        st = self.get_status()
        return {
            "ok": True,
            "relayMode": relay_mode,
            "hasBuiltinRelay": st["hasBuiltinRelay"],
            "deviceId": st["deviceId"],
            "deviceLabel": label,
            "relayHost": "",
            "status": st,
        }

    def use_default_relay(self, device_label: str = "") -> dict[str, Any]:
        if self.bin_path is None:
            return {"ok": False, "error": "未检测到同步组件"}
        builtin_uri = _unseal_builtin_relay_uri()
        if not builtin_uri:
            return {"ok": False, "error": "未内置默认中继"}
        try:
            cfg_dir = self._ensure_hydrated()
        except PermissionError as exc:
            return {"ok": False, "error": str(exc)}
        label = self._resolve_device_label(cfg_dir, device_label)
        return self._init_with_relay_uri(builtin_uri, label, relay_mode="builtin")

    def ping(self) -> dict[str, Any]:
        if self.bin_path is None:
            return {"ok": False, "error": "未检测到同步组件"}
        init_res = self._ensure_relay_initialized()
        if not init_res.get("ok"):
            return init_res
        if not init_res.get("alreadyConfigured") and init_res.get("latencyMs") is not None:
            ms = int(init_res.get("latencyMs") or 0)
            return {
                "ok": True,
                "latencyMs": ms,
                "statusText": f"已连通 {ms}ms",
            }
        try:
            rc, _, data, err_obj = self._run_cli(["ping"], timeout=15.0)
            if rc != 0 or err_obj is not None or not isinstance(data, dict):
                return {"ok": False, "error": _map_sync_error(err_obj, "中继连接失败")}
            ms = int(data.get("rtt_ms") or 0)
            return {
                "ok": True,
                "latencyMs": ms,
                "statusText": f"已连通 {ms}ms",
            }
        except PermissionError as exc:
            return {"ok": False, "error": str(exc)}
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "连接中继超时"}
        except Exception:
            return {"ok": False, "error": "中继连接失败"}

    # ---- Async Pairing & One-Shot Session Management ----

    def _spawn_session(
        self,
        *,
        kind: str,
        mode: str,
        sub_args: list[str],
        initial_stdin: str | None = None,
        cleanup_dir: Path | None = None,
        pending_note_id: str = "",
        phase: str = "",
        wait_ready_sec: float = 8.0,
    ) -> _SyncSession:
        binary = self.bin_path
        if binary is None:
            raise FileNotFoundError("未检测到同步组件")
        cfg_dir = self._ensure_hydrated()
        cmd = self._build_cmd(binary, cfg_dir, sub_args)
        env = self._build_env(cfg_dir)

        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=env,
            creationflags=_CREATE_NO_WINDOW,
        )
        self._prune_stale_sessions()
        sid = uuid.uuid4().hex[:16]
        with self._lock:
            cur_epoch = self._closed_epoch
        sess = _SyncSession(
            session_id=sid,
            kind=kind,
            mode=mode,
            proc=proc,
            state="waiting",
            cleanup_dir=cleanup_dir,
            pending_note_id=pending_note_id,
            phase=phase,
            epoch=cur_epoch,
        )
        with self._lock:
            self._sessions[sid] = sess

        if initial_stdin is not None and proc.stdin is not None:
            try:
                proc.stdin.write(initial_stdin)
                proc.stdin.flush()
            except OSError:
                pass

        t = threading.Thread(target=self._session_reader_loop, args=(sess,), daemon=True)
        t.start()
        sess.ready_event.wait(timeout=wait_ready_sec)
        return sess

    def _session_reader_loop(self, sess: _SyncSession) -> None:
        stdout = sess.proc.stdout
        if stdout is not None:
            for raw_line in stdout:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue
                self._handle_session_message(sess, msg)

        rc = sess.proc.wait()
        self._close_proc_pipes(sess.proc)

        should_auto_send = False
        auto_dev_id = ""
        auto_dev_label = ""
        auto_dev_platform = ""
        auto_note_id = ""

        with sess.lock:
            if sess.state in ("starting", "waiting", "awaiting_sas", "sending"):
                if rc == 0:
                    if sess.kind == "pair_offer" and sess.pending_note_id and sess.device and sess.device.get("id"):
                        sess.state = "sending"
                        sess.phase = "sending"
                        should_auto_send = True
                        auto_dev_id = str(sess.device.get("id") or "")
                        auto_dev_label = str(sess.device.get("label") or "")
                        auto_dev_platform = str(sess.device.get("platform") or "")
                        auto_note_id = sess.pending_note_id
                    elif sess.kind in ("pair_offer", "pair_accept"):
                        sess.state = "paired"
                    elif sess.kind == "oneshot":
                        sess.state = "sent"
                    elif sess.kind == "recv":
                        sess.state = "received"
                else:
                    sess.state = "failed"
                    if not sess.error:
                        sess.error = "同步会话已结束"
            sess.ready_event.set()

        if sess.cleanup_dir is not None:
            _secure_delete_dir(sess.cleanup_dir)
            sess.cleanup_dir = None

        with self._lock:
            still_current = sess.epoch == self._closed_epoch

        if rc == 0 and still_current:
            try:
                self._persist_state()
            except Exception:
                pass

        if should_auto_send and auto_dev_id and auto_note_id and still_current:
            send_res = self.send_note(
                auto_dev_id,
                auto_note_id,
                peer_label=auto_dev_label,
                peer_platform=auto_dev_platform,
            )
            with sess.lock:
                if sess.state != "cancelled":
                    if send_res.get("ok"):
                        sess.state = "sent"
                        sess.phase = "sent"
                        sess.sent_summary = send_res.get("summary")
                        sess.result = send_res
                    else:
                        sess.state = "failed"
                        sess.error = str(send_res.get("error") or "配对成功，发送失败")
        with sess.lock:
            sess.finished_at = time.monotonic()

    def _handle_session_message(self, sess: _SyncSession, msg: dict[str, Any]) -> None:
        mtype = msg.get("type")
        if mtype == "event":
            ev_name = str(msg.get("event") or "")
            if ev_name == "offer_ready":
                pair_uri = str(msg.get("pair_uri") or "")
                display_code = str(msg.get("display_code") or "")
                qr_target = pair_uri or display_code
                qr_svg = ""
                if qr_target:
                    try:
                        qr_svg = generate_qr_svg(qr_target)
                    except Exception:
                        qr_svg = ""
                with sess.lock:
                    sess.uri = pair_uri
                    sess.code = display_code
                    sess.qr_svg = qr_svg
                    sess.expires_at = int(msg.get("expires_at") or 0)
                    sess.state = "waiting"
                    sess.ready_event.set()
            elif ev_name == "sas_ready":
                with sess.lock:
                    sess.sas = str(msg.get("sas") or "")
                    sess.state = "awaiting_sas"
                    sess.ready_event.set()
            elif ev_name == "awaiting_sas":
                with sess.lock:
                    if msg.get("sas"):
                        sess.sas = str(msg.get("sas") or "")
                    sess.role = str(msg.get("role") or "")
                    sess.state = "awaiting_sas"
                    sess.ready_event.set()
        elif mtype == "result":
            data = msg.get("data")
            imported: list[dict[str, Any]] = []
            if sess.kind == "recv" and isinstance(data, dict):
                try:
                    imported = self._import_pulled_parcel(data.get("manifest"), data.get("files") or [])
                except Exception as exc:
                    with sess.lock:
                        sess.state = "failed"
                        sess.error = redact_secrets(str(exc)) or "导入笔记失败"
                        sess.ready_event.set()
                    return
            with sess.lock:
                sess.result = data
                if sess.kind in ("pair_offer", "pair_accept"):
                    if isinstance(data, dict):
                        sess.device = {
                            "id": str(data.get("device_id") or ""),
                            "label": str(data.get("label") or ""),
                            "platform": str(data.get("platform") or ""),
                            "createdAt": _ts_to_iso(data.get("paired_at")),
                        }
                    if sess.kind == "pair_offer" and sess.pending_note_id:
                        sess.state = "sending"
                        sess.phase = "sending"
                    else:
                        sess.state = "paired"
                elif sess.kind == "oneshot":
                    sess.state = "sent"
                elif sess.kind == "recv":
                    sess.state = "received"
                    sess.imported = imported
                sess.ready_event.set()
        elif mtype == "error":
            err_obj = msg.get("error") if isinstance(msg.get("error"), dict) else None
            with sess.lock:
                if sess.state != "cancelled":
                    sess.state = "failed"
                    sess.error = _map_sync_error(err_obj, "操作失败")
                sess.ready_event.set()

    def _serialize_session(self, sess: _SyncSession) -> dict[str, Any]:
        with sess.lock:
            payload: dict[str, Any] = {
                "ok": sess.state != "failed",
                "sessionId": sess.session_id,
                "kind": sess.kind,
                "mode": sess.mode,
                "state": sess.state,
                "phase": sess.phase,
                "noteId": sess.pending_note_id,
                "uri": sess.uri,
                "code": sess.code,
                "qrSvg": sess.qr_svg,
                "expiresAt": sess.expires_at,
                "sas": sess.sas,
                "role": sess.role,
                "peerLabel": str((sess.device or {}).get("label") or ""),
                "device": sess.device,
                "imported": list(sess.imported),
                "count": len(sess.imported),
            }
            if sess.sent_summary is not None:
                payload["summary"] = sess.sent_summary
            if sess.result is not None and sess.kind == "oneshot":
                payload["result"] = sess.result
            if sess.error:
                payload["error"] = sess.error
            return payload

    def pair_offer(self, mode: str = "qr", label: str | None = None) -> dict[str, Any]:
        m = (mode or "qr").strip().lower()
        if m not in ("qr", "sas"):
            return {"ok": False, "error": "不支持的配对方式"}
        if self.bin_path is None:
            return {"ok": False, "error": "未检测到同步组件"}
        init_res = self._ensure_relay_initialized(label or "")
        if not init_res.get("ok"):
            return init_res
        args = ["pair", "offer", "--mode", m, "--include-relay"]
        if label and label.strip():
            args.extend(["--label", label.strip()])
        try:
            sess = self._spawn_session(kind="pair_offer", mode=m, sub_args=args, wait_ready_sec=10.0)
            return self._serialize_session(sess)
        except PermissionError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception:
            return {"ok": False, "error": "发起配对失败"}

    def pair_accept(self, uri_or_code: str, label: str | None = None) -> dict[str, Any]:
        raw = extract_pair_input(uri_or_code)
        if not raw:
            return {"ok": False, "error": "请输入配对码或链接"}
        if self.bin_path is None:
            return {"ok": False, "error": "未检测到同步组件"}
        init_res = self._ensure_relay_initialized(label or "")
        if not init_res.get("ok"):
            return init_res
        inferred_mode = "qr" if raw.lower().startswith("synctool://") else "sas"
        args = ["pair", "accept", "--stdin"]
        if label and label.strip():
            args.extend(["--label", label.strip()])
        try:
            # Always send pair URI/code via stdin (NEVER argv!)
            sess = self._spawn_session(
                kind="pair_accept",
                mode=inferred_mode,
                sub_args=args,
                initial_stdin=raw + "\n",
                wait_ready_sec=10.0,
            )
            return self._serialize_session(sess)
        except PermissionError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception:
            return {"ok": False, "error": "接受配对失败"}

    def pair_poll(self, session_id: str) -> dict[str, Any]:
        self._prune_stale_sessions()
        with self._lock:
            sess = self._sessions.get(session_id)
        if sess is None:
            return {"ok": False, "error": "配对会话不存在或已过期"}
        res = self._serialize_session(sess)
        if res.get("state") in ("paired", "sent", "received", "failed", "cancelled"):
            with self._lock:
                # Keep briefly or remove once terminal is read
                self._sessions.pop(session_id, None)
        return res

    def oneshot_poll(self, session_id: str) -> dict[str, Any]:
        return self.pair_poll(session_id)

    def pair_confirm_sas(self, session_id: str, sas: str) -> dict[str, Any]:
        with self._lock:
            sess = self._sessions.get(session_id)
        if sess is None:
            return {"ok": False, "error": "会话不存在或已结束"}
        ans = (sas or "").strip()
        if not ans:
            return {"ok": False, "error": "请输入 6 位核验码"}
        if sess.proc.poll() is not None or sess.proc.stdin is None or sess.proc.stdin.closed:
            return {"ok": False, "error": "会话已结束"}
        try:
            sess.proc.stdin.write(ans + "\n")
            sess.proc.stdin.flush()
            with sess.lock:
                sess.state = "waiting"
            return {"ok": True, "sessionId": session_id, "state": "waiting"}
        except OSError:
            return {"ok": False, "error": "提交核验码失败"}

    def pair_cancel(self, session_id: str) -> dict[str, Any]:
        with self._lock:
            sess = self._sessions.pop(session_id, None)
        if sess is None:
            return {"ok": True, "sessionId": session_id, "state": "cancelled"}
        with sess.lock:
            sess.state = "cancelled"
        self._terminate_session(sess)
        return {"ok": True, "sessionId": session_id, "state": "cancelled"}

    # ---- Device Management ----

    def list_devices(self) -> dict[str, Any]:
        if self.bin_path is None:
            return {"ok": False, "error": "未检测到同步组件"}
        init_res = self._ensure_relay_initialized()
        if not init_res.get("ok"):
            return init_res
        try:
            rc, _, data, err_obj = self._run_cli(["device", "list"], timeout=15.0)
            if rc != 0 or err_obj is not None:
                return {"ok": False, "error": _map_sync_error(err_obj, "获取设备列表失败")}
            devices: list[dict[str, Any]] = []
            for item in data or []:
                if not isinstance(item, dict):
                    continue
                devices.append(
                    {
                        "id": str(item.get("device_id") or ""),
                        "label": str(item.get("label") or "未命名设备"),
                        "platform": str(item.get("platform") or ""),
                        "createdAt": _ts_to_iso(item.get("paired_at")),
                    }
                )
            return {"ok": True, "devices": devices}
        except PermissionError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception:
            return {"ok": False, "error": "获取设备列表失败"}

    def revoke_device(self, device_id: str) -> dict[str, Any]:
        dev_id = (device_id or "").strip()
        if not dev_id:
            return {"ok": False, "error": "缺少设备标识"}
        if self.bin_path is None:
            return {"ok": False, "error": "未检测到同步组件"}
        try:
            rc, _, _, err_obj = self._run_cli(["device", "revoke", dev_id], timeout=20.0)
            if rc != 0 or err_obj is not None:
                return {"ok": False, "error": _map_sync_error(err_obj, "移除设备失败")}
            self._persist_state()
            return {"ok": True, "deviceId": dev_id}
        except PermissionError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception:
            return {"ok": False, "error": "移除设备失败"}

    # ---- Note Packing & Unpacking ----

    def _collect_note_asset_ids(self, note: dict[str, Any]) -> list[str]:
        found: list[str] = []
        seen: set[str] = set()

        def _add(aid: Any) -> None:
            s = str(aid or "").strip().lower()
            if _ASSET_ID_RE.match(s) and s not in seen:
                seen.add(s)
                found.append(s)

        def _walk(obj: Any) -> None:
            if isinstance(obj, dict):
                for k, v in obj.items():
                    if k in ("assetId", "asset_id", "snapshotAssetId"):
                        _add(v)
                    else:
                        _walk(v)
            elif isinstance(obj, list):
                for item in obj:
                    _walk(item)
            elif isinstance(obj, str) and "data-asset-id" in obj:
                for m in _HTML_ASSET_RE.findall(obj):
                    _add(m)

        _walk(note.get("content"))
        return found

    def _stage_note_for_send(self, note_id: str) -> tuple[Path, Path, list[tuple[Path, str]], dict[str, Any]]:
        """Decrypt note + referenced assets into a private temp dir for `synctool send` (runnote.note.v2)."""
        from .vault import compute_note_content_hash, html_to_markdown

        note = self._vault.get_note(note_id)
        export_note = json.loads(json.dumps(note, ensure_ascii=False))
        export_note["schemaVersion"] = 2

        # Populate canonical markdown alongside HTML for Android Jetpack Compose interoperability
        if export_note.get("type") == "text":
            content = export_note.get("content") if isinstance(export_note.get("content"), dict) else {}
            if content.get("html") and not content.get("markdown"):
                content["markdown"] = html_to_markdown(str(content.get("html") or ""))
            export_note["content"] = content

        stage_dir = Path(tempfile.mkdtemp(prefix=f"RunNote_send_{os.getpid()}_"))
        try:
            os.chmod(stage_dir, 0o700)
        except OSError:
            pass

        note_file = stage_dir / "note.json"
        note_file.write_text(json.dumps(export_note, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

        file_specs: list[tuple[Path, str]] = [(note_file, "note")]
        asset_metas: list[dict[str, str]] = []

        for idx, aid in enumerate(self._collect_note_asset_ids(export_note)):
            try:
                data_url, mime = self._vault.get_asset(aid)
            except Exception:
                continue
            b64_part = data_url.split(",", 1)[1] if "," in data_url else data_url
            raw_bytes = base64.b64decode(b64_part)
            ext = _MIME_TO_EXT.get((mime or "").lower(), ".bin")
            fname = f"asset_{idx}_{aid[:12]}{ext}"
            apath = stage_dir / fname
            apath.write_bytes(raw_bytes)
            file_specs.append((apath, "asset"))
            asset_metas.append(
                {
                    "assetId": aid,
                    "sha256": aid,
                    "mime": mime or "application/octet-stream",
                    "fileName": fname,
                }
            )

        ocr_text = ""
        if hasattr(self._vault, "get_note_ocr_text"):
            try:
                ocr_text = str(self._vault.get_note_ocr_text(note_id) or "")
            except Exception:
                ocr_text = ""
        elif hasattr(self._vault, "_index") and isinstance(self._vault._index, dict):
            ocr_text = str((self._vault._index.get(note_id) or {}).get("ocrText") or "")

        sync_meta = note.get("syncMeta") if isinstance(note.get("syncMeta"), dict) else {}
        local_hash = compute_note_content_hash(note)
        content_hash = compute_note_content_hash(export_note)
        rev = max(1, int(sync_meta.get("rev") or 1))
        base_hash = str(sync_meta.get("baseHash") or "")
        ocr_asset_ids = list(sync_meta.get("ocrAssetIds") or [])

        origin_device_id = ""
        if self._ephemeral_dir and self._ephemeral_dir.exists():
            ks = self._read_keystore_dict(self._ephemeral_dir)
            meta = self._read_sync_meta(self._ephemeral_dir)
            origin_device_id = str(meta.get("deviceId") or ks.get("device_id") or "")

        inline_meta = {
            "schemaVersion": 2,
            "format": 2,
            "noteId": str(note.get("id") or ""),
            "title": str(note.get("title") or "未命名笔记")[:120],
            "noteType": str(note.get("type") or "text"),
            "rev": rev,
            "contentHash": content_hash,
            "localContentHash": local_hash,
            "baseHash": base_hash,
            "sortOrder": float(note.get("sortOrder", 0.0)),
            "originDeviceId": origin_device_id,
            "originPlatform": "windows",
            "updatedAt": str(note.get("updatedAt") or ""),
            "assetCount": len(asset_metas),
            "assets": asset_metas,
            "ocrText": ocr_text[:4000],
            "ocrAssetIds": ocr_asset_ids,
        }
        meta_file = stage_dir / "meta.json"
        meta_file.write_text(json.dumps(inline_meta, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        return stage_dir, meta_file, file_specs, inline_meta

    def _import_pulled_parcel(self, manifest: Any, files: list[str]) -> list[dict[str, Any]]:
        if not isinstance(manifest, dict):
            return []
        inline = manifest.get("inline_payload") if isinstance(manifest.get("inline_payload"), dict) else {}
        blobs_meta = manifest.get("blobs") if isinstance(manifest.get("blobs"), list) else []
        sender = manifest.get("sender") if isinstance(manifest.get("sender"), dict) else {}

        mime_by_name: dict[str, str] = {}
        for am in inline.get("assets") or []:
            if isinstance(am, dict) and am.get("fileName"):
                mime_by_name[str(am["fileName"])] = str(am.get("mime") or "application/octet-stream")
        for bm in blobs_meta:
            if isinstance(bm, dict) and bm.get("name") and bm.get("mime"):
                mime_by_name.setdefault(str(bm["name"]), str(bm["mime"]))

        note_payload: dict[str, Any] | None = None
        asset_files: list[Path] = []

        for fstr in files or []:
            fpath = Path(fstr)
            if not fpath.is_file():
                continue
            fname = fpath.name
            if note_payload is None and (fname == "note.json" or (fname.startswith("note_") and fname.endswith(".json"))):
                try:
                    parsed = json.loads(fpath.read_text(encoding="utf-8"))
                    if isinstance(parsed, dict) and ("content" in parsed or "title" in parsed):
                        note_payload = parsed
                        continue
                except Exception:
                    pass
            asset_files.append(fpath)

        for af in asset_files:
            raw = af.read_bytes()
            mime = mime_by_name.get(af.name) or _EXT_TO_MIME.get(af.suffix.lower(), "application/octet-stream")
            data_url = f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"
            self._vault.save_asset(data_url, mime=mime)

        if note_payload is None:
            if isinstance(inline.get("note"), dict):
                note_payload = inline["note"]
            elif isinstance(inline.get("text"), str):
                text_body = inline["text"]
                first_line = next((ln.strip() for ln in text_body.splitlines() if ln.strip()), "")
                title = str(inline.get("title") or first_line[:36] or "同步笔记")
                escaped_body = html_lib.escape(text_body).replace("\r\n", "\n").replace("\n", "<br>")
                note_payload = {
                    "type": "text",
                    "title": title,
                    "content": {"html": f"<p>{escaped_body}</p>", "markdown": text_body, "embeds": []},
                }
            else:
                return []

        sender_id = str(sender.get("device_id") or inline.get("originDeviceId") or "").strip()
        sender_label = str(sender.get("label") or "已配对设备").strip()
        sender_platform = str(sender.get("platform") or inline.get("originPlatform") or "").strip()

        if hasattr(self._vault, "apply_incoming_sync_note"):
            merge_res = self._vault.apply_incoming_sync_note(
                note_payload,
                sender_id=sender_id,
                sender_label=sender_label,
                sender_platform=sender_platform,
                incoming_meta=inline,
                snapshot_cb=getattr(self._vault, "create_note_snapshot", None),
            )
            summary = merge_res["summary"]
            item: dict[str, Any] = {
                "id": summary["id"],
                "title": summary["title"],
                "type": summary["type"],
                "action": merge_res.get("action", "updated"),
                "summary": summary,
            }
            if merge_res.get("conflictCopy"):
                item["conflictCopy"] = merge_res["conflictCopy"]
            return [item]

        # Legacy fallback for custom mock vaults without apply_incoming_sync_note
        note_id = str(note_payload.get("id") or "").strip()
        if note_id:
            try:
                self._vault.get_note(note_id)
                if hasattr(self._vault, "create_note_snapshot"):
                    self._vault.create_note_snapshot(note_id, label="同步前")
            except Exception:
                pass
            _, summary = self._vault.save_note(note_payload)
        else:
            _, summary = self._vault.create_note(note_payload)
        imported_ocr = str(inline.get("ocrText") or note_payload.get("ocrText") or "").strip()
        if imported_ocr and hasattr(self._vault, "update_note_ocr_text"):
            try:
                self._vault.update_note_ocr_text(summary["id"], imported_ocr, append=False)
            except Exception:
                pass
        return [{"id": summary["id"], "title": summary["title"], "type": summary["type"], "action": "updated"}]

    # ---- Send, Share & Receive ----

    def _lookup_device_meta(self, device_id: str) -> tuple[str, str]:
        if not self._ephemeral_dir or not self._ephemeral_dir.exists():
            return "", ""
        ks = self._read_keystore_dict(self._ephemeral_dir)
        devices = ks.get("devices") if isinstance(ks.get("devices"), dict) else {}
        info = devices.get(device_id)
        if isinstance(info, dict):
            return str(info.get("label") or ""), str(info.get("platform") or "")
        return "", ""

    def send_note(
        self,
        device_id: str,
        note_id: str,
        *,
        peer_label: str = "",
        peer_platform: str = "",
    ) -> dict[str, Any]:
        dev_id = (device_id or "").strip()
        if not dev_id:
            return {"ok": False, "error": "请选择目标设备"}
        if not note_id:
            return {"ok": False, "error": "请选择要发送的笔记"}
        if self.bin_path is None:
            return {"ok": False, "error": "未检测到同步组件"}

        stage_dir: Path | None = None
        try:
            init_res = self._ensure_relay_initialized()
            if not init_res.get("ok"):
                return init_res
            stage_dir, meta_file, file_specs, inline_meta = self._stage_note_for_send(note_id)
            args = [
                "send",
                "--to",
                dev_id,
                "--schema",
                SYNCTOOL_SCHEMA,
                "--inline-json",
                str(meta_file),
            ]
            for fpath, role in file_specs:
                args.extend(["--file", f"{fpath}:{role}"])

            rc, _, data, err_obj = self._run_cli(args, timeout=120.0)
            if rc != 0 or err_obj is not None or not isinstance(data, dict):
                return {"ok": False, "error": _map_sync_error(err_obj, "发送笔记失败")}
            self._persist_state()

            ks_label, ks_platform = self._lookup_device_meta(dev_id)
            eff_label = peer_label or ks_label or "已配对设备"
            eff_platform = peer_platform or ks_platform
            summary = None
            if hasattr(self._vault, "record_note_synced"):
                try:
                    summary = self._vault.record_note_synced(
                        note_id,
                        dev_id,
                        eff_label,
                        eff_platform,
                        synced_hash=inline_meta.get("localContentHash") or inline_meta.get("contentHash"),
                        peer_last_hash=inline_meta.get("contentHash"),
                        synced_rev=inline_meta.get("rev"),
                        local_device_id=inline_meta.get("originDeviceId") or "",
                    )
                except Exception:
                    summary = None

            out: dict[str, Any] = {
                "ok": True,
                "msgId": str(data.get("msg_id") or ""),
                "itemId": str(data.get("item_id") or ""),
                "mode": str(data.get("mode") or ""),
                "totalBytes": int(data.get("total_bytes") or 0),
                "peerLabel": eff_label,
            }
            if summary is not None:
                out["summary"] = summary
            return out
        except FileNotFoundError:
            return {"ok": False, "error": "找不到该笔记"}
        except PermissionError as exc:
            return {"ok": False, "error": str(exc)}
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "发送超时，请重试"}
        except Exception:
            return {"ok": False, "error": "发送笔记失败"}
        finally:
            _secure_delete_dir(stage_dir)

    def share_note(self, note_id: str, device_id: str = "", mode: str = "qr") -> dict[str, Any]:
        """Unified 'Match-First -> Auto-Send' entry for the right-side share drop dock."""
        if not note_id:
            return {"ok": False, "error": "请选择要分享的笔记"}
        if self.bin_path is None:
            return {"ok": False, "error": "未检测到同步组件"}
        init_res = self._ensure_relay_initialized()
        if not init_res.get("ok"):
            return init_res

        # Ensure note exists before matching/sending
        try:
            self._vault.get_note(note_id)
        except FileNotFoundError:
            return {"ok": False, "error": "找不到该笔记"}

        dev_id = (device_id or "").strip()
        if dev_id:
            # Paired device: fast match/reachability verification -> immediate v2 send
            ping_res = self.ping()
            if not ping_res.get("ok"):
                return {"ok": False, "error": ping_res.get("error") or "无法连接中继服务"}

            ks_label, ks_platform = self._lookup_device_meta(dev_id)
            send_res = self.send_note(dev_id, note_id, peer_label=ks_label, peer_platform=ks_platform)
            if not send_res.get("ok"):
                return send_res
            return {
                "ok": True,
                "state": "completed",
                "phase": "sent",
                "noteId": note_id,
                "deviceId": dev_id,
                "peerLabel": send_res.get("peerLabel") or ks_label or "已配对设备",
                "latencyMs": int(ping_res.get("latencyMs") or 0),
                "summary": send_res.get("summary"),
            }

        # Unpaired / New device: start pair offer (--include-relay) bound to pending_note_id
        m = (mode or "qr").strip().lower()
        if m not in ("qr", "sas"):
            m = "qr"
        args = ["pair", "offer", "--mode", m, "--include-relay"]
        try:
            sess = self._spawn_session(
                kind="pair_offer",
                mode=m,
                sub_args=args,
                pending_note_id=note_id,
                phase="matching",
                wait_ready_sec=10.0,
            )
            return self._serialize_session(sess)
        except PermissionError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception:
            return {"ok": False, "error": "发起匹配失败"}

    def push_note(self, note_id: str, device_id: str = "") -> dict[str, Any]:
        """Push updated revision of a synced note to its paired peer(s)."""
        if not note_id:
            return {"ok": False, "error": "请选择笔记"}
        if self.bin_path is None:
            return {"ok": False, "error": "未检测到同步组件"}
        try:
            note = self._vault.get_note(note_id)
        except FileNotFoundError:
            return {"ok": False, "error": "找不到该笔记"}

        dev_id = (device_id or "").strip()
        sync_meta = note.get("syncMeta") if isinstance(note.get("syncMeta"), dict) else {}
        peers = sync_meta.get("peers") if isinstance(sync_meta.get("peers"), dict) else {}

        targets: list[tuple[str, str, str]] = []
        if dev_id:
            pinfo = peers.get(dev_id) or {}
            targets.append((dev_id, str(pinfo.get("label") or ""), str(pinfo.get("platform") or "")))
        else:
            for pid, pinfo in peers.items():
                if pid and not pid.startswith("peer:") and isinstance(pinfo, dict):
                    targets.append((pid, str(pinfo.get("label") or ""), str(pinfo.get("platform") or "")))

        if not targets:
            return {"ok": False, "error": "该笔记尚未关联设备"}

        pushed = 0
        last_err = ""
        latest_summary = None
        for pid, plabel, pplat in targets:
            res = self.send_note(pid, note_id, peer_label=plabel, peer_platform=pplat)
            if res.get("ok"):
                pushed += 1
                if res.get("summary"):
                    latest_summary = res["summary"]
            else:
                last_err = str(res.get("error") or "发送失败")

        if pushed == 0:
            return {"ok": False, "error": last_err or "同步失败"}
        return {"ok": True, "pushedCount": pushed, "summary": latest_summary}

    def check_inbox(self) -> dict[str, Any]:
        """Quiet inbox check for topbar badge polling (never noisy when unconfigured or unpaired)."""
        if self.bin_path is None or not getattr(self._vault, "is_unlocked", False):
            return {"ok": True, "count": 0, "items": []}
        try:
            cfg_dir = self._ensure_hydrated()
            ks = self._read_keystore_dict(cfg_dir)
            info = self._extract_status_from_keystore(ks)
            if not info["configured"] or info["deviceCount"] == 0:
                return {"ok": True, "count": 0, "items": []}
        except Exception:
            return {"ok": True, "count": 0, "items": []}

        res = self.list_inbox()
        if not res.get("ok"):
            return {"ok": True, "count": 0, "items": []}
        items = res.get("items") or []
        return {"ok": True, "count": len(items), "items": items}

    def send_oneshot(self, note_id: str, mode: str = "qr") -> dict[str, Any]:
        m = (mode or "qr").strip().lower()
        if m not in ("qr", "sas"):
            return {"ok": False, "error": "不支持的发送方式"}
        if not note_id:
            return {"ok": False, "error": "请选择要发送的笔记"}
        if self.bin_path is None:
            return {"ok": False, "error": "未检测到同步组件"}

        stage_dir: Path | None = None
        try:
            init_res = self._ensure_relay_initialized()
            if not init_res.get("ok"):
                return init_res
            stage_dir, meta_file, file_specs, _ = self._stage_note_for_send(note_id)
            args = [
                "send",
                "--oneshot",
                "--mode",
                m,
                "--include-relay",
                "--schema",
                SYNCTOOL_SCHEMA,
                "--inline-json",
                str(meta_file),
            ]
            for fpath, role in file_specs:
                args.extend(["--file", f"{fpath}:{role}"])

            sess = self._spawn_session(
                kind="oneshot",
                mode=m,
                sub_args=args,
                cleanup_dir=stage_dir,
                wait_ready_sec=10.0,
            )
            stage_dir = None  # Ownership transferred to session cleanup
            return self._serialize_session(sess)
        except FileNotFoundError:
            return {"ok": False, "error": "找不到该笔记"}
        except PermissionError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception:
            return {"ok": False, "error": "创建单次发送失败"}
        finally:
            if stage_dir is not None:
                _secure_delete_dir(stage_dir)

    def recv_oneshot(self, uri_or_code: str) -> dict[str, Any]:
        raw = extract_pair_input(uri_or_code)
        if not raw:
            return {"ok": False, "error": "请输入接收码或链接"}
        if self.bin_path is None:
            return {"ok": False, "error": "未检测到同步组件"}
        init_res = self._ensure_relay_initialized()
        if not init_res.get("ok"):
            return init_res
        out_dir = Path(tempfile.mkdtemp(prefix=f"RunNote_recv_{os.getpid()}_"))
        try:
            os.chmod(out_dir, 0o700)
        except OSError:
            pass
        inferred_mode = "qr" if raw.lower().startswith("synctool://") else "sas"
        try:
            sess = self._spawn_session(
                kind="recv",
                mode=inferred_mode,
                sub_args=["recv", "--stdin", "--out", str(out_dir)],
                initial_stdin=raw + "\n",
                cleanup_dir=out_dir,
                wait_ready_sec=10.0,
            )
            out_dir = None  # Ownership transferred to session cleanup
            return self._serialize_session(sess)
        except PermissionError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception:
            return {"ok": False, "error": "接收失败"}
        finally:
            if out_dir is not None:
                _secure_delete_dir(out_dir)

    def list_inbox(self) -> dict[str, Any]:
        if self.bin_path is None:
            return {"ok": False, "error": "未检测到同步组件"}
        init_res = self._ensure_relay_initialized()
        if not init_res.get("ok"):
            return init_res
        try:
            rc, _, data, err_obj = self._run_cli(["inbox", "list", "--app", SYNCTOOL_APP_ID], timeout=25.0)
            if rc != 0 or err_obj is not None:
                return {"ok": False, "error": _map_sync_error(err_obj, "获取收件箱失败")}
            self._persist_state()
            items: list[dict[str, Any]] = []
            for entry in data or []:
                if not isinstance(entry, dict):
                    continue
                manifest = entry.get("manifest") if isinstance(entry.get("manifest"), dict) else {}
                inline = manifest.get("inline_payload") if isinstance(manifest.get("inline_payload"), dict) else {}
                sender = manifest.get("sender") if isinstance(manifest.get("sender"), dict) else {}
                items.append(
                    {
                        "itemId": str(entry.get("item_id") or ""),
                        "title": str(inline.get("title") or "未命名笔记"),
                        "noteType": str(inline.get("noteType") or "text"),
                        "senderLabel": str(sender.get("label") or "已配对设备"),
                        "createdAt": _ts_to_iso(entry.get("created_at") or manifest.get("created_at")),
                        "size": int(entry.get("total_bytes") or 0),
                    }
                )
            return {"ok": True, "items": items}
        except PermissionError as exc:
            return {"ok": False, "error": str(exc)}
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "刷新收件箱超时"}
        except Exception:
            return {"ok": False, "error": "获取收件箱失败"}

    def pull_inbox(self, item_id: str | None = None) -> dict[str, Any]:
        if self.bin_path is None:
            return {"ok": False, "error": "未检测到同步组件"}
        init_res = self._ensure_relay_initialized()
        if not init_res.get("ok"):
            return init_res
        out_dir = Path(tempfile.mkdtemp(prefix=f"RunNote_pull_{os.getpid()}_"))
        try:
            os.chmod(out_dir, 0o700)
        except OSError:
            pass
        try:
            self._ensure_hydrated()
            args = ["inbox", "pull", "--app", SYNCTOOL_APP_ID, "--out", str(out_dir)]
            if item_id and str(item_id).strip():
                args.extend(["--item", str(item_id).strip()])
            else:
                args.append("--all")

            rc, _, data, err_obj = self._run_cli(args, timeout=120.0)
            if rc != 0 or err_obj is not None:
                return {"ok": False, "error": _map_sync_error(err_obj, "接收笔记失败")}

            imported: list[dict[str, Any]] = []
            for item in data or []:
                if not isinstance(item, dict):
                    continue
                imported.extend(self._import_pulled_parcel(item.get("manifest"), item.get("files") or []))

            self._persist_state()
            return {"ok": True, "imported": imported, "count": len(imported)}
        except PermissionError as exc:
            return {"ok": False, "error": str(exc)}
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "接收笔记超时"}
        except Exception:
            return {"ok": False, "error": "接收笔记失败"}
        finally:
            _secure_delete_dir(out_dir)
