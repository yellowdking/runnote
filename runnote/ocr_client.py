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
import http.client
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
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple

__all__ = [
    "DEFAULT_OCR_PORT",
    "MAX_OCR_UPLOAD_BYTES",
    "OCR_DEPLOY_CMD",
    "OHP_PROTOCOL_KEY",
    "OHP_VERSION",
    "OcrClient",
    "OcrClientError",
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
    "verify_cn_relay_passcode",
    "get_ocr_public_config_dict",
    "migrate_ocr_config_dict",
    "normalize_ocr_config_for_save",
]

from .qr_codec import verify_cn_relay_passcode

DEFAULT_OCR_PORT = 18620
MAX_OCR_UPLOAD_BYTES = 15 * 1024 * 1024
_MAX_RESPONSE_BYTES = 64 * 1024 * 1024
OCR_DEPLOY_CMD = (
    "# 1. 启动文字识别服务（放行 TCP 18620）\n"
    "docker run -d --name ocr-hub --restart unless-stopped -p 18620:18620 -v ocr-models:/opt/ocr-hub/models bbplin/ocr-hub:latest\n\n"
    "# 2. 验证服务状态\n"
    "curl http://127.0.0.1:18620/health"
)
OHP_VERSION = "OHP-v1"
OHP_PROTOCOL_KEY = b"ocr-hub-protocol-v1:9f4c2e7a1b8d3065e4a9c7d2f1803b56"
_CLIENT_ID = "runnote/1.2"
_CLIENT_NAME_RE = re.compile(r"^[A-Za-z0-9._/-]{1,64}$")
_USER_AGENT = "RunNote/2.1"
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
    return bool((_BUILTIN_OCR_SEALED_HEX or "").strip())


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


class OcrClientError(RuntimeError):
    """Raised when an OCR Hub HTTP call fails."""

    def __init__(self, message: str, status_code: int = 0, *, oversized_response: bool = False) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.oversized_response = oversized_response


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject HTTP 3xx redirects so signed headers and tickets are never leaked."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        return None


class ParsedOcrEndpoint(NamedTuple):
    """Normalized OCR service connection target (`host`, `port`, `scheme`, `base_url`)."""

    host: str
    port: int
    scheme: str
    base_url: str


@dataclass(slots=True)
class _TicketState:
    ticket: str
    session_key: str
    expires_at_mono: float
    expires_at_wall: float
    refresh_margin_s: float
    clock_offset_s: float


_CachedSession = _TicketState
_SESSION_LOCK = threading.Lock()
_SESSION_CACHE: dict[str, _TicketState] = {}
_CLIENT_CACHE: dict[str, OcrClient] = {}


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
    was_ocrhub_http = False
    if lower.startswith("ocrhub://"):
        raw = "http://" + raw[len("ocrhub://") :]
        has_explicit_scheme = True
        was_ocrhub_http = True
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
    port_unspecified = port is None or port == 0 or str(port).strip() in ("", "0")

    if url_port is not None:
        if not (1 <= url_port <= 65535):
            raise ValueError("服务地址无效")
        eff_port = url_port
    elif has_explicit_scheme and port_unspecified and not was_ocrhub_http:
        eff_port = 443 if scheme == "https" else 80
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


def _normalize_clean_path(path_with_query: str) -> str:
    clean_path = (path_with_query or "/").split("#", 1)[0].strip() or "/"
    if not clean_path.startswith("/"):
        clean_path = f"/{clean_path}"
    if "?" in clean_path:
        path_part, query_part = clean_path.split("?", 1)
        clean_path = f"{path_part}?{query_part}" if query_part else (path_part or "/")
    return clean_path.replace(" ", "%20")


def _format_roi_param(roi: str | Sequence[int] | None) -> str | None:
    if roi is None:
        return None
    if isinstance(roi, bool) or isinstance(roi, (bytes, bytearray)):
        raise ValueError("roi 参数无效")
    if isinstance(roi, Sequence) and not isinstance(roi, str):
        if len(roi) != 4 or any(isinstance(v, bool) for v in roi):
            raise ValueError("roi 参数无效")
        return ",".join(str(int(v)) for v in roi)
    text = str(roi).strip()
    if not text:
        return None
    if text.lower() in ("true", "false"):
        raise ValueError("roi 参数无效")
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except (ValueError, TypeError) as exc:
            raise ValueError("roi 参数无效") from exc
        if not isinstance(parsed, list) or len(parsed) != 4 or any(isinstance(v, bool) for v in parsed):
            raise ValueError("roi 参数无效")
        return ",".join(str(int(v)) for v in parsed)
    parts = [p.strip() for p in text.split(",")]
    if len(parts) != 4:
        raise ValueError("roi 参数无效")
    return ",".join(str(int(p)) for p in parts)


