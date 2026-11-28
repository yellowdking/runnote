"""Zero-dependency HTTP & HMAC-SHA256 client for OCR Hub (`runnote/ocr_client.py`)."""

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
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from typing import Any, NamedTuple

__all__ = [
    "ParsedOcrConfig",
    "build_hmac_headers",
    "decode_data_url",
    "make_tiny_png",
    "mask_api_key",
    "ocr_ping",
    "ocr_recognize_bytes",
    "ocr_recognize_data_url",
    "parse_ocr_config",
]

_KNOWN_ENDPOINT_SUFFIXES: tuple[str, ...] = (
    "/v1/ocr/batch",
    "/v1/ocr",
    "/v1/chat/completions",
    "/v1/models",
    "/v1/health",
    "/healthz",
    "/health",
    "/v1",
)

_SECRET_PARAM_NAMES = frozenset({"k", "key", "api_key", "apikey", "token"})
_USER_AGENT = "RunNote/1.1"


class ParsedOcrConfig(NamedTuple):
    """Normalized OCR service base URL and secret key."""

    endpoint: str
    api_key: str


def mask_api_key(api_key: str) -> str:
    """Return a masked display string without exposing secret key material."""
    clean = (api_key or "").strip()
    if not clean:
        return ""
    if len(clean) <= 8:
        return "••••••••"
    return f"{clean[:4]}••••{clean[-4:]}"


def _extract_kv_secret(raw_params: str) -> tuple[str, str]:
    """Extract secret parameter (`k`/`key`/`api_key`) without corrupting `+` signs."""
    if not raw_params:
        return "", ""
    kept: list[str] = []
    found_secret = ""
    for part in raw_params.split("&"):
        if not part:
            continue
        if "=" in part:
            k_raw, v_raw = part.split("=", 1)
            k_clean = urllib.parse.unquote(k_raw).strip().lower()
            if k_clean in _SECRET_PARAM_NAMES:
                val = urllib.parse.unquote(v_raw).strip()
                if val and not found_secret:
                    found_secret = val
                continue
        kept.append(part)
    return found_secret, "&".join(kept)


def parse_ocr_config(endpoint_or_uri: str, api_key: str = "") -> ParsedOcrConfig:
    """Parse & normalize endpoint URL or single-paste URI (`ocrhub://host:port#k=<key>`).

    Automatically strips `/v1/ocr` (or `/v1/...`) suffixes if the user pasted a full route.
    Raises `ValueError` if a non-empty endpoint is malformed.
    """
    raw = (endpoint_or_uri or "").strip()
    explicit_key = (api_key or "").strip()
    if not raw:
        return ParsedOcrConfig("", explicit_key)

    lower = raw.lower()
    if lower.startswith("ocrhub://"):
        raw = "http://" + raw[len("ocrhub://") :]
    elif lower.startswith("ocrhubs://"):
        raw = "https://" + raw[len("ocrhubs://") :]
    elif "://" not in raw:
        raw = "http://" + raw

    split = urllib.parse.urlsplit(raw)
    scheme = split.scheme.lower()
    if scheme not in ("http", "https") or not split.netloc or not split.hostname:
        raise ValueError("服务地址无效")

    try:
        port = split.port
    except ValueError as exc:
        raise ValueError("服务地址无效") from exc

    frag_secret, _ = _extract_kv_secret(split.fragment)
    query_secret, clean_query = _extract_kv_secret(split.query)
    uri_secret = frag_secret or query_secret
    resolved_key = explicit_key or uri_secret

    # Rebuild clean netloc without userinfo credentials if any
    host = split.hostname
    if ":" in host and not host.startswith("["):
        netloc = f"[{host}]"
    else:
        netloc = host
    if port is not None:
        netloc = f"{netloc}:{port}"

    path = re.sub(r"/+", "/", split.path or "").rstrip("/")
    path_lower = path.lower()
    for suffix in _KNOWN_ENDPOINT_SUFFIXES:
        if path_lower.endswith(suffix):
            path = path[: len(path) - len(suffix)].rstrip("/")
            break

    normalized = urllib.parse.urlunsplit((scheme, netloc, path, clean_query, ""))
    return ParsedOcrConfig(normalized.rstrip("/"), resolved_key)


