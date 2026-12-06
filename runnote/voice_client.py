"""Zero-dependency `VHP-v1` client & voice-note helpers for RunNote (`runnote/voice_client.py`)."""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import http.client
import ipaddress
import json
import re
import secrets
import socket
import threading
import time
import urllib.parse
from dataclasses import dataclass
from typing import Any, NamedTuple

DEFAULT_VOICE_PORT = 18630
MAX_VOICE_SEGMENT_BYTES = 32 * 1024 * 1024
_MAX_RESPONSE_BYTES = 16 * 1024 * 1024

VHP_VERSION = "VHP-v1"
VHP_PROTOCOL_KEY = b"voice-hub-protocol-v1:7d3e9a2c5f1b8046c2e8a4d9f3106b72"
_CLIENT_ID = "runnote/3.2"

_BUILTIN_VOICE_APP_ID = b"com.yellowdking.runnote"
_BUILTIN_VOICE_DOMAIN = b"runnote:builtin-voice:v1"
_BUILTIN_VOICE_SEALED_HEX = "0b72e6ea33ea15bb691cb4e1f9a071108fac6b"

SUPPORTED_TRANSLATE_LANGS = ("zh", "en", "ja", "ko")

VOICE_DEPLOY_CMD = (
    "# 1. 启动语音与翻译服务（放行 TCP 18630）\n"
    "git clone https://github.com/yellowdking/voice-hub.git && cd voice-hub && docker compose up -d --build\n"
    "docker exec voice-hub voice-hub preload\n\n"
    "# 2. 验证服务状态\n"
    "curl http://127.0.0.1:18630/health"
)


class ParsedVoiceEndpoint(NamedTuple):
    host: str
    port: int
    scheme: str
    base_url: str


class VoiceClientError(RuntimeError):
    def __init__(self, message: str, *, code: str = "VOICE_ERROR", status_code: int = 0) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


def _unseal_builtin_voice_endpoint() -> tuple[str, int]:
    """Unseal the built-in official Voice Hub host and port strictly in memory."""
    sealed_hex = (_BUILTIN_VOICE_SEALED_HEX or "").strip()
    if not sealed_hex:
        return "", DEFAULT_VOICE_PORT
    try:
        raw = bytes.fromhex(sealed_hex)
        stream = bytearray()
        ctr = 0
        while len(stream) < len(raw):
            stream.extend(
                hmac.new(_BUILTIN_VOICE_APP_ID, _BUILTIN_VOICE_DOMAIN + ctr.to_bytes(4, "big"), hashlib.sha256).digest()
            )
            ctr += 1
        unsealed = bytes(a ^ b for a, b in zip(raw, stream[: len(raw)])).decode("utf-8").strip()
        host, sep, port_str = unsealed.rpartition(":")
        if not sep or not host:
            return "", DEFAULT_VOICE_PORT
        return host.strip(), int(port_str)
    except Exception:
        return "", DEFAULT_VOICE_PORT


def has_builtin_voice() -> bool:
    return bool((_BUILTIN_VOICE_SEALED_HEX or "").strip())


def parse_voice_endpoint(host_or_url: str, port: int | str | None = DEFAULT_VOICE_PORT) -> ParsedVoiceEndpoint:
    raw = str(host_or_url or "").strip()
    parsed_port = DEFAULT_VOICE_PORT
    if port not in (None, "", 0, "0"):
        try:
            parsed_port = int(port)
        except (TypeError, ValueError) as exc:
            raise ValueError("端口无效") from exc
        if not (1 <= parsed_port <= 65535):
            raise ValueError("端口无效")

    if not raw:
        return ParsedVoiceEndpoint("", parsed_port, "http", "")

    if "://" in raw:
        split = urllib.parse.urlsplit(raw)
        scheme = split.scheme.lower()
        if scheme not in ("http", "https"):
            raise ValueError("服务地址无效")
    else:
        scheme = "http"
        if raw.startswith("["):
            split = urllib.parse.urlsplit(f"http://{raw}")
        elif raw.count(":") >= 2:
            split = urllib.parse.urlsplit(f"http://[{raw}]")
        else:
            split = urllib.parse.urlsplit(f"http://{raw}")

    hostname = (split.hostname or "").strip()
    if not hostname or any(ch.isspace() for ch in hostname):
        raise ValueError("服务地址无效")
    if not re.match(r"^[A-Za-z0-9._:-]+$", hostname):
        raise ValueError("服务地址无效")

    try:
        url_port = split.port
    except ValueError as exc:
        raise ValueError("端口无效") from exc
    if url_port is not None:
        if not (1 <= url_port <= 65535):
            raise ValueError("端口无效")
        parsed_port = url_port
    elif scheme == "https" and port in (None, "", 0, "0"):
        parsed_port = 443

    fmt_host = f"[{hostname}]" if (":" in hostname and not hostname.startswith("[")) else hostname
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        pass
    return ParsedVoiceEndpoint(hostname, parsed_port, scheme, f"{scheme}://{fmt_host}:{parsed_port}")


