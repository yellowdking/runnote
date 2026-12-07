"""Pure on-device local OCR client and image/PDF helpers for RunNote (`runnote/ocr_client.py`).

Routes 100% of image OCR, data-URL OCR, and PDF multi-zone OCR directly to the built-in
on-device engine (`runnote.domains.offline_ai`) with zero remote network calls.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import io
import json
import math
import re
import struct
import zlib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .qr_codec import verify_cn_relay_passcode

__all__ = [
    "DEFAULT_OCR_PORT",
    "MAX_OCR_FILE_BYTES",
    "MAX_OCR_UPLOAD_BYTES",
    "OcrClient",
    "OcrClientError",
    "clear_session_cache",
    "decode_data_url",
    "get_ocr_public_config_dict",
    "is_long_screenshot_bytes",
    "is_pdf_bytes",
    "make_tiny_png",
    "migrate_ocr_config_dict",
    "normalize_ocr_config_for_save",
    "ocr_ping",
    "ocr_recognize_bytes",
    "ocr_recognize_data_url",
    "ocr_recognize_zones_bytes",
    "parse_image_dimensions",
    "prepare_image_for_ocr",
    "recognize_pdf_zones",
    "redact_builtin_ocr",
    "verify_cn_relay_passcode",
]

DEFAULT_OCR_PORT = 0
MAX_OCR_UPLOAD_BYTES = 15 * 1024 * 1024
MAX_OCR_FILE_BYTES = MAX_OCR_UPLOAD_BYTES


class OcrClientError(RuntimeError):
    """Raised when an OCR operation fails."""

    def __init__(self, message: str, status_code: int = 0, *, code: str = "OCR_ERROR") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code


def clear_session_cache() -> None:
    """Compatibility no-op (no remote OCR session tickets exist in v4.4+)."""


def redact_builtin_ocr(text: str) -> str:
    """Compatibility pass-through (no built-in remote OCR endpoint exists in v4.4+)."""
    return str(text or "")


def is_pdf_bytes(data: Any) -> bool:
    """Return True when `data` begins with a PDF `%PDF-` header."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        return False
    raw = bytes(data[:1024])
    return raw.startswith(b"%PDF-")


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


def _parse_roi_tuple(roi: str | Sequence[int] | None) -> tuple[int, int, int, int] | None:
    if roi is None:
        return None
    if isinstance(roi, bool) or isinstance(roi, (bytes, bytearray)):
        raise ValueError("roi 参数无效")
    if isinstance(roi, Sequence) and not isinstance(roi, str):
        if len(roi) != 4 or any(isinstance(v, bool) for v in roi):
            raise ValueError("roi 参数无效")
        vals = tuple(int(v) for v in roi)
    else:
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
            vals = tuple(int(v) for v in parsed)
        else:
            parts = [p.strip() for p in text.split(",")]
            if len(parts) != 4:
                raise ValueError("roi 参数无效")
            vals = tuple(int(p) for p in parts)
    x, y, w, h = vals
    if w <= 0 or h <= 0 or x < 0 or y < 0:
        raise ValueError("roi 参数无效")
    return x, y, w, h


