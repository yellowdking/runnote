#!/usr/bin/env python3
"""RunNote temporary web share server (v2: RAM-cached manifests + 64KB streamed disk blobs + HTTP Range)."""

from __future__ import annotations

import collections
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

BIND_HOST = os.environ.get("SHARE_BIND", "127.0.0.1")
BIND_PORT = int(os.environ.get("SHARE_PORT", "8788"))
DATA_DIR = Path(os.environ.get("SHARE_DATA_DIR", "/opt/runnote-share/data"))
PUBLIC_BASE = os.environ.get("SHARE_PUBLIC_BASE", "https://share.example.com").rstrip("/")
UPLOAD_TOKEN = os.environ.get("SHARE_UPLOAD_TOKEN", "").strip()

MAX_MANIFEST_BYTES = int(os.environ.get("SHARE_MAX_MANIFEST_BYTES", str(2 * 1024 * 1024)))
MAX_BLOB_BYTES = int(os.environ.get("SHARE_MAX_BLOB_BYTES", str(200 * 1024 * 1024)))
MAX_SHARE_BYTES = int(os.environ.get("SHARE_MAX_SHARE_BYTES", str(300 * 1024 * 1024)))
MAX_CHUNK_BYTES = int(os.environ.get("SHARE_MAX_CHUNK_BYTES", str(16 * 1024 * 1024)))
MAX_STORAGE_BYTES = int(os.environ.get("SHARE_MAX_STORAGE_BYTES", str(2 * 1024 * 1024 * 1024)))
MAX_BLOBS_PER_SHARE = 64

MEM_CACHE_MAX_BYTES = int(os.environ.get("SHARE_MEM_CACHE_BYTES", str(16 * 1024 * 1024)))
MEM_CACHE_ITEM_CAP = 512 * 1024
BURN_GRACE_SEC = int(os.environ.get("SHARE_BURN_GRACE_SEC", "600"))
STAGING_TTL_SEC = 900
STREAM_BUF_SIZE = 65536

MIN_TTL = int(os.environ.get("SHARE_MIN_TTL", "300"))
MAX_TTL = int(os.environ.get("SHARE_MAX_TTL", str(7 * 86400)))
DEFAULT_TTL = int(os.environ.get("SHARE_DEFAULT_TTL", "86400"))

VIEWER_PATH = Path(__file__).resolve().parent / "viewer.html"
SHARE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,32}$")
BLOB_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,24}$")
HEX64_RE = re.compile(r"^[a-f0-9]{64}$")
RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")

SAFE_INLINE_MIMES = frozenset({
    "image/png",
    "image/jpeg",
    "image/jpg",
    "image/webp",
    "image/gif",
    "video/mp4",
    "video/webm",
    "video/quicktime",
    "audio/mpeg",
    "audio/mp4",
    "audio/webm",
    "audio/ogg",
    "audio/wav",
    "audio/aac",
    "audio/x-m4a",
    "audio/flac",
    "application/pdf",
})

STORE_LOCK = threading.RLock()
RATE_LOCK = threading.Lock()
RATE_BUCKETS: dict[str, collections.deque[float]] = {}
RATE_LIMIT_MAX = 120
RATE_LIMIT_WINDOW = 600.0

CACHE_LOCK = threading.Lock()
MANIFEST_CACHE: collections.OrderedDict[str, bytes] = collections.OrderedDict()
MANIFEST_CACHE_BYTES = 0

VIEWER_HTML = b""

