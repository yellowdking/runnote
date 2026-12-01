"""Pure-Python ISO/IEC 18004 QR SVG codec and stateless sync URI/NDJSON helpers."""

from __future__ import annotations

import json
import os
import re
import shutil
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_ASSET_ID_RE = re.compile(r"^[a-f0-9]{64}$")
_HTML_ASSET_RE = re.compile(r'data-asset-id=["\']([a-f0-9]{64})["\']', re.IGNORECASE)
_SECRET_URI_RE = re.compile(r"synctool://[^\s\"'<>]+", re.IGNORECASE)
_RELAY_URI_EXTRACT_RE = re.compile(r"synctool://relay[^\s\"'`<>|;]+", re.IGNORECASE)
_PAIR_URI_EXTRACT_RE = re.compile(r"synctool://(?:pair|oneshot)[^\s\"'`<>|;]+", re.IGNORECASE)
_SECRET_FRAG_RE = re.compile(r"([#?&](?:k|s)=)[^&\s\"'<>#]+", re.IGNORECASE)
_URI_TRIM_CHARS = " \t\r\n'\"`<>.,;)]}"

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
    "ERR_REPLAY_DETECTED": "重复消息已忽略",
    "ERR_DOWNLOAD_LIMIT_EXCEEDED": "接收次数已达上限",
    "ERR_INVALID_STATE": "当前状态不可执行此操作",
    "ERR_CONFLICT": "状态冲突，请重试",
    "ERR_CHUNK_TOO_LARGE": "单次数据过大",
    "ERR_STREAM_TRUNCATED": "数据接收不完整，请重试",
    "ERR_UNSUPPORTED_VERSION": "组件版本不兼容，请升级",
    "ERR_INTERRUPTED_RESUMABLE": "传输中断，可重试继续",
    "ERR_MANIFEST_INVALID": "同步数据格式异常",
    "ERR_STORAGE_IO": "本地读写失败",
}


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
    """Extract a clean `synctool://pair...` / `synctool://oneshot...` URI or pairing code."""
    text = (raw or "").strip()
    if not text:
        return ""
    m = _PAIR_URI_EXTRACT_RE.search(text)
    if m:
        return m.group(0).strip(_URI_TRIM_CHARS)
    return text.strip(" \t\r\n'\"`<>")


def detect_pair_input_purpose(raw: str) -> tuple[str, str]:
    """Inspect a pasted sync URI/code and return `(normalized_input, purpose)` where purpose is `'pair'`, `'oneshot'`, or `''`."""
    clean = extract_pair_input(raw)
    if not clean:
        return "", ""
    lower = clean.lower()
    if not lower.startswith("synctool://"):
        return clean, ""
    try:
        parsed = urllib.parse.urlparse(clean)
        host = (parsed.netloc or "").lower()
        qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        p_val = ((qs.get("p") or [""])[0] or "").strip().lower()
        if host == "oneshot":
            query = parsed.query
            if not p_val:
                query = f"{query}&p=oneshot" if query else "p=oneshot"
            normalized = urllib.parse.urlunparse(("synctool", "pair", parsed.path, "", query, parsed.fragment))
            return normalized, "oneshot"
        if host == "pair":
            if p_val in ("oneshot", "direct"):
                return clean, "oneshot"
            if p_val == "pair":
                return clean, "pair"
    except Exception:
        pass
    return clean, ""


def redact_secrets(text: str) -> str:
    """Scrub any synctool:// URI fragments or k=/s= secrets before surfacing text."""
    if not text:
        return ""
    s = _SECRET_URI_RE.sub(
        lambda m: (m.group(0).split("#", 1)[0] + "#[REDACTED]") if "#" in m.group(0) else m.group(0),
        text,
    )
    return _SECRET_FRAG_RE.sub(r"\1[REDACTED]", s)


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

    # Alignment patterns (skip only centers overlapping the 3 finder + separator corners, NEVER timing lines!)
    coords = _QR_ALIGN_COORDS[version]
    for r0 in coords:
        for c0 in coords:
            if (r0 <= 8 and c0 <= 8) or (r0 <= 8 and c0 >= n - 9) or (r0 >= n - 9 and c0 <= 8):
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
    quiet_zone: int = 4,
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
        y = r + quiet_zone + 0.02
        for c in range(n):
            if row[c] and not _in_finder(r, c):
                x = c + quiet_zone + 0.02
                parts.append(f'<rect x="{x:.2f}" y="{y:.2f}" width="0.96" height="0.96" rx="0.18" fill="{dark_color}"/>')

    parts.append("</svg>")
    return "".join(parts)


encode_qr_svg = generate_qr_svg
