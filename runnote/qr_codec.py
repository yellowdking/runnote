"""Pure-Python ISO/IEC 18004 QR SVG codec and stateless sync URI/NDJSON helpers."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import shutil
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_CN_RELAY_DOMAIN = b"runnote:builtin-relay-cn:v1"
_CN_RELAY_SEALED_HEX = (
    "a0b3d70855f8a936e8f3f5045d81f100c56d3110c9bb284749f5e7d70e6d67a8"
    "17689f017a429b8d3ffe94b04beb9d8aade48ab1208b831186d0c32ead4a5f36"
    "befa298100922ba79ede42f3caa6521eb74486b12d0cc91a659efabedd2bd317"
    "44e1ce81275be6d38de4a68cde30fee5701f71e6001004e34777dc83f02f3277"
    "664f48f6ea7a87d003fb55c60e6f54da86314e1040153e6a91e26d9a95ae7b8c"
    "c1224b3ce412aa472f3afe89"
)
_CN_RELAY_PASS_SHA256 = "3653351a69ff17d6cc59561cc83999e5e727b8d65a900def8baf079d3a64328a"


def unseal_cn_builtin_relay_uri(app_id: str = "com.yellowdking.runnote") -> str:
    """Unseal the secondary mainland official relay URI strictly in memory."""
    try:
        raw = bytes.fromhex(_CN_RELAY_SEALED_HEX)
        key = app_id.encode("utf-8")
        stream = bytearray()
        ctr = 0
        while len(stream) < len(raw):
            stream.extend(hmac.new(key, _CN_RELAY_DOMAIN + ctr.to_bytes(4, "big"), hashlib.sha256).digest())
            ctr += 1
        uri = bytes(a ^ b for a, b in zip(raw, stream[: len(raw)])).decode("utf-8").strip()
        return uri if uri.lower().startswith("synctool://relay") else ""
    except Exception:
        return ""


def verify_cn_relay_passcode(passcode: str) -> bool:
    cand = (passcode or "").strip()
    if not cand:
        return False
    digest = hashlib.sha256(f"runnote:cn-relay:{cand}".encode("utf-8")).hexdigest()
    return hmac.compare_digest(digest, _CN_RELAY_PASS_SHA256)

_ASSET_ID_RE = re.compile(r"^[a-f0-9]{64}$")
_HTML_ASSET_RE = re.compile(r'data-asset-id=["\']([a-fA-F0-9]{64})["\']', re.IGNORECASE)
_URI_ASSET_RE = re.compile(r"asset://([a-fA-F0-9]{64})", re.IGNORECASE)
_SECRET_URI_RE = re.compile(r"synctool://[^\s\"'<>]+", re.IGNORECASE)
_RELAY_URI_EXTRACT_RE = re.compile(r"synctool://relay[^\s\"'`<>|;]+", re.IGNORECASE)
_PAIR_URI_EXTRACT_RE = re.compile(r"synctool://(?:pair|oneshot)[^\s\"'`<>|;]+", re.IGNORECASE)
_SECRET_FRAG_RE = re.compile(r"([#?&](?:k|s)=)[^&\s\"'<>#]+", re.IGNORECASE)
_URI_TRIM_CHARS = " \t\r\n'\"`<>.,;)]}"


class _MimeToExtMap(dict):
    @staticmethod
    def _norm(key: Any) -> str:
        return str(key or "").split(";")[0].strip().lower()

    def get(self, key: Any, default: Any = None) -> Any:
        return super().get(self._norm(key), default)

    def __getitem__(self, key: Any) -> Any:
        return super().__getitem__(self._norm(key))

    def __contains__(self, key: Any) -> bool:
        return super().__contains__(self._norm(key))


_MIME_TO_EXT: dict[str, str] = _MimeToExtMap({
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/svg+xml": ".svg",
    "application/pdf": ".pdf",
    "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/m4a": ".m4a",
    "audio/aac": ".aac",
    "audio/webm": ".webm",
    "audio/ogg": ".ogg",
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/msword": ".doc",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "application/vnd.ms-excel": ".xls",
    "text/csv": ".csv",
    "application/csv": ".csv",
    "text/tab-separated-values": ".tsv",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
    "application/vnd.ms-powerpoint": ".ppt",
    "text/plain": ".txt",
    "text/markdown": ".md",
    "application/rtf": ".rtf",
    "text/rtf": ".rtf",
})

_EXT_TO_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
    ".pdf": "application/pdf",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".webm": "audio/webm",
    ".ogg": "audio/ogg",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".doc": "application/msword",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".xls": "application/vnd.ms-excel",
    ".csv": "text/csv",
    ".tsv": "text/tab-separated-values",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".ppt": "application/vnd.ms-powerpoint",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".rtf": "application/rtf",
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


def _cn_relay_redact_tokens() -> tuple[str, ...]:
    ep = _extract_uri_endpoint(unseal_cn_builtin_relay_uri())
    if not ep:
        return ()
    split = urllib.parse.urlsplit(ep if "://" in ep else f"https://{ep}")
    h = (split.hostname or "").strip()
    if not h:
        return ()
    p = split.port
    tokens: list[str] = []
    if p:
        tokens.extend([
            f"https://{h}:{p}",
            f"http://{h}:{p}",
            f"https%3A%2F%2F{h}%3A{p}",
            f"https%3a%2f%2f{h}%3a{p}",
            f"{h}:{p}",
            f"{h}%3A{p}",
            f"{h}%3a{p}",
        ])
    tokens.extend([f"https://{h}", f"http://{h}", h])
    return tuple(tokens)


def redact_secrets(text: str) -> str:
    """Scrub any synctool:// URI fragments, k=/s= secrets, or sealed CN relay hosts."""
    if not text:
        return ""
    s = _SECRET_URI_RE.sub(
        lambda m: (m.group(0).split("#", 1)[0] + "#[REDACTED]") if "#" in m.group(0) else m.group(0),
        text,
    )
    s = _SECRET_FRAG_RE.sub(r"\1[REDACTED]", s)
    for tok in _cn_relay_redact_tokens():
        if tok in s:
            s = s.replace(tok, "[REDACTED]")
    return s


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