INDEX_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow"><title>润记</title>
<style>body{margin:0;min-height:100vh;display:grid;place-items:center;font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;background:#faf9f6;color:#2c3531}@media(prefers-color-scheme:dark){body{background:#15171a;color:#e5e7eb}}.box{text-align:center;padding:32px}h1{font-size:20px;font-weight:600;margin:0 0 8px}p{font-size:14px;opacity:.65;margin:0}</style>
</head><body><div class="box"><h1>润记</h1><p>请通过完整分享链接访问笔记</p></div></body></html>
""".encode("utf-8")


def _load_viewer() -> bytes:
    if VIEWER_PATH.is_file():
        return VIEWER_PATH.read_bytes()
    return b"<!doctype html><html><body>viewer missing</body></html>"


def _sha256_ascii(text: str) -> str:
    return hashlib.sha256(text.encode("ascii", errors="ignore")).hexdigest()


def _share_dir(sid: str) -> Path:
    return DATA_DIR / sid


def _meta_path(sid: str) -> Path:
    return DATA_DIR / sid / "meta.json"


def _manifest_path(sid: str) -> Path:
    return DATA_DIR / sid / "manifest.bin"


def _blob_path(sid: str, bid: str) -> Path:
    return DATA_DIR / sid / f"b_{bid}.bin"


def _cache_get(sid: str) -> bytes | None:
    with CACHE_LOCK:
        val = MANIFEST_CACHE.get(sid)
        if val is not None:
            MANIFEST_CACHE.move_to_end(sid)
        return val


def _cache_put(sid: str, data: bytes) -> None:
    global MANIFEST_CACHE_BYTES
    if len(data) > MEM_CACHE_ITEM_CAP or MEM_CACHE_MAX_BYTES <= 0:
        return
    with CACHE_LOCK:
        old = MANIFEST_CACHE.pop(sid, None)
        if old is not None:
            MANIFEST_CACHE_BYTES -= len(old)
        MANIFEST_CACHE[sid] = data
        MANIFEST_CACHE_BYTES += len(data)
        while MANIFEST_CACHE_BYTES > MEM_CACHE_MAX_BYTES and MANIFEST_CACHE:
            _, evicted = MANIFEST_CACHE.popitem(last=False)
            MANIFEST_CACHE_BYTES -= len(evicted)


def _cache_evict(sid: str) -> None:
    global MANIFEST_CACHE_BYTES
    with CACHE_LOCK:
        old = MANIFEST_CACHE.pop(sid, None)
        if old is not None:
            MANIFEST_CACHE_BYTES -= len(old)


def _delete_share_dir(sid: str) -> None:
    _cache_evict(sid)
    d = _share_dir(sid)
    if d.exists():
        shutil.rmtree(d, ignore_errors=True)


def _write_atomic(path: Path, data: bytes) -> None:
    tmp = path.parent / f".{path.name}.{secrets.token_hex(6)}.tmp"
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        view = memoryview(data)
        written = 0
        while written < len(view):
            n = os.write(fd, view[written:])
            if n <= 0:
                raise OSError("short write")
            written += n
    finally:
        os.close(fd)
    os.replace(str(tmp), str(path))


def _load_meta(sid: str) -> dict[str, Any] | None:
    mp = _meta_path(sid)
    if not mp.is_file():
        return None
    try:
        obj = json.loads(mp.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def _save_meta(sid: str, meta: dict[str, Any]) -> None:
    _write_atomic(_meta_path(sid), json.dumps(meta, separators=(",", ":")).encode("utf-8"))


def _is_share_expired_meta(meta: dict[str, Any], now: int) -> bool:
    state = str(meta.get("state") or "")
    if state == "staging":
        return int(meta.get("createdAt") or 0) + STAGING_TTL_SEC <= now
    if meta.get("burned"):
        grace = int(meta.get("burnGraceUntil") or 0)
        return grace <= now
    return int(meta.get("expiresAt") or 0) <= now


def _reap_expired_locked(now: int | None = None) -> int:
    ts = int(time.time()) if now is None else now
    removed = 0
    if not DATA_DIR.is_dir():
        return 0
    for entry in list(DATA_DIR.iterdir()):
        if entry.is_file():
            # Remove any stale loose/legacy v1 files
            try:
                entry.unlink(missing_ok=True)
                removed += 1
            except OSError:
                pass
            continue
        if not entry.is_dir():
            continue
        sid = entry.name
        meta = _load_meta(sid)
        if meta is None or _is_share_expired_meta(meta, ts):
            _delete_share_dir(sid)
            removed += 1
    return removed


def _current_storage_bytes_locked() -> int:
    total = 0
    if not DATA_DIR.is_dir():
        return 0
    for entry in DATA_DIR.iterdir():
        if not entry.is_dir():
            continue
        meta = _load_meta(entry.name)
        if meta is not None:
            total += int(meta.get("declaredBytes") or 0)
        else:
            for f in entry.rglob("*"):
                if f.is_file():
                    try:
                        total += f.stat().st_size
                    except OSError:
                        pass
    return total


def _reaper_loop() -> None:
    while True:
        time.sleep(120)
        with STORE_LOCK:
            _reap_expired_locked()


def _check_rate_limit(ip: str) -> bool:
    now = time.monotonic()
    with RATE_LOCK:
        dq = RATE_BUCKETS.get(ip)
        if dq is None:
            dq = collections.deque()
            RATE_BUCKETS[ip] = dq
        cutoff = now - RATE_LIMIT_WINDOW
        while dq and dq[0] < cutoff:
            dq.popleft()
        if len(dq) >= RATE_LIMIT_MAX:
            return False
        dq.append(now)
        if len(RATE_BUCKETS) > 4096:
            stale = [k for k, v in RATE_BUCKETS.items() if not v or v[-1] < cutoff]
            for k in stale:
                RATE_BUCKETS.pop(k, None)
        return True


def _sanitize_filename(name: str) -> str:
    clean = re.sub(r'[\x00-\x1f\x7f/\\:*?"<>|]+', "_", (name or "file").strip()).strip("._ ")
    return (clean or "file")[:120]


def _content_disposition(disposition: str, filename: str) -> str:
    safe = _sanitize_filename(filename)
    ascii_fallback = re.sub(r"[^A-Za-z0-9._-]", "_", safe) or "file"
    utf8_encoded = quote(safe, safe="")
    return f'{disposition}; filename="{ascii_fallback}"; filename*=UTF-8\'\'{utf8_encoded}'


def _parse_range_header(header_val: str, file_size: int) -> tuple[int, int] | None | str:
    """Returns None (no range), 'invalid' (416), or (start, end) inclusive."""
    raw = (header_val or "").strip()
    if not raw:
        return None
    m = RANGE_RE.match(raw)
    if not m or file_size <= 0:
        return "invalid"
    start_s, end_s = m.group(1), m.group(2)
    if not start_s and not end_s:
        return "invalid"
    if not start_s:
        suffix = int(end_s)
        if suffix <= 0:
            return "invalid"
        start = max(0, file_size - suffix)
        end = file_size - 1
    else:
        start = int(start_s)
        end = int(end_s) if end_s else (file_size - 1)
        if start >= file_size:
            return "invalid"
        end = min(end, file_size - 1)
        if end < start:
            return "invalid"
    return (start, end)


class ShareHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "RunNoteShare/2"

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write(f"[share] {self.address_string()} - {fmt % args}\n")

    def _client_ip(self) -> str:
        xff = self.headers.get("X-Forwarded-For") or ""
        if xff:
            return xff.split(",")[0].strip()
        return self.client_address[0] if self.client_address else "unknown"

    def _check_auth(self) -> bool:
        if not UPLOAD_TOKEN:
            return False
        auth = (self.headers.get("Authorization") or "").strip()
        if not auth.startswith("Bearer "):
            return False
        return hmac.compare_digest(auth[7:].strip(), UPLOAD_TOKEN)

    def _send_common_headers(self, *, extra_csp: str | None = None) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, private")
        self.send_header("X-Robots-Tag", "noindex, nofollow")
        if extra_csp:
            self.send_header("Content-Security-Policy", extra_csp)

    def _send_bytes(
        self,
        status: int,
        data: bytes,
        content_type: str,
        *,
        extra_headers: dict[str, str] | None = None,
        head_only: bool = False,
    ) -> None:
        self.send_response(status)
        self._send_common_headers()
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        if not head_only and data:
            self.wfile.write(data)

    def _send_json(self, status: int, obj: dict[str, Any]) -> None:
        raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._send_bytes(status, raw, "application/json; charset=utf-8")

    def _read_exact_json(self, max_len: int) -> dict[str, Any] | None:
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "INVALID_LENGTH"})
            return None
        if length <= 0 or length > max_len:
            self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"ok": False, "error": "PAYLOAD_TOO_LARGE"})
            return None
        try:
            obj = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "INVALID_JSON"})
            return None
        if not isinstance(obj, dict):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "INVALID_JSON"})
            return None
        return obj

    def do_HEAD(self) -> None:
        self._dispatch_get(head_only=True)

    def do_GET(self) -> None:
        self._dispatch_get(head_only=False)

    def _dispatch_get(self, *, head_only: bool) -> None:
        parts = urlsplit(self.path)
        path = parts.path
        if path in ("/", ""):
            self._send_bytes(HTTPStatus.OK, INDEX_HTML, "text/html; charset=utf-8", head_only=head_only)
            return
        if path in ("/healthz", "/health"):
            raw = b'{"ok":true,"v":2}'
            self._send_bytes(HTTPStatus.OK, raw, "application/json; charset=utf-8", head_only=head_only)
            return
        if path.startswith("/s/"):
            sid = path[3:].strip("/")
            if SHARE_ID_RE.match(sid):
                self._send_bytes(HTTPStatus.OK, VIEWER_HTML, "text/html; charset=utf-8", head_only=head_only)
                return
            self._send_bytes(HTTPStatus.NOT_FOUND, b"Not Found", "text/plain; charset=utf-8", head_only=head_only)
            return
        if path.startswith("/api/v1/shares/"):
            rest = path[len("/api/v1/shares/"):]
            segs = [s for s in rest.split("/") if s]
            if len(segs) == 1 and SHARE_ID_RE.match(segs[0]) and not head_only:
                self._handle_get_manifest(segs[0])
                return
            if len(segs) == 3 and segs[1] == "blobs" and SHARE_ID_RE.match(segs[0]) and BLOB_ID_RE.match(segs[2]):
                qs = parse_qs(parts.query, keep_blank_values=False)
                self._handle_get_blob(segs[0], segs[2], qs, head_only=head_only)
                return
        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "NOT_FOUND"})

    def do_POST(self) -> None:
        path = urlsplit(self.path).path.rstrip("/")
        if path == "/api/v1/shares/init":
            self._handle_init_share()
            return
        if path == "/api/v1/shares/status":
            self._handle_status_batch()
            return
        if path.startswith("/api/v1/shares/") and path.endswith("/commit"):
            inner = path[len("/api/v1/shares/"):-len("/commit")].strip("/")
            if SHARE_ID_RE.match(inner):
                self._handle_commit_share(inner)
                return
        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "NOT_FOUND"})

    def do_PUT(self) -> None:
        parts = urlsplit(self.path)
        path = parts.path
        if path.startswith("/api/v1/shares/"):
            rest = path[len("/api/v1/shares/"):]
            segs = [s for s in rest.split("/") if s]
            if len(segs) == 3 and segs[1] == "blobs" and SHARE_ID_RE.match(segs[0]) and BLOB_ID_RE.match(segs[2]):
                qs = parse_qs(parts.query, keep_blank_values=False)
                self._handle_upload_blob_chunk(segs[0], segs[2], qs)
                return
        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "NOT_FOUND"})

    def do_DELETE(self) -> None:
        path = urlsplit(self.path).path
        if path.startswith("/api/v1/shares/"):
            sid = path[len("/api/v1/shares/"):].strip("/")
            if SHARE_ID_RE.match(sid):
                self._handle_delete_share(sid)
                return
        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "NOT_FOUND"})

    # ---------- Upload lifecycle: init -> put blob chunks -> commit ----------

    def _handle_init_share(self) -> None:
        if not self._check_auth():
            self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "UNAUTHORIZED"})
            return
        if not _check_rate_limit(self._client_ip()):
            self._send_json(HTTPStatus.TOO_MANY_REQUESTS, {"ok": False, "error": "RATE_LIMITED"})
            return
        body = self._read_exact_json(256 * 1024)
        if body is None:
            return

        try:
            ttl = int(body.get("ttl") or DEFAULT_TTL)
        except (TypeError, ValueError):
            ttl = DEFAULT_TTL
        ttl = max(MIN_TTL, min(MAX_TTL, ttl))

        try:
            max_views = int(body.get("maxViews") or 0)
        except (TypeError, ValueError):
            max_views = 0
        max_views = max(0, min(100, max_views))

        raw_blobs = body.get("blobs") if isinstance(body.get("blobs"), list) else []
        if len(raw_blobs) > MAX_BLOBS_PER_SHARE:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "TOO_MANY_BLOBS"})
            return

        blobs_meta: dict[str, dict[str, Any]] = {}
        total_blob_bytes = 0
        for item in raw_blobs:
            if not isinstance(item, dict):
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "INVALID_BLOB"})
                return
            bid = str(item.get("id") or "").strip()
            mode = str(item.get("mode") or "e2ee").strip().lower()
            mime = str(item.get("mime") or "application/octet-stream").split(";")[0].strip().lower()[:96]
            name = _sanitize_filename(str(item.get("name") or "file"))
            tok_hash = str(item.get("tokenHash") or "").strip().lower()
            try:
                size = int(item.get("size") or 0)
            except (TypeError, ValueError):
                size = 0
            if (
                not BLOB_ID_RE.match(bid)
                or bid in blobs_meta
                or mode not in ("e2ee", "direct")
                or not HEX64_RE.match(tok_hash)
                or size <= 0
            ):
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "INVALID_BLOB"})
                return
            if size > MAX_BLOB_BYTES:
                self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"ok": False, "error": "BLOB_TOO_LARGE"})
                return
            total_blob_bytes += size
            if total_blob_bytes > MAX_SHARE_BYTES:
                self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"ok": False, "error": "SHARE_TOO_LARGE"})
                return
            blobs_meta[bid] = {
                "size": size,
                "received": 0,
                "mode": mode,
                "mime": mime or "application/octet-stream",
                "name": name,
                "tokenHash": tok_hash,
            }

        now = int(time.time())
        expires_at = now + ttl
        sid = secrets.token_urlsafe(10).rstrip("=")
        upload_id = secrets.token_urlsafe(24).rstrip("=")
        delete_token = secrets.token_urlsafe(24).rstrip("=")

        with STORE_LOCK:
            _reap_expired_locked(now)
            if _current_storage_bytes_locked() + total_blob_bytes + MAX_MANIFEST_BYTES > MAX_STORAGE_BYTES:
                self._send_json(HTTPStatus.INSUFFICIENT_STORAGE, {"ok": False, "error": "STORAGE_FULL"})
                return
            sdir = _share_dir(sid)
            sdir.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(sdir, 0o700)
            except OSError:
                pass
            meta = {
                "v": 2,
                "state": "staging",
                "uploadHash": _sha256_ascii(upload_id),
                "deleteHash": _sha256_ascii(delete_token),
                "createdAt": now,
                "expiresAt": expires_at,
                "maxViews": max_views,
                "views": 0,
                "burned": False,
                "burnGraceUntil": 0,
                "sessionHash": "",
                "declaredBytes": total_blob_bytes,
                "blobs": blobs_meta,
            }
            _save_meta(sid, meta)

        self._send_json(
            HTTPStatus.OK,
            {
                "ok": True,
                "id": sid,
                "uploadId": upload_id,
                "deleteToken": delete_token,
                "expiresAt": expires_at,
                "url": f"{PUBLIC_BASE}/s/{sid}",
            },
        )

    def _handle_upload_blob_chunk(self, sid: str, bid: str, qs: dict[str, list[str]]) -> None:
        if not self._check_auth():
            self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "UNAUTHORIZED"})
            return
        upload_id = (self.headers.get("X-Upload-Id") or "").strip()
        if not upload_id:
            self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "MISSING_UPLOAD_ID"})
            return
        try:
            length = int(self.headers.get("Content-Length") or "0")
            offset = int((qs.get("offset") or ["0"])[0])
        except ValueError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "INVALID_PARAMS"})
            return
        if length <= 0 or length > MAX_CHUNK_BYTES or offset < 0:
            self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"ok": False, "error": "INVALID_CHUNK_SIZE"})
            return

        uid_hash = _sha256_ascii(upload_id)
        with STORE_LOCK:
            meta = _load_meta(sid)
            if meta is None or meta.get("state") != "staging":
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "NOT_FOUND"})
                return
            if not hmac.compare_digest(uid_hash, str(meta.get("uploadHash") or "")):
                self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "FORBIDDEN"})
                return
            binfo = (meta.get("blobs") or {}).get(bid)
            if not isinstance(binfo, dict):
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "BLOB_NOT_FOUND"})
                return
            expected_offset = int(binfo.get("received") or 0)
            declared_size = int(binfo.get("size") or 0)
            if offset != expected_offset or offset + length > declared_size:
                self._send_json(
                    HTTPStatus.CONFLICT,
                    {"ok": False, "error": "OFFSET_MISMATCH", "received": expected_offset},
                )
                return
            target_path = _blob_path(sid, bid)

        # Stream chunk directly to disk in 64KB slices outside STORE_LOCK (zero RAM spike!)
        remaining = length
        written_total = 0
        try:
            flags = os.O_WRONLY | os.O_CREAT
            fd = os.open(str(target_path), flags, 0o600)
            try:
                os.lseek(fd, offset, os.SEEK_SET)
                while remaining > 0:
                    chunk = self.rfile.read(min(STREAM_BUF_SIZE, remaining))
                    if not chunk:
                        raise IOError("unexpected EOF during blob upload")
                    view = memoryview(chunk)
                    pos = 0
                    while pos < len(view):
                        n = os.write(fd, view[pos:])
                        if n <= 0:
                            raise OSError("short disk write")
                        pos += n
                    remaining -= len(chunk)
                    written_total += len(chunk)
            finally:
                os.close(fd)
        except Exception:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "UPLOAD_INTERRUPTED"})
            return

        new_received = offset + written_total
        with STORE_LOCK:
            meta = _load_meta(sid)
            if meta is None or meta.get("state") != "staging":
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "NOT_FOUND"})
                return
            meta["blobs"][bid]["received"] = new_received
            _save_meta(sid, meta)

        self._send_json(HTTPStatus.OK, {"ok": True, "received": new_received})

    def _handle_commit_share(self, sid: str) -> None:
        if not self._check_auth():
            self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "UNAUTHORIZED"})
            return
        upload_id = (self.headers.get("X-Upload-Id") or "").strip()
        if not upload_id:
            self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "MISSING_UPLOAD_ID"})
            return
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "INVALID_LENGTH"})
            return
        if length < 29 or length > MAX_MANIFEST_BYTES:
            self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"ok": False, "error": "MANIFEST_SIZE_INVALID"})
            return

        manifest_bytes = self.rfile.read(length)
        if len(manifest_bytes) != length or manifest_bytes[0] != 2:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "INVALID_MANIFEST"})
            return

        uid_hash = _sha256_ascii(upload_id)
        with STORE_LOCK:
            meta = _load_meta(sid)
            if meta is None or meta.get("state") != "staging":
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "NOT_FOUND"})
                return
            if not hmac.compare_digest(uid_hash, str(meta.get("uploadHash") or "")):
                self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "FORBIDDEN"})
                return
            for bid, binfo in (meta.get("blobs") or {}).items():
                bp = _blob_path(sid, bid)
                declared = int(binfo.get("size") or 0)
                if not bp.is_file() or bp.stat().st_size != declared:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"INCOMPLETE_BLOB:{bid}"})
                    return
            _write_atomic(_manifest_path(sid), manifest_bytes)
            meta["state"] = "ready"
            meta["declaredBytes"] = int(meta.get("declaredBytes") or 0) + len(manifest_bytes)
            _save_meta(sid, meta)
            if int(meta.get("maxViews") or 0) == 0:
                _cache_put(sid, manifest_bytes)
            expires_at = int(meta.get("expiresAt") or 0)

        self._send_json(
            HTTPStatus.OK,
            {
                "ok": True,
                "id": sid,
                "expiresAt": expires_at,
                "url": f"{PUBLIC_BASE}/s/{sid}",
            },
        )

    # ---------- Status, Read Manifest, Stream Blob, Delete ----------

    def _handle_status_batch(self) -> None:
        if not self._check_auth():
            self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "UNAUTHORIZED"})
            return
        body = self._read_exact_json(65536)
        if body is None:
            return
        raw_ids = body.get("ids")
        if not isinstance(raw_ids, list):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "INVALID_IDS"})
            return

        now = int(time.time())
        active: list[str] = []
        seen: set[str] = set()
        with STORE_LOCK:
            for item in raw_ids[:200]:
                sid = str(item or "").strip()
                if not sid or sid in seen or not SHARE_ID_RE.match(sid):
                    continue
                seen.add(sid)
                meta = _load_meta(sid)
                if meta is None:
                    continue
                if _is_share_expired_meta(meta, now):
                    _delete_share_dir(sid)
                    continue
                if meta.get("state") == "ready" and not meta.get("burned"):
                    active.append(sid)
        self._send_json(HTTPStatus.OK, {"ok": True, "active": active})

    def _handle_get_manifest(self, sid: str) -> None:
        now = int(time.time())
        session_token = ""
        with STORE_LOCK:
            meta = _load_meta(sid)
            if meta is None or meta.get("state") != "ready":
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "NOT_FOUND"})
                return
            if meta.get("burned"):
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "BURNED"})
                return
            expires_at = int(meta.get("expiresAt") or 0)
            if expires_at <= now:
                _delete_share_dir(sid)
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "EXPIRED"})
                return

            data = _cache_get(sid)
            if data is None:
                mp = _manifest_path(sid)
                if not mp.is_file():
                    _delete_share_dir(sid)
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "NOT_FOUND"})
                    return
                data = mp.read_bytes()

            max_views = int(meta.get("maxViews") or 0)
            views = int(meta.get("views") or 0) + 1
            has_blobs = bool(meta.get("blobs"))

            if max_views > 0 and views >= max_views:
                _cache_evict(sid)
                if has_blobs:
                    session_token = secrets.token_urlsafe(24).rstrip("=")
                    meta["views"] = views
                    meta["burned"] = True
                    meta["burnGraceUntil"] = min(expires_at, now + BURN_GRACE_SEC)
                    meta["sessionHash"] = _sha256_ascii(session_token)
                    _save_meta(sid, meta)
                    try:
                        _manifest_path(sid).unlink(missing_ok=True)
                    except OSError:
                        pass
                else:
                    _delete_share_dir(sid)
                views_left = 0
            else:
                meta["views"] = views
                _save_meta(sid, meta)
                if max_views == 0:
                    _cache_put(sid, data)
                views_left = (max_views - views) if max_views > 0 else -1

        extra = {
            "X-Share-Expires-At": str(expires_at),
            "X-Share-Views-Left": str(views_left),
            "X-Share-Burn-After-Read": "1" if max_views == 1 else "0",
        }
        if session_token:
            extra["X-Share-Session-Token"] = session_token
        self._send_bytes(HTTPStatus.OK, data, "application/octet-stream", extra_headers=extra)

    def _handle_get_blob(self, sid: str, bid: str, qs: dict[str, list[str]], *, head_only: bool) -> None:
        bt = ((qs.get("bt") or [""])[0]).strip()
        st = ((qs.get("st") or [""])[0]).strip()
        force_dl = ((qs.get("download") or ["0"])[0]).strip() == "1"
        if not bt:
            self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "FORBIDDEN"})
            return

        now = int(time.time())
        bt_hash = _sha256_ascii(bt)
        with STORE_LOCK:
            meta = _load_meta(sid)
            if meta is None or meta.get("state") != "ready":
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "NOT_FOUND"})
                return
            if meta.get("burned"):
                grace = int(meta.get("burnGraceUntil") or 0)
                shash = str(meta.get("sessionHash") or "")
                if grace <= now:
                    _delete_share_dir(sid)
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "EXPIRED"})
                    return
                if not st or not shash or not hmac.compare_digest(_sha256_ascii(st), shash):
                    self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "FORBIDDEN"})
                    return
            else:
                if int(meta.get("expiresAt") or 0) <= now:
                    _delete_share_dir(sid)
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "EXPIRED"})
                    return

            binfo = (meta.get("blobs") or {}).get(bid)
            if not isinstance(binfo, dict):
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "NOT_FOUND"})
                return
            expected_tok_hash = str(binfo.get("tokenHash") or "")
            if not expected_tok_hash or not hmac.compare_digest(bt_hash, expected_tok_hash):
                self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "FORBIDDEN"})
                return
            bp = _blob_path(sid, bid)
            if not bp.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "NOT_FOUND"})
                return
            file_size = bp.stat().st_size
            mode = str(binfo.get("mode") or "e2ee")
            mime = str(binfo.get("mime") or "application/octet-stream")
            fname = str(binfo.get("name") or "file")

        rng = _parse_range_header(self.headers.get("Range") or "", file_size)
        if rng == "invalid":
            self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
            self._send_common_headers()
            self.send_header("Content-Range", f"bytes */{file_size}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if rng is None:
            start, end = 0, file_size - 1
            status = HTTPStatus.OK
        else:
            start, end = rng
            status = HTTPStatus.PARTIAL_CONTENT

        content_len = (end - start + 1) if file_size > 0 else 0

        if mode == "e2ee":
            resp_mime = "application/octet-stream"
            disp = None
        else:
            can_inline = (not force_dl) and (mime in SAFE_INLINE_MIMES)
            if can_inline:
                resp_mime = mime
                disp = _content_disposition("inline", fname)
            else:
                resp_mime = "application/octet-stream"
                disp = _content_disposition("attachment", fname)

        self.send_response(status)
        self._send_common_headers(extra_csp="sandbox")
        self.send_header("Content-Type", resp_mime)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(content_len))
        if disp:
            self.send_header("Content-Disposition", disp)
        if status == HTTPStatus.PARTIAL_CONTENT:
            self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
        self.end_headers()

        if head_only or content_len <= 0:
            return

        # Stream file from disk in 64KB slices (constant tiny RAM!)
        try:
            with open(bp, "rb") as fp:
                fp.seek(start)
                left = content_len
                while left > 0:
                    buf = fp.read(min(STREAM_BUF_SIZE, left))
                    if not buf:
                        break
                    self.wfile.write(buf)
                    left -= len(buf)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _handle_delete_share(self, sid: str) -> None:
        tok = (self.headers.get("X-Delete-Token") or "").strip()
        if not tok:
            self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "FORBIDDEN"})
            return
        tok_hash = _sha256_ascii(tok)
        with STORE_LOCK:
            meta = _load_meta(sid)
            if meta is None:
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "NOT_FOUND"})
                return
            expected_hash = str(meta.get("deleteHash") or "")
            if not expected_hash or not hmac.compare_digest(tok_hash, expected_hash):
                self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "FORBIDDEN"})
                return
            _delete_share_dir(sid)
        self._send_json(HTTPStatus.OK, {"ok": True})


def main() -> None:
    global VIEWER_HTML
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(DATA_DIR, 0o700)
    except OSError:
        pass
    VIEWER_HTML = _load_viewer()
    with STORE_LOCK:
        _reap_expired_locked()
    reaper = threading.Thread(target=_reaper_loop, name="share-reaper", daemon=True)
    reaper.start()
    server = ThreadingHTTPServer((BIND_HOST, BIND_PORT), ShareHandler)
    server.daemon_threads = True
    sys.stderr.write(f"[share] v2 listening on http://{BIND_HOST}:{BIND_PORT} (data={DATA_DIR})\n")
    server.serve_forever()


if __name__ == "__main__":
    main()