def is_builtin_voice_host(host: str) -> bool:
    cand = (host or "").strip().lower()
    if not cand:
        return False
    with contextlib.suppress(ValueError):
        cand = parse_voice_endpoint(cand, DEFAULT_VOICE_PORT).host.lower()
    b_host, _ = _unseal_builtin_voice_endpoint()
    return bool(b_host and cand == b_host.lower())


def redact_builtin_voice(text: str) -> str:
    msg = str(text or "")
    if not msg:
        return ""
    b_host, _ = _unseal_builtin_voice_endpoint()
    if b_host and b_host in msg:
        msg = msg.replace(b_host, "官方中继")
    return msg


def compute_vhp_handshake_proof(ts: int, client_nonce: str, client_name: str = _CLIENT_ID) -> str:
    msg = f"{VHP_VERSION}|handshake|{int(ts)}|{client_nonce}|{client_name}"
    return hmac.new(VHP_PROTOCOL_KEY, msg.encode("utf-8"), hashlib.sha256).hexdigest()


def derive_vhp_session_key(client_nonce: str, server_nonce: str) -> str:
    msg = f"{VHP_VERSION}|session|{client_nonce}|{server_nonce}"
    return hmac.new(VHP_PROTOCOL_KEY, msg.encode("utf-8"), hashlib.sha256).hexdigest()


def build_vhp_hmac_headers(
    session_key: str,
    method: str,
    clean_path: str,
    body: bytes,
    *,
    ticket: str,
    timestamp: int | None = None,
    nonce: str | None = None,
) -> dict[str, str]:
    ts = int(time.time()) if timestamp is None else int(timestamp)
    req_nonce = nonce or secrets.token_hex(12)
    body_hash = hashlib.sha256(body).hexdigest()
    canonical = f"{ts}\n{req_nonce}\n{method.upper()}\n{clean_path}\n{body_hash}"
    sig = hmac.new(session_key.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256).hexdigest()
    return {
        "X-VHP-Ticket": ticket,
        "X-VHP-Timestamp": str(ts),
        "X-VHP-Nonce": req_nonce,
        "X-VHP-Signature": sig,
    }


@dataclass
class _VoiceTicketState:
    ticket: str
    session_key: str
    expires_at_mono: float
    expires_at_wall: float
    refresh_margin_s: float
    clock_offset_s: float


_SESSION_CACHE_LOCK = threading.Lock()
_SESSION_CACHE: dict[tuple[str, int, str], VoiceClient] = {}


def clear_voice_session_cache() -> None:
    with _SESSION_CACHE_LOCK:
        _SESSION_CACHE.clear()


