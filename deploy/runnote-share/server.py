#!/usr/bin/env python3
"""Zero-trust ciphertext temporary share server for RunNote."""

from __future__ import annotations

import collections
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

BIND_HOST = os.environ.get("SHARE_BIND", "127.0.0.1")
BIND_PORT = int(os.environ.get("SHARE_PORT", "8788"))
DATA_DIR = Path(os.environ.get("SHARE_DATA_DIR", "/opt/runnote-share/data"))
PUBLIC_BASE = os.environ.get("SHARE_PUBLIC_BASE", "https://share.example.com").rstrip("/")
UPLOAD_TOKEN = os.environ.get("SHARE_UPLOAD_TOKEN", "").strip()
MAX_BYTES = int(os.environ.get("SHARE_MAX_BYTES", str(20 * 1024 * 1024)))
MAX_STORAGE_BYTES = int(os.environ.get("SHARE_MAX_STORAGE_BYTES", str(2 * 1024 * 1024 * 1024)))
MIN_TTL = int(os.environ.get("SHARE_MIN_TTL", "300"))
MAX_TTL = int(os.environ.get("SHARE_MAX_TTL", str(7 * 86400)))
DEFAULT_TTL = int(os.environ.get("SHARE_DEFAULT_TTL", "86400"))

VIEWER_PATH = Path(__file__).resolve().parent / "viewer.html"
SHARE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,32}$")
STORE_LOCK = threading.Lock()
RATE_LOCK = threading.Lock()
RATE_BUCKETS: dict[str, collections.deque[float]] = {}
RATE_LIMIT_MAX = 60
RATE_LIMIT_WINDOW = 600.0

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


def _meta_path(sid: str) -> Path:
    return DATA_DIR / f"{sid}.meta.json"


def _bin_path(sid: str) -> Path:
    return DATA_DIR / f"{sid}.bin"


def _delete_share_files(sid: str) -> None:
    for p in (_bin_path(sid), _meta_path(sid)):
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass


def _reap_expired_locked(now: int | None = None) -> int:
    ts = int(time.time()) if now is None else now
    removed = 0
    if not DATA_DIR.is_dir():
        return 0
    for mp in list(DATA_DIR.glob("*.meta.json")):
        sid = mp.name[:-10]
        try:
            meta = json.loads(mp.read_text(encoding="utf-8"))
            exp = int(meta.get("expiresAt") or 0)
            if exp <= ts or not _bin_path(sid).is_file():
                _delete_share_files(sid)
                removed += 1
        except Exception:
            _delete_share_files(sid)
            removed += 1
    for bp in list(DATA_DIR.glob("*.bin")):
        sid = bp.stem
        if not _meta_path(sid).is_file():
            try:
                bp.unlink(missing_ok=True)
            except OSError:
                pass
    for tp in list(DATA_DIR.glob("*.tmp")):
        try:
            if ts - int(tp.stat().st_mtime) > 300:
                tp.unlink(missing_ok=True)
        except OSError:
            pass
    return removed


def _current_storage_bytes_locked() -> int:
    total = 0
    for bp in DATA_DIR.glob("*.bin"):
        try:
            total += bp.stat().st_size
        except OSError:
            pass
    return total


def _reaper_loop() -> None:
    while True:
        time.sleep(300)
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


def _write_atomic(path: Path, data: bytes) -> None:
    tmp = DATA_DIR / f".{path.name}.{secrets.token_hex(6)}.tmp"
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    os.replace(str(tmp), str(path))


class ShareHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        # Never log query/fragment or tokens; minimal structured stderr line
        sys.stderr.write(f"[share] {self.command} {self.path.split('?', 1)[0]} -> {args[1] if len(args) > 1 else ''}\n")

    def _client_ip(self) -> str:
        fwd = (self.headers.get("X-Real-IP") or self.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
        return fwd or (self.client_address[0] if self.client_address else "unknown")

    def _send_common_headers(self) -> None:
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Robots-Tag", "noindex, nofollow")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")

    def _send_json(self, status: int, obj: dict[str, Any]) -> None:
        body = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self._send_common_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self._send_common_headers()
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; connect-src 'self'; font-src data:; base-uri 'none'; form-action 'none'",
        )
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/healthz":
            self._send_json(HTTPStatus.OK, {"ok": True})
            return
        if path in ("/", "/s", "/s/"):
            self._send_html(HTTPStatus.OK, INDEX_HTML)
            return
        if path.startswith("/s/"):
            sid = path[3:].strip("/")
            if not SHARE_ID_RE.match(sid):
                self._send_html(HTTPStatus.NOT_FOUND, VIEWER_HTML)
                return
            self._send_html(HTTPStatus.OK, VIEWER_HTML)
            return
        if path.startswith("/api/v1/shares/"):
            sid = path[len("/api/v1/shares/"):].strip("/")
            if not SHARE_ID_RE.match(sid):
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "NOT_FOUND"})
                return
            self._handle_get_share(sid)
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "NOT_FOUND"})

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/api/v1/shares":
            self._handle_create_share()
            return
        if path == "/api/v1/shares/status":
            self._handle_status_batch()
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "NOT_FOUND"})

    def do_DELETE(self) -> None:
        path = self.path.split("?", 1)[0]
        if path.startswith("/api/v1/shares/"):
            sid = path[len("/api/v1/shares/"):].strip("/")
            if not SHARE_ID_RE.match(sid):
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "NOT_FOUND"})
                return
            self._handle_delete_share(sid)
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "NOT_FOUND"})

    def _handle_create_share(self) -> None:
        if not UPLOAD_TOKEN:
            self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "error": "SERVER_UNCONFIGURED"})
            return
        auth = (self.headers.get("Authorization") or "").strip()
        if not auth.startswith("Bearer ") or not hmac.compare_digest(auth[7:].strip(), UPLOAD_TOKEN):
            self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "UNAUTHORIZED"})
            return
        if not _check_rate_limit(self._client_ip()):
            self._send_json(HTTPStatus.TOO_MANY_REQUESTS, {"ok": False, "error": "RATE_LIMITED"})
            return
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "INVALID_LENGTH"})
            return
        if length < 29 or length > MAX_BYTES:
            self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE if length > MAX_BYTES else HTTPStatus.BAD_REQUEST, {"ok": False, "error": "PAYLOAD_SIZE_INVALID"})
            return

        raw_ttl = self.headers.get("X-Share-TTL")
        try:
            ttl = int(raw_ttl) if raw_ttl is not None else DEFAULT_TTL
        except ValueError:
            ttl = DEFAULT_TTL
        ttl = max(MIN_TTL, min(MAX_TTL, ttl))

        raw_mv = self.headers.get("X-Share-Max-Views")
        try:
            max_views = int(raw_mv) if raw_mv is not None else 0
        except ValueError:
            max_views = 0
        max_views = max(0, min(100, max_views))

        payload = self.rfile.read(length)
        if len(payload) != length or payload[0] not in (1, 2):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "INVALID_PAYLOAD"})
            return

        now = int(time.time())
        expires_at = now + ttl
        with STORE_LOCK:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            cur_used = _current_storage_bytes_locked()
            if cur_used + length > MAX_STORAGE_BYTES:
                _reap_expired_locked(now)
                if _current_storage_bytes_locked() + length > MAX_STORAGE_BYTES:
                    self._send_json(HTTPStatus.INSUFFICIENT_STORAGE, {"ok": False, "error": "STORAGE_FULL"})
                    return

            sid = ""
            for _ in range(8):
                cand = secrets.token_urlsafe(12)
                if SHARE_ID_RE.match(cand) and not _meta_path(cand).exists():
                    sid = cand
                    break
            if not sid:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": "ID_COLLISION"})
                return

            del_token = secrets.token_hex(16)
            del_hash = hashlib.sha256(del_token.encode("ascii")).hexdigest()
            meta = {
                "id": sid,
                "createdAt": now,
                "expiresAt": expires_at,
                "maxViews": max_views,
                "views": 0,
                "size": length,
                "deleteHash": del_hash,
            }
            _write_atomic(_bin_path(sid), payload)
            _write_atomic(_meta_path(sid), json.dumps(meta, separators=(",", ":")).encode("utf-8"))

        self._send_json(
            HTTPStatus.CREATED,
            {
                "ok": True,
                "id": sid,
                "expiresAt": expires_at,
                "maxViews": max_views,
                "deleteToken": del_token,
                "url": f"{PUBLIC_BASE}/s/{sid}",
            },
        )

    def _handle_status_batch(self) -> None:
        if not UPLOAD_TOKEN:
            self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "error": "SERVER_UNCONFIGURED"})
            return
        auth = (self.headers.get("Authorization") or "").strip()
        if not auth.startswith("Bearer ") or not hmac.compare_digest(auth[7:].strip(), UPLOAD_TOKEN):
            self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "UNAUTHORIZED"})
            return
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "INVALID_LENGTH"})
            return
        if length <= 0 or length > 65536:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "INVALID_LENGTH"})
            return
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "INVALID_JSON"})
            return
        raw_ids = body.get("ids") if isinstance(body, dict) else None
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
                mp, bp = _meta_path(sid), _bin_path(sid)
                if not mp.is_file() or not bp.is_file():
                    continue
                try:
                    meta = json.loads(mp.read_text(encoding="utf-8"))
                    if int(meta.get("expiresAt") or 0) <= now:
                        _delete_share_files(sid)
                        continue
                    active.append(sid)
                except Exception:
                    _delete_share_files(sid)
        self._send_json(HTTPStatus.OK, {"ok": True, "active": active})

    def _handle_get_share(self, sid: str) -> None:
        now = int(time.time())
        with STORE_LOCK:
            mp, bp = _meta_path(sid), _bin_path(sid)
            if not mp.is_file() or not bp.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "NOT_FOUND"})
                return
            try:
                meta = json.loads(mp.read_text(encoding="utf-8"))
            except Exception:
                _delete_share_files(sid)
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "NOT_FOUND"})
                return
            expires_at = int(meta.get("expiresAt") or 0)
            if expires_at <= now:
                _delete_share_files(sid)
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "EXPIRED"})
                return

            max_views = int(meta.get("maxViews") or 0)
            views = int(meta.get("views") or 0) + 1
            data = bp.read_bytes()
            if max_views > 0 and views >= max_views:
                _delete_share_files(sid)
                views_left = 0
            else:
                meta["views"] = views
                _write_atomic(mp, json.dumps(meta, separators=(",", ":")).encode("utf-8"))
                views_left = (max_views - views) if max_views > 0 else -1

        self.send_response(HTTPStatus.OK)
        self._send_common_headers()
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Share-Expires-At", str(expires_at))
        self.send_header("X-Share-Views-Left", str(views_left))
        self.send_header("X-Share-Burn-After-Read", "1" if max_views == 1 else "0")
        self.end_headers()
        self.wfile.write(data)

    def _handle_delete_share(self, sid: str) -> None:
        tok = (self.headers.get("X-Delete-Token") or "").strip()
        if not tok:
            self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "FORBIDDEN"})
            return
        tok_hash = hashlib.sha256(tok.encode("ascii", errors="ignore")).hexdigest()
        with STORE_LOCK:
            mp = _meta_path(sid)
            if not mp.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "NOT_FOUND"})
                return
            try:
                meta = json.loads(mp.read_text(encoding="utf-8"))
            except Exception:
                _delete_share_files(sid)
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "NOT_FOUND"})
                return
            expected_hash = str(meta.get("deleteHash") or "")
            if not expected_hash or not hmac.compare_digest(tok_hash, expected_hash):
                self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "FORBIDDEN"})
                return
            _delete_share_files(sid)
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
    sys.stderr.write(f"[share] listening on http://{BIND_HOST}:{BIND_PORT} (data={DATA_DIR})\n")
    server.serve_forever()


if __name__ == "__main__":
    main()
