"""Cryptographic primitives & atomic file I/O for RunNote portable vault.

Uses envelope encryption:
- Random 256-bit DEK encrypts all vault payloads with AES-256-GCM (`RNVT` envelope).
- In "password" mode, Argon2id derives a 256-bit KEK to wrap the DEK.
- In "local" mode, a random local wrap key wraps the DEK until the user sets a password.
"""

from __future__ import annotations

import base64
import json
import os
import secrets
import struct
import time
import zlib
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id

MAGIC = b"RNVT"
FORMAT_VERSION = 1

KIND_CONFIG = 1
KIND_INDEX = 2
KIND_NOTE = 3
KIND_ASSET = 4

FLAG_COMPRESSED = 0x01

HEADER_STRUCT = struct.Struct(">4sBBB12s")  # magic(4), ver(1), kind(1), flags(1), nonce(12) = 19 bytes

DEFAULT_KDF_PARAMS = {
    "algorithm": "argon2id",
    "memory_cost": 65536,  # 64 MiB
    "iterations": 3,
    "lanes": 4,
    "key_len": 32,
}


class VaultCryptoError(Exception):
    """Base error for RunNote cryptographic failures."""


class VaultAuthError(VaultCryptoError):
    """Raised when password/KEK authentication fails."""


class VaultCorruptionError(VaultCryptoError):
    """Raised when an encrypted file fails integrity or format verification."""


def b64e(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def b64d(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"))


def generate_dek() -> bytes:
    return os.urandom(32)


def generate_salt(length: int = 16) -> bytes:
    return os.urandom(length)


def derive_kek(
    password: str,
    salt: bytes,
    *,
    memory_cost: int = DEFAULT_KDF_PARAMS["memory_cost"],
    iterations: int = DEFAULT_KDF_PARAMS["iterations"],
    lanes: int = DEFAULT_KDF_PARAMS["lanes"],
    key_len: int = DEFAULT_KDF_PARAMS["key_len"],
) -> bytes:
    kdf = Argon2id(
        salt=salt,
        length=key_len,
        iterations=iterations,
        lanes=lanes,
        memory_cost=memory_cost,
    )
    return kdf.derive(password.encode("utf-8"))


def _wrap_aad(vault_id: str, auth_mode: str, version: int) -> bytes:
    return f"runnote:wrap:v{version}:{vault_id}:{auth_mode}".encode("utf-8")


def wrap_dek(
    dek: bytes,
    kek: bytes,
    *,
    vault_id: str,
    auth_mode: str,
    version: int = FORMAT_VERSION,
) -> dict[str, str]:
    nonce = os.urandom(12)
    aad = _wrap_aad(vault_id, auth_mode, version)
    ct = AESGCM(kek).encrypt(nonce, dek, aad)
    return {"nonce": b64e(nonce), "ciphertext": b64e(ct)}


def unwrap_dek(
    wrapped: dict[str, str],
    kek: bytes,
    *,
    vault_id: str,
    auth_mode: str,
    version: int = FORMAT_VERSION,
) -> bytes:
    try:
        nonce = b64d(wrapped["nonce"])
        ct = b64d(wrapped["ciphertext"])
        aad = _wrap_aad(vault_id, auth_mode, version)
        dek = AESGCM(kek).decrypt(nonce, ct, aad)
    except (KeyError, ValueError, InvalidTag) as exc:
        raise VaultAuthError("密码不正确或密钥验证失败") from exc
    if len(dek) != 32:
        raise VaultCorruptionError("无效的数据密钥长度")
    return dek


def encrypt_envelope(
    data: bytes,
    dek: bytes,
    *,
    kind: int,
    file_id: str,
    compress: bool = True,
) -> bytes:
    flags = FLAG_COMPRESSED if compress else 0
    payload = zlib.compress(data, level=6) if compress else data
    nonce = os.urandom(12)
    header = HEADER_STRUCT.pack(MAGIC, FORMAT_VERSION, kind, flags, nonce)
    aad = header + file_id.encode("utf-8")
    ct = AESGCM(dek).encrypt(nonce, payload, aad)
    return header + ct


def decrypt_envelope(
    blob: bytes,
    dek: bytes,
    *,
    expected_kind: int | None,
    file_id: str,
) -> bytes:
    if len(blob) < HEADER_STRUCT.size + 16:
        raise VaultCorruptionError("加密文件已损坏或长度不足")
    header = blob[: HEADER_STRUCT.size]
    magic, version, kind, flags, nonce = HEADER_STRUCT.unpack(header)
    if magic != MAGIC:
        raise VaultCorruptionError("非润记加密文件格式")
    if version != FORMAT_VERSION:
        raise VaultCorruptionError(f"不支持的加密格式版本: {version}")
    if expected_kind is not None and kind != expected_kind:
        raise VaultCorruptionError("文件类型标识不匹配")
    aad = header + file_id.encode("utf-8")
    try:
        payload = AESGCM(dek).decrypt(nonce, blob[HEADER_STRUCT.size :], aad)
    except InvalidTag as exc:
        raise VaultCorruptionError("文件认证失败，可能已损坏或被篡改") from exc
    if flags & FLAG_COMPRESSED:
        try:
            return zlib.decompress(payload)
        except zlib.error as exc:
            raise VaultCorruptionError("解压失败，文件可能已损坏") from exc
    return payload


def encrypt_json(obj: Any, dek: bytes, *, kind: int, file_id: str) -> bytes:
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return encrypt_envelope(raw, dek, kind=kind, file_id=file_id, compress=True)


def decrypt_json(blob: bytes, dek: bytes, *, expected_kind: int | None, file_id: str) -> Any:
    raw = decrypt_envelope(blob, dek, expected_kind=expected_kind, file_id=file_id)
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise VaultCorruptionError("JSON 解析失败") from exc


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Atomically write bytes via sibling temp file + fsync + os.replace (with Windows AV retry)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    try:
        with open(tmp_path, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        last_exc: OSError | None = None
        for attempt in range(6):
            try:
                os.replace(tmp_path, path)
                last_exc = None
                break
            except PermissionError as exc:
                last_exc = exc
                time.sleep(0.02 * (attempt + 1))
            except OSError as exc:
                if getattr(exc, "winerror", None) in (5, 32):
                    last_exc = exc
                    time.sleep(0.02 * (attempt + 1))
                else:
                    raise
        if last_exc is not None:
            raise last_exc
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise


def atomic_write_json(path: Path, obj: Any) -> None:
    raw = json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8")
    atomic_write_bytes(path, raw)


def zero_bytearray(buf: bytearray | None) -> None:
    if buf is None:
        return
    for i in range(len(buf)):
        buf[i] = 0
