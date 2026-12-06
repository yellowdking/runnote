"""Thread-safe sanitized diagnostic ring buffer (`runnote/domains/diag.py`)."""

from __future__ import annotations

import base64
import collections
import contextlib
import json
import platform
import re
import sys
import threading
from datetime import datetime, timezone
from typing import Any

from .. import __version__

VALID_DIAG_DOMAINS: frozenset[str] = frozenset({
    "VAULT",
    "NOTE",
    "DOC",
    "VOICE",
    "OCR",
    "SYNC",
    "LAN",
    "UI",
})

_DATA_URL_RE = re.compile(r"data:[A-Za-z0-9.+/-]+(?:;[A-Za-z0-9=._+-]+)*,[^\s\"'<>]+", re.IGNORECASE)
_SYNCTOOL_URI_RE = re.compile(r"synctool://[^\s\"'<>]+", re.IGNORECASE)
_SECRET_KV_RE = re.compile(
    r"((?:password|passcode|secret|token|authorization|ticket|signature|api[_-]?key|[#?&](?:k|s))\s*[:=]\s*)(?:Bearer\s+)?[^\s&\"'<>#,;]+",
    re.IGNORECASE,
)
_BEARER_RE = re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]+=*", re.IGNORECASE)
_WIN_PATH_RE = re.compile(r"\b[A-Za-z]:[\\/][^\s\"'<>|]+")
_UNC_PATH_RE = re.compile(r"\\\\[A-Za-z0-9._$-]+\\[^\s\"'<>|]+")
_POSIX_PATH_RE = re.compile(r"(?<![A-Za-z0-9_:])/(?:Users|home|var|tmp|private|opt|etc|Volumes|mnt|root)/[^\s\"'<>|]+")
_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}(?::\d{1,5})?\b")
_IPV6_BRACKET_RE = re.compile(r"\[[[0-9a-fA-F:]{2,45}\](?::\d{1,5})?".replace("[[", "["))
_IPV6_COLON_RE = re.compile(r"\b(?:[0-9a-fA-F]{1,4}:){2,7}[0-9a-fA-F]{1,4}\b")
_LONG_HEX_RE = re.compile(r"\b[a-fA-F0-9]{32,}\b")
_WS_RE = re.compile(r"\s+")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def sanitize_diag_text(raw: Any, *, max_len: int = 200) -> str:
    """Strip file paths, IP addresses, relay secrets, data URLs, and long hashes from diagnostic text."""
    text = str(raw or "")
    if not text:
        return ""

    if "." in text or ":" in text or "#" in text:
        with contextlib.suppress(Exception):
            from ..qr_codec import redact_secrets

            text = redact_secrets(text)
        with contextlib.suppress(Exception):
            from ..ocr_client import redact_builtin_ocr

            text = redact_builtin_ocr(text)
        with contextlib.suppress(Exception):
            from ..voice_client import redact_builtin_voice

            text = redact_builtin_voice(text)

    text = _DATA_URL_RE.sub("[DATA_URL]", text)
    text = _SYNCTOOL_URI_RE.sub("synctool://[REDACTED]", text)
    text = _BEARER_RE.sub("Bearer [REDACTED]", text)
    text = _SECRET_KV_RE.sub(r"\1[REDACTED]", text)
    text = _WIN_PATH_RE.sub("[PATH]", text)
    text = _UNC_PATH_RE.sub("[PATH]", text)
    text = _POSIX_PATH_RE.sub("[PATH]", text)
    text = _IPV6_BRACKET_RE.sub("[IP]", text)
    text = _IPV6_COLON_RE.sub("[IP]", text)
    text = _IPV4_RE.sub("[IP]", text)
    text = _LONG_HEX_RE.sub("[HASH]", text)
    text = _WS_RE.sub(" ", text).strip()
    if max_len > 0 and len(text) > max_len:
        return text[: max_len - 1] + "…"
    return text