# ---------------------------------------------------------------------------
# v2.1.0 Sync Metadata, Profile Parcel & Inactive-Device Helpers
# ---------------------------------------------------------------------------

SYNCTOOL_PROFILE_SCHEMA = "runnote.profile.v1"
INACTIVE_DEVICE_TTL_SEC = 7 * 86400
INACTIVE_PRUNE_THROTTLE_SEC = 3600.0
MIN_VALID_CLOCK_SEC = 1_700_000_000


def clamp_device_label(label: str, fallback: str) -> str:
    clean = (label or "").strip()
    if not clean:
        return fallback
    return clean[:64]


def collect_note_asset_ids(note: dict[str, Any]) -> list[str]:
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
        elif isinstance(obj, str):
            low_s = obj.lower()
            if "data-asset-id" in low_s:
                for m in _HTML_ASSET_RE.findall(obj):
                    _add(m.lower())
            if "asset://" in low_s:
                for m in _URI_ASSET_RE.findall(obj):
                    _add(m.lower())

    content = note.get("content")
    _walk(content)
    if isinstance(content, dict):
        from .domains.registry import attachment_block_registry

        for extra_aid in attachment_block_registry.extract_asset_ids(content):
            _add(extra_aid)
    return found


def extract_manifest_peer_info(manifest: Any, fallback_ts: Any = 0) -> dict[str, Any]:
    """Extract verified sender identity, candidate label, timestamp, and profile flag from a Manifest."""
    if not isinstance(manifest, dict):
        return {"senderId": "", "label": "", "msgTs": 0, "isProfile": False, "schema": ""}
    schema = str(manifest.get("schema") or "").strip()
    sender = manifest.get("sender") if isinstance(manifest.get("sender"), dict) else {}
    inline = manifest.get("inline_payload") if isinstance(manifest.get("inline_payload"), dict) else {}
    sender_id = str(sender.get("device_id") or "").strip()
    is_profile = schema == SYNCTOOL_PROFILE_SCHEMA
    try:
        base_ts = int(manifest.get("created_at") or fallback_ts or 0)
    except (TypeError, ValueError):
        base_ts = 0

    cand_label = str(sender.get("label") or "").strip()[:64]
    msg_ts = base_ts
    if is_profile and inline.get("op") == "device_rename":
        claimed_id = str(inline.get("deviceId") or "").strip()
        if not claimed_id or claimed_id == sender_id:
            inline_lbl = str(inline.get("label") or "").strip()[:64]
            if inline_lbl:
                cand_label = inline_lbl
            try:
                upd_ts = int(inline.get("updatedAt") or 0)
                if upd_ts > 0:
                    msg_ts = upd_ts
            except (TypeError, ValueError):
                pass
        else:
            cand_label = ""

    return {
        "senderId": sender_id,
        "label": cand_label,
        "msgTs": max(0, msg_ts),
        "isProfile": is_profile,
        "schema": schema,
    }