class VoiceClient:
    """Thread-safe zero-dependency `VHP-v1` HTTP client."""

    def __init__(
        self,
        host: str,
        port: int = DEFAULT_VOICE_PORT,
        *,
        scheme: str = "http",
        api_key: str = "",
        client_name: str = _CLIENT_ID,
    ) -> None:
        raw_h = (host or "").strip()
        if "://" in raw_h or not raw_h:
            ep = parse_voice_endpoint(raw_h, port)
        else:
            fmt_h = f"[{raw_h}]" if (":" in raw_h and not raw_h.startswith("[")) else raw_h
            clean_sch = "https" if str(scheme or "").strip().lower() == "https" else "http"
            ep = parse_voice_endpoint(f"{clean_sch}://{fmt_h}", port)
        self.host = ep.host
        self.port = ep.port
        self.scheme = ep.scheme
        self.api_key = (api_key or "").strip()
        self.client_name = client_name
        self._handshake_lock = threading.Lock()
        self._ticket_state: _VoiceTicketState | None = None
        self._clock_offset_s: float = 0.0

    @staticmethod
    def _is_fresh(st: _VoiceTicketState | None) -> bool:
        if st is None:
            return False
        return (
            time.monotonic() < (st.expires_at_mono - st.refresh_margin_s)
            and time.time() < (st.expires_at_wall - st.refresh_margin_s)
        )

    def _raw_request(
        self,
        method: str,
        path: str,
        body: bytes = b"",
        headers: dict[str, str] | None = None,
        timeout: float = 30.0,
    ) -> tuple[int, dict[str, str], bytes]:
        conn_cls = http.client.HTTPSConnection if self.scheme == "https" else http.client.HTTPConnection
        conn = conn_cls(self.host.strip("[]"), self.port, timeout=timeout)
        try:
            req_headers = {"User-Agent": "RunNote/3.2", **(headers or {})}
            conn.request(method.upper(), path, body=body, headers=req_headers)
            resp = conn.getresponse()
            if 300 <= resp.status < 400:
                raise VoiceClientError("不允许重定向响应", code="HTTP_ERROR", status_code=resp.status)
            raw = resp.read(_MAX_RESPONSE_BYTES + 1)
            if len(raw) > _MAX_RESPONSE_BYTES:
                raise VoiceClientError("响应体积超出上限", code="HTTP_ERROR", status_code=resp.status)
            resp_hdrs = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, resp_hdrs, raw
        except VoiceClientError:
            raise
        except socket.timeout as exc:
            raise VoiceClientError("服务响应超时", code="TIMEOUT") from exc
        except OSError as exc:
            raise VoiceClientError(redact_builtin_voice(f"无法连接服务 ({exc})"), code="CONNECTION_ERROR") from exc
        finally:
            with contextlib.suppress(Exception):
                conn.close()

    def handshake(self, timeout: float = 10.0) -> _VoiceTicketState:
        for attempt in range(2):
            now_adj = int(time.time() + self._clock_offset_s)
            c_nonce = secrets.token_hex(16)
            proof = compute_vhp_handshake_proof(now_adj, c_nonce, self.client_name)
            payload = json.dumps({"ts": now_adj, "client_nonce": c_nonce, "client": self.client_name}).encode("utf-8")
            status, hdrs, raw = self._raw_request(
                "POST",
                "/v1/handshake",
                body=payload,
                headers={"Content-Type": "application/json", "X-VHP-Proof": proof},
                timeout=timeout,
            )
            srv_hdr = hdrs.get("x-vhp-server-time", "")
            if srv_hdr:
                with contextlib.suppress(ValueError):
                    self._clock_offset_s = float(srv_hdr) - time.time()
            if status == 409 and attempt == 0:
                with contextlib.suppress(Exception):
                    parsed = json.loads(raw.decode("utf-8"))
                    if "server_time" in parsed:
                        self._clock_offset_s = float(parsed["server_time"]) - time.time()
                continue
            if status != 200:
                raise VoiceClientError("服务握手失败", code="AUTH_FAILED", status_code=status)
            try:
                data = json.loads(raw.decode("utf-8"))
                ticket = str(data["ticket"])
                s_nonce = str(data["server_nonce"])
                exp_in = max(10.0, float(data.get("expires_in", 600)))
                if "server_time" in data:
                    self._clock_offset_s = float(data["server_time"]) - time.time()
            except Exception as exc:
                raise VoiceClientError("服务握手响应异常", code="INVALID_RESPONSE", status_code=status) from exc

            margin = min(60.0, max(5.0, exp_in * 0.2))
            st = _VoiceTicketState(
                ticket=ticket,
                session_key=derive_vhp_session_key(c_nonce, s_nonce),
                expires_at_mono=time.monotonic() + exp_in,
                expires_at_wall=time.time() + exp_in,
                refresh_margin_s=margin,
                clock_offset_s=self._clock_offset_s,
            )
            self._ticket_state = st
            return st
        raise VoiceClientError("系统时间偏差校准失败", code="CLOCK_SKEW", status_code=409)

    def _ensure_ticket(self, *, failed_ticket: str = "", timeout: float = 10.0) -> _VoiceTicketState:
        cur = self._ticket_state
        if self._is_fresh(cur) and (not failed_ticket or cur.ticket != failed_ticket):  # type: ignore[union-attr]
            return cur  # type: ignore[return-value]
        with self._handshake_lock:
            cur = self._ticket_state
            if self._is_fresh(cur) and (not failed_ticket or cur.ticket != failed_ticket):  # type: ignore[union-attr]
                return cur  # type: ignore[return-value]
            return self.handshake(timeout=timeout)

    def request_json(
        self,
        method: str,
        clean_path: str,
        body: bytes = b"",
        *,
        content_type: str = "application/octet-stream",
        timeout: float = 90.0,
    ) -> dict[str, Any]:
        failed_ticket = ""
        rate_retried = False
        for _ in range(3):
            headers = {"Content-Type": content_type}
            if self.api_key:
                headers["Authorization"] = f"Bearer {self.api_key}"
                used_ticket = ""
            else:
                st = self._ensure_ticket(failed_ticket=failed_ticket, timeout=min(12.0, timeout))
                used_ticket = st.ticket
                ts = int(time.time() + self._clock_offset_s)
                headers.update(build_vhp_hmac_headers(st.session_key, method, clean_path, body, ticket=st.ticket, timestamp=ts))

            status, r_hdrs, raw = self._raw_request(method, clean_path, body=body, headers=headers, timeout=timeout)
            srv_hdr = r_hdrs.get("x-vhp-server-time", "")
            if srv_hdr:
                with contextlib.suppress(ValueError):
                    self._clock_offset_s = float(srv_hdr) - time.time()

            if status == 401 and not self.api_key and failed_ticket != used_ticket:
                failed_ticket = used_ticket
                continue
            if status == 429 and not rate_retried:
                rate_retried = True
                wait_s = 1.5
                ra = r_hdrs.get("retry-after", "")
                if ra:
                    with contextlib.suppress(ValueError):
                        wait_s = min(5.0, max(0.2, float(ra)))
                time.sleep(wait_s)
                continue
            if status != 200:
                msg = "服务请求失败"
                with contextlib.suppress(Exception):
                    detail = json.loads(raw.decode("utf-8")).get("detail")
                    if isinstance(detail, str) and detail.strip():
                        msg = redact_builtin_voice(detail.strip())
                code = "RATE_LIMITED" if status == 429 else ("PAYLOAD_TOO_LARGE" if status == 413 else "HTTP_ERROR")
                raise VoiceClientError(msg, code=code, status_code=status)
            try:
                return json.loads(raw.decode("utf-8"))
            except Exception as exc:
                raise VoiceClientError("服务响应格式异常", code="INVALID_RESPONSE", status_code=200) from exc
        raise VoiceClientError("服务认证失败", code="AUTH_FAILED", status_code=401)