def _sniff_mime(raw: bytes, fallback: str = "image/png") -> str:
    if is_pdf_bytes(raw):
        return "application/pdf"
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if raw[:2] == b"\xff\xd8":
        return "image/jpeg"
    if raw[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if raw[:2] == b"BM":
        return "image/bmp"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    clean = (fallback or "").strip().lower()
    return clean or "image/png"


def prepare_image_for_ocr(
    image_bytes: bytes,
    mime: str = "image/png",
    *,
    roi: str | Sequence[int] | None = None,
) -> tuple[bytes, str]:
    """Validate size/header and optionally crop pixel `roi=(x, y, w, h)` locally before OCR."""
    if not isinstance(image_bytes, (bytes, bytearray, memoryview)) or len(image_bytes) == 0:
        raise ValueError("图片数据无效")
    raw = bytes(image_bytes)
    if len(raw) > MAX_OCR_UPLOAD_BYTES:
        raise ValueError("文件体积过大")
    eff_mime = _sniff_mime(raw, mime)
    roi_box = _parse_roi_tuple(roi)
    if roi_box is None or eff_mime == "application/pdf":
        return raw, eff_mime

    x, y, w, h = roi_box
    from PIL import Image, ImageOps  # type: ignore

    with Image.open(io.BytesIO(raw)) as im:
        im_up = ImageOps.exif_transpose(im)
        iw, ih = im_up.size
        x0 = max(0, min(iw - 1, x))
        y0 = max(0, min(ih - 1, y))
        x1 = max(x0 + 1, min(iw, x + w))
        y1 = max(y0 + 1, min(ih, y + h))
        cropped = im_up.crop((x0, y0, x1, y1)).convert("RGB")
        buf = io.BytesIO()
        cropped.save(buf, format="PNG")
        return buf.getvalue(), "image/png"


def ocr_ping(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
    """Probe the local on-device OCR engine."""
    from .domains.offline_ai import offline_ocr_ping

    return offline_ocr_ping()


def ocr_recognize_bytes(
    image_bytes: bytes,
    mime: str = "image/png",
    *,
    fmt: str = "text",
    roi: str | Sequence[int] | None = None,
    **_kwargs: Any,
) -> dict[str, Any]:
    """Recognize text from image or PDF bytes directly via the local on-device OCR engine."""
    if not isinstance(image_bytes, (bytes, bytearray, memoryview)) or len(image_bytes) == 0:
        return {"ok": False, "error": "图片数据无效", "code": "INVALID_IMAGE"}
    raw = bytes(image_bytes)
    if len(raw) > MAX_OCR_UPLOAD_BYTES:
        return {"ok": False, "error": "文件体积过大", "code": "PAYLOAD_TOO_LARGE"}

    try:
        prepared_bytes, eff_mime = prepare_image_for_ocr(raw, mime=mime, roi=roi)
    except ValueError as exc:
        msg = str(exc)
        if "体积过大" in msg:
            return {"ok": False, "error": "文件体积过大", "code": "PAYLOAD_TOO_LARGE"}
        return {"ok": False, "error": "图片格式不支持", "code": "BAD_REQUEST"}
    except Exception:
        return {"ok": False, "error": "图片格式不支持", "code": "BAD_REQUEST"}

    fmt_clean = (fmt or "text").strip().lower()
    if fmt_clean not in ("text", "json", "markdown"):
        fmt_clean = "text"

    from .domains.offline_ai import offline_ocr_recognize_bytes

    try:
        res = offline_ocr_recognize_bytes(prepared_bytes, mime_type=eff_mime, fmt=fmt_clean)
    except TypeError:
        res = offline_ocr_recognize_bytes(prepared_bytes, mime_type=eff_mime)
    if not isinstance(res, dict) or not res.get("ok"):
        return res if isinstance(res, dict) else {"ok": False, "error": "本地识别失败", "code": "OCR_ERROR"}
    return {**res, "format": fmt_clean}


def ocr_recognize_data_url(
    data_url: str,
    *,
    fmt: str = "text",
    **_kwargs: Any,
) -> dict[str, Any]:
    """Decode a Base64 data URL and recognize text locally via `ocr_recognize_bytes`."""
    try:
        img_bytes, mime = decode_data_url(data_url)
    except ValueError:
        return {"ok": False, "error": "图片数据无效", "code": "INVALID_IMAGE"}
    return ocr_recognize_bytes(img_bytes, mime=mime, fmt=fmt)


def _parse_zone_rect(val: Any):
    from .pdf_tools import NormalizedRect

    if val is None or val == "":
        return None
    if isinstance(val, bool) or isinstance(val, (bytes, bytearray)):
        raise ValueError("zone 参数无效")
    if isinstance(val, NormalizedRect):
        return val
    if isinstance(val, dict):
        rect = NormalizedRect.from_any(val)
        if rect is None:
            raise ValueError("zone 参数无效")
        return rect
    if isinstance(val, Sequence) and not isinstance(val, str):
        if len(val) != 4 or any(isinstance(v, bool) for v in val):
            raise ValueError("zone 参数无效")
        rect = NormalizedRect.from_any(tuple(float(v) for v in val))
        if rect is None:
            raise ValueError("zone 参数无效")
        return rect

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
            if len(parsed) != 4 or any(isinstance(v, bool) for v in parsed):
                raise ValueError("zone 参数无效")
            rect = NormalizedRect.from_any(tuple(float(v) for v in parsed))
            if rect is None:
                raise ValueError("zone 参数无效")
            return rect
        text = text.strip("[]")
    parts = [p for p in re.split(r"[\s,_]+", text) if p]
    if len(parts) != 4:
        raise ValueError("zone 参数无效")
    nums = tuple(float(p) for p in parts)
    if not all(math.isfinite(n) for n in nums):
        raise ValueError("zone 参数无效")
    rect = NormalizedRect.from_any(nums)
    if rect is None:
        raise ValueError("zone 参数无效")
    return rect


def recognize_pdf_zones(
    payload_bytes: bytes,
    mime: str = "application/pdf",
    *,
    pages: str = "",
    page_spec: str = "",
    z_main: Any = None,
    z_header: Any = None,
    z_footer: Any = None,
    main: Any = None,
    header: Any = None,
    footer: Any = None,
    mirror: bool = False,
    mirror_even: bool = False,
    include_markdown: bool = True,
    **_kwargs: Any,
) -> dict[str, Any]:
    """Render requested PDF pages locally via `pypdfium2`, crop `(x, y, w, h)` zones, and run local OCR."""
    del mime
    if not isinstance(payload_bytes, (bytes, bytearray, memoryview)) or len(payload_bytes) == 0:
        return {"ok": False, "error": "文件数据无效", "code": "INVALID_IMAGE"}
    raw_pdf = bytes(payload_bytes)
    if not is_pdf_bytes(raw_pdf):
        return {"ok": False, "error": "PDF 格式无效", "code": "BAD_REQUEST"}

    try:
        r_main = _parse_zone_rect(z_main if z_main not in (None, "") else main)
        r_header = _parse_zone_rect(z_header if z_header not in (None, "") else header)
        r_footer = _parse_zone_rect(z_footer if z_footer not in (None, "") else footer)
    except (ValueError, TypeError):
        return {"ok": False, "error": "区域参数无效", "code": "BAD_REQUEST"}

    if r_main is None and r_header is None and r_footer is None:
        return {"ok": False, "error": "请至少启用一个识图区域", "code": "INVALID_ARGUMENT"}

    from .pdf_tools import PdfSessionManager

    mgr = PdfSessionManager()
    session_id = ""
    try:
        info = mgr.open_bytes(raw_pdf, file_name="document.pdf")
        session_id = str(info["sessionId"])
        eff_spec = str(page_spec or pages or "").strip()
        res = mgr.recognize_zones(
            session_id,
            z_main=r_main,
            z_header=r_header,
            z_footer=r_footer,
            mirror_even=bool(mirror_even or mirror),
            page_spec=eff_spec,
        )
    except ValueError as exc:
        return {"ok": False, "error": str(exc), "code": "INVALID_ARGUMENT"}
    except Exception as exc:
        return {"ok": False, "error": f"本地识别失败：{exc}", "code": "OCR_ERROR"}
    finally:
        if session_id:
            mgr.close_session(session_id)

    if not res.get("ok"):
        return res

    merged = res.get("merged") if isinstance(res.get("merged"), dict) else {}
    top_text = str(merged.get("text") or "")
    top_md = str(merged.get("markdown") or top_text) if include_markdown else top_text
    return {
        **res,
        "text": top_text,
        "markdown": top_md,
        "zones": {
            "main": res.get("main", {}),
            "header": res.get("header", {}),
            "footer": res.get("footer", {}),
        },
    }


ocr_recognize_zones_bytes = recognize_pdf_zones


class OcrClient:
    """Pure-local on-device OCR client delegating directly to `runnote.domains.offline_ai`."""

    def __init__(self, *_args: Any, timeout: float = 30.0, **_kwargs: Any) -> None:
        self.timeout = max(1.0, float(timeout))

    def ping(self, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return ocr_ping()

    def recognize_bytes(
        self,
        data: bytes,
        mime: str = "image/png",
        *,
        fmt: str = "text",
        roi: str | Sequence[int] | None = None,
        **_kwargs: Any,
    ) -> dict[str, Any]:
        return ocr_recognize_bytes(data, mime=mime, fmt=fmt, roi=roi)

    def recognize_data_url(
        self,
        data_url: str,
        *,
        fmt: str = "text",
        **_kwargs: Any,
    ) -> dict[str, Any]:
        return ocr_recognize_data_url(data_url, fmt=fmt)

    def recognize_file(
        self,
        path: str | Path,
        *,
        fmt: str = "text",
        roi: str | Sequence[int] | None = None,
        **_kwargs: Any,
    ) -> dict[str, Any]:
        file_path = Path(path)
        data = file_path.read_bytes()
        mime = "application/pdf" if is_pdf_bytes(data) else _sniff_mime(data, "image/png")
        return self.recognize_bytes(data, mime=mime, fmt=fmt, roi=roi)

    def recognize_pdf_zones(self, pdf_bytes: bytes, **kwargs: Any) -> dict[str, Any]:
        return recognize_pdf_zones(pdf_bytes, **kwargs)


def migrate_ocr_config_dict(loaded_ocr: Any) -> tuple[dict[str, Any], bool]:
    """Normalize any legacy `ocr` config dict to `{'mode': 'offline', 'autoIndex': bool}`."""
    if not isinstance(loaded_ocr, dict):
        return {"mode": "offline", "autoIndex": True}, True
    auto_index = bool(loaded_ocr.get("autoIndex", True))
    normalized = {"mode": "offline", "autoIndex": auto_index}
    return normalized, (loaded_ocr != normalized)


def get_ocr_public_config_dict(raw_ocr: Any = None) -> dict[str, Any]:
    """Return minimalist public OCR config (always pure local `offline` & `configured=True`)."""
    auto_index = bool(raw_ocr.get("autoIndex", True)) if isinstance(raw_ocr, dict) else True
    return {
        "mode": "offline",
        "autoIndex": auto_index,
        "configured": True,
        "statusText": "已就绪",
    }


def normalize_ocr_config_for_save(
    cur_ocr_in: Any = None,
    *,
    auto_index: bool | None = None,
    **_kwargs: Any,
) -> dict[str, Any]:
    """Persist pure-local OCR config keeping only `mode='offline'` and `autoIndex`."""
    if auto_index is None:
        eff_auto = bool(cur_ocr_in.get("autoIndex", True)) if isinstance(cur_ocr_in, dict) else True
    else:
        eff_auto = bool(auto_index)
    return {"mode": "offline", "autoIndex": eff_auto}