def unpack_state_zip(blob: bytes, dest_dir: Path) -> bool:
    import contextlib
    import io
    import zipfile

    dest_resolved = dest_dir.resolve()
    try:
        with zipfile.ZipFile(io.BytesIO(blob), "r") as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                rel = Path(info.filename)
                if rel.is_absolute() or ".." in rel.parts or rel.name.endswith((".tmp", ".lock")):
                    continue
                target = (dest_dir / rel).resolve()
                if dest_resolved not in target.parents and target != dest_resolved:
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(zf.read(info.filename))
        return True
    except (zipfile.BadZipFile, OSError):
        for child in list(dest_dir.iterdir()):
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                with contextlib.suppress(OSError):
                    child.unlink()
        return False


def pack_state_zip_bytes(ephemeral_dir: Path) -> bytes:
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for root, dirs, files in os.walk(ephemeral_dir):
            dirs[:] = [d for d in dirs if d != "tmp"]
            for fname in files:
                if fname.endswith((".tmp", ".lock")):
                    continue
                fpath = Path(root) / fname
                rel = fpath.relative_to(ephemeral_dir).as_posix()
                zf.write(fpath, arcname=rel)
    return buf.getvalue()


def broadcast_device_rename_on_engine(
    engine: Any,
    new_label: str,
    peer_ids: list[str],
    local_id: str,
    epoch: int,
    *,
    app_id: str,
    platform_name: str,
) -> int:
    import contextlib
    import json
    import tempfile
    import time

    sent = 0
    stage_dir = Path(tempfile.mkdtemp(prefix=f"RunNote_prof_{os.getpid()}_"))
    try:
        with contextlib.suppress(OSError):
            os.chmod(stage_dir, 0o700)
        payload = {
            "op": "device_rename",
            "deviceId": local_id,
            "label": new_label,
            "platform": platform_name,
            "updatedAt": int(time.time()),
        }
        meta_file = stage_dir / "profile.json"
        meta_file.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        for pid in peer_ids:
            with engine._lock:
                if engine._closed_epoch != epoch or not getattr(engine._vault, "is_unlocked", False):
                    break
            try:
                rc, _, _, err_obj = engine._run_cli(
                    [
                        "send", "--to", pid, "--mode", "spool",
                        "--schema", SYNCTOOL_PROFILE_SCHEMA,
                        "--inline-json", str(meta_file),
                    ],
                    timeout=20.0,
                )
                if rc == 0 and err_obj is None:
                    sent += 1
            except Exception:
                continue
    finally:
        _secure_delete_dir(stage_dir)
    return sent