def _format_zone_param(val: str | Sequence[float] | None) -> str | None:
    if val is None:
        return None
    if isinstance(val, bool) or isinstance(val, (bytes, bytearray)):
        raise ValueError("zone 参数无效")
    if isinstance(val, Sequence) and not isinstance(val, str):
        if any(isinstance(v, bool) for v in val):
            raise ValueError("zone 参数无效")
        return "_".join(str(v) for v in val)
    text = str(val).strip()
    if not text:
        return None
    if text.lower() in ("true", "false"):
        raise ValueError("zone 参数无效")
    if text.startswith("["):
        parsed: Any = None
        with contextlib.suppress(json.JSONDecodeError, TypeError):
            parsed = json.loads(text)
        if isinstance(parsed, list):
            if any(isinstance(v, bool) for v in parsed):
                raise ValueError("zone 参数无效")
            return "_".join(str(v) for v in parsed)
        text = text.strip("[]")
    return re.sub(r"[\s,]+", "_", text).strip("_")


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
    norm_path = _normalize_clean_path(path_with_query)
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
    handlers: list[urllib.request.BaseHandler] = [_NoRedirectHandler()]
    if _is_local_or_private_host(split.hostname):
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers).open(req, timeout=timeout)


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


def _map_client_error(exc: OcrClientError) -> dict[str, Any]:
    if exc.oversized_response:
        return {"ok": False, "error": "响应体积超出上限", "code": "PAYLOAD_TOO_LARGE"}
    if exc.status_code > 0:
        return _map_http_error(exc.status_code)
    if exc.__cause__ is not None:
        return _map_network_error(exc.__cause__)
    return {"ok": False, "error": "无法连接识别服务", "code": "CONNECTION_ERROR"}


def _extract_server_time(raw_err: bytes, headers: Any) -> float | None:
    if raw_err:
        with contextlib.suppress(ValueError, UnicodeDecodeError):
            err_obj = json.loads(raw_err.decode("utf-8"))
            if isinstance(err_obj, dict):
                st_val = err_obj.get("server_time")
                if isinstance(st_val, (int, float)) and not isinstance(st_val, bool):
                    return float(st_val)
    srv_hdr = headers.get("X-OCR-Server-Time") if headers else None
    if srv_hdr:
        with contextlib.suppress(ValueError, TypeError):
            return float(str(srv_hdr).strip())
    return None