def build_hmac_headers(
    api_key: str,
    method: str,
    path_with_query: str,
    body: bytes,
    *,
    timestamp: int | str | None = None,
    nonce: str | None = None,
) -> dict[str, str]:
    """Build `X-OCR-Timestamp`, `X-OCR-Nonce`, and `X-OCR-Signature` headers."""
    clean_key = (api_key or "").strip()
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
    return {
        "X-OCR-Timestamp": ts,
        "X-OCR-Nonce": nc,
        "X-OCR-Signature": sig,
    }


def make_tiny_png(width: int = 8, height: int = 8) -> bytes:
    """Create a valid miniature white RGB PNG using pure Python stdlib (`zlib` + `struct`)."""
    w = max(1, int(width))
    h = max(1, int(height))

    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    row = b"\x00" + (b"\xff\xff\xff" * w)
    idat = zlib.compress(row * h, level=6)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def decode_data_url(data_url: str) -> tuple[bytes, str]:
    """Decode a `data:image/...;base64,...` URI or raw Base64 string into `(bytes, mime)`."""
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
    """Execute HTTP request, bypassing system proxies for loopback/LAN addresses."""
    split = urllib.parse.urlsplit(req.full_url)
    no_proxy_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    if _is_local_or_private_host(split.hostname):
        return no_proxy_opener.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


def _map_http_error(code: int) -> dict[str, Any]:
    if code == 401:
        return {"ok": False, "error": "密钥校验失败", "code": "AUTH_FAILED"}
    if code == 403:
        return {"ok": False, "error": "访问被拒绝", "code": "FORBIDDEN"}
    if code == 404:
        return {"ok": False, "error": "识别接口不存在", "code": "NOT_FOUND"}
    if code == 413:
        return {"ok": False, "error": "图片体积过大", "code": "PAYLOAD_TOO_LARGE"}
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


def _build_signed_request(
    full_url: str,
    *,
    method: str,
    api_key: str,
    body: bytes = b"",
    headers: dict[str, str] | None = None,
) -> urllib.request.Request:
    split = urllib.parse.urlsplit(full_url)
    path_with_query = (split.path or "/") + (f"?{split.query}" if split.query else "")
    req_headers: dict[str, str] = {"User-Agent": _USER_AGENT}
    if headers:
        req_headers.update(headers)
    if api_key:
        req_headers.update(build_hmac_headers(api_key, method, path_with_query, body))
    data_arg = body if method.upper() not in ("GET", "HEAD") else None
    return urllib.request.Request(full_url, data=data_arg, headers=req_headers, method=method.upper())


def ocr_ping(endpoint: str, api_key: str = "", timeout: float = 8.0) -> dict[str, Any]:
    """Verify OCR service reachability AND HMAC signature / secret key validity.

    Returns `{"ok": True, "latencyMs": int, "statusText": "已连通 120ms"}` or minimalist error.
    """
    try:
        base_url, resolved_key = parse_ocr_config(endpoint, api_key)
    except ValueError:
        return {"ok": False, "error": "服务地址无效", "code": "INVALID_ENDPOINT"}

    if not base_url:
        return {"ok": False, "error": "未配置识别服务", "code": "NOT_CONFIGURED"}

    eff_timeout = max(1.0, float(timeout))
    t0 = time.perf_counter()

    # Step 1: Signed GET /v1/models validates reachability + HMAC key even on loopback, without
    # forcing idle ONNX weights to load into memory just for a settings connectivity check.
    models_url = f"{base_url}/v1/models"
    req = _build_signed_request(
        models_url,
        method="GET",
        api_key=resolved_key,
        body=b"",
        headers={"Accept": "application/json"},
    )
    try:
        with _open_url(req, timeout=eff_timeout) as resp:
            _ = resp.read(8192)
            ms = max(1, round((time.perf_counter() - t0) * 1000))
            return {"ok": True, "latencyMs": ms, "statusText": f"已连通 {ms}ms"}
    except urllib.error.HTTPError as exc:
        code = exc.code
        with contextlib.suppress(Exception):
            exc.close()
        if code not in (404, 405):
            return _map_http_error(code)
    except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
        return _map_network_error(exc)

    # Step 2: Fallback for minimal `/v1/ocr`-only servers that omit `/v1/models`
    t1 = time.perf_counter()
    tiny_png = make_tiny_png(8, 8)
    ocr_url = f"{base_url}/v1/ocr?format=text"
    fallback_req = _build_signed_request(
        ocr_url,
        method="POST",
        api_key=resolved_key,
        body=tiny_png,
        headers={"Content-Type": "image/png", "Accept": "text/plain"},
    )
    try:
        with _open_url(fallback_req, timeout=eff_timeout) as resp:
            _ = resp.read(8192)
            ms = max(1, round((time.perf_counter() - t1) * 1000))
            return {"ok": True, "latencyMs": ms, "statusText": f"已连通 {ms}ms"}
    except urllib.error.HTTPError as exc:
        code = exc.code
        with contextlib.suppress(Exception):
            exc.close()
        return _map_http_error(code)
    except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
        return _map_network_error(exc)