def observe_verified_manifest_on_engine(
    engine: Any,
    manifest: Any,
    *,
    fallback_ts: Any = 0,
    is_note_transfer: bool = False,
) -> dict[str, Any]:
    import contextlib
    import time

    info = extract_manifest_peer_info(manifest, fallback_ts=fallback_ts)
    sender_id = info["senderId"]
    if not sender_id or not getattr(engine._vault, "is_unlocked", False):
        return info
    try:
        cfg_dir = engine._ensure_hydrated()
        ks = engine._read_keystore_dict(cfg_dir)
        devices = ks.get("devices") if isinstance(ks.get("devices"), dict) else {}
        card_key = next(
            (
                str(k)
                for k, v in devices.items()
                if str(k).lower() == sender_id.lower() and isinstance(v, dict) and not v.get("revoked", False)
            ),
            "",
        )
        if not card_key:
            return info
        card = devices[card_key]
        meta = engine._read_sync_meta(cfg_dir)
        lbl_map = dict(meta.get("deviceLabelUpdatedAt") or {})
        tx_map = dict(meta.get("deviceLastTransferAt") or {})
        meta_dirty = False

        cand_label = info["label"]
        msg_ts = int(info["msgTs"] or 0)
        prev_lbl_ts = int(lbl_map.get(card_key) or 0)
        if cand_label and msg_ts >= prev_lbl_ts:
            if cand_label != str(card.get("label") or "").strip():
                engine._rename_paired_device_in_keystore(cfg_dir, card_key, cand_label)
                if hasattr(engine._vault, "update_peer_label"):
                    with contextlib.suppress(Exception):
                        engine._vault.update_peer_label(card_key, cand_label)
                meta_dirty = True
            info["effectiveLabel"] = cand_label
            if msg_ts > prev_lbl_ts or card_key not in lbl_map:
                lbl_map[card_key] = msg_ts
                meta_dirty = True
        else:
            info["effectiveLabel"] = str(card.get("label") or cand_label or "已配对设备")

        if is_note_transfer and not info["isProfile"]:
            now_s = int(time.time())
            tx_map[card_key] = max(int(tx_map.get(card_key) or 0), now_s)
            meta_dirty = True

        if meta_dirty:
            engine._write_sync_meta(cfg_dir, {"deviceLabelUpdatedAt": lbl_map, "deviceLastTransferAt": tx_map})
            engine._persist_state()
    except Exception:
        pass
    return info


def burn_profile_items_on_engine(engine: Any, item_ids: list[str], epoch: int, app_id: str) -> None:
    import contextlib
    import tempfile

    out_dir = Path(tempfile.mkdtemp(prefix=f"RunNote_burn_{os.getpid()}_"))
    try:
        with contextlib.suppress(OSError):
            os.chmod(out_dir, 0o700)
        for iid in item_ids:
            with engine._lock:
                if engine._closed_epoch != epoch or not getattr(engine._vault, "is_unlocked", False):
                    break
            try:
                engine._run_cli(["recv", "--item", iid, "--app", app_id, "--out", str(out_dir)], timeout=15.0)
            except Exception:
                pass
            finally:
                with engine._lock:
                    engine._burning_items.discard(iid)
        with engine._lock:
            if engine._closed_epoch == epoch and getattr(engine._vault, "is_unlocked", False):
                engine._persist_state()
    finally:
        with engine._lock:
            for iid in item_ids:
                engine._burning_items.discard(iid)
        _secure_delete_dir(out_dir)