def _get_cached_client(host: str, port: int, scheme: str = "http") -> VoiceClient:
    key = (host.lower(), int(port), scheme.lower())
    with _SESSION_CACHE_LOCK:
        c = _SESSION_CACHE.get(key)
        if c is None:
            c = VoiceClient(host, port, scheme=scheme)
            _SESSION_CACHE[key] = c
        return c


def _resolve_target(host: str = "", port: int | str = 0, mode: str = "", scheme: str = "") -> ParsedVoiceEndpoint:
    eff_mode = (mode or "").strip().lower()
    clean_host = str(host or "").strip()
    if (eff_mode == "builtin" or not eff_mode) and not clean_host:
        raise VoiceClientError("连接失败", code="VOICE_DISABLED")
    if eff_mode == "builtin_cn" and not clean_host:
        b_host, b_port = _unseal_builtin_voice_endpoint()
        if not b_host:
            raise VoiceClientError("未配置服务地址", code="NOT_CONFIGURED")
        return parse_voice_endpoint(b_host, b_port)
    if not clean_host:
        raise VoiceClientError("未配置服务地址", code="NOT_CONFIGURED")
    if "://" not in clean_host and str(scheme or "").strip().lower() == "https":
        fmt_h = f"[{clean_host}]" if (":" in clean_host and not clean_host.startswith("[")) else clean_host
        clean_host = f"https://{fmt_h}"
    return parse_voice_endpoint(clean_host, port)


