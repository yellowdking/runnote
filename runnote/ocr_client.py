"""Zero-dependency `OHP-v1` built-in anti-abuse HTTP client for OCR Hub (`runnote/ocr_client.py`).

Requires ONLY `host` (IP or domain) and `port` (default `18620`) — zero manual API keys.
Automatically performs the stateless `OHP-v1` handshake (`POST /v1/handshake`), compensates
clock skew via `server_time`, caches the 10-minute session ticket in RAM, and signs each
request body with HMAC-SHA256.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import hmac
import ipaddress
import json
import re
import secrets
import socket
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from dataclasses import dataclass
from typing import Any, NamedTuple

__all__ = [
    "DEFAULT_OCR_PORT",
    "MAX_OCR_UPLOAD_BYTES",
    "OCR_DEPLOY_CMD",
    "OHP_PROTOCOL_KEY",
    "OHP_VERSION",
    "ParsedOcrEndpoint",
    "build_hmac_headers",
    "clear_session_cache",
    "compute_handshake_proof",
    "decode_data_url",
    "derive_session_key",
    "has_builtin_ocr",
    "is_builtin_ocr_host",
    "is_long_screenshot_bytes",
    "make_tiny_png",
    "ocr_capabilities",
    "ocr_ping",
    "ocr_recognize_bytes",
    "ocr_recognize_data_url",
    "ocr_recognize_zones_bytes",
    "parse_image_dimensions",
    "parse_ocr_endpoint",
    "redact_builtin_ocr",
]

DEFAULT_OCR_PORT = 18620
MAX_OCR_UPLOAD_BYTES = 15 * 1024 * 1024
OCR_DEPLOY_CMD = (
    "# 1. 启动文字识别服务（放行 TCP 18620）\n"
    "docker run -d --name ocr-hub --restart unless-stopped -p 18620:18620 -v ocr-models:/opt/ocr-hub/models bbplin/ocr-hub:latest\n\n"
    "# 2. 验证服务状态\n"
    "curl http://127.0.0.1:18620/health"
)
OHP_VERSION = "OHP-v1"
OHP_PROTOCOL_KEY = b"ocr-hub-protocol-v1:9f4c2e7a1b8d3065e4a9c7d2f1803b56"
_CLIENT_ID = "runnote/1.2"
_USER_AGENT = "RunNote/1.3"
_TICKET_REFRESH_MARGIN_S = 60.0

_BUILTIN_OCR_APP_ID = b"com.yellowdking.runnote"
_BUILTIN_OCR_DOMAIN = b"runnote:builtin-ocr:v1"
_BUILTIN_OCR_SEALED_HEX = "3ad98c232d070dc6f1166478614fb609d2ddd4"


def _unseal_builtin_ocr_endpoint() -> tuple[str, int]:
    """Unseal the built-in official OCR host and port strictly in memory."""
    sealed_hex = (_BUILTIN_OCR_SEALED_HEX or "").strip()
    if not sealed_hex:
        return "", DEFAULT_OCR_PORT
    try:
        raw = bytes.fromhex(sealed_hex)
        stream = bytearray()
        ctr = 0
        while len(stream) < len(raw):
            stream.extend(
                hmac.new(_BUILTIN_OCR_APP_ID, _BUILTIN_OCR_DOMAIN + ctr.to_bytes(4, "big"), hashlib.sha256).digest()
            )
            ctr += 1
        unsealed = bytes(a ^ b for a, b in zip(raw, stream[: len(raw)])).decode("utf-8").strip()
        host, sep, port_str = unsealed.rpartition(":")
        if not sep or not host:
            return "", DEFAULT_OCR_PORT
        return host.strip(), int(port_str)
    except Exception:
        return "", DEFAULT_OCR_PORT


def has_builtin_ocr() -> bool:
    """Return True when the built-in official OCR endpoint is available."""
    host, _ = _unseal_builtin_ocr_endpoint()
    return bool(host)


def is_builtin_ocr_host(host: str) -> bool:
    """Return True if `host` matches the sealed built-in official OCR host."""
    cand = (host or "").strip().lower()
    if not cand:
        return False
    with contextlib.suppress(ValueError):
        cand = parse_ocr_endpoint(cand, DEFAULT_OCR_PORT).host.lower()
    b_host, _ = _unseal_builtin_ocr_endpoint()
    return bool(b_host and cand == b_host.lower())


def redact_builtin_ocr(text: str) -> str:
    """Strip any accidental built-in official OCR host/URL from diagnostic strings."""
    out = str(text or "")
    if not out:
        return ""
    b_host, b_port = _unseal_builtin_ocr_endpoint()
    if not b_host:
        return out
    for token in (
        f"https://{b_host}:{b_port}",
        f"http://{b_host}:{b_port}",
        f"https://{b_host}",
        f"http://{b_host}",
        f"{b_host}:{b_port}",
        b_host,
    ):
        out = out.replace(token, "[已隐藏]")
    return out

_KNOWN_ENDPOINT_SUFFIXES: tuple[str, ...] = (
    "/v1/ocr/batch",
    "/v1/ocr",
    "/v1/chat/completions",
    "/v1/handshake",
    "/v1/models",
    "/v1/health",
    "/healthz",
    "/health",
    "/v1",
)

_HOST_SAFE_RE = re.compile(r"^[A-Za-z0-9._-]+$")


class ParsedOcrEndpoint(NamedTuple):
    """Normalized OCR service connection target (`host`, `port`, `scheme`, `base_url`)."""

    host: str
    port: int
    scheme: str
    base_url: str


@dataclass(slots=True)
class _CachedSession:
    ticket: str
    session_key: str
    expires_at_mono: float
    clock_offset_s: float


_SESSION_LOCK = threading.Lock()
_SESSION_CACHE: dict[str, _CachedSession] = {}


def _parse_port_value(port: int | str | None, default: int = DEFAULT_OCR_PORT) -> int:
    if port is None:
        return default
    if isinstance(port, bool):
        raise ValueError("服务地址无效")
    if isinstance(port, int):
        if port == 0:
            return default
        if 1 <= port <= 65535:
            return port
        raise ValueError("服务地址无效")
    raw = str(port).strip()
    if not raw or raw == "0":
        return default
    try:
        val = int(raw, 10)
    except ValueError as exc:
        raise ValueError("服务地址无效") from exc
    if not (1 <= val <= 65535):
        raise ValueError("服务地址无效")
    return val


def _validate_hostname(host: str) -> str:
    clean = host.strip()
    if not clean or any(ch.isspace() for ch in clean):
        raise ValueError("服务地址无效")
    try:
        ip = ipaddress.ip_address(clean)
        return str(ip)
    except ValueError:
        pass
    if len(clean) > 253 or not _HOST_SAFE_RE.match(clean) or clean.startswith(".") or ".." in clean:
        raise ValueError("服务地址无效")
    return clean.lower()


def parse_ocr_endpoint(
    host_or_url: str,
    port: int | str | None = DEFAULT_OCR_PORT,
) -> ParsedOcrEndpoint:
    """Normalize `(host, port)` or a pasted `ip:port` / `http(s)://ip:port/v1/ocr` string.

    Returns `ParsedOcrEndpoint(host="", port=..., scheme="http", base_url="")` when blank.
    Raises `ValueError("服务地址无效")` if non-empty input is malformed.
    """
    fallback_port = _parse_port_value(port, DEFAULT_OCR_PORT)
    raw = (host_or_url or "").strip()
    if not raw:
        return ParsedOcrEndpoint(host="", port=fallback_port, scheme="http", base_url="")

    has_explicit_scheme = "://" in raw
    lower = raw.lower()
    if lower.startswith("ocrhub://"):
        raw = "http://" + raw[len("ocrhub://") :]
        has_explicit_scheme = True
    elif lower.startswith("ocrhubs://"):
        raw = "https://" + raw[len("ocrhubs://") :]
        has_explicit_scheme = True
    elif not has_explicit_scheme:
        # Handle bare IPv6 address without brackets (e.g., "::1" or "2001:db8::1")
        try:
            ip6 = ipaddress.IPv6Address(raw)
            raw = f"http://[{ip6}]"
        except ValueError:
            raw = f"http://{raw}"

    split = urllib.parse.urlsplit(raw)
    scheme = split.scheme.lower()
    if scheme not in ("http", "https") or not split.netloc or not split.hostname:
        raise ValueError("服务地址无效")

    try:
        url_port = split.port
    except ValueError as exc:
        raise ValueError("服务地址无效") from exc

    clean_host = _validate_hostname(split.hostname)

    if url_port is not None:
        if not (1 <= url_port <= 65535):
            raise ValueError("服务地址无效")
        eff_port = url_port
    elif has_explicit_scheme and scheme == "https" and (port is None or port == 0 or str(port).strip() in ("", "0")):
        eff_port = 443
    else:
        eff_port = fallback_port

    path = re.sub(r"/+", "/", split.path or "").rstrip("/")
    path_lower = path.lower()
    for suffix in _KNOWN_ENDPOINT_SUFFIXES:
        if path_lower.endswith(suffix):
            path = path[: len(path) - len(suffix)].rstrip("/")
            break

    netloc_host = f"[{clean_host}]" if ":" in clean_host else clean_host
    if (scheme == "http" and eff_port == 80 and has_explicit_scheme and url_port is None) or (
        scheme == "https" and eff_port == 443 and url_port is None
    ):
        netloc = netloc_host
    else:
        netloc = f"{netloc_host}:{eff_port}"

    base_url = urllib.parse.urlunsplit((scheme, netloc, path, "", "")).rstrip("/")
    return ParsedOcrEndpoint(host=clean_host, port=eff_port, scheme=scheme, base_url=base_url)


def compute_handshake_proof(ts: int | str, client_nonce: str, client_name: str = _CLIENT_ID) -> str:
    """Compute Stage-1 `OHP-v1` client proof header (`X-OCR-Proof`)."""
    msg = f"{OHP_VERSION}|handshake|{int(ts)}|{client_nonce}|{client_name}"
    return hmac.new(OHP_PROTOCOL_KEY, msg.encode("utf-8"), hashlib.sha256).hexdigest()


def derive_session_key(client_nonce: str, server_nonce: str) -> str:
    """Derive Stage-2 `OHP-v1` session HMAC key from `(client_nonce, server_nonce)`."""
    msg = f"{OHP_VERSION}|session|{client_nonce}|{server_nonce}"
    return hmac.new(OHP_PROTOCOL_KEY, msg.encode("utf-8"), hashlib.sha256).hexdigest()


def build_hmac_headers(
    session_or_api_key: str,
    method: str,
    path_with_query: str,
    body: bytes,
    *,
    ticket: str = "",
    timestamp: int | str | None = None,
    nonce: str | None = None,
) -> dict[str, str]:
    """Build body-bound HMAC-SHA256 headers (with optional `X-OCR-Ticket` for `OHP-v1`)."""
    clean_key = (session_or_api_key or "").strip()
    if not clean_key:
        return {}

    ts = str(int(time.time())) if timestamp is None else str(timestamp).strip()
    nc = secrets.token_hex(12) if nonce is None else str(nonce).strip()
    norm_path = path_with_query if path_with_query.startswith("/") else f"/{path_with_query}"
    body_hash = hashlib.sha256(body).hexdigest()
    payload = f"{ts}\n{nc}\n{method.upper()}\n{norm_path}\n{body_hash}"
    sig = hmac.new(
        clean_key.encode("utf-8"),
        payload.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    headers = {
        "X-OCR-Timestamp": ts,
        "X-OCR-Nonce": nc,
        "X-OCR-Signature": sig,
    }
    if ticket:
        headers["X-OCR-Ticket"] = ticket
    return headers


def make_tiny_png(width: int = 8, height: int = 8) -> bytes:
    """Create a valid miniature white RGB PNG using pure Python stdlib."""
    w = max(1, int(width))
    h = max(1, int(height))

    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    row = b"\x00" + (b"\xff\xff\xff" * w)
    idat = zlib.compress(row * h, level=6)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def _parse_jpeg_exif_orientation(app1_payload: bytes) -> int | None:
    if not app1_payload.startswith(b"Exif\x00\x00") or len(app1_payload) < 14:
        return None
    tiff = app1_payload[6:]
    bo = tiff[:2]
    endian = "<" if bo == b"II" else (">" if bo == b"MM" else "")
    if not endian or struct.unpack(endian + "H", tiff[2:4])[0] != 42:
        return None
    ifd0_off = struct.unpack(endian + "I", tiff[4:8])[0]
    if ifd0_off + 2 > len(tiff):
        return None
    num_entries = struct.unpack(endian + "H", tiff[ifd0_off : ifd0_off + 2])[0]
    for i in range(min(num_entries, 64)):
        ent_off = ifd0_off + 2 + i * 12
        if ent_off + 12 > len(tiff):
            break
        tag, typ, cnt = struct.unpack(endian + "HHI", tiff[ent_off : ent_off + 8])
        if tag == 0x0112 and typ == 3 and cnt >= 1:
            return int(struct.unpack(endian + "H", tiff[ent_off + 8 : ent_off + 10])[0])
    return None


def parse_image_dimensions(image_bytes: bytes) -> tuple[int, int] | None:
    """Extract `(width, height)` from PNG/JPEG(+EXIF)/GIF/BMP/WebP headers in stdlib."""
    if not isinstance(image_bytes, (bytes, bytearray, memoryview)):
        return None
    data = bytes(image_bytes)
    n = len(data)
    if n < 10:
        return None

    if data[:8] == b"\x89PNG\r\n\x1a\n" and n >= 24 and data[12:16] == b"IHDR":
        w, h = struct.unpack(">II", data[16:24])
        return (int(w), int(h)) if w > 0 and h > 0 else None

    if data[:6] in (b"GIF87a", b"GIF89a"):
        w, h = struct.unpack("<HH", data[6:10])
        return (int(w), int(h)) if w > 0 and h > 0 else None

    if data[:2] == b"BM" and n >= 26:
        w, h = struct.unpack("<ii", data[18:26])
        h = abs(int(h))
        return (int(w), h) if w > 0 and h > 0 else None

    if data[:4] == b"RIFF" and n >= 30 and data[8:12] == b"WEBP":
        fourcc = data[12:16]
        if fourcc == b"VP8X":
            w = 1 + int.from_bytes(data[24:27], "little")
            h = 1 + int.from_bytes(data[27:30], "little")
            return (w, h) if w > 0 and h > 0 else None
        if fourcc == b"VP8 " and data[23:26] == b"\x9d\x01\x2a":
            w = struct.unpack("<H", data[26:28])[0] & 0x3FFF
            h = struct.unpack("<H", data[28:30])[0] & 0x3FFF
            return (int(w), int(h)) if w > 0 and h > 0 else None
        if fourcc == b"VP8L" and data[20] == 0x2F:
            bits = struct.unpack("<I", data[21:25])[0]
            w = (bits & 0x3FFF) + 1
            h = ((bits >> 14) & 0x3FFF) + 1
            return (int(w), int(h)) if w > 0 and h > 0 else None

    if data[:2] == b"\xff\xd8":
        idx = 2
        sof_wh: tuple[int, int] | None = None
        orient: int | None = None
        sof_markers = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
        while idx < n:
            while idx < n and data[idx] != 0xFF:
                idx += 1
            while idx < n and data[idx] == 0xFF:
                idx += 1
            if idx >= n:
                break
            marker = data[idx]
            idx += 1
            if marker in (0xD9, 0xDA):
                break
            if marker == 0x01 or 0xD0 <= marker <= 0xD7:
                continue
            if idx + 2 > n:
                break
            seg_len = struct.unpack(">H", data[idx : idx + 2])[0]
            if seg_len < 2 or idx + seg_len > n:
                break
            if marker == 0xE1 and orient is None:
                orient = _parse_jpeg_exif_orientation(data[idx + 2 : idx + seg_len])
            elif marker in sof_markers and seg_len >= 7 and sof_wh is None:
                h, w = struct.unpack(">HH", data[idx + 3 : idx + 7])
                if w > 0 and h > 0:
                    sof_wh = (int(w), int(h))
            if sof_wh is not None and orient is not None:
                break
            idx += seg_len
        if sof_wh is not None:
            w, h = sof_wh
            return (h, w) if orient in (5, 6, 7, 8) else (w, h)

    return None


def is_long_screenshot_bytes(image_bytes: bytes) -> bool:
    """Return True when `max(w, h) > 2560` and aspect ratio `max(w, h) / min(w, h) >= 2.8`."""
    dims = parse_image_dimensions(image_bytes)
    if not dims:
        return False
    w, h = dims
    short_edge = min(w, h)
    long_edge = max(w, h)
    if short_edge <= 0:
        return False
    return long_edge > 2560 and (long_edge / short_edge) >= 2.8


def decode_data_url(data_url: str) -> tuple[bytes, str]:
    """Decode `data:image/...;base64,...` or raw Base64 string into `(bytes, mime)`."""
    raw = (data_url or "").strip()
    if not raw:
        raise ValueError("图片数据无效")

    mime = "image/png"
    b64_part = raw
    if raw.startswith("data:"):
        header, sep, payload = raw.partition(",")
        if not sep:
            raise ValueError("图片数据无效")
        b64_part = payload
        meta = header[5:].split(";")[0].strip().lower()
        if meta:
            mime = meta

    cleaned = re.sub(r"\s+", "", b64_part).replace("-", "+").replace("_", "/")
    if not cleaned:
        raise ValueError("图片数据无效")
    rem = len(cleaned) % 4
    if rem == 1:
        raise ValueError("图片数据无效")
    if rem in (2, 3):
        cleaned += "=" * (4 - rem)

    try:
        decoded = base64.b64decode(cleaned, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("图片数据无效") from exc

    if not decoded:
        raise ValueError("图片数据无效")
    return decoded, mime


def _is_local_or_private_host(hostname: str | None) -> bool:
    if not hostname:
        return False
    lower = hostname.strip().lower()
    if lower in ("localhost", "localhost.localdomain"):
        return True
    try:
        ip = ipaddress.ip_address(lower)
        return bool(ip.is_loopback or ip.is_private or ip.is_link_local)
    except ValueError:
        return False


def _open_url(req: urllib.request.Request, timeout: float):
    split = urllib.parse.urlsplit(req.full_url)
    if _is_local_or_private_host(split.hostname):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        return opener.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


def _map_http_error(code: int) -> dict[str, Any]:
    if code == 401:
        return {"ok": False, "error": "服务校验失败", "code": "AUTH_FAILED"}
    if code == 403:
        return {"ok": False, "error": "访问被拒绝", "code": "FORBIDDEN"}
    if code == 404:
        return {"ok": False, "error": "识别接口不存在", "code": "NOT_FOUND"}
    if code == 413:
        return {"ok": False, "error": "文件体积过大", "code": "PAYLOAD_TOO_LARGE"}
    if code == 429:
        return {"ok": False, "error": "请求过于频繁", "code": "RATE_LIMITED"}
    if code in (400, 415, 422):
        return {"ok": False, "error": "图片格式不支持", "code": "BAD_REQUEST"}
    if code >= 500:
        return {"ok": False, "error": "识别服务异常", "code": "SERVER_ERROR"}
    return {"ok": False, "error": "识别请求失败", "code": "HTTP_ERROR"}


def _map_network_error(exc: BaseException) -> dict[str, Any]:
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return {"ok": False, "error": "连接超时", "code": "TIMEOUT"}
    if isinstance(exc, urllib.error.URLError) and isinstance(
        getattr(exc, "reason", None), (TimeoutError, socket.timeout)
    ):
        return {"ok": False, "error": "连接超时", "code": "TIMEOUT"}
    return {"ok": False, "error": "无法连接识别服务", "code": "CONNECTION_ERROR"}


_CAPS_CACHE: dict[str, tuple[float, set[str]]] = {}
_CAPABILITIES_CACHE = _CAPS_CACHE


def clear_session_cache() -> None:
    """Clear cached `OHP-v1` tickets and capabilities (used by tests or endpoint switches)."""
    with _SESSION_LOCK:
        _SESSION_CACHE.clear()
        _CAPS_CACHE.clear()


def _invalidate_session(base_url: str) -> None:
    with _SESSION_LOCK:
        _SESSION_CACHE.pop(base_url, None)


def _perform_handshake(base_url: str, timeout: float, *, clock_offset: float = 0.0) -> _CachedSession:
    handshake_url = f"{base_url}/v1/handshake"
    client_nonce = secrets.token_hex(16)
    ts = int(time.time() + clock_offset)
    proof = compute_handshake_proof(ts, client_nonce, _CLIENT_ID)
    body = json.dumps(
        {"client_nonce": client_nonce, "ts": ts, "client": _CLIENT_ID},
        separators=(",", ":"),
    ).encode("utf-8")

    req = urllib.request.Request(
        handshake_url,
        data=body,
        headers={
            "User-Agent": _USER_AGENT,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-OCR-Proof": proof,
        },
        method="POST",
    )

    try:
        with _open_url(req, timeout=timeout) as resp:
            raw_body = resp.read(16384)
        resp_data = json.loads(raw_body.decode("utf-8"))
        if not isinstance(resp_data, dict):
            raise ValueError("Invalid handshake payload")
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
        raise urllib.error.HTTPError(handshake_url, 502, "Invalid Handshake JSON", {}, None) from None
    except urllib.error.HTTPError as exc:
        code = exc.code
        err_bytes = b""
        try:
            err_bytes = exc.read(8192)
        finally:
            with contextlib.suppress(Exception):
                exc.close()

        # Automatic clock-skew recovery on HTTP 409 (`{"server_time": ...}`)
        if code == 409 and clock_offset == 0.0:
            with contextlib.suppress(ValueError, UnicodeDecodeError):
                err_json = json.loads(err_bytes.decode("utf-8"))
                srv_time = err_json.get("server_time")
                if isinstance(srv_time, (int, float)):
                    adjusted_offset = float(srv_time) - time.time()
                    return _perform_handshake(base_url, timeout, clock_offset=adjusted_offset)
        raise urllib.error.HTTPError(handshake_url, code, "Handshake Error", {}, None) from None

    ticket = str(resp_data.get("ticket") or "").strip()
    server_nonce = str(resp_data.get("server_nonce") or "").strip()
    expires_in = float(resp_data.get("expires_in") or 600.0)
    srv_time = resp_data.get("server_time")
    if not ticket or not server_nonce:
        raise urllib.error.HTTPError(handshake_url, 401, "Invalid Handshake", {}, None)

    eff_offset = float(srv_time) - time.time() if isinstance(srv_time, (int, float)) else clock_offset
    session_key = derive_session_key(client_nonce, server_nonce)
    session = _CachedSession(
        ticket=ticket,
        session_key=session_key,
        expires_at_mono=time.monotonic() + max(30.0, expires_in),
        clock_offset_s=eff_offset,
    )
    with _SESSION_LOCK:
        _SESSION_CACHE[base_url] = session
    return session


def _get_or_create_session(base_url: str, timeout: float, *, force_refresh: bool = False) -> _CachedSession:
    if not force_refresh:
        now_mono = time.monotonic()
        with _SESSION_LOCK:
            cached = _SESSION_CACHE.get(base_url)
            if cached is not None and (cached.expires_at_mono - now_mono) > _TICKET_REFRESH_MARGIN_S:
                return cached
    return _perform_handshake(base_url, timeout)


def _execute_ohp_request(
    base_url: str,
    path_with_query: str,
    *,
    method: str,
    body: bytes = b"",
    headers: dict[str, str] | None = None,
    timeout: float = 15.0,
    force_handshake: bool = False,
) -> tuple[bytes, str]:
    """Send an `OHP-v1` authenticated HTTP request with transparent 401 refresh & single 429 retry."""
    full_url = f"{base_url}{path_with_query}"
    need_refresh = force_handshake
    refreshed_401 = False
    retried_429 = False

    for _ in range(3):
        session = _get_or_create_session(
            base_url,
            timeout=min(timeout, 8.0),
            force_refresh=need_refresh,
        )
        need_refresh = False
        ts = int(time.time() + session.clock_offset_s)
        req_headers: dict[str, str] = {"User-Agent": _USER_AGENT}
        if headers:
            req_headers.update(headers)
        req_headers.update(
            build_hmac_headers(
                session.session_key,
                method,
                path_with_query,
                body,
                ticket=session.ticket,
                timestamp=ts,
            )
        )
        data_arg = body if method.upper() not in ("GET", "HEAD") else None
        req = urllib.request.Request(full_url, data=data_arg, headers=req_headers, method=method.upper())
        try:
            with _open_url(req, timeout=timeout) as resp:
                resp_bytes = resp.read(8 * 1024 * 1024)
                resp_ct = (resp.headers.get("Content-Type") or "").lower()
                return resp_bytes, resp_ct
        except urllib.error.HTTPError as exc:
            code = exc.code
            ra_raw = exc.headers.get("Retry-After") if exc.headers else None
            with contextlib.suppress(Exception):
                exc.close()
            if code == 401 and not refreshed_401:
                _invalidate_session(base_url)
                refreshed_401 = True
                need_refresh = True
                continue
            if code == 429 and not retried_429:
                retried_429 = True
                delay = 1.5
                if ra_raw is not None:
                    with contextlib.suppress(ValueError, TypeError):
                        parsed_ra = float(str(ra_raw).strip())
                        if 0.0 < parsed_ra <= 5.0:
                            delay = parsed_ra
                time.sleep(delay)
                continue
            raise urllib.error.HTTPError(full_url, code, "OCR Error", {}, None) from None

    raise urllib.error.HTTPError(full_url, 401, "OCR Unauthorized", {}, None)


def ocr_ping(
    host: str = "",
    port: int | str = DEFAULT_OCR_PORT,
    timeout: float = 8.0,
    *,
    mode: str = "",
) -> dict[str, Any]:
    """Test live connectivity using `(host, port)` or `mode='builtin'`.

    Returns `{"ok": True, "latencyMs": int, "statusText": "已连通 118ms"}` or minimalist error.
    """
    eff_host, eff_port = host, port
    if str(mode or "").strip().lower() == "builtin":
        eff_host, eff_port = _unseal_builtin_ocr_endpoint()

    try:
        ep = parse_ocr_endpoint(eff_host, eff_port)
    except ValueError:
        return {"ok": False, "error": "服务地址无效", "code": "INVALID_ENDPOINT"}

    if not ep.base_url:
        return {"ok": False, "error": "未配置识别服务", "code": "NOT_CONFIGURED"}

    eff_timeout = max(1.0, float(timeout))
    t0 = time.perf_counter()
    try:
        _execute_ohp_request(
            ep.base_url,
            "/v1/models",
            method="GET",
            body=b"",
            headers={"Accept": "application/json"},
            timeout=eff_timeout,
            force_handshake=True,
        )
        ms = max(1, round((time.perf_counter() - t0) * 1000))
        return {"ok": True, "latencyMs": ms, "statusText": f"已连通 {ms}ms"}
    except urllib.error.HTTPError as exc:
        code = exc.code
        with contextlib.suppress(Exception):
            exc.close()
        if code == 404:
            with contextlib.suppress(Exception):
                req = urllib.request.Request(
                    f"{ep.base_url}/health",
                    headers={"User-Agent": _USER_AGENT, "Accept": "application/json"},
                    method="GET",
                )
                with _open_url(req, timeout=eff_timeout) as resp:
                    if 200 <= resp.status < 300:
                        ms = max(1, round((time.perf_counter() - t0) * 1000))
                        return {"ok": True, "latencyMs": ms, "statusText": f"已连通 {ms}ms"}
        return _map_http_error(code)
    except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
        return _map_network_error(exc)
    except Exception:
        return {"ok": False, "error": "无法连接识别服务", "code": "CONNECTION_ERROR"}


def ocr_recognize_bytes(
    image_bytes: bytes,
    mime: str = "image/png",
    *,
    host: str = "",
    port: int | str = DEFAULT_OCR_PORT,
    mode: str = "",
    fmt: str = "text",
    timeout: float = 90.0,
) -> dict[str, Any]:
    """Recognize text from image/PDF bytes using `(host, port)` or `mode='builtin'`."""
    eff_host, eff_port = host, port
    if str(mode or "").strip().lower() == "builtin":
        eff_host, eff_port = _unseal_builtin_ocr_endpoint()

    try:
        ep = parse_ocr_endpoint(eff_host, eff_port)
    except ValueError:
        return {"ok": False, "error": "服务地址无效", "code": "INVALID_ENDPOINT"}

    if not ep.base_url:
        return {"ok": False, "error": "未配置识别服务", "code": "NOT_CONFIGURED"}

    if not isinstance(image_bytes, (bytes, bytearray, memoryview)) or len(image_bytes) == 0:
        return {"ok": False, "error": "图片数据无效", "code": "INVALID_IMAGE"}

    raw_body = bytes(image_bytes)
    if len(raw_body) > MAX_OCR_UPLOAD_BYTES:
        return {"ok": False, "error": "文件体积过大", "code": "PAYLOAD_TOO_LARGE"}

    fmt_clean = (fmt or "text").strip().lower()
    if fmt_clean not in ("text", "json", "markdown"):
        fmt_clean = "text"

    path_with_query = f"/v1/ocr?{urllib.parse.urlencode({'format': fmt_clean})}"
    content_type = (mime or "application/octet-stream").strip() or "application/octet-stream"
    accept = "application/json" if fmt_clean == "json" else "text/plain"
    eff_timeout = max(1.0, float(timeout))

    t0 = time.perf_counter()
    try:
        resp_bytes, resp_ct = _execute_ohp_request(
            ep.base_url,
            path_with_query,
            method="POST",
            body=raw_body,
            headers={"Content-Type": content_type, "Accept": accept},
            timeout=eff_timeout,
        )
    except urllib.error.HTTPError as exc:
        code = exc.code
        with contextlib.suppress(Exception):
            exc.close()
        return _map_http_error(code)
    except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
        return _map_network_error(exc)
    except Exception:
        return {"ok": False, "error": "识别请求失败", "code": "OCR_ERROR"}

    elapsed_ms = max(1, round((time.perf_counter() - t0) * 1000))
    decoded_text = resp_bytes.decode("utf-8", errors="replace")

    if "application/json" in resp_ct or fmt_clean == "json":
        with contextlib.suppress(json.JSONDecodeError):
            payload = json.loads(decoded_text)
            if isinstance(payload, dict):
                text_val = str(payload.get("text") or "").replace("\r\n", "\n").strip()
                out: dict[str, Any] = {
                    "ok": True,
                    "text": text_val,
                    "elapsedMs": elapsed_ms,
                }
                if fmt_clean == "json":
                    out["lines"] = payload.get("lines", [])
                    out["meta"] = payload.get("meta", {})
                return out

    return {
        "ok": True,
        "text": decoded_text.replace("\r\n", "\n").strip(),
        "elapsedMs": elapsed_ms,
    }


def ocr_recognize_data_url(
    data_url: str,
    *,
    host: str = "",
    port: int | str = DEFAULT_OCR_PORT,
    mode: str = "",
    fmt: str = "text",
    timeout: float = 90.0,
) -> dict[str, Any]:
    """Decode a Base64 data URL and run OCR using `(host, port)` or `mode='builtin'`."""
    try:
        img_bytes, mime = decode_data_url(data_url)
    except ValueError:
        return {"ok": False, "error": "图片数据无效", "code": "INVALID_IMAGE"}

    return ocr_recognize_bytes(
        img_bytes,
        mime=mime,
        host=host,
        port=port,
        mode=mode,
        fmt=fmt,
        timeout=timeout,
    )


_UNRESERVED_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def ocr_capabilities(
    host: str = "",
    port: int | str = DEFAULT_OCR_PORT,
    timeout: float = 8.0,
    *,
    mode: str = "",
) -> set[str]:
    """Query `/v1/models` `capabilities` list (e.g. `{'zones_v1', 'pages_v1', 'dual_markdown'}`)."""
    eff_host, eff_port = host, port
    if str(mode or "").strip().lower() == "builtin":
        eff_host, eff_port = _unseal_builtin_ocr_endpoint()

    try:
        ep = parse_ocr_endpoint(eff_host, eff_port)
    except ValueError:
        return set()
    if not ep.base_url:
        return set()

    now_mono = time.monotonic()
    with _SESSION_LOCK:
        cached = _CAPS_CACHE.get(ep.base_url)
        if cached is not None and cached[0] > now_mono:
            return set(cached[1])

    try:
        resp_bytes, _ = _execute_ohp_request(
            ep.base_url,
            "/v1/models",
            method="GET",
            body=b"",
            headers={"Accept": "application/json"},
            timeout=max(1.0, float(timeout)),
        )
        data = json.loads(resp_bytes.decode("utf-8", errors="replace"))
        caps_raw = data.get("capabilities") if isinstance(data, dict) else None
        caps = {str(x).strip() for x in (caps_raw or []) if str(x).strip()}
        with _SESSION_LOCK:
            _CAPS_CACHE[ep.base_url] = (time.monotonic() + 300.0, set(caps))
        return caps
    except Exception:
        return set()


def _sanitize_unreserved_token(val: str) -> str:
    s = (val or "").strip()
    if not s:
        return ""
    if _UNRESERVED_RE.match(s):
        return s
    return urllib.parse.quote(s, safe="._-")


def ocr_recognize_zones_bytes(
    payload_bytes: bytes,
    mime: str = "application/pdf",
    *,
    host: str = "",
    port: int | str = DEFAULT_OCR_PORT,
    mode: str = "",
    pages: str = "",
    page_map: str = "",
    z_main: str = "",
    z_header: str = "",
    z_footer: str = "",
    mirror: bool = False,
    include_markdown: bool = True,
    timeout: float = 90.0,
) -> dict[str, Any]:
    """Call `ocr-hub v0.6.0` multi-zone `/v1/ocr` using strictly RFC-3986 unreserved query parameters."""
    eff_host, eff_port = host, port
    if str(mode or "").strip().lower() == "builtin":
        eff_host, eff_port = _unseal_builtin_ocr_endpoint()

    try:
        ep = parse_ocr_endpoint(eff_host, eff_port)
    except ValueError:
        return {"ok": False, "error": "服务地址无效", "code": "INVALID_ENDPOINT"}
    if not ep.base_url:
        return {"ok": False, "error": "未配置识别服务", "code": "NOT_CONFIGURED"}
    if not isinstance(payload_bytes, (bytes, bytearray, memoryview)) or len(payload_bytes) == 0:
        return {"ok": False, "error": "文件数据无效", "code": "INVALID_IMAGE"}

    raw_body = bytes(payload_bytes)
    if len(raw_body) > MAX_OCR_UPLOAD_BYTES:
        return {"ok": False, "error": "文件体积过大", "code": "PAYLOAD_TOO_LARGE"}

    q_pairs: list[tuple[str, str]] = [
        ("format", "json"),
        ("include_markdown", "1" if include_markdown else "0"),
    ]
    for key, raw_val in (
        ("pages", pages),
        ("page_map", page_map),
        ("z_main", z_main),
        ("z_header", z_header),
        ("z_footer", z_footer),
    ):
        tok = _sanitize_unreserved_token(raw_val)
        if tok:
            q_pairs.append((key, tok))
    if mirror:
        q_pairs.append(("mirror", "1"))

    query_str = "&".join(f"{k}={v}" for k, v in q_pairs)
    path_with_query = f"/v1/ocr?{query_str}"
    content_type = (mime or "application/pdf").strip() or "application/pdf"
    eff_timeout = max(1.0, float(timeout))

    t0 = time.perf_counter()
    try:
        resp_bytes, _resp_ct = _execute_ohp_request(
            ep.base_url,
            path_with_query,
            method="POST",
            body=raw_body,
            headers={"Content-Type": content_type, "Accept": "application/json"},
            timeout=eff_timeout,
        )
    except urllib.error.HTTPError as exc:
        code = exc.code
        with contextlib.suppress(Exception):
            exc.close()
        return _map_http_error(code)
    except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
        return _map_network_error(exc)
    except Exception:
        return {"ok": False, "error": "识别请求失败", "code": "OCR_ERROR"}

    elapsed_ms = max(1, round((time.perf_counter() - t0) * 1000))
    decoded = resp_bytes.decode("utf-8", errors="replace")
    try:
        payload = json.loads(decoded)
    except json.JSONDecodeError:
        return {
            "ok": True,
            "text": decoded.replace("\r\n", "\n").strip(),
            "markdown": decoded.replace("\r\n", "\n").strip(),
            "zones": {},
            "elapsedMs": elapsed_ms,
        }

    if not isinstance(payload, dict):
        return {"ok": False, "error": "识别结果格式异常", "code": "OCR_ERROR"}

    top_text = str(payload.get("text") or "").replace("\r\n", "\n").strip()
    top_md = str(payload.get("markdown") or top_text).replace("\r\n", "\n").strip()
    zones = payload.get("zones") if isinstance(payload.get("zones"), dict) else {}
    return {
        "ok": True,
        "text": top_text,
        "markdown": top_md,
        "zones": zones,
        "lines": payload.get("lines", []),
        "meta": payload.get("meta", {}),
        "elapsedMs": elapsed_ms,
    }