def prune_inactive_devices_on_engine(
    engine: Any,
    *,
    app_id: str,
    force: bool = False,
    now_sec: int | None = None,
    pending_inbox_senders: set[str] | None = None,
) -> list[str]:
    import contextlib
    import time

    if not getattr(engine._vault, "is_unlocked", False) or engine.bin_path is None:
        return []
    now_mono = time.monotonic()
    if not force and engine._last_device_prune_mono > 0.0 and (now_mono - engine._last_device_prune_mono) < INACTIVE_PRUNE_THROTTLE_SEC:
        return []
    engine._last_device_prune_mono = now_mono

    cur_sec = int(time.time() if now_sec is None else now_sec)
    if cur_sec < MIN_VALID_CLOCK_SEC or engine._has_active_session():
        return []

    try:
        cfg_dir = engine._ensure_hydrated()
        ks = engine._read_keystore_dict(cfg_dir)
        devices = ks.get("devices") if isinstance(ks.get("devices"), dict) else {}
        active_cards = {
            str(did): card
            for did, card in devices.items()
            if did and isinstance(card, dict) and not card.get("revoked", False)
        }
        if not active_cards:
            return []

        meta = engine._read_sync_meta(cfg_dir)
        if engine._resolve_relay_mode(ks, meta) == "builtin":
            return []
        last_map: dict[str, int] = {}
        for k, v in (meta.get("deviceLastTransferAt") or {}).items():
            with contextlib.suppress(TypeError, ValueError):
                last_map[str(k)] = int(v)

        meta_dirty = False
        candidates: list[str] = []
        for did, card in active_cards.items():
            if did not in last_map:
                paired_at = int(card.get("paired_at") or 0)
                max_note_ts = int(engine._vault.max_peer_sync_ts(did)) if hasattr(engine._vault, "max_peer_sync_ts") else 0
                last_map[did] = max(paired_at, max_note_ts, cur_sec)
                meta_dirty = True
                continue
            anchor_ts = int(last_map[did])
            if cur_sec <= anchor_ts:
                continue
            if (cur_sec - anchor_ts) >= INACTIVE_DEVICE_TTL_SEC:
                candidates.append(did)

        if meta_dirty:
            engine._write_sync_meta(cfg_dir, {"deviceLastTransferAt": last_map})
            engine._persist_state()
        if not candidates:
            return []

        if pending_inbox_senders is not None:
            blocked = {str(s).lower() for s in pending_inbox_senders if s}
        else:
            rc, _, inbox_data, err_obj = engine._run_cli(["inbox", "list", "--app", app_id], timeout=15.0)
            if rc != 0 or err_obj is not None:
                return []
            blocked = set()
            for entry in inbox_data or []:
                if not isinstance(entry, dict):
                    continue
                minfo = extract_manifest_peer_info(entry.get("manifest"), fallback_ts=entry.get("created_at"))
                if not minfo["isProfile"] and minfo["senderId"]:
                    blocked.add(minfo["senderId"].lower())

        pruned: list[str] = []
        for did in candidates:
            if did.lower() in blocked or engine._has_active_session():
                continue
            rev = engine.revoke_device(did)
            if rev.get("ok"):
                pruned.append(did)
        return pruned
    except Exception:
        return []


def share_note_on_engine(engine: Any, note_id: str, device_id: str = "", mode: str = "qr") -> dict[str, Any]:
    if not note_id:
        return {"ok": False, "error": "请选择要分享的笔记"}
    if engine.bin_path is None:
        return {"ok": False, "error": "未检测到同步组件"}
    init_res = engine._ensure_relay_initialized()
    if not init_res.get("ok"):
        return init_res
    try:
        engine._vault.get_note(note_id)
    except FileNotFoundError:
        return {"ok": False, "error": "找不到该笔记"}

    dev_id = (device_id or "").strip()
    if dev_id:
        ping_res = engine.ping()
        if not ping_res.get("ok"):
            return {"ok": False, "error": ping_res.get("error") or "无法连接中继服务"}
        ks_label, ks_platform = engine._lookup_device_meta(dev_id)
        send_res = engine.send_note(dev_id, note_id, peer_label=ks_label, peer_platform=ks_platform)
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

    m = (mode or "qr").strip().lower()
    if m not in ("qr", "sas"):
        m = "qr"
    args = ["pair", "offer", "--mode", m, "--include-relay"]
    try:
        sess = engine._spawn_session(
            kind="pair_offer", mode=m, sub_args=args, pending_note_id=note_id, phase="matching", wait_ready_sec=10.0
        )
        return engine._serialize_session(sess)
    except PermissionError as exc:
        return {"ok": False, "error": str(exc)}
    except Exception:
        return {"ok": False, "error": "发起匹配失败"}


def push_note_on_engine(engine: Any, note_id: str, device_id: str = "") -> dict[str, Any]:
    if not note_id:
        return {"ok": False, "error": "请选择笔记"}
    if engine.bin_path is None:
        return {"ok": False, "error": "未检测到同步组件"}
    try:
        note = engine._vault.get_note(note_id)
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
        res = engine.send_note(pid, note_id, peer_label=plabel, peer_platform=pplat)
        if res.get("ok"):
            pushed += 1
            if res.get("summary"):
                latest_summary = res["summary"]
        else:
            last_err = str(res.get("error") or "发送失败")
    if pushed == 0:
        return {"ok": False, "error": last_err or "同步失败"}
    return {"ok": True, "pushedCount": pushed, "summary": latest_summary}