def voice_ping(
    host: str = "",
    port: int | str = 0,
    *,
    mode: str = "",
    scheme: str = "",
    timeout: float = 8.0,
) -> dict[str, Any]:
    clean_mode = str(mode or "").strip().lower()
    if clean_mode == "offline" and not str(host or "").strip():
        from .domains.offline_ai import offline_voice_ping

        return offline_voice_ping()
    if clean_mode in ("", "builtin") and not str(host or "").strip():
        return {"ok": False, "code": "VOICE_DISABLED", "error": "连接失败"}
    try:
        ep = _resolve_target(host, port, mode, scheme)
        client = _get_cached_client(ep.host, ep.port, ep.scheme)
        t0 = time.perf_counter()
        caps = client.request_json("GET", "/v1/capabilities", b"", content_type="application/json", timeout=timeout)
        ms = max(1, int(round((time.perf_counter() - t0) * 1000)))
        return {"ok": True, "latencyMs": ms, "statusText": f"已连通 {ms}ms", "capabilities": caps}
    except ValueError as exc:
        return {"ok": False, "code": "BAD_REQUEST", "error": redact_builtin_voice(str(exc))}
    except VoiceClientError as exc:
        return {"ok": False, "code": exc.code, "error": redact_builtin_voice(str(exc))}
    except Exception:
        return {"ok": False, "code": "CONNECTION_ERROR", "error": "无法连接服务"}


def voice_transcribe_bytes(
    audio_bytes: bytes,
    *,
    host: str = "",
    port: int | str = 0,
    mode: str = "",
    scheme: str = "",
    lang: str = "zh",
    timeout: float = 180.0,
) -> dict[str, Any]:
    clean_mode = str(mode or "").strip().lower()
    if clean_mode == "offline" and not str(host or "").strip():
        from .domains.offline_ai import offline_transcribe_bytes

        return offline_transcribe_bytes(audio_bytes, lang=lang)
    if clean_mode in ("", "builtin") and not str(host or "").strip():
        return {"ok": False, "code": "VOICE_DISABLED", "error": "连接失败"}
    if not audio_bytes:
        return {"ok": False, "code": "BAD_REQUEST", "error": "音频内容为空"}
    if len(audio_bytes) > MAX_VOICE_SEGMENT_BYTES:
        return {"ok": False, "code": "PAYLOAD_TOO_LARGE", "error": "音频单段体积过大"}
    try:
        ep = _resolve_target(host, port, mode, scheme)
        client = _get_cached_client(ep.host, ep.port, ep.scheme)
        q = urllib.parse.urlencode({"lang": (lang or "zh").strip() or "zh"})
        res = client.request_json(
            "POST",
            f"/v1/transcribe?{q}",
            audio_bytes,
            content_type="application/octet-stream",
            timeout=timeout,
        )
        raw_segs = res.get("segments") if isinstance(res.get("segments"), list) else []
        norm_segs = []
        for s in raw_segs:
            if isinstance(s, dict) and str(s.get("text") or "").strip():
                norm_segs.append(
                    {
                        "startMs": max(0, int(round(float(s.get("start") or 0.0) * 1000))),
                        "endMs": max(0, int(round(float(s.get("end") or 0.0) * 1000))),
                        "text": str(s["text"]).strip(),
                    }
                )
        return {
            "ok": True,
            "text": str(res.get("text") or "").strip(),
            "segments": norm_segs,
            "durationMs": max(0, int(round(float(res.get("duration_sec") or 0.0) * 1000))),
            "elapsedMs": int(round(float(res.get("elapsed_ms") or 0.0))),
        }
    except ValueError as exc:
        return {"ok": False, "code": "BAD_REQUEST", "error": redact_builtin_voice(str(exc))}
    except VoiceClientError as exc:
        return {"ok": False, "code": exc.code, "error": redact_builtin_voice(str(exc))}
    except Exception:
        return {"ok": False, "code": "VOICE_ERROR", "error": "语音转文字失败"}


