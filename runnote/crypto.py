"""Cryptographic primitives & atomic file I/O for RunNote portable vault.

Uses envelope encryption:
- Random 256-bit DEK encrypts all vault payloads with AES-256-GCM (`RNVT` envelope).
- In "password" mode, Argon2id derives a 256-bit KEK to wrap the DEK.
- In "local" mode, a random local wrap key wraps the DEK until the user sets a password.
"""

from __future__ import annotations

import base64
import hashlib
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

DEFAULT_PBKDF2_ITERATIONS = 210_000
DEFAULT_PBKDF2_PARAMS = {
    "algorithm": "pbkdf2_sha256",
    "iterations": DEFAULT_PBKDF2_ITERATIONS,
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
    algorithm: str = "argon2id",
    memory_cost: int = DEFAULT_KDF_PARAMS["memory_cost"],
    iterations: int = DEFAULT_KDF_PARAMS["iterations"],
    lanes: int = DEFAULT_KDF_PARAMS["lanes"],
    key_len: int = DEFAULT_KDF_PARAMS["key_len"],
) -> bytes:
    alg = (algorithm or "argon2id").strip().lower()
    pwd_bytes = password.encode("utf-8")
    dk_len = max(16, int(key_len))
    if alg in ("pbkdf2_sha256", "pbkdf2-sha256", "pbkdf2"):
        return hashlib.pbkdf2_hmac("sha256", pwd_bytes, salt, max(1, int(iterations)), dklen=dk_len)
    if alg == "argon2id":
        kdf = Argon2id(
            salt=salt,
            length=dk_len,
            iterations=max(1, int(iterations)),
            lanes=max(1, int(lanes)),
            memory_cost=max(8, int(memory_cost)),
        )
        return kdf.derive(pwd_bytes)
    raise VaultCorruptionError(f"不支持的密钥派生算法: {algorithm}")


def derive_kek_from_params(password: str, kdf: dict[str, Any]) -> bytes:
    """Derive 256-bit KEK from a manifest `kdf` dict (`argon2id` or `pbkdf2_sha256`, `key_len` or `keyLen`)."""
    if not isinstance(kdf, dict) or "salt" not in kdf:
        raise VaultCorruptionError("清单密钥参数无效")
    alg = str(kdf.get("algorithm") or "argon2id").strip().lower()
    salt = b64d(str(kdf["salt"]))
    raw_klen = kdf.get("key_len") if kdf.get("key_len") is not None else kdf.get("keyLen")
    key_len = int(raw_klen) if raw_klen is not None else 32
    if alg in ("pbkdf2_sha256", "pbkdf2-sha256", "pbkdf2"):
        iters = int(kdf.get("iterations") or DEFAULT_PBKDF2_ITERATIONS)
        return derive_kek(password, salt, algorithm="pbkdf2_sha256", iterations=iters, key_len=key_len)
    if alg == "argon2id":
        raw_mem = kdf.get("memory_cost") if kdf.get("memory_cost") is not None else kdf.get("memoryCost")
        raw_lanes = kdf.get("lanes") if kdf.get("lanes") is not None else kdf.get("parallelism")
        mem = int(raw_mem) if raw_mem is not None else DEFAULT_KDF_PARAMS["memory_cost"]
        iters = int(kdf.get("iterations") or DEFAULT_KDF_PARAMS["iterations"])
        lanes = int(raw_lanes) if raw_lanes is not None else DEFAULT_KDF_PARAMS["lanes"]
        return derive_kek(
            password,
            salt,
            algorithm="argon2id",
            memory_cost=mem,
            iterations=iters,
            lanes=lanes,
            key_len=key_len,
        )
    raise VaultCorruptionError(f"不支持的密钥派生算法: {alg}")


def _wrap_aad(vault_id: str, auth_mode: str, version: int) -> bytes:
    return f"runnote:wrap:v{version}:{vault_id}:{auth_mode}".encode("utf-8")


def wrap_dek(
    dek: bytes | bytearray,
    kek: bytes | bytearray,
    *,
    vault_id: str,
    auth_mode: str,
    version: int = FORMAT_VERSION,
) -> dict[str, str]:
    nonce = os.urandom(12)
    aad = _wrap_aad(vault_id, auth_mode, version)
    ct = AESGCM(kek).encrypt(nonce, bytes(dek) if not isinstance(dek, (bytes, bytearray)) else dek, aad)
    return {"nonce": b64e(nonce), "ciphertext": b64e(ct)}


def unwrap_dek(
    wrapped: dict[str, str],
    kek: bytes | bytearray,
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
    dek: bytes | bytearray,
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
    dek: bytes | bytearray,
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


def encrypt_json(obj: Any, dek: bytes | bytearray, *, kind: int, file_id: str) -> bytes:
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return encrypt_envelope(raw, dek, kind=kind, file_id=file_id, compress=True)


def decrypt_json(blob: bytes, dek: bytes | bytearray, *, expected_kind: int | None, file_id: str) -> Any:
    raw = decrypt_envelope(blob, dek, expected_kind=expected_kind, file_id=file_id)
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise VaultCorruptionError("JSON 解析失败") from exc


def replace_with_win_retry(tmp_path: Path, target_path: Path) -> None:
    """Replace `target_path` with `tmp_path`, retrying transient Windows AV/Indexer sharing locks."""
    last_exc: OSError | None = None
    try:
        for attempt in range(6):
            try:
                os.replace(tmp_path, target_path)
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


def atomic_write_bytes(path: Path, data: bytes, *, mode: int | None = None) -> None:
    """Atomically write bytes via sibling temp file + fsync + os.replace (with Windows AV retry)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    try:
        with open(tmp_path, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if mode is not None and os.name != "nt":
            try:
                os.chmod(tmp_path, mode)
            except OSError:
                pass
        replace_with_win_retry(tmp_path, path)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise


def atomic_write_json(path: Path, obj: Any, *, mode: int | None = None) -> None:
    raw = json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8")
    atomic_write_bytes(path, raw, mode=mode)


def zero_bytearray(buf: bytearray | None) -> None:
    if buf is None:
        return
    for i in range(len(buf)):
        buf[i] = 0
