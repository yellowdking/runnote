"""Portable per-note secondary privacy lock & OS biometrics (`runnote/domains/note_lock_api.py`)."""

from __future__ import annotations

import base64, binascii, contextlib, hashlib, hmac, os, subprocess, sys, tempfile, threading, time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .diag import _err, diag_logger

NOTE_LOCK_PBKDF2_ITERATIONS = 120_000
NOTE_LOCK_SALT_LEN = 16
NOTE_LOCK_DK_LEN = 32
NOTE_LOCK_DOMAIN_PREFIX = "runnote:note-lock:v1:"
BIO_CACHE_TTL_SEC = 30.0
ROOT = Path(__file__).resolve().parents[2]

biometric_verifier_override: Callable[..., bool] | None = None
biometric_available_override: Callable[[], bool] | None = None

_BIO_LOCK = threading.RLock()
_bio_avail_cache: tuple[float, bool] | None = None
_macos_helper_cache: Path | None = None

_WINRT_BIO_PS_SCRIPT = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; $ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Security.Credentials.UI.UserConsentVerifier, Windows.Security.Credentials.UI, ContentType = WindowsRuntime]
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await-Op($op, [Type]$t, [int]$ms) { $k = $asTask.MakeGenericMethod($t).Invoke($null, @($op)); if (-not $k.Wait($ms)) { throw 'TIMEOUT' }; return $k.Result }
if ($env:RUNNOTE_BIO_MODE -eq 'check') {
  $null = [Windows.Security.Credentials.UI.UserConsentVerifierAvailability, Windows.Security.Credentials.UI, ContentType = WindowsRuntime]
  Write-Output ([string](Await-Op ([Windows.Security.Credentials.UI.UserConsentVerifier]::CheckAvailabilityAsync()) ([Windows.Security.Credentials.UI.UserConsentVerifierAvailability]) 8000))
} else {
  $null = [Windows.Security.Credentials.UI.UserConsentVerificationResult, Windows.Security.Credentials.UI, ContentType = WindowsRuntime]
  Write-Output ([string](Await-Op ([Windows.Security.Credentials.UI.UserConsentVerifier]::RequestVerificationAsync('润记')) ([Windows.Security.Credentials.UI.UserConsentVerificationResult]) 60000))
}
""".strip()

_MACOS_BIO_OBJC_SRC = r"""
#import <Foundation/Foundation.h>
#import <LocalAuthentication/LocalAuthentication.h>
#include <stdio.h>
int main(int argc, const char * argv[]) {
  @autoreleasepool {
    NSString *mode = (argc > 1) ? [NSString stringWithUTF8String:argv[1]] : @"check";
    LAContext *ctx = [[LAContext alloc] init];
    NSError *err = nil;
    BOOL canEval = [ctx canEvaluatePolicy:LAPolicyDeviceOwnerAuthenticationWithBiometrics error:&err];
    if ([mode isEqualToString:@"check"]) { printf("%s\n", canEval ? "Available" : "Unavailable"); return 0; }
    if (!canEval) { printf("Unavailable\n"); return 0; }
    NSString *reason = (argc > 2) ? [NSString stringWithUTF8String:argv[2]] : @"解锁笔记";
    if ([reason length] == 0) reason = @"解锁笔记";
    __block BOOL verified = NO;
    dispatch_semaphore_t sem = dispatch_semaphore_create(0);
    [ctx evaluatePolicy:LAPolicyDeviceOwnerAuthenticationWithBiometrics localizedReason:reason reply:^(BOOL ok, NSError *e) {
      verified = ok; dispatch_semaphore_signal(sem);
    }];
    dispatch_semaphore_wait(sem, dispatch_time(DISPATCH_TIME_NOW, (int64_t)(60 * NSEC_PER_SEC)));
    printf("%s\n", verified ? "Verified" : "Failed");
    return 0;
  }
}
""".strip()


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
    biometric_allowed: bool = True,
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
        "biometricAllowed": bool(biometric_allowed),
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
        "biometricAllowed": bool(raw_lock.get("biometricAllowed", False)),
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
        "noteLockBiometric": bool(summary.get("noteLockBiometric", False)),
        "content": {},
    }


def clear_biometric_cache() -> None:
    global _bio_avail_cache
    with _BIO_LOCK:
        _bio_avail_cache = None


def _invoke_override(fn: Callable[..., Any], reason: str) -> bool:
    try:
        return bool(fn(reason))
    except TypeError:
        return bool(fn())


def _ensure_macos_biometric_helper() -> Path | None:
    global _macos_helper_cache
    with _BIO_LOCK:
        if _macos_helper_cache is not None and _macos_helper_cache.is_file() and os.access(_macos_helper_cache, os.X_OK):
            return _macos_helper_cache
        exe_dir = Path(sys.executable).resolve().parent
        for cand in (
            exe_dir / "runnote_biometric_auth",
            exe_dir.parent / "MacOS" / "runnote_biometric_auth",
            ROOT / "vendor" / "runnote_biometric_auth",
            ROOT / "build" / "runnote_biometric_auth",
        ):
            if cand.is_file() and os.access(cand, os.X_OK):
                _macos_helper_cache = cand
                return cand
        bin_dir = Path.home() / "Library" / "Application Support" / "RunNote" / "bin"
        try:
            bin_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            bin_dir = Path(tempfile.gettempdir()) / "runnote_bin"
            with contextlib.suppress(OSError):
                bin_dir.mkdir(parents=True, exist_ok=True)
        target = bin_dir / "runnote_biometric_auth_v1"
        if target.is_file() and os.access(target, os.X_OK):
            _macos_helper_cache = target
            return target
        tmp_src, tmp_bin = bin_dir / f".bio_{os.getpid()}.m", bin_dir / f".bio_{os.getpid()}.bin"
        try:
            tmp_src.write_text(_MACOS_BIO_OBJC_SRC, encoding="utf-8")
            cmd = ["xcrun", "clang", "-fobjc-arc", "-O2", "-framework", "Foundation", "-framework", "LocalAuthentication", str(tmp_src), "-o", str(tmp_bin)]
            proc = subprocess.run(cmd, capture_output=True, timeout=20.0)
            if proc.returncode == 0 and tmp_bin.is_file():
                os.chmod(tmp_bin, 0o700)
                os.replace(tmp_bin, target)
                _macos_helper_cache = target
                return target
        except Exception:
            pass
        finally:
            with contextlib.suppress(OSError):
                tmp_src.unlink(missing_ok=True)
                tmp_bin.unlink(missing_ok=True)
        return None


def _run_win32_biometric_ps(mode: str, timeout_sec: float) -> str:
    env = {**os.environ, "RUNNOTE_BIO_MODE": mode}
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if sys.platform == "win32" else 0
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _WINRT_BIO_PS_SCRIPT],
        env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout_sec, creationflags=flags,
    )
    return (proc.stdout or "").strip().splitlines()[-1].strip() if proc.returncode == 0 and (proc.stdout or "").strip() else ""


def check_biometric_available(
    *, verifier_override: Callable[..., bool] | None = None, available_override: Callable[[], bool] | None = None
) -> bool:
    """Return `True` iff local OS biometric hardware & enrollment are ready."""
    global _bio_avail_cache
    eff_avail = available_override if available_override is not None else biometric_available_override
    if callable(eff_avail):
        with contextlib.suppress(Exception):
            return bool(eff_avail())
        return False
    eff_ver = verifier_override if verifier_override is not None else biometric_verifier_override
    if callable(eff_ver):
        return True
    now_mono = time.monotonic()
    with _BIO_LOCK:
        if _bio_avail_cache is not None and (now_mono - _bio_avail_cache[0]) < BIO_CACHE_TTL_SEC:
            return _bio_avail_cache[1]
    ready = False
    try:
        if sys.platform == "win32":
            ready = _run_win32_biometric_ps("check", 10.0) == "Available"
        elif sys.platform == "darwin" and (helper := _ensure_macos_biometric_helper()) is not None:
            proc = subprocess.run([str(helper), "check"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=8.0)
            ready = proc.returncode == 0 and (proc.stdout or "").strip().endswith("Available")
    except Exception:
        ready = False
    with _BIO_LOCK:
        _bio_avail_cache = (time.monotonic(), ready)
    return ready


def verify_os_biometrics(reason: str = "解锁笔记", *, verifier_override: Callable[..., bool] | None = None) -> bool:
    """Prompt OS biometric verification and return `True` iff verified."""
    eff_ver = verifier_override if verifier_override is not None else biometric_verifier_override
    if callable(eff_ver):
        with contextlib.suppress(Exception):
            return _invoke_override(eff_ver, reason)
        return False
    try:
        if sys.platform == "win32":
            return _run_win32_biometric_ps("verify", 65.0) == "Verified"
        if sys.platform == "darwin" and (helper := _ensure_macos_biometric_helper()) is not None:
            proc = subprocess.run([str(helper), "verify", str(reason or "解锁笔记")], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=65.0)
            return proc.returncode == 0 and (proc.stdout or "").strip().endswith("Verified")
    except Exception:
        return False
    return False


class NoteLockApiMixin:
    """JS bridge endpoints for per-note secondary privacy lock & OS biometrics."""

    _vault: Any
    _lock: threading.RLock
    _biometric_verifier_override: Callable[..., bool] | None
    _biometric_available_override: Callable[[], bool] | None

    def _resolve_bio_verifier(self) -> Callable[..., bool] | None:
        return getattr(self, "biometric_verifier_override", None) or getattr(self, "_biometric_verifier_override", None)

    def _resolve_bio_available(self) -> Callable[[], bool] | None:
        return getattr(self, "biometric_available_override", None) or getattr(self, "_biometric_available_override", None)

    def get_biometric_status(self) -> dict[str, Any]:
        avail = check_biometric_available(verifier_override=self._resolve_bio_verifier(), available_override=self._resolve_bio_available())
        return {"ok": True, "available": bool(avail)}

    def set_note_lock(self, note_id: str, passcode: str, biometric_allowed: bool = True, current_passcode: str = "") -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            nid = str(note_id or "").strip()
            note = self._vault.get_note(nid)
            existing_lock = normalize_note_lock(note.get("noteLock"))
            if existing_lock is not None:
                must_verify = self._vault.is_note_locked_effective(nid) or bool(current_passcode)
                if must_verify and not verify_note_lock_passcode(nid, current_passcode or "", existing_lock):
                    return _err("口令错误", code="WRONG_NOTE_PASSCODE")
            new_lock = build_note_lock_dict(nid, passcode, biometric_allowed=bool(biometric_allowed))
            note["noteLock"] = new_lock
            self._vault._unlocked_note_ids.add(nid)
            updated_at, summary, sync_meta = self._vault.save_note_full(note, skip_auto_history=True)
            self._schedule_autopush_if_needed(nid, summary)
            diag_logger.record("NOTE", "NOTE-LOCK_SET", "set_note_lock", ok=True, detail=f"bio={bool(biometric_allowed)}")
            return {"ok": True, "updatedAt": updated_at, "summary": summary, "noteLock": new_lock, "syncMeta": sync_meta}

        return self._safe_call(_run)

    def unlock_note(self, note_id: str, passcode: str = "", use_biometrics: bool = False) -> dict[str, Any]:
        nid = str(note_id or "").strip()
        try:
            with self._lock:
                note = self._vault.get_note(nid)
                norm_lock = normalize_note_lock(note.get("noteLock"))
                if norm_lock is None:
                    return {"ok": True, "note": note, "summary": self._vault.get_note_summary(nid)}
                if use_biometrics and not norm_lock.get("biometricAllowed", False):
                    return _err("验证未通过", code="BIOMETRIC_FAILED")
                if not use_biometrics:
                    if not verify_note_lock_passcode(nid, passcode or "", norm_lock):
                        return _err("口令错误", code="WRONG_NOTE_PASSCODE")
                    unlocked_note, summary = self._vault.mark_note_session_unlocked(nid)
                    diag_logger.record("NOTE", "NOTE-UNLOCK", "unlock_note", ok=True, detail="mode=passcode")
                    return {"ok": True, "note": unlocked_note, "summary": summary}

            if not verify_os_biometrics("解锁笔记", verifier_override=self._resolve_bio_verifier()):
                return _err("验证未通过", code="BIOMETRIC_FAILED")

            with self._lock:
                fresh = self._vault.get_note(nid)
                fresh_lock = normalize_note_lock(fresh.get("noteLock"))
                if fresh_lock is not None and not fresh_lock.get("biometricAllowed", False):
                    return _err("验证未通过", code="BIOMETRIC_FAILED")
                unlocked_note, summary = self._vault.mark_note_session_unlocked(nid)
                diag_logger.record("NOTE", "NOTE-UNLOCK", "unlock_note", ok=True, detail="mode=biometric")
                return {"ok": True, "note": unlocked_note, "summary": summary}
        except Exception as exc:
            return self._map_exception(exc)

    def relock_note(self, note_id: str) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            summary = self._vault.relock_note_session(str(note_id or "").strip())
            diag_logger.record("NOTE", "NOTE-RELOCK", "relock_note", ok=True)
            return {"ok": True, "summary": summary}

        return self._safe_call(_run)

    def remove_note_lock(self, note_id: str, passcode: str = "", use_biometrics: bool = False) -> dict[str, Any]:
        nid = str(note_id or "").strip()
        try:
            with self._lock:
                note = self._vault.get_note(nid)
                norm_lock = normalize_note_lock(note.get("noteLock"))
                if norm_lock is None:
                    return {"ok": True, "note": note, "summary": self._vault.get_note_summary(nid)}
                if use_biometrics and not norm_lock.get("biometricAllowed", False):
                    return _err("验证未通过", code="BIOMETRIC_FAILED")
                if not use_biometrics and not verify_note_lock_passcode(nid, passcode or "", norm_lock):
                    return _err("口令错误", code="WRONG_NOTE_PASSCODE")

            if use_biometrics and not verify_os_biometrics("移除锁", verifier_override=self._resolve_bio_verifier()):
                return _err("验证未通过", code="BIOMETRIC_FAILED")

            with self._lock:
                fresh = self._vault.get_note(nid)
                fresh_lock = normalize_note_lock(fresh.get("noteLock"))
                if use_biometrics and fresh_lock is not None and not fresh_lock.get("biometricAllowed", False):
                    return _err("验证未通过", code="BIOMETRIC_FAILED")
                fresh["noteLock"] = None
                self._vault._unlocked_note_ids.discard(nid)
                updated_at, summary, sync_meta = self._vault.save_note_full(fresh, skip_auto_history=True)
                self._schedule_autopush_if_needed(nid, summary)
                clean_note = self._vault.get_note(nid)
                diag_logger.record("NOTE", "NOTE-LOCK_REMOVE", "remove_note_lock", ok=True)
                return {"ok": True, "updatedAt": updated_at, "note": clean_note, "summary": summary, "syncMeta": sync_meta}
        except Exception as exc:
            return self._map_exception(exc)