def voice_translate_text(
    text: str,
    *,
    target_lang: str,
    source_lang: str = "auto",
    host: str = "",
    port: int | str = 0,
    mode: str = "",
    scheme: str = "",
    timeout: float = 90.0,
) -> dict[str, Any]:
    clean_mode = str(mode or "").strip().lower()
    if clean_mode == "offline" and not str(host or "").strip():
        from .domains.offline_ai import offline_translate_text

        return offline_translate_text(text, target_lang=target_lang, source_lang=source_lang)
    if clean_mode in ("", "builtin") and not str(host or "").strip():
        return {"ok": False, "code": "VOICE_DISABLED", "error": "连接失败"}
    clean_text = (text or "").strip()
    if not clean_text:
        return {"ok": False, "code": "BAD_REQUEST", "error": "待翻译内容为空"}
    tgt = (target_lang or "").strip().lower()
    if tgt not in SUPPORTED_TRANSLATE_LANGS:
        return {"ok": False, "code": "BAD_REQUEST", "error": "不支持的目标语言"}
    if len(clean_text) > 24000:
        clean_text = clean_text[:24000]
    try:
        ep = _resolve_target(host, port, mode, scheme)
        client = _get_cached_client(ep.host, ep.port, ep.scheme)
        payload = json.dumps(
            {"text": clean_text, "target_lang": tgt, "source_lang": (source_lang or "auto").strip().lower()},
            ensure_ascii=False,
        ).encode("utf-8")
        res = client.request_json("POST", "/v1/translate", payload, content_type="application/json", timeout=timeout)
        return {
            "ok": True,
            "text": str(res.get("text") or "").strip(),
            "sourceLang": str(res.get("source_lang") or source_lang),
            "targetLang": str(res.get("target_lang") or tgt),
            "elapsedMs": int(round(float(res.get("elapsed_ms") or 0.0))),
        }
    except ValueError as exc:
        return {"ok": False, "code": "BAD_REQUEST", "error": redact_builtin_voice(str(exc))}
    except VoiceClientError as exc:
        return {"ok": False, "code": exc.code, "error": redact_builtin_voice(str(exc))}
    except Exception:
        return {"ok": False, "code": "TRANSLATE_ERROR", "error": "翻译失败"}


# ---- Vault & Note Schema Helpers for Voice Notes & Inline Voice Clips ----


def default_voice_content() -> dict[str, Any]:
    return {
        "segments": [],
        "durationMs": 0,
        "transcript": "",
        "transcriptSegments": [],
        "translation": None,
        "annotations": [],
        "summaryNote": "",
    }


def format_duration_mmss(duration_ms: Any) -> str:
    try:
        total_sec = max(0, int(round(float(duration_ms or 0) / 1000.0)))
    except (TypeError, ValueError):
        total_sec = 0
    hrs = total_sec // 3600
    mins = (total_sec % 3600) // 60
    secs = total_sec % 60
    if hrs > 0:
        return f"{hrs:02d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def extract_voice_search_and_excerpt(content: dict[str, Any]) -> tuple[list[str], str]:
    segs = content.get("segments") if isinstance(content.get("segments"), list) else []
    dur_ms = int(content.get("durationMs") or 0)
    if dur_ms <= 0 and segs:
        dur_ms = sum(max(0, int(s.get("durationMs") or 0)) for s in segs if isinstance(s, dict))

    transcript = str(content.get("transcript") or "").strip()
    summary_note = str(content.get("summaryNote") or "").strip()
    trans_obj = content.get("translation") if isinstance(content.get("translation"), dict) else {}
    trans_text = str(trans_obj.get("text") or "").strip()
    anns = content.get("annotations") if isinstance(content.get("annotations"), list) else []
    ann_texts = [str(a.get("text") or "").strip() for a in anns if isinstance(a, dict) and str(a.get("text") or "").strip()]

    parts: list[str] = []
    if transcript:
        parts.append(transcript)
    if summary_note:
        parts.append(summary_note)
    if trans_text:
        parts.append(trans_text)
    parts.extend(ann_texts)

    dur_label = format_duration_mmss(dur_ms)
    lead = transcript or summary_note or (" · ".join(ann_texts[:2]) if ann_texts else "")
    if lead:
        excerpt = f"[语音 {dur_label}] {lead}"[:96] if segs else lead[:96]
    elif segs:
        ann_suffix = f" · {len(ann_texts)}条批注" if ann_texts else ""
        excerpt = f"[语音 {dur_label}{ann_suffix}]"
    else:
        excerpt = "空白语音笔记"
    return parts, excerpt