def ocr_recognize_bytes(
    image_bytes: bytes,
    mime: str = "image/png",
    *,
    endpoint: str,
    api_key: str = "",
    fmt: str = "text",
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Send raw image/PDF bytes to `/v1/ocr` with HMAC-SHA256 request signing."""
    try:
        base_url, resolved_key = parse_ocr_config(endpoint, api_key)
    except ValueError:
        return {"ok": False, "error": "服务地址无效", "code": "INVALID_ENDPOINT"}

    if not base_url:
        return {"ok": False, "error": "未配置识别服务", "code": "NOT_CONFIGURED"}

    if not isinstance(image_bytes, (bytes, bytearray, memoryview)) or len(image_bytes) == 0:
        return {"ok": False, "error": "图片数据无效", "code": "INVALID_IMAGE"}

    raw_body = bytes(image_bytes)
    fmt_clean = (fmt or "text").strip().lower()
    if fmt_clean not in ("text", "json", "markdown"):
        fmt_clean = "text"

    query = urllib.parse.urlencode({"format": fmt_clean})
    ocr_url = f"{base_url}/v1/ocr?{query}"
    content_type = (mime or "application/octet-stream").strip() or "application/octet-stream"
    accept = "application/json" if fmt_clean == "json" else "text/plain"

    req = _build_signed_request(
        ocr_url,
        method="POST",
        api_key=resolved_key,
        body=raw_body,
        headers={"Content-Type": content_type, "Accept": accept},
    )

    eff_timeout = max(1.0, float(timeout))
    t0 = time.perf_counter()
    try:
        with _open_url(req, timeout=eff_timeout) as resp:
            resp_bytes = resp.read()
            resp_ct = (resp.headers.get("Content-Type") or "").lower()
    except urllib.error.HTTPError as exc:
        code = exc.code
        with contextlib.suppress(Exception):
            exc.close()
        return _map_http_error(code)
    except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
        return _map_network_error(exc)

    elapsed_ms = max(1, round((time.perf_counter() - t0) * 1000))
    decoded_text = resp_bytes.decode("utf-8", errors="replace")

    if "application/json" in resp_ct or fmt_clean == "json":
        try:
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
        except json.JSONDecodeError:
            pass

    clean_text = decoded_text.replace("\r\n", "\n").strip()
    return {
        "ok": True,
        "text": clean_text,
        "elapsedMs": elapsed_ms,
    }


def ocr_recognize_data_url(
    data_url: str,
    *,
    endpoint: str,
    api_key: str = "",
    fmt: str = "text",
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Decode a Base64 data URL (e.g. from canvas/clipboard) and run signed OCR."""
    try:
        img_bytes, mime = decode_data_url(data_url)
    except ValueError:
        return {"ok": False, "error": "图片数据无效", "code": "INVALID_IMAGE"}

    return ocr_recognize_bytes(
        img_bytes,
        mime=mime,
        endpoint=endpoint,
        api_key=api_key,
        fmt=fmt,
        timeout=timeout,
    )
