"""Smart room-code joiner for RunNote Desktop (`synctool-v1`).

Bare 8-character Crockford room codes (`XXXX-XXXX`) carry no `p=pair|oneshot`
query parameter on the client side; their purpose lives inside the room's `M1`
wire message on the relay, and `POST /v1/rooms/<id>/join` is one-time-use.

This module joins the room once, inspects `M1.purpose`, and dispatches:
- `purpose in ("oneshot", "direct")` -> replays the single `/join` response over
  an authenticated `127.0.0.1` loopback proxy to `synctool recv --stdin`, while
  forwarding all subsequent room/pipe/chunk calls to the real relay.
- `purpose == "pair"` -> completes the responder Flow 1A/1B handshake, `PairBind`
  verification, mailbox/deposit-token registration, and atomic `keystore.json`
  update directly against the real relay so `relayOrigin` and `mailboxId` are
  never rewritten to loopback.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import http.client
import http.server
import json
import os
import secrets
import socketserver
import ssl
import struct
import sys
import tempfile
import threading
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .crypto import replace_with_win_retry
from .qr_codec import _map_sync_error, _ts_to_iso
import re as _re

_VALID_DIAGRAM_EMBED_TYPES = {"sketch", "mindmap", "topology"}
_SAFE_NOTE_ID_RE = _re.compile(r"^[A-Za-z0-9_-]{1,96}$")
_ASSET_HEX64_RE = _re.compile(r"^[a-f0-9]{64}$")
_MD_LINKED_DIAGRAM_FOOTER_RE = _re.compile(
    r"(?:^|\n+)(?:---\s*\n+)?##\s*关联图示\s*\n+(?:-\s*\[[^\]]*\]\(runnote://note/[^\)]*\)(?:\s*\([^\)]*\))?\s*\n*)+",
    _re.MULTILINE,
)
_HTML_LINKED_DIAGRAM_FOOTER_RE = _re.compile(
    r"(?:<hr\s*/?>\s*)?<h2[^>]*>\s*关联图示\s*</h2>\s*<ul>(?:\s*<li[^>]*>.*?runnote://note/.*?\s*</li>)+\s*</ul>",
    _re.IGNORECASE | _re.DOTALL,
)


def sanitize_text_note_embeds_and_body(content: dict[str, Any], markdown_to_html_fn: Any = None) -> dict[str, Any]:
    """Ensure `content['embeds']` holds only valid linked diagrams (`sourceNoteId`),
    migrating any legacy photo-only embed objects into `markdown`/`html` and
    stripping any polluted `## 关联图示` (`runnote://note/...`) footer blocks.
    """
    out = dict(content)
    raw_md = str(out.get("markdown") or "")
    raw_html = str(out.get("html") or "")
    clean_md = _MD_LINKED_DIAGRAM_FOOTER_RE.sub("\n", raw_md).strip() if raw_md else ""
    clean_html = _HTML_LINKED_DIAGRAM_FOOTER_RE.sub("", raw_html) if raw_html else ""

    raw_embeds = out.get("embeds")
    if isinstance(raw_embeds, list):
        valid_diagrams: list[dict[str, Any]] = []
        combined_lc = f"{clean_html}\n{clean_md}".lower()
        had_invalid_embed = False
        for item in raw_embeds:
            if not isinstance(item, dict):
                had_invalid_embed = True
                continue
            src_id = str(item.get("sourceNoteId") or "").strip()
            if src_id and src_id.lower() != "undefined" and _SAFE_NOTE_ID_RE.match(src_id):
                dtype = str(item.get("type") or "").strip().lower()
                if dtype not in _VALID_DIAGRAM_EMBED_TYPES:
                    dtype = "sketch"
                norm_item = dict(item)
                norm_item["sourceNoteId"] = src_id
                norm_item["type"] = dtype
                valid_diagrams.append(norm_item)
            else:
                had_invalid_embed = True
                aid = str(item.get("assetId") or "").strip().lower()
                if _ASSET_HEX64_RE.match(aid) and aid not in combined_lc:
                    clean_md = f"{clean_md}\n\n![图片](asset://{aid})".strip() if clean_md else f"![图片](asset://{aid})"
                    fig = (
                        f'<figure class="rn-image-block" contenteditable="false" data-asset-id="{aid}" data-width="100">'
                        f'<img data-asset-id="{aid}" alt="图片" /></figure>'
                    )
                    clean_html = f"{clean_html}{fig}" if clean_html else fig
                    combined_lc += f"\n{aid}"
        if had_invalid_embed:
            out["embeds"] = valid_diagrams

    if raw_md and clean_md != raw_md.strip():
        out["markdown"] = clean_md + ("\n" if raw_md.endswith("\n") and clean_md else "")
    elif "markdown" in out and clean_md and not raw_md:
        out["markdown"] = clean_md
    if raw_html and clean_html != raw_html:
        out["html"] = clean_html or (markdown_to_html_fn(clean_md) if (clean_md and callable(markdown_to_html_fn)) else "<p></p>")
    elif not raw_html and clean_html:
        out["html"] = clean_html
    return out

_CROCKFORD_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_CROCKFORD_MAP: dict[str, str] = {ch: ch for ch in _CROCKFORD_ALPHABET}
for _ch in _CROCKFORD_ALPHABET:
    _CROCKFORD_MAP[_ch.lower()] = _ch
for _alias, _canon in (("O", "0"), ("o", "0"), ("I", "1"), ("i", "1"), ("L", "1"), ("l", "1")):
    _CROCKFORD_MAP[_alias] = _canon

_ED25519_FIELD_P = (1 << 255) - 19
_ED25519_ORDER_L = (1 << 252) + 27742317777372353535851937790883648493
_ED25519_SMALL_ORDER_PKS = {
    bytes.fromhex(h)
    for h in (
        "0000000000000000000000000000000000000000000000000000000000000000",
        "0000000000000000000000000000000000000000000000000000000000000080",
        "0100000000000000000000000000000000000000000000000000000000000000",
        "0100000000000000000000000000000000000000000000000000000000000080",
        "ecffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f",
        "ecffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff",
        "26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc05",
        "26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc85",
        "c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac037a",
        "c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac03fa",
    )
}

_MIN_VALID_SERVER_TS = 1_700_000_000
_MAX_VALID_SERVER_TS = 4_102_444_800
_MAX_CLOCK_OFFSET_SEC = 86_400


class SyncWireError(Exception):
    """Structured `synctool-v1` wire/crypto error with error code."""

    def __init__(
        self,
        code: str,
        message: str = "",
        *,
        http_status: int = 0,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message or code)
        self.code = code
        self.message = message or code
        self.http_status = http_status
        self.details = dict(details or {})

    def to_error_obj(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "details": self.details}


# ---------------------------------------------------------------------------
# Encoding & Cryptographic Primitives (`CRYPTO_AND_AUTH.md`)
# ---------------------------------------------------------------------------


def b64u_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64u_decode(s: str) -> bytes:
    if not isinstance(s, str):
        raise SyncWireError("ERR_BAD_REQUEST", "base64url input must be string")
    if s == "":
        return b""
    if len(s) % 4 == 1:
        raise SyncWireError("ERR_BAD_REQUEST", "invalid base64url length")
    for ch in s:
        o = ord(ch)
        if not ((0x41 <= o <= 0x5A) or (0x61 <= o <= 0x7A) or (0x30 <= o <= 0x39) or o in (0x2D, 0x5F)):
            raise SyncWireError("ERR_BAD_REQUEST", "invalid base64url character")
    padded = s + ("=" * ((4 - (len(s) % 4)) % 4))
    raw = base64.urlsafe_b64decode(padded.encode("ascii"))
    if b64u_encode(raw) != s:
        raise SyncWireError("ERR_BAD_REQUEST", "non-canonical base64url")
    return raw


def normalize_room_code(raw: str) -> str:
    out: list[str] = []
    for ch in str(raw or ""):
        if ch in ("-", " ", "\t", "\r", "\n"):
            continue
        mapped = _CROCKFORD_MAP.get(ch)
        if mapped is None or len(out) >= 8:
            raise SyncWireError("ERR_URI_INVALID", "invalid Crockford room_id")
        out.append(mapped)
    if len(out) != 8:
        raise SyncWireError("ERR_URI_INVALID", "room_id must be 8 characters")
    return "".join(out)


def _sha256(*parts: bytes) -> bytes:
    h = hashlib.sha256()
    for p in parts:
        h.update(p)
    return h.digest()


def _hmac_sha256(key: bytes, *parts: bytes) -> bytes:
    mac = hmac.new(key if key else (b"\x00" * 32), digestmod=hashlib.sha256)
    for p in parts:
        mac.update(p)
    return mac.digest()


def _hkdf_extract(salt: bytes, ikm: bytes) -> bytes:
    return _hmac_sha256(salt if salt else (b"\x00" * 32), ikm)


def _hkdf_expand(prk: bytes, info: bytes, length: int) -> bytes:
    out = bytearray()
    t = b""
    counter = 1
    while len(out) < length:
        t = _hmac_sha256(prk, t, info, bytes([counter]))
        out.extend(t[: max(0, min(32, length - len(out)))])
        counter += 1
    return bytes(out)


def _ed25519_verify_strict(pk: bytes, message: bytes, sig: bytes) -> bool:
    if len(pk) != 32 or len(sig) != 64:
        return False
    if any(hmac.compare_digest(pk, bad) for bad in _ED25519_SMALL_ORDER_PKS):
        return False
    pk_y = int.from_bytes(bytes(pk[:31]) + bytes([pk[31] & 0x7F]), "little")
    r_y = int.from_bytes(bytes(sig[:31]) + bytes([sig[31] & 0x7F]), "little")
    s_val = int.from_bytes(sig[32:64], "little")
    if pk_y >= _ED25519_FIELD_P or r_y >= _ED25519_FIELD_P or s_val >= _ED25519_ORDER_L:
        return False
    try:
        Ed25519PublicKey.from_public_bytes(pk).verify(sig, message)
        return True
    except InvalidSignature:
        return False
    except Exception:
        return False


def _derive_relay_id(canonical_origin: str) -> str:
    return _sha256(b"synctool-v1/relay-id:", canonical_origin.encode("utf-8"))[:16].hex()


def _derive_device_id(sign_pk: bytes) -> str:
    return _sha256(b"synctool-v1/device-id:", sign_pk)[:16].hex()


def _derive_mailbox_id(auth_pk: bytes) -> str:
    return _sha256(b"synctool-v1/mailbox-id:", auth_pk)[:16].hex()


def _device_card_sign_input(sign_pk: bytes, kem_pk: bytes, issued_at: int) -> bytes:
    return b"synctool-v1/device-card\n" + sign_pk + kem_pk + struct.pack(">Q", int(issued_at))


def _verify_device_card(device_id: str, sign_pk: bytes, kem_pk: bytes, issued_at: int, card_sig: bytes) -> None:
    clean_id = (device_id or "").strip().lower()
    if (
        len(clean_id) != 32
        or any(c not in "0123456789abcdef" for c in clean_id)
        or len(sign_pk) != 32
        or len(kem_pk) != 32
        or len(card_sig) != 64
        or issued_at < 0
    ):
        raise SyncWireError("ERR_CRYPTO_SIGNATURE_INVALID", "invalid DeviceCard fields")
    expected_id = _derive_device_id(sign_pk)
    if not hmac.compare_digest(clean_id.encode("ascii"), expected_id.encode("ascii")):
        raise SyncWireError("ERR_CRYPTO_SIGNATURE_INVALID", "device_id mismatch")
    msg = _device_card_sign_input(sign_pk, kem_pk, issued_at)
    if not _ed25519_verify_strict(sign_pk, msg, card_sig):
        raise SyncWireError("ERR_CRYPTO_SIGNATURE_INVALID", "invalid DeviceCard signature")


@dataclass
class _BridgeState:
    cfg_dir: Path
    endpoint: str
    access_key: str
    tls_mode: str
    spki_pins: list[str]
    relay_id: str
    local_label: str
    device_id: str
    sig_seed: bytes
    sig_pk: bytes
    kem_sk: bytes
    kem_pk: bytes
    mailbox_id: str
    mailbox_auth_seed: bytes
    mailbox_auth_pk: bytes


def load_bridge_state(cfg_dir: Path) -> _BridgeState | None:
    ks_path = cfg_dir / "keystore.json"
    if not ks_path.is_file():
        return None
    try:
        ks = json.loads(ks_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(ks, dict):
        return None
    seed_b64u = str(ks.get("master_seed_b64u") or ks.get("masterSeedB64u") or "").strip()
    if not seed_b64u:
        return None
    relays = ks.get("relays")
    if not isinstance(relays, dict) or not relays:
        return None
    default_prof: dict[str, Any] | None = None
    for prof in relays.values():
        if isinstance(prof, dict):
            if prof.get("is_default") or prof.get("isDefault") or default_prof is None:
                default_prof = prof
    if not default_prof:
        return None
    endpoint = str(default_prof.get("endpoint") or "").strip().rstrip("/")
    access_key = str(default_prof.get("access_key") or default_prof.get("accessKey") or "").strip()
    if not endpoint or len(access_key) < 32:
        return None

    raw_pins = default_prof.get("spki_pins") or default_prof.get("spkiPins") or []
    pins: list[str] = []
    if isinstance(raw_pins, list):
        for p in raw_pins:
            s = str(p or "").strip().lower()
            if s.startswith("sha256:"):
                s = s[7:]
            if len(s) == 64 and all(c in "0123456789abcdef" for c in s) and s not in pins:
                pins.append(s)
    single_pin = str(default_prof.get("spki_pin") or default_prof.get("spkiPin") or "").strip().lower()
    if single_pin.startswith("sha256:"):
        single_pin = single_pin[7:]
    if len(single_pin) == 64 and all(c in "0123456789abcdef" for c in single_pin) and single_pin not in pins:
        pins.append(single_pin)

    tls_mode = str(default_prof.get("tls_mode") or default_prof.get("tlsMode") or "").strip().lower()
    if not tls_mode:
        tls_mode = "spki_pin" if pins else "system_ca"
    elif tls_mode == "ca":
        tls_mode = "system_ca"

    try:
        master_seed = b64u_decode(seed_b64u)
    except Exception:
        return None
    if len(master_seed) != 32:
        return None

    master_prk = _hkdf_extract(b"synctool-v1/master-seed-salt", master_seed)
    sig_seed = _hkdf_expand(master_prk, b"synctool-v1/ed25519-sign", 32)
    kem_sk = _hkdf_expand(master_prk, b"synctool-v1/x25519-kem", 32)
    sig_pk = Ed25519PrivateKey.from_private_bytes(sig_seed).public_key().public_bytes(
        serialization.Encoding.Raw,
        serialization.PublicFormat.Raw,
    )
    kem_pk = X25519PrivateKey.from_private_bytes(kem_sk).public_key().public_bytes(
        serialization.Encoding.Raw,
        serialization.PublicFormat.Raw,
    )
    device_id = _derive_device_id(sig_pk)
    relay_id = str(default_prof.get("relay_id") or default_prof.get("relayId") or "").strip() or _derive_relay_id(endpoint)
    mb_auth_seed = _hkdf_expand(master_prk, f"synctool-v1/mailbox-auth/{relay_id}".encode("utf-8"), 32)
    mb_auth_pk = Ed25519PrivateKey.from_private_bytes(mb_auth_seed).public_key().public_bytes(
        serialization.Encoding.Raw,
        serialization.PublicFormat.Raw,
    )
    mailbox_id = _derive_mailbox_id(mb_auth_pk)
    local_label = str(ks.get("local_label") or ks.get("localLabel") or "").strip()

    return _BridgeState(
        cfg_dir=cfg_dir,
        endpoint=endpoint,
        access_key=access_key,
        tls_mode=tls_mode,
        spki_pins=pins,
        relay_id=relay_id,
        local_label=local_label,
        device_id=device_id,
        sig_seed=sig_seed,
        sig_pk=sig_pk,
        kem_sk=kem_sk,
        kem_pk=kem_pk,
        mailbox_id=mailbox_id,
        mailbox_auth_seed=mb_auth_seed,
        mailbox_auth_pk=mb_auth_pk,
    )


# ---------------------------------------------------------------------------
# Signed Relay Transport with SPKI Pinning & Clock-Skew Retry
# ---------------------------------------------------------------------------


class _RelayHttpClient:
    def __init__(self, st: _BridgeState) -> None:
        self.st = st
        parsed = urllib.parse.urlsplit(st.endpoint)
        self.scheme = (parsed.scheme or "https").lower()
        self.host = parsed.hostname or ""
        self.port = parsed.port or (443 if self.scheme == "https" else 80)
        self._lock = threading.Lock()
        self._clock_offset_sec = 0

    def _unix_now(self) -> int:
        with self._lock:
            return int(time.time()) + self._clock_offset_sec

    def _calibrate_offset(self, server_ts: int) -> None:
        if not (_MIN_VALID_SERVER_TS <= server_ts <= _MAX_VALID_SERVER_TS):
            return
        raw_off = int(server_ts) - int(time.time())
        clamped = max(-_MAX_CLOCK_OFFSET_SEC, min(_MAX_CLOCK_OFFSET_SEC, raw_off))
        with self._lock:
            self._clock_offset_sec = clamped

    def _open_conn(self, timeout: float) -> http.client.HTTPConnection:
        if self.scheme != "https":
            conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
            conn.connect()
            return conn

        if self.st.tls_mode == "spki_pin":
            if not self.st.spki_pins:
                raise SyncWireError("ERR_TLS_PIN_MISMATCH", "missing SPKI pin")
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            if hasattr(ssl, "TLSVersion") and hasattr(ssl.TLSVersion, "TLSv1_3"):
                ctx.minimum_version = ssl.TLSVersion.TLSv1_3
            conn = http.client.HTTPSConnection(self.host, self.port, timeout=timeout, context=ctx)
            conn.connect()
            try:
                der_cert = conn.sock.getpeercert(binary_form=True) if conn.sock else None
                if not der_cert:
                    raise SyncWireError("ERR_TLS_CERT_INVALID", "empty peer TLS certificate")
                cert_obj = x509.load_der_x509_certificate(der_cert)
                spki_bytes = cert_obj.public_key().public_bytes(
                    serialization.Encoding.DER,
                    serialization.PublicFormat.SubjectPublicKeyInfo,
                )
                got_pin = hashlib.sha256(spki_bytes).hexdigest()
                if not any(hmac.compare_digest(got_pin, pin) for pin in self.st.spki_pins):
                    raise SyncWireError("ERR_TLS_PIN_MISMATCH", "relay SPKI pin mismatch")
            except SyncWireError:
                with contextlib.suppress(Exception):
                    conn.close()
                raise
            except Exception as exc:
                with contextlib.suppress(Exception):
                    conn.close()
                raise SyncWireError("ERR_TLS_CERT_INVALID", str(exc)) from exc
            return conn

        ctx = ssl.create_default_context()
        if hasattr(ssl, "TLSVersion") and hasattr(ssl.TLSVersion, "TLSv1_3"):
            ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        conn = http.client.HTTPSConnection(self.host, self.port, timeout=timeout, context=ctx)
        conn.connect()
        return conn

    def _sign_headers(
        self,
        method: str,
        path_and_query: str,
        *,
        control_body: bytes | None = None,
        stream_len: int | None = None,
        room_token: str = "",
        deposit_token: str = "",
        upload_token: str = "",
        mailbox_auth: bool = False,
        content_type: str = "",
    ) -> dict[str, str]:
        ts = str(self._unix_now())
        nonce = secrets.token_hex(16)
        if stream_len is not None:
            body_binding = f"stream:{int(stream_len)}"
        else:
            body_binding = f"sha256:{_sha256(control_body or b'').hex()}"
        if deposit_token:
            extra = f"deposit:{_sha256(b'synctool-v1/deposit-token:', deposit_token.encode('utf-8')).hex()}"
        elif upload_token:
            extra = f"upload:{_sha256(b'synctool-v1/upload-token:', upload_token.encode('utf-8')).hex()}"
        else:
            extra = ""

        canon = f"{method.upper()}\n{path_and_query}\n{ts}\n{nonce}\n{body_binding}\n{extra}"
        relay_hmac_key = _sha256(b"synctool-v1/access-key:", self.st.access_key.encode("utf-8"))
        sig = _hmac_sha256(relay_hmac_key, canon.encode("utf-8")).hex()

        headers: dict[str, str] = {
            "X-Sync-Client": "synctool-py/1.0",
            "X-Sync-TS": ts,
            "X-Sync-Nonce": nonce,
            "X-Sync-Sig": sig,
        }
        if content_type:
            headers["Content-Type"] = content_type
        if room_token:
            headers["X-Sync-Room-Token"] = room_token
        if deposit_token:
            headers["X-Sync-Deposit-Token"] = deposit_token
        if upload_token:
            headers["X-Sync-Upload-Token"] = upload_token
        if mailbox_auth:
            mb_in = (
                f"synctool-v1/mailbox-auth\n{method.upper()}\n{path_and_query}\n"
                f"{self.st.mailbox_id}\n{ts}\n{nonce}\n{body_binding}"
            ).encode("utf-8")
            mb_sig = Ed25519PrivateKey.from_private_bytes(self.st.mailbox_auth_seed).sign(mb_in)
            headers["X-Sync-Mailbox-Sig"] = b64u_encode(mb_sig)
        return headers

    @staticmethod
    def _decode_wire_error(status: int, body: bytes) -> SyncWireError:
        try:
            parsed = json.loads(body.decode("utf-8", errors="replace"))
        except Exception:
            parsed = None
        if isinstance(parsed, dict):
            err = parsed.get("error") if isinstance(parsed.get("error"), dict) else parsed
            code = str(err.get("code") or "").strip()
            msg = str(err.get("message") or "").strip()
            details = err.get("details") if isinstance(err.get("details"), dict) else {}
            if code:
                return SyncWireError(code, msg, http_status=status, details=details)
        fallback = "ERR_NOT_FOUND" if status == 404 else ("ERR_ROOM_BURNED" if status == 410 else "ERR_RELAY_UNREACHABLE")
        return SyncWireError(fallback, f"HTTP {status}", http_status=status)

    def do_control(
        self,
        method: str,
        path_and_query: str,
        *,
        json_obj: Any = None,
        room_token: str = "",
        mailbox_auth: bool = False,
        timeout: float = 20.0,
    ) -> bytes:
        raw_body: bytes | None = None
        ctype = ""
        if json_obj is not None:
            raw_body = json.dumps(json_obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            ctype = "application/json; charset=utf-8"

        for attempt in range(2):
            headers = self._sign_headers(
                method,
                path_and_query,
                control_body=raw_body,
                room_token=room_token,
                mailbox_auth=mailbox_auth,
                content_type=ctype,
            )
            body_to_send = raw_body if raw_body is not None else (b"" if method.upper() in ("POST", "PUT", "PATCH") else None)
            if body_to_send is not None:
                headers["Content-Length"] = str(len(body_to_send))

            conn: http.client.HTTPConnection | None = None
            try:
                conn = self._open_conn(timeout=timeout)
                conn.request(method.upper(), path_and_query, body=body_to_send, headers=headers)
                resp = conn.getresponse()
                data = resp.read(4 * 1024 * 1024 + 1)
                if len(data) > 4 * 1024 * 1024:
                    raise SyncWireError("ERR_BAD_REQUEST", "control response exceeded 4 MiB")
                if 200 <= resp.status <= 299:
                    return data
                if 300 <= resp.status <= 399:
                    raise SyncWireError("ERR_RELAY_UNREACHABLE", "redirect blocked", http_status=resp.status)
                werr = self._decode_wire_error(resp.status, data)
            except SyncWireError as werr_exc:
                werr = werr_exc
            except (OSError, http.client.HTTPException) as exc:
                raise SyncWireError("ERR_RELAY_UNREACHABLE", str(exc)) from exc
            finally:
                if conn is not None:
                    with contextlib.suppress(Exception):
                        conn.close()

            if werr.code == "ERR_CLOCK_SKEW" and attempt == 0:
                srv_ts_raw = werr.details.get("server_ts")
                try:
                    srv_ts = int(srv_ts_raw)
                except (TypeError, ValueError):
                    srv_ts = 0
                if _MIN_VALID_SERVER_TS <= srv_ts <= _MAX_VALID_SERVER_TS:
                    self._calibrate_offset(srv_ts)
                    continue
            raise werr
        raise SyncWireError("ERR_CLOCK_SKEW", "clock skew persisted")


# ---------------------------------------------------------------------------
# Ephemeral 127.0.0.1 Join-Replay Proxy for `synctool recv` (`oneshot`/`direct`)
# ---------------------------------------------------------------------------


class _ThreadedLoopbackServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = False


class _OneShotJoinReplayProxy:
    """Replays the already-consumed `POST /v1/rooms/<id>/join` once to `synctool recv`
    on `127.0.0.1`, and transparently forwards all subsequent room/pipe/chunk/SSE
    requests to the real upstream relay with SPKI pin verification.
    """

    def __init__(self, client: _RelayHttpClient, room_id: str, join_resp_bytes: bytes) -> None:
        self._client = client
        self._join_path = f"/v1/rooms/{room_id}/join"
        self._join_resp_bytes = join_resp_bytes
        self._join_lock = threading.Lock()
        self._join_replayed = False
        self._closed = False

        proxy_ref = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                return

            def _dispatch(self) -> None:
                if proxy_ref._closed:
                    self.send_error(503)
                    return

                clen_hdr = self.headers.get("Content-Length")
                req_body = b""
                if clen_hdr is not None:
                    try:
                        nbytes = int(clen_hdr)
                    except ValueError:
                        nbytes = 0
                    if nbytes > 0:
                        req_body = self.rfile.read(nbytes)

                if self.command == "POST" and self.path == proxy_ref._join_path:
                    with proxy_ref._join_lock:
                        if not proxy_ref._join_replayed:
                            proxy_ref._join_replayed = True
                            payload = proxy_ref._join_resp_bytes
                            self.send_response(200)
                            self.send_header("Content-Type", "application/json; charset=utf-8")
                            self.send_header("Content-Length", str(len(payload)))
                            self.send_header("Connection", "close")
                            self.end_headers()
                            self.wfile.write(payload)
                            self.wfile.flush()
                            return

                fwd_headers: dict[str, str] = {}
                for hname, hval in self.headers.items():
                    low = hname.lower()
                    if low in ("host", "connection", "proxy-connection", "keep-alive", "transfer-encoding"):
                        continue
                    fwd_headers[hname] = hval
                if req_body or self.command in ("POST", "PUT", "PATCH"):
                    fwd_headers["Content-Length"] = str(len(req_body))
                fwd_headers["Connection"] = "close"

                accept_sse = "text/event-stream" in (self.headers.get("Accept") or "").lower()
                conn: http.client.HTTPConnection | None = None
                try:
                    conn = proxy_ref._client._open_conn(timeout=65.0 if accept_sse else 35.0)
                    conn.request(self.command, self.path, body=req_body if (req_body or self.command in ("POST", "PUT", "PATCH")) else None, headers=fwd_headers)
                    up_resp = conn.getresponse()
                    up_ct = up_resp.getheader("Content-Type") or "application/octet-stream"
                    is_sse = 200 <= up_resp.status <= 299 and "text/event-stream" in up_ct.lower()

                    if is_sse:
                        self.send_response(up_resp.status)
                        self.send_header("Content-Type", up_ct)
                        self.send_header("Cache-Control", "no-cache")
                        self.send_header("Connection", "close")
                        self.end_headers()
                        self.wfile.flush()
                        while not proxy_ref._closed:
                            line = up_resp.fp.readline(65536)
                            if not line:
                                break
                            self.wfile.write(line)
                            if line in (b"\n", b"\r\n"):
                                self.wfile.flush()
                        return

                    data = up_resp.read()
                    self.send_response(up_resp.status)
                    for hk, hv in up_resp.getheaders():
                        if hk.lower() in ("transfer-encoding", "connection", "keep-alive", "content-length"):
                            continue
                        self.send_header(hk, hv)
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    if data:
                        self.wfile.write(data)
                    self.wfile.flush()
                except SyncWireError as werr:
                    err_bytes = json.dumps({"error": werr.to_error_obj()}).encode("utf-8")
                    self.send_response(werr.http_status or 502)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(err_bytes)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    with contextlib.suppress(OSError):
                        self.wfile.write(err_bytes)
                except Exception:
                    with contextlib.suppress(Exception):
                        self.send_error(502)
                finally:
                    if conn is not None:
                        with contextlib.suppress(Exception):
                            conn.close()

            do_GET = _dispatch
            do_POST = _dispatch
            do_PUT = _dispatch
            do_DELETE = _dispatch

        self._server = _ThreadedLoopbackServer(("127.0.0.1", 0), _Handler)
        self.port = int(self._server.server_address[1])
        origin_esc = urllib.parse.quote(f"http://127.0.0.1:{self.port}", safe="")
        key_esc = urllib.parse.quote(client.st.access_key, safe="-._~")
        self.relay_uri = f"synctool://relay?v=1&u={origin_esc}#k={key_esc}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        with contextlib.suppress(Exception):
            self._server.shutdown()
        with contextlib.suppress(Exception):
            self._server.server_close()


# ---------------------------------------------------------------------------
# Responder `purpose == "pair"` Handshake & KeyStore Bind
# ---------------------------------------------------------------------------


def _close_room_best_effort(client: _RelayHttpClient, room_id: str, room_token: str, reason: str) -> None:
    if not room_id or not room_token:
        return
    with contextlib.suppress(Exception):
        client.do_control(
            "POST",
            f"/v1/rooms/{room_id}/close",
            json_obj={"reason": reason},
            room_token=room_token,
            timeout=5.0,
        )


def _post_room_message(client: _RelayHttpClient, room_id: str, room_token: str, kind: str, payload: bytes) -> int:
    resp_bytes = client.do_control(
        "POST",
        f"/v1/rooms/{room_id}/messages",
        json_obj={"kind": kind, "msg_b64": b64u_encode(payload)},
        room_token=room_token,
        timeout=15.0,
    )
    try:
        return int(json.loads(resp_bytes.decode("utf-8")).get("seq") or 0)
    except Exception:
        return 0


def _poll_peer_room_message(
    client: _RelayHttpClient,
    room_id: str,
    room_token: str,
    expected_from: str,
    since_seq: int,
    cancel_event: threading.Event,
    *,
    deadline_mono: float,
) -> tuple[dict[str, Any], int]:
    cur_since = int(since_seq)
    backoff = 0.25
    while not cancel_event.is_set():
        remaining = deadline_mono - time.monotonic()
        if remaining <= 0:
            raise SyncWireError("ERR_RENDEZVOUS_TIMEOUT", "rendezvous timed out")
        wait_sec = max(1, min(5, int(remaining)))
        try:
            raw = client.do_control(
                "GET",
                f"/v1/rooms/{room_id}/events?since={cur_since}&mode=poll&wait_sec={wait_sec}",
                room_token=room_token,
                timeout=float(wait_sec) + 10.0,
            )
            backoff = 0.25
        except SyncWireError as werr:
            if werr.code in ("ERR_ROOM_BURNED", "ERR_NOT_FOUND", "ERR_AUTH_FAILED", "ERR_TLS_PIN_MISMATCH", "ERR_UNSUPPORTED_VERSION"):
                raise
            if cancel_event.wait(backoff):
                break
            backoff = min(backoff * 2.0, 3.0)
            continue

        try:
            pr = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise SyncWireError("ERR_BAD_REQUEST", "invalid poll json") from exc
        for m in pr.get("messages") or []:
            if not isinstance(m, dict):
                continue
            mseq = int(m.get("seq") or 0)
            if mseq > cur_since:
                cur_since = mseq
            if str(m.get("from") or "") == expected_from:
                return m, cur_since
        state = str(pr.get("state") or "")
        if state == "burned":
            raise SyncWireError("ERR_ROOM_BURNED", "room burned")
        if state == "closed":
            raise SyncWireError("ERR_NOT_FOUND", "room closed")
    raise SyncWireError("ERR_CANCELLED", "cancelled")


def _derive_mode2_sas_handshake(
    *,
    room_id: str,
    eph_b_sk_raw: bytes,
    eph_b_pub: bytes,
    n_b: bytes,
    commit_a: bytes,
    e_a_pub: bytes,
    n_a: bytes,
) -> tuple[bytes, bytes, bytes, bytes, bytes, str]:
    # Verify commit_a: SHA256("synctool-v1/commit" || 0x02 || room_id || E_a || n_a)
    expected_commit = _sha256(b"synctool-v1/commit", b"\x02", room_id.encode("ascii"), e_a_pub, n_a)
    if not hmac.compare_digest(expected_commit, commit_a):
        raise SyncWireError("ERR_SAS_MISMATCH", "commit_a mismatch")

    try:
        shared = X25519PrivateKey.from_private_bytes(eph_b_sk_raw).exchange(X25519PublicKey.from_public_bytes(e_a_pub))
    except Exception as exc:
        raise SyncWireError("ERR_CRYPTO_HANDSHAKE_FAILED", "X25519 exchange failed") from exc
    if hmac.compare_digest(shared, b"\x00" * 32):
        raise SyncWireError("ERR_CRYPTO_HANDSHAKE_FAILED", "all-zero X25519 shared secret")

    transcript = b"".join([b"synctool-v1/hs-sas", b"\x02", room_id.encode("ascii"), commit_a, e_a_pub, n_a, eph_b_pub, n_b])
    th = _sha256(transcript)
    prk = _hkdf_extract(th, shared)
    session_key = _hkdf_expand(prk, b"synctool-v1/session-key", 32)
    confirm_a = _hkdf_expand(prk, b"synctool-v1/confirm-a", 32)
    confirm_b = _hkdf_expand(prk, b"synctool-v1/confirm-b", 32)
    mac_a = _hmac_sha256(confirm_a, th)
    mac_b = _hmac_sha256(confirm_b, th)
    sas_bytes = _hkdf_expand(prk, b"synctool-v1/sas", 4)
    sas_int = struct.unpack(">I", sas_bytes)[0] % 1_000_000
    return th, prk, session_key, mac_a, mac_b, f"{sas_int:06d}"


def _sync_mailbox_and_register_token(client: _RelayHttpClient, ks_snapshot: dict[str, Any]) -> tuple[str, str, str] | None:
    caps_raw = client.do_control("GET", "/v1/caps", timeout=15.0)
    try:
        caps = json.loads(caps_raw.decode("utf-8"))
    except Exception:
        caps = {}
    spool_cfg = caps.get("spool") if isinstance(caps.get("spool"), dict) else {}
    if not spool_cfg.get("enabled"):
        return None

    specs: list[dict[str, str]] = []
    seen_tok: set[str] = set()
    devices = ks_snapshot.get("devices") if isinstance(ks_snapshot.get("devices"), dict) else {}
    for card in devices.values():
        if not isinstance(card, dict) or card.get("revoked"):
            continue
        c_relay_id = str(card.get("relay_id") or card.get("relayId") or "")
        if c_relay_id and c_relay_id != client.st.relay_id:
            continue
        if card.get("pending_token_delete") or card.get("pendingTokenDelete"):
            continue
        tid = str(card.get("inbound_token_id") or card.get("inboundTokenId") or "").strip()
        thash = str(card.get("inbound_token_hash") or card.get("inboundTokenHash") or "").strip().lower()
        if tid and len(thash) == 64 and tid not in seen_tok and len(specs) < 16:
            seen_tok.add(tid)
            specs.append({"token_id": tid, "token_hash_hex": thash})

    put_body: dict[str, Any] = {"auth_pk_b64": b64u_encode(client.st.mailbox_auth_pk)}
    if specs:
        put_body["deposit_tokens"] = specs
    try:
        client.do_control("PUT", f"/v1/mailboxes/{client.st.mailbox_id}", json_obj=put_body, mailbox_auth=True, timeout=15.0)
    except SyncWireError as werr:
        if werr.code == "ERR_SPOOL_DISABLED":
            return None
        raise

    raw_token = b64u_encode(secrets.token_bytes(32))
    token_id = f"dt_{secrets.token_hex(8)}"
    token_hash_hex = _sha256(b"synctool-v1/deposit-token:", raw_token.encode("utf-8")).hex()
    try:
        client.do_control(
            "POST",
            f"/v1/mailboxes/{client.st.mailbox_id}/deposit-tokens",
            json_obj={"token_id": token_id, "token_hash_hex": token_hash_hex},
            mailbox_auth=True,
            timeout=15.0,
        )
    except SyncWireError as werr:
        if werr.code == "ERR_SPOOL_DISABLED":
            return None
        raise
    return token_id, token_hash_hex, raw_token


def _run_responder_pair_session(
    engine: Any,
    sess: Any,
    client: _RelayHttpClient,
    joined: dict[str, Any],
    m1: dict[str, Any],
    label_override: str,
    cancel_event: threading.Event,
) -> None:
    room_id = str(joined["room_id"])
    room_token = str(joined["receiver_token"])
    last_seq = int(joined.get("seq") or 0)
    expires_at = int(joined.get("expires_at") or (int(time.time()) + 300))
    deadline = time.monotonic() + max(30.0, min(310.0, float(expires_at - int(time.time())) + 10.0))
    registered_token_id = ""
    bind_succeeded = False

    try:
        mode = int(m1.get("mode") or 0)
        if mode != 2:
            _close_room_best_effort(client, room_id, room_token, "verify_failed")
            raise SyncWireError("ERR_URI_INVALID", "bare room code requires SAS mode=2")

        commit_a = b64u_decode(str(m1.get("commit_a") or ""))
        if len(commit_a) != 32:
            _close_room_best_effort(client, room_id, room_token, "verify_failed")
            raise SyncWireError("ERR_CRYPTO_HANDSHAKE_FAILED", "invalid M1 commit_a")

        eph_b_sk_raw = secrets.token_bytes(32)
        eph_b_pub = X25519PrivateKey.from_private_bytes(eph_b_sk_raw).public_key().public_bytes(
            serialization.Encoding.Raw,
            serialization.PublicFormat.Raw,
        )
        n_b = secrets.token_bytes(32)

        m2_bytes = json.dumps(
            {"proto_v": 1, "mode": 2, "e_b": b64u_encode(eph_b_pub), "n_b": b64u_encode(n_b)},
            separators=(",", ":"),
        ).encode("utf-8")
        seq_m2 = _post_room_message(client, room_id, room_token, "handshake", m2_bytes)
        if seq_m2 > last_seq:
            last_seq = seq_m2

        m3_wire, last_seq = _poll_peer_room_message(
            client, room_id, room_token, "sender", last_seq, cancel_event, deadline_mono=deadline
        )
        m3 = json.loads(b64u_decode(str(m3_wire.get("msg_b64") or "")).decode("utf-8"))
        if int(m3.get("proto_v") or 1) != 1 or int(m3.get("mode") or 0) != 2:
            _close_room_best_effort(client, room_id, room_token, "verify_failed")
            raise SyncWireError("ERR_CRYPTO_HANDSHAKE_FAILED", "invalid M3 header")
        e_a_pub = b64u_decode(str(m3.get("e_a") or ""))
        n_a = b64u_decode(str(m3.get("n_a") or ""))
        got_mac_a = b64u_decode(str(m3.get("mac_a") or ""))
        if len(e_a_pub) != 32 or len(n_a) != 32 or len(got_mac_a) != 32:
            _close_room_best_effort(client, room_id, room_token, "verify_failed")
            raise SyncWireError("ERR_CRYPTO_HANDSHAKE_FAILED", "invalid M3 field lengths")

        try:
            th, prk, session_key, exp_mac_a, mac_b, sas_str = _derive_mode2_sas_handshake(
                room_id=room_id,
                eph_b_sk_raw=eph_b_sk_raw,
                eph_b_pub=eph_b_pub,
                n_b=n_b,
                commit_a=commit_a,
                e_a_pub=e_a_pub,
                n_a=n_a,
            )
        except SyncWireError:
            _close_room_best_effort(client, room_id, room_token, "verify_failed")
            raise
        if not hmac.compare_digest(exp_mac_a, got_mac_a):
            _close_room_best_effort(client, room_id, room_token, "verify_failed")
            raise SyncWireError("ERR_SAS_MISMATCH", "M3 mac_a mismatch")

        m4_bytes = json.dumps({"proto_v": 1, "mode": 2, "mac_b": b64u_encode(mac_b)}, separators=(",", ":")).encode("utf-8")
        seq_m4 = _post_room_message(client, room_id, room_token, "handshake", m4_bytes)
        if seq_m4 > last_seq:
            last_seq = seq_m4

        with sess.lock:
            if sess.state != "cancelled":
                sess.sas = sas_str
                sess.role = "responder"
                sess.responder_acked = True
                sess.state = "awaiting_sas"
            sess.ready_event.set()

        # Wait for initiator to confirm 6-digit SAS and post `PairBindWire` (`frameA`)
        pb_wire_msg, last_seq = _poll_peer_room_message(
            client, room_id, room_token, "sender", last_seq, cancel_event, deadline_mono=deadline
        )
        pb_wire = json.loads(b64u_decode(str(pb_wire_msg.get("msg_b64") or "")).decode("utf-8"))
        if int(pb_wire.get("proto_v") or 1) != 1 or str(pb_wire.get("op") or "pair_bind") != "pair_bind":
            _close_room_best_effort(client, room_id, room_token, "verify_failed")
            raise SyncWireError("ERR_CRYPTO_DECRYPT_FAILED", "invalid PairBindWire")
        ct_a = b64u_decode(str(pb_wire.get("ct") or ""))
        nonce_a = _hkdf_expand(prk, b"synctool-v1/pair-nonce-a", 12)
        nonce_b = _hkdf_expand(prk, b"synctool-v1/pair-nonce-b", 12)
        try:
            pt_a = AESGCM(session_key).decrypt(nonce_a, ct_a, b"synctool-v1/pair-bind/a" + th)
            peer_bind = json.loads(pt_a.decode("utf-8"))
        except (InvalidTag, ValueError, UnicodeDecodeError) as exc:
            _close_room_best_effort(client, room_id, room_token, "verify_failed")
            raise SyncWireError("ERR_CRYPTO_DECRYPT_FAILED", "decrypt PairBind failed") from exc

        dc = peer_bind.get("device_card") if isinstance(peer_bind, dict) else None
        if not isinstance(dc, dict):
            _close_room_best_effort(client, room_id, room_token, "verify_failed")
            raise SyncWireError("ERR_CRYPTO_SIGNATURE_INVALID", "missing device_card")
        peer_id = str(dc.get("device_id") or "").strip().lower()
        peer_sign_pk = b64u_decode(str(dc.get("sign_pk") or ""))
        peer_kem_pk = b64u_decode(str(dc.get("kem_pk") or ""))
        peer_issued_at = int(dc.get("issued_at") or 0)
        peer_card_sig = b64u_decode(str(dc.get("card_sig") or ""))
        try:
            _verify_device_card(peer_id, peer_sign_pk, peer_kem_pk, peer_issued_at, peer_card_sig)
        except SyncWireError:
            _close_room_best_effort(client, room_id, room_token, "verify_failed")
            raise

        # Register local mailbox & deposit token for this peer
        ks_snap = engine._read_keystore_dict(client.st.cfg_dir)
        tok_info = _sync_mailbox_and_register_token(client, ks_snap)
        inbound_tok_id = ""
        inbound_tok_hash = ""
        mb_payload: dict[str, str] | None = None
        if tok_info is not None:
            inbound_tok_id, inbound_tok_hash, raw_tok = tok_info
            registered_token_id = inbound_tok_id
            mb_payload = {
                "relay_origin": client.st.endpoint,
                "mailbox_id": client.st.mailbox_id,
                "deposit_token": raw_tok,
            }

        eff_local_label = (label_override or "").strip() or client.st.local_label or engine._resolve_device_label(client.st.cfg_dir, "")
        local_issued_at = int(time.time())
        local_card_sig = Ed25519PrivateKey.from_private_bytes(client.st.sig_seed).sign(
            _device_card_sign_input(client.st.sig_pk, client.st.kem_pk, local_issued_at)
        )
        local_plat = "macos" if sys.platform == "darwin" else ("windows" if sys.platform == "win32" else "linux")
        local_bind_obj: dict[str, Any] = {
            "device_card": {
                "device_id": client.st.device_id,
                "sign_pk": b64u_encode(client.st.sig_pk),
                "kem_pk": b64u_encode(client.st.kem_pk),
                "issued_at": local_issued_at,
                "card_sig": b64u_encode(local_card_sig),
                "label": eff_local_label,
                "platform": local_plat,
            },
            "mailbox": mb_payload,
        }
        pt_b = json.dumps(local_bind_obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        ct_b = AESGCM(session_key).encrypt(nonce_b, pt_b, b"synctool-v1/pair-bind/b" + th)
        frame_b = json.dumps({"proto_v": 1, "op": "pair_bind", "ct": b64u_encode(ct_b)}, separators=(",", ":")).encode("utf-8")

        # Persist peer DeviceCard atomically into keystore.json BEFORE posting frameB (matches Go/Swift/Kotlin order)
        peer_mb = peer_bind.get("mailbox") if isinstance(peer_bind.get("mailbox"), dict) else None
        peer_relay_origin = str((peer_mb or {}).get("relay_origin") or client.st.endpoint).strip().rstrip("/")
        peer_relay_id = _derive_relay_id(peer_relay_origin) if peer_relay_origin else client.st.relay_id
        peer_mailbox_id = str((peer_mb or {}).get("mailbox_id") or "")
        peer_outbound_tok = str((peer_mb or {}).get("deposit_token") or "")
        peer_label = str(dc.get("label") or "已配对设备")
        peer_platform = str(dc.get("platform") or "")
        paired_at = int(time.time())

        prev_inbound_tok_id = ""
        with engine._cli_lock, engine._lock:
            ks_path = client.st.cfg_dir / "keystore.json"
            ks = engine._read_keystore_dict(client.st.cfg_dir)
            devices_map = ks.get("devices")
            if not isinstance(devices_map, dict):
                devices_map = {}
                ks["devices"] = devices_map
            prev_card = devices_map.get(peer_id)
            if isinstance(prev_card, dict):
                prev_inbound_tok_id = str(prev_card.get("inbound_token_id") or prev_card.get("inboundTokenId") or "")
            devices_map[peer_id] = {
                "device_id": peer_id,
                "label": peer_label,
                "platform": peer_platform,
                "sign_pk": str(dc.get("sign_pk") or ""),
                "kem_pk": str(dc.get("kem_pk") or ""),
                "issued_at": peer_issued_at,
                "card_sig": str(dc.get("card_sig") or ""),
                "relay_origin": peer_relay_origin,
                "relay_id": peer_relay_id,
                "mailbox_id": peer_mailbox_id,
                "outbound_deposit_token": peer_outbound_tok,
                "inbound_token_id": inbound_tok_id,
                "inbound_token_hash": inbound_tok_hash,
                "paired_at": paired_at,
                "revoked": False,
            }
            if label_override and label_override.strip():
                ks["local_label"] = label_override.strip()
            tmp = client.st.cfg_dir / f"keystore.{secrets.token_hex(4)}.tmp"
            try:
                tmp.write_text(json.dumps(ks, ensure_ascii=False, indent=2), encoding="utf-8")
                if os.name != "nt":
                    with contextlib.suppress(OSError):
                        os.chmod(tmp, 0o600)
                replace_with_win_retry(tmp, ks_path)
            except Exception:
                with contextlib.suppress(OSError):
                    tmp.unlink(missing_ok=True)
                raise

        if prev_inbound_tok_id and prev_inbound_tok_id != inbound_tok_id:
            with contextlib.suppress(Exception):
                client.do_control(
                    "DELETE",
                    f"/v1/mailboxes/{client.st.mailbox_id}/deposit-tokens/{prev_inbound_tok_id}",
                    mailbox_auth=True,
                    timeout=8.0,
                )

        _post_room_message(client, room_id, room_token, "handshake", frame_b)
        bind_succeeded = True

        engine._record_peer_activity(peer_id, transfer_ts=paired_at, label_ts=paired_at)
        with engine._lock:
            still_current = sess.epoch == engine._closed_epoch
        if still_current:
            with contextlib.suppress(Exception):
                engine._persist_state()
            with contextlib.suppress(Exception):
                engine.start_bg_watcher()
            if getattr(engine._vault, "is_unlocked", False) and hasattr(engine._vault, "update_peer_label"):
                with contextlib.suppress(Exception):
                    engine._vault.update_peer_label(peer_id, peer_label)

        dev_summary = {
            "id": peer_id,
            "label": peer_label,
            "platform": peer_platform,
            "createdAt": _ts_to_iso(paired_at),
        }
        with sess.lock:
            if sess.state != "cancelled":
                sess.device = dev_summary
                sess.result = {
                    "device_id": peer_id,
                    "label": peer_label,
                    "platform": peer_platform,
                    "paired_at": paired_at,
                }
                sess.state = "paired"
                sess.finished_at = time.monotonic()
            sess.ready_event.set()
    except SyncWireError as werr:
        if not bind_succeeded and registered_token_id:
            with contextlib.suppress(Exception):
                client.do_control(
                    "DELETE",
                    f"/v1/mailboxes/{client.st.mailbox_id}/deposit-tokens/{registered_token_id}",
                    mailbox_auth=True,
                    timeout=5.0,
                )
        with sess.lock:
            if sess.state != "cancelled":
                sess.state = "failed"
                sess.error = _map_sync_error(werr.to_error_obj(), "配对失败")
                sess.finished_at = time.monotonic()
            sess.ready_event.set()
    except Exception:
        if not bind_succeeded and registered_token_id:
            with contextlib.suppress(Exception):
                client.do_control(
                    "DELETE",
                    f"/v1/mailboxes/{client.st.mailbox_id}/deposit-tokens/{registered_token_id}",
                    mailbox_auth=True,
                    timeout=5.0,
                )
        with sess.lock:
            if sess.state != "cancelled":
                sess.state = "failed"
                sess.error = "配对失败"
                sess.finished_at = time.monotonic()
            sess.ready_event.set()


# ---------------------------------------------------------------------------
# Public Entry Point Called by `SyncEngine.pair_accept` & `SyncEngine.recv_oneshot`
# ---------------------------------------------------------------------------


def accept_bare_room_code_on_engine(
    engine: Any,
    raw_code: str,
    *,
    label: str = "",
    expected_purpose: str = "",
    fallback_default: str = "连接失败",
) -> dict[str, Any] | None:
    """Join a bare 8-char room code once, inspect `M1.purpose`, and route to
    either `pair_accept` (Python responder bind) or `recv_oneshot` (`synctool recv`
    via loopback `/join` replay).

    Returns `None` ONLY when `keystore.json` lacks a real `master_seed_b64u`
    (e.g., synthetic unit-test fixtures), allowing `SyncEngine` to fall back to
    its standard `_spawn_session` path.
    """
    cfg_dir = engine._ensure_hydrated()
    st = load_bridge_state(cfg_dir)
    if st is None:
        return None

    try:
        room_id = normalize_room_code(raw_code)
    except SyncWireError as werr:
        return {"ok": False, "error": _map_sync_error(werr.to_error_obj(), fallback_default)}

    client = _RelayHttpClient(st)
    try:
        join_bytes = client.do_control("POST", f"/v1/rooms/{room_id}/join", json_obj={}, timeout=15.0)
        joined = json.loads(join_bytes.decode("utf-8"))
        if not isinstance(joined, dict) or not joined.get("receiver_token"):
            return {"ok": False, "error": fallback_default}
    except SyncWireError as werr:
        return {"ok": False, "error": _map_sync_error(werr.to_error_obj(), fallback_default)}
    except Exception:
        return {"ok": False, "error": fallback_default}

    room_token = str(joined["receiver_token"])
    messages = joined.get("messages") if isinstance(joined.get("messages"), list) else []
    if not messages:
        cancel_ev = threading.Event()
        try:
            m1_wire, next_seq = _poll_peer_room_message(
                client,
                room_id,
                room_token,
                "sender",
                int(joined.get("seq") or 0),
                cancel_ev,
                deadline_mono=time.monotonic() + 12.0,
            )
            joined["seq"] = next_seq
            joined["messages"] = [m1_wire]
            messages = [m1_wire]
            join_bytes = json.dumps(joined, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        except SyncWireError as werr:
            _close_room_best_effort(client, room_id, room_token, "cancelled")
            return {"ok": False, "error": _map_sync_error(werr.to_error_obj(), fallback_default)}

    try:
        raw_m1 = b64u_decode(str((messages[0] or {}).get("msg_b64") or ""))
        m1 = json.loads(raw_m1.decode("utf-8"))
        if not isinstance(m1, dict):
            raise ValueError("M1 not object")
    except Exception:
        _close_room_best_effort(client, room_id, room_token, "verify_failed")
        return {"ok": False, "error": _map_sync_error({"code": "ERR_CRYPTO_HANDSHAKE_FAILED"}, fallback_default)}

    proto_v = int(m1.get("proto_v") or 1)
    if proto_v > 1:
        _close_room_best_effort(client, room_id, room_token, "verify_failed")
        return {"ok": False, "error": _map_sync_error({"code": "ERR_UNSUPPORTED_VERSION"}, fallback_default)}
    if proto_v != 1:
        _close_room_best_effort(client, room_id, room_token, "verify_failed")
        return {"ok": False, "error": _map_sync_error({"code": "ERR_CRYPTO_HANDSHAKE_FAILED"}, fallback_default)}

    purpose = str(m1.get("purpose") or "").strip().lower()
    want_purpose = (expected_purpose or "").strip().lower()
    if want_purpose == "pair" and purpose in ("oneshot", "direct"):
        _close_room_best_effort(client, room_id, room_token, "cancelled")
        return {"ok": False, "code": "PURPOSE_MISMATCH", "error": "这是笔记接收码，请到接收页接收"}
    if want_purpose == "oneshot" and purpose == "pair":
        _close_room_best_effort(client, room_id, room_token, "cancelled")
        return {"ok": False, "code": "PURPOSE_MISMATCH", "error": "这是设备配对码，请到设备页配对"}
    if purpose in ("oneshot", "direct"):
        out_dir = Path(tempfile.mkdtemp(prefix=f"RunNote_recv_{os.getpid()}_"))
        with contextlib.suppress(OSError):
            os.chmod(out_dir, 0o700)
        proxy: _OneShotJoinReplayProxy | None = None
        try:
            proxy = _OneShotJoinReplayProxy(client, room_id, join_bytes)
            sess = engine._spawn_session(
                kind="recv",
                mode="sas" if int(m1.get("mode") or 0) == 2 else "qr",
                sub_args=["recv", "--stdin", "--out", str(out_dir)],
                initial_stdin=room_id + "\n",
                cleanup_dir=out_dir,
                extra_env={"SYNCTOOL_RELAY": proxy.relay_uri},
                cancel_fn=proxy.close,
                wait_ready_sec=10.0,
            )
            out_dir = None  # Transferred to session cleanup
            proxy = None  # Transferred to session cancel_fn / reader loop cleanup
            return engine._serialize_session(sess)
        except Exception:
            if proxy is not None:
                proxy.close()
            _close_room_best_effort(client, room_id, room_token, "cancelled")
            return {"ok": False, "error": "接收失败"}
        finally:
            if out_dir is not None:
                from .qr_codec import _secure_delete_dir

                _secure_delete_dir(out_dir)

    if purpose == "pair":
        cancel_event = threading.Event()

        def _cancel_pair() -> None:
            if not cancel_event.is_set():
                cancel_event.set()
                threading.Thread(
                    target=_close_room_best_effort,
                    args=(client, room_id, room_token, "cancelled"),
                    daemon=True,
                ).start()

        sess = engine._register_custom_session(
            kind="pair_accept",
            mode="sas",
            cancel_fn=_cancel_pair,
        )
        t = threading.Thread(
            target=_run_responder_pair_session,
            args=(engine, sess, client, joined, m1, label or "", cancel_event),
            daemon=True,
        )
        t.start()
        sess.ready_event.wait(timeout=10.0)
        return engine._serialize_session(sess)

    _close_room_best_effort(client, room_id, room_token, "verify_failed")
    return {"ok": False, "error": _map_sync_error({"code": "ERR_INVALID_STATE"}, fallback_default)}