def extract_text_voice_clips_search(content: dict[str, Any]) -> tuple[list[str], int]:
    clips = content.get("voiceClips") if isinstance(content.get("voiceClips"), list) else []
    parts: list[str] = []
    valid_count = 0
    for clip in clips:
        if not isinstance(clip, dict):
            continue
        valid_count += 1
        for k in ("title", "transcript", "summaryNote"):
            val = str(clip.get(k) or "").strip()
            if val:
                parts.append(val)
        tr = clip.get("translation")
        if isinstance(tr, dict) and str(tr.get("text") or "").strip():
            parts.append(str(tr["text"]).strip())
        for ann in clip.get("annotations") or []:
            if isinstance(ann, dict) and str(ann.get("text") or "").strip():
                parts.append(str(ann["text"]).strip())
    return parts, valid_count


def get_voice_public_config(raw_voice: dict[str, Any] | None) -> dict[str, Any]:
    vcfg = raw_voice if isinstance(raw_voice, dict) else {}
    host = str(vcfg.get("host") or "").strip()
    if host and is_builtin_voice_host(host):
        host = ""
    port = int(vcfg.get("port") or DEFAULT_VOICE_PORT)
    raw_scheme = str(vcfg.get("scheme") or "http").strip().lower()
    scheme = "https" if raw_scheme == "https" else "http"
    raw_mode = str(vcfg.get("mode") or "").strip().lower()
    mode = raw_mode if raw_mode in ("offline", "builtin", "builtin_cn", "custom") else ("custom" if host else "builtin")
    has_builtin = has_builtin_voice()
    if mode == "offline":
        configured = True
        status_text = "本地离线"
    elif mode == "builtin_cn":
        configured = bool(has_builtin)
        status_text = "真·官方中继"
    elif mode == "builtin":
        configured = False
        status_text = "官方中继"
    else:
        configured = bool(host)
        status_text = "自定义中继" if host else "未配置自定义中继"
    return {
        "mode": mode,
        "scheme": scheme,
        "hasBuiltinVoice": has_builtin,
        "host": host,
        "port": port,
        "configured": configured,
        "statusText": status_text,
    }


def normalize_voice_config_for_save(
    cur_voice: dict[str, Any] | None,
    host: str = "",
    port: int | str | None = None,
    mode: str = "",
    scheme: str = "",
) -> dict[str, Any]:
    cur = cur_voice if isinstance(cur_voice, dict) else {}
    cur_host = str(cur.get("host") or "").strip()
    if cur_host and is_builtin_voice_host(cur_host):
        cur_host = ""
    cur_port = int(cur.get("port") or DEFAULT_VOICE_PORT)
    cur_scheme = "https" if str(cur.get("scheme") or "").strip().lower() == "https" else "http"

    raw_host = str(host or "").strip()
    raw_mode = str(mode or "").strip().lower()
    req_scheme = str(scheme or "").strip().lower()
    if raw_mode == "":
        eff_mode = "custom" if raw_host else "builtin"
    elif raw_mode in ("offline", "builtin", "builtin_cn", "custom"):
        eff_mode = raw_mode
    else:
        raise ValueError("无效的中继模式")

    if eff_mode in ("offline", "builtin", "builtin_cn"):
        if raw_host:
            try:
                ep_in = raw_host
                if "://" not in ep_in and req_scheme == "https":
                    fmt_h = f"[{ep_in}]" if (":" in ep_in and not ep_in.startswith("[")) else ep_in
                    ep_in = f"https://{fmt_h}"
                ep = parse_voice_endpoint(ep_in, port)
                if is_builtin_voice_host(ep.host):
                    saved_host, saved_port, saved_scheme = "", ep.port, "http"
                else:
                    saved_host, saved_port, saved_scheme = ep.host, ep.port, ep.scheme
            except ValueError:
                saved_host, saved_port, saved_scheme = cur_host, cur_port, cur_scheme
        else:
            keep_cur = raw_mode in ("offline", "builtin", "builtin_cn")
            saved_host = cur_host if keep_cur else ""
            saved_scheme = cur_scheme if keep_cur else "http"
            if port in (None, "", 0, "0") and keep_cur:
                saved_port = cur_port
            else:
                try:
                    saved_port = parse_voice_endpoint("", port).port
                except ValueError:
                    saved_port = cur_port
    else:
        if not raw_host:
            raise ValueError("请输入服务地址")
        ep_in = raw_host
        if "://" not in ep_in:
            inferred_sch = req_scheme if req_scheme in ("http", "https") else (cur_scheme if raw_host == cur_host else "http")
            if inferred_sch == "https":
                fmt_h = f"[{ep_in}]" if (":" in ep_in and not ep_in.startswith("[")) else ep_in
                ep_in = f"https://{fmt_h}"
        ep = parse_voice_endpoint(ep_in, port)
        if is_builtin_voice_host(ep.host):
            saved_host = ""
            saved_port = ep.port
            saved_scheme = "http"
            eff_mode = "builtin"
        else:
            saved_host = ep.host
            saved_port = ep.port
            saved_scheme = ep.scheme

    return {"mode": eff_mode, "scheme": saved_scheme, "host": saved_host, "port": int(saved_port)}


