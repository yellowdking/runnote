"""Portable per-note secondary privacy lock (`runnote/domains/note_lock_api.py`)."""

from __future__ import annotations

import base64, binascii, hashlib, hmac, os, threading
from datetime import datetime, timezone
from typing import Any

from .diag import _err, diag_logger

NOTE_LOCK_PBKDF2_ITERATIONS = 120_000
NOTE_LOCK_SALT_LEN = 16
NOTE_LOCK_DK_LEN = 32
NOTE_LOCK_DOMAIN_PREFIX = "runnote:note-lock:v1:"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def derive_note_lock_verifier(note_id: str, passcode: str, salt_bytes: bytes, iterations: int = NOTE_LOCK_PBKDF2_ITERATIONS) -> bytes:
    """Derive cross-platform portable 32-byte HMAC-SHA256 verifier bound to `note_id`."""
    dk = hashlib.pbkdf2_hmac("sha256", passcode.encode("utf-8"), bytes(salt_bytes), int(iterations), dklen=NOTE_LOCK_DK_LEN)
    return hmac.new(dk, f"{NOTE_LOCK_DOMAIN_PREFIX}{note_id}".encode("utf-8"), hashlib.sha256).digest()


def build_note_lock_dict(
    note_id: str,
    passcode: str,
    *,
    salt_bytes: bytes | None = None,
    iterations: int = NOTE_LOCK_PBKDF2_ITERATIONS,
    updated_at: str | None = None,
) -> dict[str, Any]:
    """Validate `passcode` and construct canonical `note['noteLock']` metadata."""
    if not isinstance(passcode, str) or len(passcode.strip()) < 4:
        raise ValueError("口令至少需要 4 位字符")
    nid = str(note_id or "").strip()
    if not nid:
        raise ValueError("无效的笔记 ID")
    raw_salt = bytes(salt_bytes) if salt_bytes is not None else os.urandom(NOTE_LOCK_SALT_LEN)
    if len(raw_salt) != NOTE_LOCK_SALT_LEN:
        raise ValueError("盐值长度无效")
    iters = max(1, int(iterations or NOTE_LOCK_PBKDF2_ITERATIONS))
    verifier_bytes = derive_note_lock_verifier(nid, passcode, raw_salt, iters)
    return {
        "enabled": True,
        "salt": base64.b64encode(raw_salt).decode("ascii"),
        "iterations": iters,
        "verifier": base64.b64encode(verifier_bytes).decode("ascii"),
        "updatedAt": str(updated_at or _utc_now_iso()),
    }


def normalize_note_lock(raw_lock: Any) -> dict[str, Any] | None:
    """Normalize a `noteLock` dict or return `None` when absent/disabled/malformed."""
    if not isinstance(raw_lock, dict) or not bool(raw_lock.get("enabled", False)):
        return None
    try:
        salt_raw = base64.b64decode(str(raw_lock.get("salt") or "").strip(), validate=True)
        ver_raw = base64.b64decode(str(raw_lock.get("verifier") or "").strip(), validate=True)
        iters = int(raw_lock.get("iterations") or NOTE_LOCK_PBKDF2_ITERATIONS)
    except (binascii.Error, ValueError, TypeError):
        return None
    if len(salt_raw) != NOTE_LOCK_SALT_LEN or len(ver_raw) != NOTE_LOCK_DK_LEN or iters < 1:
        return None
    return {
        "enabled": True,
        "salt": base64.b64encode(salt_raw).decode("ascii"),
        "iterations": iters,
        "verifier": base64.b64encode(ver_raw).decode("ascii"),
        "updatedAt": str(raw_lock.get("updatedAt") or ""),
    }


def is_note_lock_enabled(note_or_entry: dict[str, Any] | None) -> bool:
    if not isinstance(note_or_entry, dict):
        return False
    if "noteLock" in note_or_entry:
        return normalize_note_lock(note_or_entry.get("noteLock")) is not None
    return bool(note_or_entry.get("noteLocked", False))


def verify_note_lock_passcode(note_id: str, passcode: str, raw_lock: Any) -> bool:
    """Constant-time verification of `passcode` against `raw_lock`."""
    norm = normalize_note_lock(raw_lock)
    if norm is None or not isinstance(passcode, str) or not passcode:
        return False
    actual = derive_note_lock_verifier(str(note_id or "").strip(), passcode, base64.b64decode(norm["salt"]), int(norm["iterations"]))
    return hmac.compare_digest(actual, base64.b64decode(norm["verifier"]))