def list_inbox_on_engine(engine: Any, app_id: str) -> dict[str, Any]:
    import subprocess
    import threading

    if engine.bin_path is None:
        return {"ok": False, "error": "未检测到同步组件"}
    init_res = engine._ensure_relay_initialized()
    if not init_res.get("ok"):
        return init_res
    try:
        rc, _, data, err_obj = engine._run_cli(["inbox", "list", "--app", app_id], timeout=25.0)
        if rc != 0 or err_obj is not None:
            return {"ok": False, "error": _map_sync_error(err_obj, "获取收件箱失败")}
        engine._persist_state()
        items: list[dict[str, Any]] = []
        profile_iids: list[str] = []
        for entry in data or []:
            if not isinstance(entry, dict):
                continue
            iid = str(entry.get("item_id") or "")
            manifest = entry.get("manifest") if isinstance(entry.get("manifest"), dict) else {}
            minfo = engine._observe_verified_manifest(
                manifest, fallback_ts=entry.get("created_at"), is_note_transfer=False
            )
            if minfo["isProfile"]:
                if iid:
                    with engine._lock:
                        if iid not in engine._burning_items:
                            engine._burning_items.add(iid)
                            profile_iids.append(iid)
                continue
            inline = manifest.get("inline_payload") if isinstance(manifest.get("inline_payload"), dict) else {}
            sender = manifest.get("sender") if isinstance(manifest.get("sender"), dict) else {}
            eff_sender_label = str(minfo.get("effectiveLabel") or sender.get("label") or "已配对设备")
            items.append(
                {
                    "itemId": iid,
                    "title": str(inline.get("title") or "未命名笔记"),
                    "noteType": str(inline.get("noteType") or "text"),
                    "senderDeviceId": str(sender.get("device_id") or ""),
                    "senderLabel": eff_sender_label,
                    "createdAt": _ts_to_iso(entry.get("created_at") or manifest.get("created_at")),
                    "size": int(entry.get("total_bytes") or 0),
                }
            )
        if profile_iids:
            with engine._lock:
                ep = engine._closed_epoch
            t = threading.Thread(target=engine._burn_profile_items, args=(profile_iids, ep), daemon=True)
            t.start()
            t.join(timeout=1.5)
        return {"ok": True, "items": items}
    except PermissionError as exc:
        return {"ok": False, "error": str(exc)}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "刷新收件箱超时"}
    except Exception:
        return {"ok": False, "error": "获取收件箱失败"}


def pull_inbox_on_engine(engine: Any, app_id: str, item_id: str | None = None) -> dict[str, Any]:
    import subprocess
    import tempfile

    if engine.bin_path is None:
        return {"ok": False, "error": "未检测到同步组件"}
    init_res = engine._ensure_relay_initialized()
    if not init_res.get("ok"):
        return init_res
    out_dir = Path(tempfile.mkdtemp(prefix=f"RunNote_pull_{os.getpid()}_"))
    try:
        os.chmod(out_dir, 0o700)
    except OSError:
        pass
    try:
        engine._ensure_hydrated()
        args = ["inbox", "pull", "--app", app_id, "--out", str(out_dir)]
        if item_id and str(item_id).strip():
            args.extend(["--item", str(item_id).strip()])
        else:
            args.append("--all")
        rc, _, data, err_obj = engine._run_cli(args, timeout=120.0)
        if rc != 0 or err_obj is not None:
            return {"ok": False, "error": _map_sync_error(err_obj, "接收笔记失败")}
        imported: list[dict[str, Any]] = []
        for item in data or []:
            if not isinstance(item, dict):
                continue
            manifest = item.get("manifest")
            minfo = engine._observe_verified_manifest(
                manifest, is_note_transfer=not bool(extract_manifest_peer_info(manifest)["isProfile"])
            )
            if minfo["isProfile"]:
                continue
            imported.extend(engine._import_pulled_parcel(manifest, item.get("files") or []))
        engine._persist_state()
        return {"ok": True, "imported": imported, "count": len(imported)}
    except PermissionError as exc:
        return {"ok": False, "error": str(exc)}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "接收笔记超时"}
    except Exception:
        return {"ok": False, "error": "接收笔记失败"}
    finally:
        _secure_delete_dir(out_dir)