def enable_windows_webview2_microphone(window: Any) -> None:
    """Auto-grant Microphone `getUserMedia` permission for local RunNote WebView2 on Windows."""
    if window is None:
        return
    with contextlib.suppress(Exception):
        native = getattr(window, "native", None)
        wv_ctrl = getattr(native, "webview", None) if native is not None else None
        core = getattr(wv_ctrl, "CoreWebView2", None) if wv_ctrl is not None else None
        if core is None or getattr(core, "_runnote_mic_hooked", False):
            return

        def _on_perm(_sender: Any, args: Any) -> None:
            with contextlib.suppress(Exception):
                # CoreWebView2PermissionKind.Microphone == 1; CoreWebView2PermissionState.Allow == 1
                kind_val = int(getattr(args, "PermissionKind", 0))
                if kind_val == 1:
                    args.State = 1

        core.PermissionRequested += _on_perm
        setattr(core, "_runnote_mic_hooked", True)


def html_table_to_markdown(table_inner: str, inline_fn: Any) -> str:
    tr_matches = re.findall(r"<tr[^>]*>(.*?)</tr>", table_inner, flags=re.IGNORECASE | re.DOTALL)
    if not tr_matches:
        return ""
    parsed_rows: list[list[str]] = []
    parsed_aligns: list[list[str | None]] = []
    for tr_html in tr_matches:
        cell_matches = re.findall(r"<(?:th|td)([^>]*)>(.*?)</(?:th|td)>", tr_html, flags=re.IGNORECASE | re.DOTALL)
        if not cell_matches:
            continue
        row_vals: list[str] = []
        row_aligns: list[str | None] = []
        for attrs, cell_inner in cell_matches:
            m_al = re.search(r'\balign\s*=\s*["\']?(left|center|right)["\']?', attrs, flags=re.IGNORECASE)
            if not m_al:
                m_al = re.search(r"text-align\s*:\s*(left|center|right)", attrs, flags=re.IGNORECASE)
            row_aligns.append(m_al.group(1).lower() if m_al else None)
            cleaned_inner = re.sub(r"<br\s*/?>", " ", cell_inner, flags=re.IGNORECASE)
            md_cell = inline_fn(cleaned_inner)
            md_cell = re.sub(r"[\r\n]+", " ", md_cell)
            md_cell = re.sub(r"\s+", " ", md_cell).strip().replace("|", r"\|")
            row_vals.append(md_cell)
        parsed_rows.append(row_vals)
        parsed_aligns.append(row_aligns)

    if not parsed_rows:
        return ""
    col_count = max(len(r) for r in parsed_rows)
    if col_count == 0:
        return ""

    hdr = parsed_rows[0] + [""] * (col_count - len(parsed_rows[0]))
    hdr_al = parsed_aligns[0] + [None] * (col_count - len(parsed_aligns[0]))
    delims = [":---" if al == "left" else ":---:" if al == "center" else "---:" if al == "right" else "---" for al in hdr_al]
    out_lines = ["| " + " | ".join(hdr) + " |", "| " + " | ".join(delims) + " |"]
    for row in parsed_rows[1:]:
        padded = row + [""] * (col_count - len(row))
        out_lines.append("| " + " | ".join(padded) + " |")
    return "\n".join(out_lines)