def build_locked_note_payload(note_id: str, summary: dict[str, Any]) -> dict[str, Any]:
    """Build zero-body metadata stub returned across JS bridge when a note is locked."""
    return {
        "id": note_id,
        "type": summary.get("type", "text"),
        "title": summary.get("title", "未命名笔记"),
        "notebookId": summary.get("notebookId"),
        "tags": list(summary.get("tags") or []),
        "pinned": bool(summary.get("pinned", False)),
        "favorite": bool(summary.get("favorite", False)),
        "trashed": bool(summary.get("trashed", False)),
        "noteLocked": True,
        "content": {},
    }


class NoteLockApiMixin:
    """JS bridge endpoints for per-note secondary privacy lock."""

    _vault: Any
    _lock: threading.RLock

    def set_note_lock(self, note_id: str, passcode: str, current_passcode: str = "") -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            nid = str(note_id or "").strip()
            note = self._vault.get_note(nid)
            existing_lock = normalize_note_lock(note.get("noteLock"))
            if existing_lock is not None:
                must_verify = self._vault.is_note_locked_effective(nid) or bool(current_passcode)
                if must_verify and not verify_note_lock_passcode(nid, current_passcode or "", existing_lock):
                    return _err("口令错误", code="WRONG_NOTE_PASSCODE")
            new_lock = build_note_lock_dict(nid, passcode)
            note["noteLock"] = new_lock
            self._vault._unlocked_note_ids.add(nid)
            updated_at, summary, sync_meta = self._vault.save_note_full(note, skip_auto_history=True)
            self._schedule_autopush_if_needed(nid, summary)
            diag_logger.record("NOTE", "NOTE-LOCK_SET", "set_note_lock", ok=True)
            return {"ok": True, "updatedAt": updated_at, "summary": summary, "noteLock": new_lock, "syncMeta": sync_meta}

        return self._safe_call(_run)

    def unlock_note(self, note_id: str, passcode: str = "") -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            nid = str(note_id or "").strip()
            note = self._vault.get_note(nid)
            norm_lock = normalize_note_lock(note.get("noteLock"))
            if norm_lock is None:
                return {"ok": True, "note": note, "summary": self._vault.get_note_summary(nid)}
            if not verify_note_lock_passcode(nid, passcode or "", norm_lock):
                return _err("口令错误", code="WRONG_NOTE_PASSCODE")
            unlocked_note, summary = self._vault.mark_note_session_unlocked(nid)
            diag_logger.record("NOTE", "NOTE-UNLOCK", "unlock_note", ok=True)
            return {"ok": True, "note": unlocked_note, "summary": summary}

        return self._safe_call(_run)

    def relock_note(self, note_id: str) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            summary = self._vault.relock_note_session(str(note_id or "").strip())
            diag_logger.record("NOTE", "NOTE-RELOCK", "relock_note", ok=True)
            return {"ok": True, "summary": summary}

        return self._safe_call(_run)

    def remove_note_lock(self, note_id: str, passcode: str = "") -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            nid = str(note_id or "").strip()
            note = self._vault.get_note(nid)
            norm_lock = normalize_note_lock(note.get("noteLock"))
            if norm_lock is None:
                return {"ok": True, "note": note, "summary": self._vault.get_note_summary(nid)}
            if not verify_note_lock_passcode(nid, passcode or "", norm_lock):
                return _err("口令错误", code="WRONG_NOTE_PASSCODE")
            note["noteLock"] = None
            self._vault._unlocked_note_ids.discard(nid)
            updated_at, summary, sync_meta = self._vault.save_note_full(note, skip_auto_history=True)
            self._schedule_autopush_if_needed(nid, summary)
            clean_note = self._vault.get_note(nid)
            diag_logger.record("NOTE", "NOTE-LOCK_REMOVE", "remove_note_lock", ok=True)
            return {"ok": True, "updatedAt": updated_at, "note": clean_note, "summary": summary, "syncMeta": sync_meta}

        return self._safe_call(_run)