def handle_session_message_on_engine(engine: Any, sess: Any, msg: dict[str, Any]) -> None:
    import contextlib
    import time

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
                if not sess.role:
                    sess.role = "responder"
                sess.state = "awaiting_sas"
                sess.ready_event.set()
        elif ev_name == "awaiting_sas":
            role = str(msg.get("role") or "")
            auto_ack = False
            with sess.lock:
                if msg.get("sas"):
                    sess.sas = str(msg.get("sas") or "")
                if role:
                    sess.role = role
                eff_role = sess.role
                sess.state = "awaiting_sas"
                if eff_role == "responder" and not sess.responder_acked:
                    sess.responder_acked = True
                    auto_ack = True
                elif eff_role == "initiator":
                    sess.sas_attempts += 1
                sess.ready_event.set()
            if auto_ack and sess.proc is not None and sess.proc.poll() is None and sess.proc.stdin is not None and not sess.proc.stdin.closed:
                with contextlib.suppress(OSError):
                    sess.proc.stdin.write("y\n")
                    sess.proc.stdin.flush()
        elif ev_name == "transfer_progress":
            with sess.lock:
                sess.transfer_stage = str(msg.get("stage") or "transferring")
                sess.bytes_done = int(msg.get("bytes_done") or 0)
                sess.bytes_total = int(msg.get("bytes_total") or 0)
                if sess.kind == "recv" and sess.state in ("waiting", "awaiting_sas"):
                    sess.state = "receiving"
                elif sess.kind == "oneshot" and sess.state in ("waiting", "awaiting_sas"):
                    sess.state = "sending"
    elif mtype == "result":
        data = msg.get("data")
        imported: list[dict[str, Any]] = []
        if sess.kind == "recv" and isinstance(data, dict):
            manifest = data.get("manifest")
            minfo = engine._observe_verified_manifest(
                manifest,
                is_note_transfer=not bool(extract_manifest_peer_info(manifest)["isProfile"]),
            )
            if not minfo["isProfile"]:
                try:
                    imported = engine._import_pulled_parcel(manifest, data.get("files") or [])
                except Exception as exc:
                    with sess.lock:
                        sess.state = "failed"
                        sess.error = redact_secrets(str(exc)) or "导入笔记失败"
                        sess.ready_event.set()
                    return
        elif sess.kind in ("pair_offer", "pair_accept") and isinstance(data, dict) and data.get("device_id"):
            pts = int(data.get("paired_at") or int(time.time()))
            engine._record_peer_activity(str(data["device_id"]), transfer_ts=pts, label_ts=pts)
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


def serialize_session_dict(sess: Any) -> dict[str, Any]:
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
            "sasAttempts": sess.sas_attempts,
            "transferStage": sess.transfer_stage,
            "bytesDone": sess.bytes_done,
            "bytesTotal": sess.bytes_total,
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