def _sanitize_value(obj: Any) -> Any:
    if isinstance(obj, str):
        return sanitize_diag_text(obj, max_len=200)
    if isinstance(obj, (bool, int, float)) or obj is None:
        return obj
    if isinstance(obj, dict):
        return {str(k)[:64]: _sanitize_value(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_sanitize_value(x) for x in obj]
    return sanitize_diag_text(str(obj), max_len=200)


def normalize_domain_and_code(domain: str, code: str) -> tuple[str, str]:
    raw_dom = str(domain or "UI").strip().upper().rstrip("-")
    norm_dom = raw_dom if raw_dom in VALID_DIAG_DOMAINS else "UI"
    raw_code = re.sub(r"[^A-Z0-9_-]", "_", str(code or "EVENT").strip().upper()) or "EVENT"
    prefix = f"{norm_dom}-"
    if raw_code.startswith(prefix):
        norm_code = raw_code
    else:
        for known in VALID_DIAG_DOMAINS:
            if raw_code.startswith(f"{known}-"):
                return known, raw_code
        norm_code = f"{prefix}{raw_code}"
    return norm_dom, norm_code[:64]


class DiagLogger:
    """Thread-safe bounded diagnostic event ring buffer (default 200 entries)."""

    def __init__(self, max_entries: int = 200) -> None:
        self._max_entries = max(1, int(max_entries))
        self._lock = threading.RLock()
        self._buf: collections.deque[dict[str, Any]] = collections.deque(maxlen=self._max_entries)
        self._seq: int = 0

    @property
    def max_entries(self) -> int:
        return self._max_entries

    def record(
        self,
        domain: str,
        code: str,
        stage: str,
        *,
        ok: bool = True,
        duration_ms: int | float = 0,
        detail: str = "",
    ) -> dict[str, Any]:
        norm_dom, norm_code = normalize_domain_and_code(domain, code)
        clean_stage = re.sub(r"\s+", "_", str(stage or "op").strip())[:64] or "op"
        clean_detail = sanitize_diag_text(detail, max_len=200)
        dur = max(0, int(round(float(duration_ms or 0))))
        with self._lock:
            self._seq += 1
            entry: dict[str, Any] = {
                "seq": self._seq,
                "ts": _utc_now_iso(),
                "domain": norm_dom,
                "code": norm_code,
                "stage": clean_stage,
                "ok": bool(ok),
                "durationMs": dur,
                "detail": clean_detail,
            }
            self._buf.append(entry)
            return dict(entry)

    def entries(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._buf]

    def clear(self) -> None:
        with self._lock:
            self._buf.clear()
            self._seq = 0

    def export_report(
        self,
        app_version: str = "",
        *,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        items = self.entries()
        by_domain: dict[str, int] = {}
        error_count = 0
        for item in items:
            dom = str(item.get("domain") or "UI")
            by_domain[dom] = by_domain.get(dom, 0) + 1
            if not item.get("ok", True):
                error_count += 1
        report: dict[str, Any] = {
            "schema": "runnote.diag.v1",
            "appVersion": sanitize_diag_text(app_version or __version__, max_len=32),
            "exportedAt": _utc_now_iso(),
            "platform": sys.platform,
            "pythonVersion": platform.python_version(),
            "maxEntries": self._max_entries,
            "count": len(items),
            "summary": {
                "total": len(items),
                "errors": error_count,
                "byDomain": by_domain,
            },
            "entries": items,
        }
        if isinstance(extra, dict) and extra:
            report["runtime"] = _sanitize_value(extra)
        return report

    def export_json(
        self,
        app_version: str = "",
        *,
        extra: dict[str, Any] | None = None,
    ) -> str:
        return json.dumps(self.export_report(app_version, extra=extra), ensure_ascii=False, indent=2)


def _err(message: str, code: str | None = None, **extra: Any) -> dict[str, Any]:
    res: dict[str, Any] = {"ok": False, "error": message}
    if code:
        res["code"] = code
    res.update(extra)
    return res


def _decode_data_url(data_url: str) -> tuple[bytes, str]:
    raw = (data_url or "").strip()
    if not raw:
        raise ValueError("图片数据为空")
    mime = "image/png"
    b64_part = raw
    if raw.startswith("data:"):
        header, sep, body = raw.partition(",")
        if not sep:
            raise ValueError("图片数据格式无效")
        b64_part = body
        if ";base64" in header:
            mime = header[5:].split(";")[0] or mime
    return base64.b64decode(b64_part), mime


diag_logger = DiagLogger(max_entries=200)