class OcrClient:
    """Thread-safe zero-key `OHP-v1` client aligned with `ocr-hub v0.7.0` hardening."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int | str | None = None,
        *,
        scheme: str = "http",
        api_key: str = "",
        timeout: float = 30.0,
        client_name: str = _CLIENT_ID,
    ) -> None:
        clean_name = (client_name or "").strip()
        if not _CLIENT_NAME_RE.match(clean_name):
            raise ValueError("client_name 格式无效")
        raw_target = (host or "").strip()
        if not raw_target:
            raise ValueError("缺少服务地址")
        if "://" not in raw_target and scheme.lower() == "https":
            try:
                ip6 = ipaddress.IPv6Address(raw_target)
                raw_target = f"https://[{ip6}]"
            except ValueError:
                raw_target = f"https://{raw_target}"
        ep = parse_ocr_endpoint(raw_target, port)
        if not ep.base_url:
            raise ValueError("服务地址无效")
        self.scheme = ep.scheme
        self.host = ep.host
        self.port = ep.port
        self.base_url = ep.base_url
        self.api_key = api_key.strip()
        self.timeout = max(1.0, float(timeout))
        self.client_name = clean_name
        self._lock = threading.Lock()
        self._handshake_lock = threading.Lock()
        self._ticket_state: _TicketState | None = None
        self._clock_offset_s: float = 0.0

        handlers: list[urllib.request.BaseHandler] = [_NoRedirectHandler()]
        if _is_local_or_private_host(self.host):
            handlers.append(urllib.request.ProxyHandler({}))
        self._opener = urllib.request.build_opener(*handlers)

    def _open(self, req: urllib.request.Request, timeout: float):
        return self._opener.open(req, timeout=timeout)

    @staticmethod
    def _is_ticket_fresh(st: _TicketState | None, failed_ticket: str | None = None) -> bool:
        if st is None:
            return False
        if failed_ticket is not None and st.ticket == failed_ticket:
            return False
        now_m = time.monotonic()
        now_w = time.time() + st.clock_offset_s
        return (st.expires_at_mono - now_m) > st.refresh_margin_s and (st.expires_at_wall - now_w) > st.refresh_margin_s

    @staticmethod
    def _parse_detail(raw: bytes) -> str:
        with contextlib.suppress(ValueError, UnicodeDecodeError):
            obj = json.loads(raw.decode("utf-8"))
            if isinstance(obj, dict) and obj.get("detail") is not None:
                detail = obj["detail"]
                if isinstance(detail, list):
                    parts: list[str] = []
                    for item in detail:
                        if isinstance(item, dict):
                            msg = str(item.get("msg") or "").strip()
                            loc = ".".join(str(p) for p in item.get("loc", ()) if p is not None)
                            if loc and msg:
                                parts.append(f"{loc}: {msg}")
                            elif msg:
                                parts.append(msg)
                            else:
                                parts.append(json.dumps(item, ensure_ascii=False))
                        else:
                            parts.append(str(item))
                    return "; ".join(p for p in parts if p)
                return str(detail)
        return ""

    def _do_handshake(
        self,
        *,
        timeout: float | None = None,
        _clock_offset: float | None = None,
        _allow_skew_retry: bool = True,
    ) -> tuple[dict[str, Any], _TicketState]:
        eff_timeout = self.timeout if timeout is None else max(1.0, float(timeout))
        if _clock_offset is None:
            with self._lock:
                eff_offset = self._clock_offset_s
        else:
            eff_offset = float(_clock_offset)

        url = f"{self.base_url}/v1/handshake"
        client_nonce = secrets.token_hex(16)
        ts = int(time.time() + eff_offset)
        proof = compute_handshake_proof(ts, client_nonce, self.client_name)
        body = json.dumps(
            {"client_nonce": client_nonce, "ts": ts, "client": self.client_name},
            separators=(",", ":"),
        ).encode("utf-8")

        req = urllib.request.Request(
            url,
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
            with self._open(req, timeout=eff_timeout) as resp:
                raw_resp = resp.read(_MAX_RESPONSE_BYTES + 1)
                if len(raw_resp) > _MAX_RESPONSE_BYTES:
                    raise OcrClientError("响应体积超出上限", status_code=resp.status, oversized_response=True)
                try:
                    data = json.loads(raw_resp.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise OcrClientError("响应格式无效", status_code=resp.status) from exc
        except urllib.error.HTTPError as exc:
            code = exc.code
            raw_err = b""
            try:
                raw_err = exc.read(8192)
            finally:
                with contextlib.suppress(Exception):
                    exc.close()

            if code == 409 and _allow_skew_retry:
                srv_time = _extract_server_time(raw_err, exc.headers)
                if srv_time is not None:
                    new_offset = srv_time - time.time()
                    with self._lock:
                        self._clock_offset_s = new_offset
                    return self._do_handshake(
                        timeout=eff_timeout,
                        _clock_offset=new_offset,
                        _allow_skew_retry=False,
                    )
            detail = self._parse_detail(raw_err) or f"HTTP {code}"
            raise OcrClientError(redact_builtin_ocr(detail), status_code=code) from None
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError, socket.timeout, OSError) as exc:
            raise OcrClientError(redact_builtin_ocr(f"连接失败: {exc}")) from exc

        if not isinstance(data, dict):
            raise OcrClientError("无效握手响应", status_code=401)
        ticket = str(data.get("ticket") or "").strip()
        server_nonce = str(data.get("server_nonce") or "").strip()
        expires_in = max(10.0, float(data.get("expires_in") or 600.0))
        srv_time_val = data.get("server_time")
        if not ticket or not server_nonce:
            raise OcrClientError("无效握手响应", status_code=401)

        has_srv_time = isinstance(srv_time_val, (int, float)) and not isinstance(srv_time_val, bool)
        offset = float(srv_time_val) - time.time() if has_srv_time else eff_offset
        srv_wall = float(srv_time_val) if has_srv_time else (time.time() + offset)
        margin = min(_TICKET_REFRESH_MARGIN_S, max(5.0, expires_in * 0.2))
        state = _TicketState(
            ticket=ticket,
            session_key=derive_session_key(client_nonce, server_nonce),
            expires_at_mono=time.monotonic() + expires_in,
            expires_at_wall=srv_wall + expires_in,
            refresh_margin_s=margin,
            clock_offset_s=offset,
        )
        with self._lock:
            self._ticket_state = state
            self._clock_offset_s = offset
        with _SESSION_LOCK:
            _SESSION_CACHE[self.base_url] = state
        return data, state

    def handshake(self, *, timeout: float | None = None, _clock_offset: float | None = None) -> dict[str, Any]:
        """Execute Stage-1 `POST /v1/handshake` and cache the session ticket."""
        data, _ = self._do_handshake(timeout=timeout, _clock_offset=_clock_offset)
        return data

    def _ensure_ticket(
        self,
        failed_ticket: str | None = None,
        *,
        force: bool = False,
        timeout: float | None = None,
    ) -> _TicketState:
        if not force:
            with self._lock:
                st = self._ticket_state
                if self._is_ticket_fresh(st, failed_ticket=failed_ticket):
                    return st  # type: ignore[return-value]
        with self._handshake_lock:
            if not force:
                with self._lock:
                    st = self._ticket_state
                    if self._is_ticket_fresh(st, failed_ticket=failed_ticket):
                        return st  # type: ignore[return-value]
            _, state = self._do_handshake(timeout=timeout)
            return state

    def _get_ticket(self, *, force: bool = False, timeout: float | None = None) -> _TicketState:
        return self._ensure_ticket(force=force, timeout=timeout)

    def request_raw(
        self,
        method: str,
        path_with_query: str,
        *,
        body: bytes = b"",
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
        force_handshake: bool = False,
    ) -> tuple[int, str, bytes]:
        """Execute an authenticated HTTP call against OCR Hub, returning `(status, content_type, body)`."""
        eff_timeout = self.timeout if timeout is None else max(1.0, float(timeout))
        clean_path = _normalize_clean_path(path_with_query)
        eff_method = method.upper()
        eff_body = b"" if eff_method in ("GET", "HEAD") else body
        url = f"{self.base_url}{clean_path}"

        used_ticket: str | None = None
        pending_failed_ticket: str | None = None
        need_force = force_handshake
        refreshed_401 = False
        retried_429 = False

        for _ in range(3):
            req_headers: dict[str, str] = {"User-Agent": _USER_AGENT}
            if headers:
                req_headers.update(headers)

            if self.api_key:
                with self._lock:
                    offset = self._clock_offset_s
                ts = int(time.time() + offset)
                req_headers.update(
                    build_hmac_headers(
                        self.api_key,
                        eff_method,
                        clean_path,
                        eff_body,
                        timestamp=ts,
                    )
                )
            else:
                st = self._ensure_ticket(
                    failed_ticket=pending_failed_ticket,
                    force=need_force,
                    timeout=min(eff_timeout, 8.0),
                )
                pending_failed_ticket = None
                need_force = False
                used_ticket = st.ticket
                ts = int(time.time() + st.clock_offset_s)
                req_headers.update(
                    build_hmac_headers(
                        st.session_key,
                        eff_method,
                        clean_path,
                        eff_body,
                        ticket=st.ticket,
                        timestamp=ts,
                    )
                )

            data_arg = eff_body if eff_method not in ("GET", "HEAD") else None
            req = urllib.request.Request(url, data=data_arg, headers=req_headers, method=eff_method)
            try:
                with self._open(req, timeout=eff_timeout) as resp:
                    resp_bytes = resp.read(_MAX_RESPONSE_BYTES + 1)
                    if len(resp_bytes) > _MAX_RESPONSE_BYTES:
                        raise OcrClientError("响应体积超出上限", status_code=resp.status, oversized_response=True)
                    return resp.status, (resp.headers.get("Content-Type") or ""), resp_bytes
            except urllib.error.HTTPError as exc:
                code = exc.code
                ra_raw = exc.headers.get("Retry-After") if exc.headers else None
                raw_err = b""
                try:
                    raw_err = exc.read(16384)
                finally:
                    with contextlib.suppress(Exception):
                        exc.close()

                if code == 401 and not refreshed_401:
                    refreshed_401 = True
                    srv_time = _extract_server_time(raw_err, exc.headers)
                    if not self.api_key:
                        if srv_time is not None:
                            new_offset = srv_time - time.time()
                            with self._lock:
                                self._clock_offset_s = new_offset
                        pending_failed_ticket = used_ticket
                        continue
                    if srv_time is not None:
                        new_offset = srv_time - time.time()
                        with self._lock:
                            self._clock_offset_s = new_offset
                        continue
                    with contextlib.suppress(OcrClientError):
                        self._do_handshake(timeout=min(eff_timeout, 8.0))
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

                detail = self._parse_detail(raw_err) or f"HTTP {code}"
                raise OcrClientError(redact_builtin_ocr(detail), status_code=code) from None
            except (urllib.error.URLError, http.client.HTTPException, TimeoutError, socket.timeout, OSError) as exc:
                raise OcrClientError(redact_builtin_ocr(f"连接失败: {exc}")) from exc

        raise OcrClientError("未授权", status_code=401)

    def ping(self, *, timeout: float = 8.0) -> dict[str, Any]:
        """Perform a fresh handshake + signed `/v1/models` check."""
        t0 = time.perf_counter()
        _, _, resp_bytes = self.request_raw(
            "GET",
            "/v1/models",
            headers={"Accept": "application/json"},
            timeout=timeout,
            force_handshake=True,
        )
        ms = max(1, round((time.perf_counter() - t0) * 1000))
        caps: list[str] = []
        with contextlib.suppress(ValueError, UnicodeDecodeError):
            obj = json.loads(resp_bytes.decode("utf-8"))
            if isinstance(obj, dict) and isinstance(obj.get("capabilities"), list):
                caps = [str(c) for c in obj["capabilities"]]
        return {"ok": True, "latency_ms": ms, "capabilities": caps}

    def capabilities(self, *, timeout: float | None = None) -> list[str]:
        """Fetch advertised server capability tokens from `GET /v1/models`."""
        status, _, resp_bytes = self.request_raw(
            "GET",
            "/v1/models",
            headers={"Accept": "application/json"},
            timeout=timeout,
        )
        try:
            obj = json.loads(resp_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise OcrClientError("响应格式无效", status_code=status) from exc
        if isinstance(obj, dict) and isinstance(obj.get("capabilities"), list):
            return [str(c) for c in obj["capabilities"]]
        return []

    def recognize_bytes(
        self,
        data: bytes,
        *,
        mime: str = "application/octet-stream",
        fmt: str = "json",
        model: str | None = None,
        roi: str | Sequence[int] | None = None,
        sort: bool | None = None,
        preprocess: bool | None = None,
        min_score: float | None = None,
        include_markdown: bool = False,
        pages: str | None = None,
        page_map: str | None = None,
        z_main: str | Sequence[float] | None = None,
        z_header: str | Sequence[float] | None = None,
        z_footer: str | Sequence[float] | None = None,
        mirror: bool = False,
        timeout: float | None = None,
    ) -> dict[str, Any] | str:
        """Recognize image or PDF bytes via `POST /v1/ocr`."""
        params: dict[str, str] = {}
        if fmt:
            params["format"] = fmt
        if include_markdown:
            params["include_markdown"] = "1"
        if model:
            params["model"] = model
        roi_val = _format_roi_param(roi)
        if roi_val:
            params["roi"] = roi_val
        if sort is not None:
            params["sort"] = "true" if sort else "false"
        if preprocess is not None:
            params["preprocess"] = "true" if preprocess else "false"
        if min_score is not None:
            params["min_score"] = str(float(min_score))
        if pages:
            params["pages"] = pages.replace(",", "_")
        if page_map:
            params["page_map"] = page_map.replace(",", "_")
        zm_val = _format_zone_param(z_main)
        if zm_val:
            params["z_main"] = zm_val
        zh_val = _format_zone_param(z_header)
        if zh_val:
            params["z_header"] = zh_val
        zf_val = _format_zone_param(z_footer)
        if zf_val:
            params["z_footer"] = zf_val
        if mirror:
            params["mirror"] = "1"
        qs = urllib.parse.urlencode(params)
        path = f"/v1/ocr?{qs}" if qs else "/v1/ocr"
        accept = "application/json" if fmt == "json" else "text/plain"
        status, ct, resp_bytes = self.request_raw(
            "POST",
            path,
            body=data,
            headers={"Content-Type": mime, "Accept": accept},
            timeout=timeout,
        )
        try:
            text_body = resp_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise OcrClientError("响应编码无效", status_code=status) from exc
        if fmt == "json" or "application/json" in ct.lower():
            try:
                return json.loads(text_body)
            except json.JSONDecodeError as exc:
                raise OcrClientError("响应格式无效", status_code=status) from exc
        return text_body

    def recognize_file(
        self,
        path: str | Path,
        *,
        fmt: str = "text",
        model: str | None = None,
        roi: str | Sequence[int] | None = None,
        sort: bool | None = None,
        preprocess: bool | None = None,
        min_score: float | None = None,
        include_markdown: bool = False,
        pages: str | None = None,
        page_map: str | None = None,
        z_main: str | Sequence[float] | None = None,
        z_header: str | Sequence[float] | None = None,
        z_footer: str | Sequence[float] | None = None,
        mirror: bool = False,
        timeout: float | None = None,
    ) -> str | dict[str, Any]:
        """Read a local image/PDF file and recognize text."""
        file_path = Path(path)
        data = file_path.read_bytes()
        mime = "application/pdf" if b"%PDF-" in data[:1024] else "application/octet-stream"
        return self.recognize_bytes(
            data,
            mime=mime,
            fmt=fmt,
            model=model,
            roi=roi,
            sort=sort,
            preprocess=preprocess,
            min_score=min_score,
            include_markdown=include_markdown,
            pages=pages,
            page_map=page_map,
            z_main=z_main,
            z_header=z_header,
            z_footer=z_footer,
            mirror=mirror,
            timeout=timeout,
        )


_CAPS_CACHE: dict[str, tuple[float, set[str]]] = {}
_CAPABILITIES_CACHE = _CAPS_CACHE


def clear_session_cache() -> None:
    """Clear cached `OHP-v1` tickets, pooled clients, and capabilities."""
    with _SESSION_LOCK:
        _SESSION_CACHE.clear()
        _CLIENT_CACHE.clear()
        _CAPS_CACHE.clear()


def _get_pooled_client(base_url: str) -> OcrClient:
    with _SESSION_LOCK:
        cli = _CLIENT_CACHE.get(base_url)
        if cli is None:
            cli = OcrClient(base_url, port=None, client_name=_CLIENT_ID)
            _CLIENT_CACHE[base_url] = cli
        return cli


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
    """Send an `OHP-v1` authenticated HTTP request using the pooled `v0.7.0`-hardened `OcrClient`."""
    cli = _get_pooled_client(base_url)
    _, resp_ct, resp_bytes = cli.request_raw(
        method,
        path_with_query,
        body=body,
        headers=headers,
        timeout=timeout,
        force_handshake=force_handshake,
    )
    return resp_bytes, resp_ct.lower()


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
    clean_mode = str(mode or "").strip().lower()
    raw_host = str(host or "").strip()
    if clean_mode == "offline" and not raw_host:
        from .domains.offline_ai import offline_ocr_ping

        return offline_ocr_ping()
    if clean_mode == "builtin" and not raw_host:
        return {"ok": False, "code": "OCR_DISABLED", "error": "连接失败"}
    eff_host, eff_port = host, port
    if clean_mode == "builtin_cn" and not raw_host:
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
    except OcrClientError as exc:
        if exc.status_code == 404:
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
        return _map_client_error(exc)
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
    roi: str | Sequence[int] | None = None,
    timeout: float = 90.0,
) -> dict[str, Any]:
    """Recognize text from image/PDF bytes using `(host, port)` or `mode='builtin'`."""
    clean_mode = str(mode or "").strip().lower()
    raw_host = str(host or "").strip()
    if clean_mode == "offline" and not raw_host:
        from .domains.offline_ai import offline_ocr_recognize_bytes

        return offline_ocr_recognize_bytes(bytes(image_bytes or b""), mime_type=mime)
    if clean_mode == "builtin" and not raw_host:
        return {"ok": False, "code": "OCR_DISABLED", "error": "连接失败"}
    eff_host, eff_port = host, port
    if clean_mode == "builtin_cn" and not raw_host:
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

    try:
        roi_val = _format_roi_param(roi)
    except ValueError:
        return {"ok": False, "error": "图片格式不支持", "code": "BAD_REQUEST"}

    fmt_clean = (fmt or "text").strip().lower()
    if fmt_clean not in ("text", "json", "markdown"):
        fmt_clean = "text"

    q_params: dict[str, str] = {"format": fmt_clean}
    if roi_val:
        q_params["roi"] = roi_val
    path_with_query = f"/v1/ocr?{urllib.parse.urlencode(q_params)}"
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
    except OcrClientError as exc:
        return _map_client_error(exc)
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
    clean_mode = str(mode or "").strip().lower()
    raw_host = str(host or "").strip()
    if clean_mode == "builtin" and not raw_host:
        return set()
    eff_host, eff_port = host, port
    if clean_mode == "builtin_cn" and not raw_host:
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
    z_main: str | Sequence[float] = "",
    z_header: str | Sequence[float] = "",
    z_footer: str | Sequence[float] = "",
    mirror: bool = False,
    include_markdown: bool = True,
    timeout: float = 90.0,
) -> dict[str, Any]:
    """Call `ocr-hub v0.7.0` multi-zone `/v1/ocr` using strictly RFC-3986 unreserved query parameters."""
    clean_mode = str(mode or "").strip().lower()
    raw_host = str(host or "").strip()
    if clean_mode == "builtin" and not raw_host:
        return {"ok": False, "code": "OCR_DISABLED", "error": "连接失败"}
    eff_host, eff_port = host, port
    if clean_mode == "builtin_cn" and not raw_host:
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
    for key, raw_page_val in (("pages", pages), ("page_map", page_map)):
        tok = _sanitize_unreserved_token(str(raw_page_val or "").replace(",", "_"))
        if tok:
            q_pairs.append((key, tok))
    try:
        for key, raw_zone_val in (("z_main", z_main), ("z_header", z_header), ("z_footer", z_footer)):
            z_norm = _format_zone_param(raw_zone_val)
            tok = _sanitize_unreserved_token(z_norm or "")
            if tok:
                q_pairs.append((key, tok))
    except ValueError:
        return {"ok": False, "error": "图片格式不支持", "code": "BAD_REQUEST"}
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
    except OcrClientError as exc:
        return _map_client_error(exc)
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


def migrate_ocr_config_dict(loaded_ocr: Any) -> tuple[dict[str, Any], bool]:
    defaults = {"mode": "builtin", "scheme": "http", "host": "", "port": DEFAULT_OCR_PORT, "autoIndex": True}
    if not isinstance(loaded_ocr, dict):
        return defaults, False
    changed = False
    auto_index = bool(loaded_ocr.get("autoIndex", True))
    host = str(loaded_ocr.get("host") or "").strip()
    port = loaded_ocr.get("port", None)
    def_sch = "https" if str(loaded_ocr.get("scheme") or "").strip().lower() == "https" else "http"
    if "apiKey" in loaded_ocr or "endpoint" in loaded_ocr:
        changed = True
    src = str(loaded_ocr["endpoint"]) if (not host and loaded_ocr.get("endpoint")) else host
    try:
        eff_in = src
        if eff_in and "://" not in eff_in and def_sch == "https":
            fmt_h = f"[{eff_in}]" if (":" in eff_in and not eff_in.startswith("[")) else eff_in
            eff_in = f"https://{fmt_h}"
        ep = parse_ocr_endpoint(eff_in, port)
        host, port, scheme = ep.host, ep.port, (ep.scheme if eff_in else def_sch)
    except ValueError:
        host, port, scheme = "", DEFAULT_OCR_PORT, "http"
    if host and is_builtin_ocr_host(host):
        host, scheme, changed = "", "http", True
    raw_mode = str(loaded_ocr.get("mode") or "").strip().lower()
    if raw_mode not in ("offline", "builtin", "builtin_cn", "custom"):
        mode, changed = ("custom" if host else "builtin"), True
    else:
        mode = raw_mode
    return {"mode": mode, "scheme": scheme, "host": host, "port": int(port), "autoIndex": auto_index}, changed


def get_ocr_public_config_dict(raw_ocr: Any) -> dict[str, Any]:
    ocr_cfg = raw_ocr if isinstance(raw_ocr, dict) else {}
    host = str(ocr_cfg.get("host") or "").strip()
    if host and is_builtin_ocr_host(host):
        host = ""
    port = int(ocr_cfg.get("port") or DEFAULT_OCR_PORT)
    scheme = "https" if str(ocr_cfg.get("scheme") or "").strip().lower() == "https" else "http"
    auto_index = bool(ocr_cfg.get("autoIndex", True))
    raw_mode = str(ocr_cfg.get("mode") or "").strip().lower()
    mode = raw_mode if raw_mode in ("offline", "builtin", "builtin_cn", "custom") else ("custom" if host else "builtin")
    has_builtin = has_builtin_ocr()
    if mode == "offline":
        configured = True
        status_text = "本地离线"
    elif mode == "builtin_cn":
        configured = bool(has_builtin)
        status_text = "真·官方中继"
    elif mode == "builtin":
        configured = bool(has_builtin)
        status_text = "官方中继"
    else:
        configured = bool(host)
        status_text = "自定义中继" if host else "未配置自定义中继"
    return {
        "mode": mode,
        "scheme": scheme,
        "hasBuiltinOcr": has_builtin,
        "host": host,
        "port": port,
        "autoIndex": auto_index,
        "configured": configured,
        "statusText": status_text,
    }


def normalize_ocr_config_for_save(
    cur_ocr_in: Any,
    *,
    host: str = "",
    port: int | str | None = None,
    auto_index: bool = True,
    mode: str = "",
    scheme: str = "",
) -> dict[str, Any]:
    cur_ocr = cur_ocr_in if isinstance(cur_ocr_in, dict) else {}
    cur_host = str(cur_ocr.get("host") or "").strip()
    if cur_host and is_builtin_ocr_host(cur_host):
        cur_host = ""
    cur_port = int(cur_ocr.get("port") or DEFAULT_OCR_PORT)
    cur_scheme = "https" if str(cur_ocr.get("scheme") or "").strip().lower() == "https" else "http"
    raw_host = str(host or "").strip()
    raw_mode = str(mode or "").strip().lower()
    req_scheme = str(scheme or "").strip().lower()
    if raw_mode == "":
        eff_mode = "custom" if raw_host else "builtin"
    elif raw_mode in ("offline", "builtin", "builtin_cn", "custom"):
        eff_mode = raw_mode
    else:
        raise ValueError("无效的中继模式")

    def _to_ep(h_str: str, p_val: Any, def_sch: str) -> ParsedOcrEndpoint:
        s_in = h_str
        if s_in and "://" not in s_in and def_sch == "https":
            fmt_h = f"[{s_in}]" if (":" in s_in and not s_in.startswith("[")) else s_in
            s_in = f"https://{fmt_h}"
        return parse_ocr_endpoint(s_in, p_val)

    if eff_mode in ("offline", "builtin", "builtin_cn"):
        if raw_host:
            try:
                ep = _to_ep(raw_host, port, req_scheme if req_scheme in ("http", "https") else "http")
                if is_builtin_ocr_host(ep.host):
                    saved_host, saved_port, saved_scheme = "", ep.port, "http"
                else:
                    saved_host, saved_port, saved_scheme = ep.host, ep.port, ep.scheme
            except ValueError:
                saved_host, saved_port, saved_scheme = cur_host, cur_port, cur_scheme
        elif raw_mode in ("offline", "builtin", "builtin_cn"):
            saved_host, saved_scheme = cur_host, cur_scheme
            if port in (None, "", 0, "0"):
                saved_port = cur_port
            else:
                try:
                    saved_port = _parse_port_value(port, DEFAULT_OCR_PORT)
                except ValueError:
                    saved_port = cur_port
        else:
            saved_host, saved_scheme = "", "http"
            saved_port = _parse_port_value(port, DEFAULT_OCR_PORT)
    else:
        if not raw_host:
            raise ValueError("请输入服务地址")
        def_sch = req_scheme if req_scheme in ("http", "https") else (cur_scheme if raw_host == cur_host else "http")
        ep = _to_ep(raw_host, port, def_sch)
        if is_builtin_ocr_host(ep.host):
            saved_host, saved_port, saved_scheme, eff_mode = "", ep.port, "http", "builtin"
        else:
            saved_host, saved_port, saved_scheme = ep.host, ep.port, ep.scheme

    return {
        "mode": eff_mode,
        "scheme": saved_scheme,
        "host": saved_host,
        "port": int(saved_port),
        "autoIndex": bool(auto_index),
    }