def stage_parcel_files_for_send(
    vault: Any,
    note_id: str,
    *,
    asset_ids: list[str],
    mime_to_ext: dict[str, str],
    origin_device_id: str = "",
    origin_platform: str = "windows",
) -> tuple[Path, Path, list[tuple[Path, str]], dict[str, Any]]:
    import base64
    import tempfile
    from .vault_codec import compute_note_content_hash, html_to_markdown

    note = vault.get_note(note_id)
    export_note = json.loads(json.dumps(note, ensure_ascii=False))
    export_note["schemaVersion"] = 2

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

    for idx, aid in enumerate(asset_ids):
        try:
            if hasattr(vault, "get_asset_bytes"):
                raw_bytes, mime = vault.get_asset_bytes(aid)
            else:
                data_url, mime = vault.get_asset(aid)
                b64_part = data_url.split(",", 1)[1] if "," in data_url else data_url
                raw_bytes = base64.b64decode(b64_part)
        except Exception:
            continue
        clean_mime = (mime or "").split(";")[0].strip().lower()
        ext = mime_to_ext.get(clean_mime, ".bin")
        fname = f"asset_{idx}_{aid[:12]}{ext}"
        apath = stage_dir / fname
        apath.write_bytes(raw_bytes)
        file_specs.append((apath, "asset"))
        asset_metas.append(
            {
                "assetId": aid,
                "sha256": aid,
                "mime": clean_mime or "application/octet-stream",
                "fileName": fname,
            }
        )

    ocr_text = ""
    if hasattr(vault, "get_note_ocr_text"):
        try:
            ocr_text = str(vault.get_note_ocr_text(note_id) or "")
        except Exception:
            ocr_text = ""
    elif hasattr(vault, "_index") and isinstance(vault._index, dict):
        ocr_text = str((vault._index.get(note_id) or {}).get("ocrText") or "")

    sync_meta = note.get("syncMeta") if isinstance(note.get("syncMeta"), dict) else {}
    local_hash = compute_note_content_hash(note)
    content_hash = compute_note_content_hash(export_note)
    rev = max(1, int(sync_meta.get("rev") or 1))
    base_hash = str(sync_meta.get("baseHash") or "")
    ocr_asset_ids = list(sync_meta.get("ocrAssetIds") or [])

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
        "originPlatform": origin_platform,
        "updatedAt": str(note.get("updatedAt") or ""),
        "assetCount": len(asset_metas),
        "assets": asset_metas,
        "ocrText": ocr_text[:4000],
        "ocrAssetIds": ocr_asset_ids,
    }
    meta_file = stage_dir / "meta.json"
    meta_file.write_text(json.dumps(inline_meta, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return stage_dir, meta_file, file_specs, inline_meta


def import_pulled_parcel_into_vault(
    vault: Any,
    manifest: Any,
    files: list[str],
    *,
    ext_to_mime: dict[str, str],
) -> list[dict[str, Any]]:
    import base64
    import html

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
        raw_m = mime_by_name.get(af.name) or ext_to_mime.get(af.suffix.lower(), "application/octet-stream")
        mime = raw_m.split(";")[0].strip().lower() or "application/octet-stream"
        if hasattr(vault, "save_asset_bytes"):
            vault.save_asset_bytes(raw, mime=mime)
        else:
            data_url = f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"
            vault.save_asset(data_url, mime=mime)

    if note_payload is None:
        if isinstance(inline.get("note"), dict):
            note_payload = inline["note"]
        elif isinstance(inline.get("text"), str):
            text_body = inline["text"]
            first_line = next((ln.strip() for ln in text_body.splitlines() if ln.strip()), "")
            title = str(inline.get("title") or first_line[:36] or "同步笔记")
            escaped_body = html.escape(text_body).replace("\r\n", "\n").replace("\n", "<br>")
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

    if hasattr(vault, "apply_incoming_sync_note"):
        merge_res = vault.apply_incoming_sync_note(
            note_payload,
            sender_id=sender_id,
            sender_label=sender_label,
            sender_platform=sender_platform,
            incoming_meta=inline,
            snapshot_cb=getattr(vault, "create_note_snapshot", None),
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

    note_id = str(note_payload.get("id") or "").strip()
    if note_id:
        try:
            vault.get_note(note_id)
            if hasattr(vault, "create_note_snapshot"):
                vault.create_note_snapshot(note_id, label="同步前")
        except Exception:
            pass
        _, summary = vault.save_note(note_payload)
    else:
        _, summary = vault.create_note(note_payload)
    imported_ocr = str(inline.get("ocrText") or note_payload.get("ocrText") or "").strip()
    if imported_ocr and hasattr(vault, "update_note_ocr_text"):
        try:
            vault.update_note_ocr_text(summary["id"], imported_ocr, append=False)
        except Exception:
            pass
    return [{"id": summary["id"], "title": summary["title"], "type": summary["type"], "action": "updated"}]
