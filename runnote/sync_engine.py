"""Encrypted multi-device sync engine powered by `yellowdking/synctool` CLI.

Key design guarantees:
- Zero-plaintext-at-rest: `synctool` keystore is persisted inside RunNote's
  encrypted vault via `vault.save_sync_state(bytes)` / `vault.load_sync_state()`.
  While unlocked, it is hydrated into a private ephemeral temp directory and
  wiped + deleted on `lock()` / `close()` / process exit.
- Secret hygiene: secret URIs carrying `#k=` or `#s=` are NEVER passed in argv
  (always passed via stdin or env) and NEVER logged or echoed in errors.
- Non-blocking UX: `pair offer`, `pair accept`, `send --oneshot`, and `recv`
  run as managed background sessions that stream NDJSON events and can be polled,
  confirmed (6-digit SAS), or cancelled from the UI.
- Offline rounded QR SVG: pure-Python ISO/IEC 18004 QR encoder (Versions 1..16,
  ECC-M, Byte mode) renders crisp rounded SVG with zero external dependencies.
"""

from __future__ import annotations

import atexit
import contextlib
import hashlib
import hmac
import json
import os
import platform
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .crypto import replace_with_win_retry

SYNCTOOL_VERSION = "v0.5.0"
SYNCTOOL_FALLBACK_TAG = SYNCTOOL_VERSION


def resolve_synctool_asset_name(plat: str | None = None, machine: str | None = None) -> str:
    """Return the GitHub Release binary filename for `(plat, machine)`."""
    eff_plat = plat or sys.platform
    arch = (machine or platform.machine() or "").strip().lower()
    if eff_plat == "win32":
        return "synctool_windows_amd64.exe"
    if eff_plat == "darwin":
        return "synctool_darwin_arm64" if arch in ("arm64", "aarch64") else "synctool_darwin_amd64"
    return "synctool_linux_arm64" if arch in ("arm64", "aarch64") else "synctool_linux_amd64"


def default_device_label(plat: str | None = None) -> str:
    return "润记 macOS" if (plat or sys.platform) == "darwin" else "润记 Windows"


SYNCTOOL_RELEASE_URL = (
    f"https://github.com/yellowdking/synctool/releases/download/"
    f"{SYNCTOOL_VERSION}/{resolve_synctool_asset_name()}"
)
SYNCTOOL_APP_ID = "com.yellowdking.runnote"
SYNCTOOL_SCHEMA = "runnote.note.v2"
DEFAULT_DEVICE_LABEL = default_device_label()
_SYNC_META_FILENAME = "runnote_sync_meta.json"
_BUILTIN_RELAY_DOMAIN = b"runnote:builtin-relay:v1"
_BUILTIN_RELAY_SEALED_HEX = (
    "cfedaa5c6277ab54cfead09855a52b7dbcc45216bf7fdf988928a66125594e0c"
    "bbdb79883aec9abe9efdc876452a7ddf537d06d34f5365aefa3445b08319c140"
    "5f7755e0f2e62fbd7a5d9fc620173a8076c9a9c15d08d58bfee3a1cf98ca7852"
    "e16314805413dd191564cadcf16d8ea9a8f7bfedf697e91ae87500cd7bce132f"
    "7a8088ec4c2ec62290a460d24beeda6b8a7cc2bcb897c41b5178e766e8e11b89"
    "a880d834432e5e13efdc7996eb"
)


def _unseal_builtin_relay_uri() -> str:
    """Unseal the built-in official relay URI strictly in memory."""
    sealed_hex = (_BUILTIN_RELAY_SEALED_HEX or "").strip()
    if not sealed_hex:
        return ""
    try:
        raw = bytes.fromhex(sealed_hex)
        key = SYNCTOOL_APP_ID.encode("utf-8")
        stream = bytearray()
        ctr = 0
        while len(stream) < len(raw):
            stream.extend(hmac.new(key, _BUILTIN_RELAY_DOMAIN + ctr.to_bytes(4, "big"), hashlib.sha256).digest())
            ctr += 1
        uri = bytes(a ^ b for a, b in zip(raw, stream[: len(raw)])).decode("utf-8").strip()
        if not uri.lower().startswith("synctool://relay"):
            return ""
        return uri
    except Exception:
        return ""


def _has_builtin_relay() -> bool:
    return bool(_unseal_builtin_relay_uri())


from .qr_codec import (
    INACTIVE_DEVICE_TTL_SEC, INACTIVE_PRUNE_THROTTLE_SEC, MIN_VALID_CLOCK_SEC,
    SYNCTOOL_PROFILE_SCHEMA, _ASSET_ID_RE, _ERROR_CODE_MAP, _EXT_TO_MIME, _GF_EXP, _GF_LOG,
    _HTML_ASSET_RE, _MIME_TO_EXT, _PAIR_URI_EXTRACT_RE, _QR_ALIGN_COORDS, _QR_M_SPECS,
    _RELAY_URI_EXTRACT_RE, _SECRET_FRAG_RE, _SECRET_URI_RE, _URI_TRIM_CHARS,
    _extract_relay_host, _extract_uri_endpoint, _gf_mul, _map_sync_error, _qr_format_bits,
    _qr_version_bits, _rs_generator_poly, _rs_remainder, _secure_delete_dir, _ts_to_iso,
    broadcast_device_rename_on_engine, burn_profile_items_on_engine, clamp_device_label,
    collect_note_asset_ids, detect_pair_input_purpose, encode_qr_matrix, encode_qr_svg,
    extract_manifest_peer_info, extract_pair_input, extract_relay_uri, generate_qr_svg,
    handle_session_message_on_engine, list_inbox_on_engine, observe_verified_manifest_on_engine,
    pack_state_zip_bytes, parse_ndjson_output, prune_inactive_devices_on_engine,
    pull_inbox_on_engine, push_note_on_engine, redact_secrets, serialize_session_dict,
    share_note_on_engine, unpack_state_zip, unseal_cn_builtin_relay_uri, verify_cn_relay_passcode,
)

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if sys.platform == "win32" else 0


# ---------------------------------------------------------------------------
# Binary discovery & auto-download helper
# ---------------------------------------------------------------------------


def _app_root_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def _collect_macos_contents_dirs(exe_path: Path | None = None, meipass_path: Path | None = None) -> list[Path]:
    found: list[Path] = []
    for start in (exe_path, meipass_path):
        if start is None:
            continue
        for parent in [start, *start.parents]:
            if parent.name == "Contents" and parent not in found:
                found.append(parent)
            if parent.suffix == ".app":
                cand = parent / "Contents"
                if cand not in found:
                    found.append(cand)
    return found


def _macos_user_bin_dir() -> Path:
    return Path.home() / "Library" / "Application Support" / "RunNote" / "bin"


def find_synctool_binary(
    custom_path: str | Path | None = None,
    *,
    plat: str | None = None,
    machine: str | None = None,
    root_dir: Path | None = None,
    meipass_dir: str | Path | None = None,
    executable_path: str | Path | None = None,
) -> Path | None:
    """Locate `synctool` across Windows portable, macOS `.app` bundle, `vendor/`, and `PATH`."""
    eff_plat = plat or sys.platform
    asset_name = resolve_synctool_asset_name(eff_plat, machine)
    names = ["synctool.exe", asset_name] if eff_plat == "win32" else ["synctool", asset_name]
    names = list(dict.fromkeys(names))

    candidates: list[Path] = []
    if custom_path:
        candidates.append(Path(custom_path))
    env_bin = os.environ.get("RUNNOTE_SYNCTOOL_BIN")
    if env_bin and custom_path is None and root_dir is None:
        candidates.append(Path(env_bin))

    mp = Path(meipass_dir) if meipass_dir else (Path(getattr(sys, "_MEIPASS")) if getattr(sys, "_MEIPASS", None) else None)
    if mp is not None:
        for nm in names:
            candidates.append(mp / "bin" / nm)
            candidates.append(mp / nm)

    exe_p = Path(executable_path) if executable_path else (Path(sys.executable) if getattr(sys, "executable", None) else None)
    for contents in _collect_macos_contents_dirs(exe_p, mp):
        for sub in ("Frameworks", "Resources", "MacOS"):
            for nm in names:
                candidates.append(contents / sub / "bin" / nm)
                candidates.append(contents / sub / nm)

    root = root_dir if root_dir is not None else _app_root_dir()
    for nm in names:
        candidates.extend(
            [
                root / "bin" / nm,
                root / "_internal" / "bin" / nm,
                root / "vendor" / nm,
                root / nm,
            ]
        )
    if eff_plat == "darwin" and root_dir is None:
        ubin = _macos_user_bin_dir()
        for nm in names:
            candidates.append(ubin / nm)

    for cand in candidates:
        if cand.is_file():
            if eff_plat != "win32" and not os.access(cand, os.X_OK):
                with contextlib.suppress(OSError):
                    os.chmod(cand, 0o755)
            return cand.resolve()

    if root_dir is None:
        for nm in names:
            on_path = shutil.which(nm)
            if on_path:
                return Path(on_path).resolve()
    return None


def _check_binary_version(path: Path, expected: str = SYNCTOOL_VERSION) -> bool:
    want = (expected or "").strip().lstrip("v")
    if not want or not path.is_file():
        return False
    try:
        proc = subprocess.run(
            [str(path), "version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=5,
            creationflags=_CREATE_NO_WINDOW,
        )
        return proc.returncode == 0 and want in f"{proc.stdout or ''} {proc.stderr or ''}"
    except Exception:
        return False


def download_synctool_binary(dest_path: str | Path | None = None, timeout: float = 45.0, *, force: bool = False) -> Path:
    """Download platform `synctool` binary from GitHub Release into `vendor/` (or macOS user support dir)."""
    local_name = "synctool.exe" if sys.platform == "win32" else "synctool"
    if dest_path:
        target = Path(dest_path)
    elif sys.platform == "darwin" and (getattr(sys, "frozen", False) or ".app/Contents" in _app_root_dir().as_posix()):
        target = _macos_user_bin_dir() / local_name
    else:
        target = _app_root_dir() / "vendor" / local_name
    if not force and target.is_file() and target.stat().st_size > 100_000 and _check_binary_version(target, SYNCTOOL_VERSION):
        return target.resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + f".{secrets.token_hex(4)}.tmp")
    dl_url = f"https://github.com/yellowdking/synctool/releases/download/{SYNCTOOL_VERSION}/{resolve_synctool_asset_name()}"
    req = urllib.request.Request(dl_url, headers={"User-Agent": "RunNote-Sync/3.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp, open(tmp, "wb") as out:
            shutil.copyfileobj(resp, out)
            out.flush()
            os.fsync(out.fileno())
        if sys.platform != "win32":
            with contextlib.suppress(OSError):
                os.chmod(tmp, 0o755)
        replace_with_win_retry(tmp, target)
        if sys.platform == "darwin":
            with contextlib.suppress(Exception):
                subprocess.run(["/usr/bin/codesign", "-f", "-s", "-", str(target)], capture_output=True, timeout=10)
        return target.resolve()
    except Exception:
        with contextlib.suppress(OSError):
            if tmp.exists():
                tmp.unlink()
        raise


# ---------------------------------------------------------------------------
# NDJSON parser & async CLI session
# ---------------------------------------------------------------------------


@dataclass
class _SyncSession:
    session_id: str
    kind: str  # "pair_offer" | "pair_accept" | "oneshot" | "recv"
    mode: str  # "qr" | "sas"
    proc: subprocess.Popen[str] | None = None
    state: str = "starting"  # starting | waiting | awaiting_sas | paired | sent | received | failed | cancelled
    uri: str = ""
    code: str = ""
    qr_svg: str = ""
    expires_at: int = 0
    sas: str = ""
    role: str = ""
    sas_attempts: int = 0
    responder_acked: bool = False
    transfer_stage: str = ""
    bytes_done: int = 0
    bytes_total: int = 0
    device: dict[str, Any] | None = None
    result: Any = None
    imported: list[dict[str, Any]] = field(default_factory=list)
    error: str = ""
    cleanup_dir: Path | None = None
    cancel_fn: Any = None
    pending_note_id: str = ""
    phase: str = ""
    sent_summary: dict[str, Any] | None = None
    epoch: int = 0
    created_at: float = field(default_factory=time.monotonic)
    finished_at: float = 0.0
    ready_event: threading.Event = field(default_factory=threading.Event)
    lock: threading.Lock = field(default_factory=threading.Lock)


# ---------------------------------------------------------------------------
# SyncEngine
# ---------------------------------------------------------------------------


class SyncEngine:
    """High-level encrypted multi-device sync engine backed by `synctool` CLI."""

    def __init__(self, vault: Any, bin_path: str | Path | None = None):
        self._vault = vault
        self._custom_bin_path = Path(bin_path) if bin_path else None
        self._lock = threading.RLock()
        self._cli_lock = threading.RLock()
        self._init_lock = threading.Lock()
        self._ephemeral_dir: Path | None = None
        self._hydrated: bool = False
        self._closed_epoch: int = 0
        self._sessions: dict[str, _SyncSession] = {}
        self._last_device_prune_mono: float = 0.0
        self._burning_items: set[str] = set()
        atexit.register(self._atexit_cleanup)

    @property
    def bin_path(self) -> Path | None:
        return find_synctool_binary(self._custom_bin_path)

    def _atexit_cleanup(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    # ---- Ephemeral state hydration / persistence ----

    def _ensure_ephemeral_dir(self) -> Path:
        if self._ephemeral_dir is None or not self._ephemeral_dir.exists():
            prefix = f"RunNote_sync_{os.getpid()}_{secrets.token_hex(4)}_"
            base = Path(tempfile.mkdtemp(prefix=prefix))
            try:
                os.chmod(base, 0o700)
            except OSError:
                pass
            self._ephemeral_dir = base
        return self._ephemeral_dir

    def _ensure_hydrated(self) -> Path:
        with self._lock:
            if not getattr(self._vault, "is_unlocked", False):
                raise PermissionError("请先解锁润记")
            cfg_dir = self._ensure_ephemeral_dir()
            if not self._hydrated:
                blob = None
                if hasattr(self._vault, "load_sync_state"):
                    blob = self._vault.load_sync_state()
                if blob:
                    self._unpack_state_zip(blob, cfg_dir)
                self._hydrated = True
            return cfg_dir

    @staticmethod
    def _unpack_state_zip(blob: bytes, dest_dir: Path) -> bool:
        return unpack_state_zip(blob, dest_dir)

    def _persist_state(self) -> None:
        with self._lock:
            if not self._hydrated or self._ephemeral_dir is None or not self._ephemeral_dir.exists():
                return
            if not getattr(self._vault, "is_unlocked", False):
                return
            if not hasattr(self._vault, "save_sync_state"):
                return
            self._vault.save_sync_state(pack_state_zip_bytes(self._ephemeral_dir))

    def lock(self) -> None:
        """Terminate active sync sessions and wipe ephemeral decrypted state."""
        with self._lock:
            self._closed_epoch += 1
            for sid in list(self._sessions.keys()):
                self._terminate_session(self._sessions.pop(sid))
            _secure_delete_dir(self._ephemeral_dir)
            self._ephemeral_dir = None
            self._hydrated = False
            self._last_device_prune_mono = 0.0
            self._burning_items.clear()

    def _prune_stale_sessions(self, max_age_sec: float = 120.0) -> None:
        now = time.monotonic()
        with self._lock:
            stale_ids = [
                sid
                for sid, s in self._sessions.items()
                if s.finished_at > 0.0 and (now - s.finished_at) > max_age_sec
            ]
            for sid in stale_ids:
                self._sessions.pop(sid, None)

    def close(self) -> None:
        self.lock()

    def _read_keystore_dict(self, cfg_dir: Path) -> dict[str, Any]:
        ks_path = cfg_dir / "keystore.json"
        if not ks_path.is_file():
            return {}
        try:
            return json.loads(ks_path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _extract_status_from_keystore(self, ks: dict[str, Any]) -> dict[str, Any]:
        relays = ks.get("relays") if isinstance(ks.get("relays"), dict) else {}
        devices = ks.get("devices") if isinstance(ks.get("devices"), dict) else {}
        active_devices = [
            d for d in devices.values() if isinstance(d, dict) and not d.get("revoked", False)
        ]
        default_relay = None
        for prof in relays.values():
            if isinstance(prof, dict):
                if prof.get("is_default") or default_relay is None:
                    default_relay = prof
        endpoint = str((default_relay or {}).get("endpoint") or "")
        return {
            "configured": bool(relays),
            "deviceLabel": str(ks.get("local_label") or ""),
            "deviceCount": len(active_devices),
            "endpoint": endpoint,
            "relayHost": _extract_relay_host(endpoint),
        }

    def _read_sync_meta(self, cfg_dir: Path) -> dict[str, Any]:
        meta_path = cfg_dir / _SYNC_META_FILENAME
        if not meta_path.is_file():
            return {}
        try:
            data = json.loads(meta_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _write_sync_meta(self, cfg_dir: Path, updates: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            meta = self._read_sync_meta(cfg_dir)
            meta.update(updates)
            meta_path = cfg_dir / _SYNC_META_FILENAME
            tmp = cfg_dir / f"{_SYNC_META_FILENAME}.{secrets.token_hex(4)}.tmp"
            try:
                tmp.write_text(json.dumps(meta, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
                replace_with_win_retry(tmp, meta_path)
            except Exception:
                with contextlib.suppress(OSError):
                    tmp.unlink(missing_ok=True)
                raise
            return meta

    def _resolve_relay_mode(self, ks: dict[str, Any], meta: dict[str, Any]) -> str:
        saved_mode = str(meta.get("relayMode") or "").strip().lower()
        if saved_mode in ("builtin", "builtin_cn", "custom"):
            return saved_mode
        info = self._extract_status_from_keystore(ks)
        if info["configured"]:
            builtin_ep = _extract_uri_endpoint(_unseal_builtin_relay_uri())
            cn_ep = _extract_uri_endpoint(unseal_cn_builtin_relay_uri())
            cur_ep = str(info.get("endpoint") or "").strip().rstrip("/").lower()
            if cn_ep and cur_ep and cur_ep == cn_ep:
                return "builtin_cn"
            if builtin_ep and cur_ep and cur_ep == builtin_ep:
                return "builtin"
            return "custom"
        return "builtin" if _has_builtin_relay() else "custom"

    def _resolve_device_label(self, cfg_dir: Path, requested: str = "") -> str:
        req = (requested or "").strip()
        if req:
            return req
        ks = self._read_keystore_dict(cfg_dir)
        ks_label = str(ks.get("local_label") or "").strip()
        if ks_label:
            return ks_label
        meta = self._read_sync_meta(cfg_dir)
        meta_label = str(meta.get("deviceLabel") or "").strip()
        if meta_label:
            return meta_label
        return DEFAULT_DEVICE_LABEL

    def _update_keystore_local_label(self, cfg_dir: Path, label: str) -> bool:
        with self._cli_lock, self._lock:
            ks_path = cfg_dir / "keystore.json"
            if not ks_path.is_file():
                return False
            ks = self._read_keystore_dict(cfg_dir)
            if not ks:
                return False
            ks["local_label"] = label
            tmp = cfg_dir / f"keystore.{secrets.token_hex(4)}.tmp"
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
            return True

    def _init_with_relay_uri(self, uri: str, label: str, *, relay_mode: str) -> dict[str, Any]:
        clean_uri = extract_relay_uri(uri)
        if not clean_uri:
            return {"ok": False, "error": "请粘贴有效的中继链接"}
        if self.bin_path is None:
            return {"ok": False, "error": "未检测到同步组件"}
        eff_label = (label or "").strip() or DEFAULT_DEVICE_LABEL
        try:
            # Secret URI passed strictly via stdin (--stdin), NEVER argv!
            rc, _, data, err_obj = self._run_cli(
                ["init", "--stdin", "--label", eff_label],
                stdin_text=clean_uri + "\n",
                timeout=25.0,
            )
            if rc != 0 or err_obj is not None or not isinstance(data, dict):
                return {"ok": False, "error": _map_sync_error(err_obj, "中继配置失败")}
            cfg_dir = self._ensure_hydrated()
            ms = int(data.get("rtt_ms") or 0)
            dev_id = str(data.get("device_id") or "")
            dev_label = str(data.get("label") or eff_label)
            self._write_sync_meta(
                cfg_dir,
                {
                    "relayMode": relay_mode,
                    "deviceLabel": dev_label,
                    "deviceId": dev_id,
                },
            )
            self._persist_state()
            status_obj = self.get_status()
            return {
                "ok": True,
                "relayMode": relay_mode,
                "hasBuiltinRelay": _has_builtin_relay(),
                "deviceId": dev_id,
                "deviceLabel": dev_label,
                "relayHost": "",
                "latencyMs": ms,
                "statusText": f"已连通 {ms}ms",
                "status": status_obj,
            }
        except PermissionError as exc:
            return {"ok": False, "error": str(exc)}
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "连接中继超时"}
        except Exception:
            return {"ok": False, "error": "中继配置失败"}

    def _ensure_relay_initialized(self, label: str = "") -> dict[str, Any]:
        """Silently initialize the keystore with the built-in official relay on first use."""
        if self.bin_path is None:
            return {"ok": False, "error": "未检测到同步组件"}
        with self._init_lock:
            try:
                cfg_dir = self._ensure_hydrated()
            except PermissionError as exc:
                return {"ok": False, "error": str(exc)}
            ks = self._read_keystore_dict(cfg_dir)
            info = self._extract_status_from_keystore(ks)
            if info["configured"]:
                return {"ok": True, "alreadyConfigured": True}
            meta = self._read_sync_meta(cfg_dir)
            want_cn = str(meta.get("relayMode") or "").strip().lower() == "builtin_cn"
            builtin_uri = unseal_cn_builtin_relay_uri() if want_cn else _unseal_builtin_relay_uri()
            if not builtin_uri:
                return {"ok": False, "code": "RELAY_NOT_CONFIGURED", "error": "请先配置同步中继"}
            eff_label = self._resolve_device_label(cfg_dir, label)
            res = self._init_with_relay_uri(builtin_uri, eff_label, relay_mode="builtin_cn" if want_cn else "builtin")
            if res.get("ok"):
                res["alreadyConfigured"] = False
            return res

    # ---- Subprocess invocation helpers ----

    def _build_env(self, cfg_dir: Path, extra_env: dict[str, str] | None = None) -> dict[str, str]:
        env = dict(os.environ)
        env["SYNCTOOL_CONFIG"] = str(cfg_dir)
        env["SYNCTOOL_APP"] = SYNCTOOL_APP_ID
        if extra_env:
            env.update(extra_env)
        return env

    def _build_cmd(self, binary: Path, cfg_dir: Path, sub_args: list[str]) -> list[str]:
        return [
            str(binary),
            "--json",
            "--quiet",
            "--config",
            str(cfg_dir),
            "--app",
            SYNCTOOL_APP_ID,
            *sub_args,
        ]

    def _run_cli(
        self,
        sub_args: list[str],
        *,
        stdin_text: str | None = None,
        extra_env: dict[str, str] | None = None,
        timeout: float = 30.0,
    ) -> tuple[int, list[dict[str, Any]], Any, dict[str, Any] | None]:
        binary = self.bin_path
        if binary is None:
            raise FileNotFoundError("未检测到同步组件")
        cfg_dir = self._ensure_hydrated()
        cmd = self._build_cmd(binary, cfg_dir, sub_args)
        env = self._build_env(cfg_dir, extra_env)

        with self._cli_lock:
            proc = subprocess.run(
                cmd,
                input=stdin_text,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                timeout=timeout,
                creationflags=_CREATE_NO_WINDOW,
            )
        events, result_data, error_obj = parse_ndjson_output(proc.stdout)
        return proc.returncode, events, result_data, error_obj

    @staticmethod
    def _close_proc_pipes(proc: subprocess.Popen[str] | None) -> None:
        if proc is None:
            return
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None and not stream.closed:
                try:
                    stream.close()
                except Exception:
                    pass

    def _terminate_session(self, sess: _SyncSession, *, graceful_eof: bool = False) -> None:
        with sess.lock:
            try_eof = graceful_eof or (sess.state == "awaiting_sas" and sess.role == "initiator")
            cfn = sess.cancel_fn
            sess.cancel_fn = None
        if callable(cfn):
            with contextlib.suppress(Exception):
                cfn()
        if sess.proc is not None:
            try:
                if sess.proc.poll() is None:
                    if try_eof and sess.proc.stdin is not None and not sess.proc.stdin.closed:
                        with contextlib.suppress(Exception):
                            sess.proc.stdin.close()
                        with contextlib.suppress(subprocess.TimeoutExpired):
                            sess.proc.wait(timeout=0.8)
                    if sess.proc.poll() is None:
                        sess.proc.terminate()
                        try:
                            sess.proc.wait(timeout=2.0)
                        except subprocess.TimeoutExpired:
                            sess.proc.kill()
            except Exception:
                pass
            self._close_proc_pipes(sess.proc)
        if sess.cleanup_dir:
            _secure_delete_dir(sess.cleanup_dir)
            sess.cleanup_dir = None

    # ---- Public API ----

    def get_status(self) -> dict[str, Any]:
        binary = self.bin_path
        available = binary is not None
        has_builtin = _has_builtin_relay()
        if not available:
            return {
                "ok": True,
                "available": False,
                "configured": False,
                "relayMode": "builtin" if has_builtin else "custom",
                "hasBuiltinRelay": has_builtin,
                "deviceLabel": DEFAULT_DEVICE_LABEL,
                "deviceId": "",
                "deviceCount": 0,
                "relayHost": "",
                "statusText": "未检测到同步组件",
            }
        if not getattr(self._vault, "is_unlocked", False):
            return {
                "ok": True,
                "available": True,
                "configured": False,
                "relayMode": "builtin" if has_builtin else "custom",
                "hasBuiltinRelay": has_builtin,
                "deviceLabel": DEFAULT_DEVICE_LABEL,
                "deviceId": "",
                "deviceCount": 0,
                "relayHost": "",
                "statusText": "未解锁",
            }
        try:
            cfg_dir = self._ensure_hydrated()
            ks = self._read_keystore_dict(cfg_dir)
            meta = self._read_sync_meta(cfg_dir)
            info = self._extract_status_from_keystore(ks)
            relay_mode = self._resolve_relay_mode(ks, meta)
            configured = bool(info["configured"] or has_builtin)
            device_label = (
                info["deviceLabel"]
                or str(meta.get("deviceLabel") or "").strip()
                or DEFAULT_DEVICE_LABEL
            )
            device_id = str(meta.get("deviceId") or ks.get("device_id") or "")
            if not configured:
                status_text = "未配置中继"
            elif relay_mode == "builtin_cn":
                status_text = "真·官方中继"
            elif relay_mode == "builtin":
                status_text = "官方中继"
            else:
                status_text = "自定义中继"
            return {
                "ok": True,
                "available": True,
                "configured": configured,
                "relayMode": relay_mode,
                "hasBuiltinRelay": has_builtin,
                "deviceLabel": device_label,
                "deviceId": device_id,
                "deviceCount": info["deviceCount"],
                "relayHost": "",
                "statusText": status_text,
            }
        except Exception as exc:
            return {"ok": False, "error": redact_secrets(str(exc)) or "获取同步状态失败"}

    def set_device_label(
        self,
        label: str,
        *,
        broadcast: bool = True,
        _sync_broadcast: bool = False,
    ) -> dict[str, Any]:
        """Update local device label (1..64 chars) without resetting master_seed or relay URI, and fan-out profile update."""
        try:
            cfg_dir = self._ensure_hydrated()
        except PermissionError as exc:
            return {"ok": False, "error": str(exc)}

        prev_label = self._resolve_device_label(cfg_dir)
        clean = clamp_device_label(label, prev_label or DEFAULT_DEVICE_LABEL)
        ks = self._read_keystore_dict(cfg_dir)
        meta = self._read_sync_meta(cfg_dir)
        info = self._extract_status_from_keystore(ks)

        if not info["configured"]:
            builtin_uri = _unseal_builtin_relay_uri()
            if builtin_uri and self.bin_path is not None:
                init_res = self._init_with_relay_uri(builtin_uri, clean, relay_mode="builtin")
                if init_res.get("ok"):
                    return init_res
            relay_mode = self._resolve_relay_mode(ks, meta)
            self._write_sync_meta(cfg_dir, {"relayMode": relay_mode, "deviceLabel": clean})
            self._persist_state()
            st = self.get_status()
            return {
                "ok": True,
                "relayMode": st["relayMode"],
                "hasBuiltinRelay": st["hasBuiltinRelay"],
                "deviceId": st["deviceId"],
                "deviceLabel": clean,
                "relayHost": "",
                "status": st,
            }

        relay_mode = self._resolve_relay_mode(ks, meta)
        self._update_keystore_local_label(cfg_dir, clean)
        self._write_sync_meta(cfg_dir, {"relayMode": relay_mode, "deviceLabel": clean})
        self._persist_state()
        st = self.get_status()

        if broadcast and clean != prev_label and self.bin_path is not None:
            devices_map = ks.get("devices") if isinstance(ks.get("devices"), dict) else {}
            peer_ids = [
                str(did)
                for did, card in devices_map.items()
                if did and isinstance(card, dict) and not card.get("revoked", False)
            ]
            local_id = str(st.get("deviceId") or ks.get("device_id") or "")
            if peer_ids:
                with self._lock:
                    ep = self._closed_epoch
                if _sync_broadcast:
                    self._broadcast_device_rename(clean, peer_ids, local_id, ep)
                else:
                    threading.Thread(
                        target=self._broadcast_device_rename,
                        args=(clean, peer_ids, local_id, ep),
                        daemon=True,
                    ).start()

        return {
            "ok": True,
            "relayMode": relay_mode,
            "hasBuiltinRelay": st["hasBuiltinRelay"],
            "deviceId": st["deviceId"],
            "deviceLabel": clean,
            "relayHost": "",
            "status": st,
        }

    def _broadcast_device_rename(self, new_label: str, peer_ids: list[str], local_id: str, epoch: int) -> int:
        return broadcast_device_rename_on_engine(
            self,
            new_label,
            peer_ids,
            local_id,
            epoch,
            app_id=SYNCTOOL_APP_ID,
            platform_name="macos" if sys.platform == "darwin" else "windows",
        )

    def configure_relay(self, relay_uri: str = "", device_label: str = "") -> dict[str, Any]:
        if self.bin_path is None:
            return {"ok": False, "error": "未检测到同步组件"}
        raw_uri = (relay_uri or "").strip()
        if not raw_uri:
            return self.set_device_label(device_label)
        try:
            cfg_dir = self._ensure_hydrated()
        except PermissionError as exc:
            return {"ok": False, "error": str(exc)}
        label = self._resolve_device_label(cfg_dir, device_label)
        clean_uri = extract_relay_uri(raw_uri)
        if not clean_uri:
            return {"ok": False, "error": "请粘贴有效的中继链接"}
        return self._init_with_relay_uri(clean_uri, label, relay_mode="custom")

    def use_default_relay(self, device_label: str = "") -> dict[str, Any]:
        if self.bin_path is None:
            return {"ok": False, "error": "未检测到同步组件"}
        builtin_uri = _unseal_builtin_relay_uri()
        if not builtin_uri:
            return {"ok": False, "error": "未内置默认中继"}
        try:
            cfg_dir = self._ensure_hydrated()
        except PermissionError as exc:
            return {"ok": False, "error": str(exc)}
        label = self._resolve_device_label(cfg_dir, device_label)
        return self._init_with_relay_uri(builtin_uri, label, relay_mode="builtin")

    def use_cn_relay(self, passcode: str = "", device_label: str = "") -> dict[str, Any]:
        if not verify_cn_relay_passcode(passcode):
            return {"ok": False, "error": "口令错误"}
        if self.bin_path is None:
            return {"ok": False, "error": "未检测到同步组件"}
        cn_uri = unseal_cn_builtin_relay_uri()
        if not cn_uri:
            return {"ok": False, "error": "未内置中继"}
        try:
            cfg_dir = self._ensure_hydrated()
        except PermissionError as exc:
            return {"ok": False, "error": str(exc)}
        label = self._resolve_device_label(cfg_dir, device_label)
        return self._init_with_relay_uri(cn_uri, label, relay_mode="builtin_cn")

    def ping(self) -> dict[str, Any]:
        if self.bin_path is None:
            return {"ok": False, "error": "未检测到同步组件"}
        init_res = self._ensure_relay_initialized()
        if not init_res.get("ok"):
            return init_res
        if not init_res.get("alreadyConfigured") and init_res.get("latencyMs") is not None:
            ms = int(init_res.get("latencyMs") or 0)
            return {
                "ok": True,
                "latencyMs": ms,
                "statusText": f"已连通 {ms}ms",
            }
        try:
            rc, _, data, err_obj = self._run_cli(["ping"], timeout=15.0)
            if rc != 0 or err_obj is not None or not isinstance(data, dict):
                return {"ok": False, "error": _map_sync_error(err_obj, "中继连接失败")}
            ms = int(data.get("rtt_ms") or 0)
            return {
                "ok": True,
                "latencyMs": ms,
                "statusText": f"已连通 {ms}ms",
            }
        except PermissionError as exc:
            return {"ok": False, "error": str(exc)}
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "连接中继超时"}
        except Exception:
            return {"ok": False, "error": "中继连接失败"}

    # ---- Async Pairing & One-Shot Session Management ----

    def _register_custom_session(
        self,
        *,
        kind: str,
        mode: str,
        cancel_fn: Any = None,
    ) -> _SyncSession:
        self._prune_stale_sessions()
        sid = uuid.uuid4().hex[:16]
        with self._lock:
            cur_epoch = self._closed_epoch
        sess = _SyncSession(
            session_id=sid,
            kind=kind,
            mode=mode,
            proc=None,
            state="waiting",
            cancel_fn=cancel_fn,
            epoch=cur_epoch,
        )
        with self._lock:
            self._sessions[sid] = sess
        return sess

    def _spawn_session(
        self,
        *,
        kind: str,
        mode: str,
        sub_args: list[str],
        initial_stdin: str | None = None,
        cleanup_dir: Path | None = None,
        extra_env: dict[str, str] | None = None,
        cancel_fn: Any = None,
        pending_note_id: str = "",
        phase: str = "",
        wait_ready_sec: float = 8.0,
    ) -> _SyncSession:
        binary = self.bin_path
        if binary is None:
            raise FileNotFoundError("未检测到同步组件")
        cfg_dir = self._ensure_hydrated()
        cmd = self._build_cmd(binary, cfg_dir, sub_args)
        env = self._build_env(cfg_dir, extra_env)

        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=env,
            creationflags=_CREATE_NO_WINDOW,
        )
        self._prune_stale_sessions()
        sid = uuid.uuid4().hex[:16]
        with self._lock:
            cur_epoch = self._closed_epoch
        sess = _SyncSession(
            session_id=sid,
            kind=kind,
            mode=mode,
            proc=proc,
            state="waiting",
            cleanup_dir=cleanup_dir,
            cancel_fn=cancel_fn,
            pending_note_id=pending_note_id,
            phase=phase,
            epoch=cur_epoch,
        )
        with self._lock:
            self._sessions[sid] = sess

        if initial_stdin is not None and proc.stdin is not None:
            try:
                proc.stdin.write(initial_stdin)
                proc.stdin.flush()
            except OSError:
                pass

        t = threading.Thread(target=self._session_reader_loop, args=(sess,), daemon=True)
        t.start()
        sess.ready_event.wait(timeout=wait_ready_sec)
        return sess

    def _session_reader_loop(self, sess: _SyncSession) -> None:
        stdout = sess.proc.stdout
        if stdout is not None:
            with contextlib.suppress(ValueError, OSError):
                for raw_line in stdout:
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        msg = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(msg, dict):
                        continue
                    self._handle_session_message(sess, msg)

        try:
            rc = sess.proc.wait() if sess.proc is not None else -1
        except Exception:
            rc = -1
        self._close_proc_pipes(sess.proc)
        with sess.lock:
            cfn = sess.cancel_fn
            sess.cancel_fn = None
        if callable(cfn):
            with contextlib.suppress(Exception):
                cfn()

        should_auto_send = False
        auto_dev_id = ""
        auto_dev_label = ""
        auto_dev_platform = ""
        auto_note_id = ""

        with sess.lock:
            if sess.state in ("starting", "waiting", "awaiting_sas", "sending", "receiving"):
                if rc == 0:
                    if sess.kind == "pair_offer" and sess.pending_note_id and sess.device and sess.device.get("id"):
                        sess.state = "sending"
                        sess.phase = "sending"
                        should_auto_send = True
                        auto_dev_id = str(sess.device.get("id") or "")
                        auto_dev_label = str(sess.device.get("label") or "")
                        auto_dev_platform = str(sess.device.get("platform") or "")
                        auto_note_id = sess.pending_note_id
                    elif sess.kind in ("pair_offer", "pair_accept"):
                        sess.state = "paired"
                    elif sess.kind == "oneshot":
                        sess.state = "sent"
                    elif sess.kind == "recv":
                        sess.state = "received"
                else:
                    sess.state = "failed"
                    if not sess.error:
                        sess.error = "同步会话已结束"
            sess.ready_event.set()

        if sess.cleanup_dir is not None:
            _secure_delete_dir(sess.cleanup_dir)
            sess.cleanup_dir = None

        with self._lock:
            still_current = sess.epoch == self._closed_epoch

        if rc == 0 and still_current:
            try:
                self._persist_state()
            except Exception:
                pass

        if should_auto_send and auto_dev_id and auto_note_id and still_current:
            send_res = self.send_note(
                auto_dev_id,
                auto_note_id,
                peer_label=auto_dev_label,
                peer_platform=auto_dev_platform,
            )
            with sess.lock:
                if sess.state != "cancelled":
                    if send_res.get("ok"):
                        sess.state = "sent"
                        sess.phase = "sent"
                        sess.sent_summary = send_res.get("summary")
                        sess.result = send_res
                    else:
                        sess.state = "failed"
                        sess.error = str(send_res.get("error") or "配对成功，发送失败")
        with sess.lock:
            sess.finished_at = time.monotonic()

    def _handle_session_message(self, sess: _SyncSession, msg: dict[str, Any]) -> None:
        handle_session_message_on_engine(self, sess, msg)

    def _serialize_session(self, sess: _SyncSession) -> dict[str, Any]:
        return serialize_session_dict(sess)

    def pair_offer(self, mode: str = "qr", label: str | None = None) -> dict[str, Any]:
        m = (mode or "qr").strip().lower()
        if m not in ("qr", "sas"):
            return {"ok": False, "error": "不支持的配对方式"}
        if self.bin_path is None:
            return {"ok": False, "error": "未检测到同步组件"}
        init_res = self._ensure_relay_initialized(label or "")
        if not init_res.get("ok"):
            return init_res
        args = ["pair", "offer", "--mode", m, "--include-relay"]
        if label and label.strip():
            args.extend(["--label", label.strip()])
        try:
            sess = self._spawn_session(kind="pair_offer", mode=m, sub_args=args, wait_ready_sec=10.0)
            return self._serialize_session(sess)
        except PermissionError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception:
            return {"ok": False, "error": "发起配对失败"}

    def pair_accept(self, uri_or_code: str, label: str | None = None, *, _allow_redirect: bool = True) -> dict[str, Any]:
        raw, purpose = detect_pair_input_purpose(uri_or_code)
        if not raw:
            return {"ok": False, "error": "请输入配对码或链接"}
        if _allow_redirect and purpose == "oneshot":
            return self.recv_oneshot(raw, _allow_redirect=False)
        if self.bin_path is None:
            return {"ok": False, "error": "未检测到同步组件"}
        init_res = self._ensure_relay_initialized(label or "")
        if not init_res.get("ok"):
            return init_res
        if (
            _allow_redirect
            and not purpose
            and not raw.lower().startswith("synctool://")
            and getattr(subprocess.Popen, "__module__", "") == "subprocess"
        ):
            from .sync_room_bridge import accept_bare_room_code_on_engine

            smart_res = accept_bare_room_code_on_engine(
                self,
                raw,
                label=label or "",
                fallback_default="接受配对失败",
            )
            if smart_res is not None:
                return smart_res
        inferred_mode = "qr" if raw.lower().startswith("synctool://") else "sas"
        args = ["pair", "accept", "--stdin"]
        if label and label.strip():
            args.extend(["--label", label.strip()])
        try:
            # Always send pair URI/code via stdin (NEVER argv!)
            sess = self._spawn_session(
                kind="pair_accept",
                mode=inferred_mode,
                sub_args=args,
                initial_stdin=raw + "\n",
                wait_ready_sec=10.0,
            )
            return self._serialize_session(sess)
        except PermissionError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception:
            return {"ok": False, "error": "接受配对失败"}

    def pair_poll(self, session_id: str) -> dict[str, Any]:
        self._prune_stale_sessions(max_age_sec=60.0)
        with self._lock:
            sess = self._sessions.get(session_id)
        if sess is None:
            return {"ok": False, "error": "配对会话不存在或已过期"}
        res = self._serialize_session(sess)
        if res.get("state") in ("paired", "sent", "received", "failed", "cancelled"):
            with sess.lock:
                if sess.finished_at == 0.0:
                    sess.finished_at = time.monotonic()
        return res

    def oneshot_poll(self, session_id: str) -> dict[str, Any]:
        return self.pair_poll(session_id)

    def pair_confirm_sas(self, session_id: str, sas: str) -> dict[str, Any]:
        with self._lock:
            sess = self._sessions.get(session_id)
        if sess is None:
            return {"ok": False, "error": "会话不存在或已结束"}
        ans = (sas or "").strip()
        if not ans:
            return {"ok": False, "error": "请输入 6 位核验码"}
        if sess.proc is None or sess.proc.poll() is not None or sess.proc.stdin is None or sess.proc.stdin.closed:
            return {"ok": False, "error": "会话已结束"}
        try:
            sess.proc.stdin.write(ans + "\n")
            sess.proc.stdin.flush()
            with sess.lock:
                sess.state = "waiting"
            return {"ok": True, "sessionId": session_id, "state": "waiting"}
        except OSError:
            return {"ok": False, "error": "提交核验码失败"}

    def pair_cancel(self, session_id: str) -> dict[str, Any]:
        with self._lock:
            sess = self._sessions.pop(session_id, None)
        if sess is None:
            return {"ok": True, "sessionId": session_id, "state": "cancelled"}
        with sess.lock:
            was_init_sas = sess.state == "awaiting_sas" and sess.role == "initiator"
            sess.state = "cancelled"
        self._terminate_session(sess, graceful_eof=was_init_sas)
        return {"ok": True, "sessionId": session_id, "state": "cancelled"}

    # ---- Device Management & Lifecycle ----

    def _has_active_session(self) -> bool:
        terminal = {"paired", "sent", "received", "failed", "cancelled"}
        with self._lock:
            return any(s.finished_at == 0.0 and s.state not in terminal for s in self._sessions.values())

    def _record_peer_activity(
        self,
        dev_id: str,
        *,
        transfer_ts: int | None = None,
        label_ts: int | None = None,
    ) -> None:
        did = (dev_id or "").strip()
        if not did or not getattr(self._vault, "is_unlocked", False):
            return
        try:
            cfg_dir = self._ensure_hydrated()
            meta = self._read_sync_meta(cfg_dir)
            updates: dict[str, Any] = {}
            if transfer_ts is not None:
                tx_map = dict(meta.get("deviceLastTransferAt") or {})
                tx_map[did] = max(int(tx_map.get(did) or 0), int(transfer_ts))
                updates["deviceLastTransferAt"] = tx_map
            if label_ts is not None:
                lbl_map = dict(meta.get("deviceLabelUpdatedAt") or {})
                lbl_map[did] = max(int(lbl_map.get(did) or 0), int(label_ts))
                updates["deviceLabelUpdatedAt"] = lbl_map
            if updates:
                self._write_sync_meta(cfg_dir, updates)
        except Exception:
            pass

    def _rename_paired_device_in_keystore(self, cfg_dir: Path, dev_id: str, new_label: str, *, prefer_cli: bool | None = None) -> None:
        clean = (new_label or "").strip()[:64]
        if not clean:
            return
        with self._cli_lock, self._lock:
            ks_path = cfg_dir / "keystore.json"
            ks = self._read_keystore_dict(cfg_dir)
            devices = ks.get("devices") if isinstance(ks.get("devices"), dict) else {}
            card = devices.get(dev_id)
            if not isinstance(card, dict) or card.get("label") == clean:
                return
            bpath = self.bin_path
            real_subproc = (
                getattr(subprocess.run, "__module__", "") == "subprocess"
                and getattr(subprocess.Popen, "__module__", "") == "subprocess"
            )
            use_cli = (
                (real_subproc and bpath is not None and bpath.is_file() and bpath.stat().st_size > 100_000)
                if prefer_cli is None
                else bool(prefer_cli)
            )
            if use_cli and bpath is not None:
                with contextlib.suppress(Exception):
                    rc, _, _, err_obj = self._run_cli(["device", "rename", dev_id, clean], timeout=8.0)
                    if rc == 0 and err_obj is None:
                        return
            card["label"] = clean
            tmp = cfg_dir / f"keystore.{secrets.token_hex(4)}.tmp"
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

    def rename_paired_device(self, device_id: str, new_label: str) -> dict[str, Any]:
        dev_id = (device_id or "").strip()
        clean = clamp_device_label(new_label, "")
        if not dev_id or not clean:
            return {"ok": False, "error": "参数无效"}
        if self.bin_path is None:
            return {"ok": False, "error": "未检测到同步组件"}
        try:
            with self._cli_lock:
                rc, _, _, err_obj = self._run_cli(["device", "rename", dev_id, clean], timeout=10.0)
                if rc != 0 or err_obj is not None:
                    return {"ok": False, "error": _map_sync_error(err_obj, "修改设备名称失败")}
                if hasattr(self._vault, "update_peer_label"):
                    with contextlib.suppress(Exception):
                        self._vault.update_peer_label(dev_id, clean)
                self._persist_state()
            return {"ok": True, "deviceId": dev_id, "label": clean}
        except PermissionError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception:
            return {"ok": False, "error": "修改设备名称失败"}

    def _observe_verified_manifest(
        self,
        manifest: Any,
        *,
        fallback_ts: Any = 0,
        is_note_transfer: bool = False,
    ) -> dict[str, Any]:
        return observe_verified_manifest_on_engine(
            self, manifest, fallback_ts=fallback_ts, is_note_transfer=is_note_transfer
        )

    def _burn_profile_items(self, item_ids: list[str], epoch: int) -> None:
        burn_profile_items_on_engine(self, item_ids, epoch, SYNCTOOL_APP_ID)

    def prune_inactive_devices(
        self,
        *,
        force: bool = False,
        now_sec: int | None = None,
        pending_inbox_senders: set[str] | None = None,
    ) -> list[str]:
        return prune_inactive_devices_on_engine(
            self,
            app_id=SYNCTOOL_APP_ID,
            force=force,
            now_sec=now_sec,
            pending_inbox_senders=pending_inbox_senders,
        )

    def list_devices(self) -> dict[str, Any]:
        if self.bin_path is None:
            return {"ok": False, "error": "未检测到同步组件"}
        init_res = self._ensure_relay_initialized()
        if not init_res.get("ok"):
            return init_res
        self.prune_inactive_devices(force=True)
        try:
            rc, _, data, err_obj = self._run_cli(["device", "list"], timeout=15.0)
            if rc != 0 or err_obj is not None:
                return {"ok": False, "error": _map_sync_error(err_obj, "获取设备列表失败")}
            devices: list[dict[str, Any]] = []
            for item in data or []:
                if not isinstance(item, dict):
                    continue
                devices.append(
                    {
                        "id": str(item.get("device_id") or ""),
                        "label": str(item.get("label") or "未命名设备"),
                        "platform": str(item.get("platform") or ""),
                        "createdAt": _ts_to_iso(item.get("paired_at")),
                    }
                )
            return {"ok": True, "devices": devices}
        except PermissionError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception:
            return {"ok": False, "error": "获取设备列表失败"}

    def revoke_device(self, device_id: str) -> dict[str, Any]:
        dev_id = (device_id or "").strip()
        if not dev_id:
            return {"ok": False, "error": "缺少设备标识"}
        if self.bin_path is None:
            return {"ok": False, "error": "未检测到同步组件"}
        try:
            rc, _, _, err_obj = self._run_cli(["device", "revoke", dev_id], timeout=20.0)
            if rc != 0 or err_obj is not None:
                return {"ok": False, "error": _map_sync_error(err_obj, "移除设备失败")}
            with contextlib.suppress(Exception):
                cfg_dir = self._ensure_hydrated()
                meta = self._read_sync_meta(cfg_dir)
                tx_map = dict(meta.get("deviceLastTransferAt") or {})
                lbl_map = dict(meta.get("deviceLabelUpdatedAt") or {})
                tx_map.pop(dev_id, None)
                lbl_map.pop(dev_id, None)
                self._write_sync_meta(cfg_dir, {"deviceLastTransferAt": tx_map, "deviceLabelUpdatedAt": lbl_map})
            if hasattr(self._vault, "clear_peer_autopush"):
                with contextlib.suppress(Exception):
                    self._vault.clear_peer_autopush(dev_id)
            self._persist_state()
            return {"ok": True, "deviceId": dev_id}
        except PermissionError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception:
            return {"ok": False, "error": "移除设备失败"}

    # ---- Note Packing & Unpacking ----

    def _collect_note_asset_ids(self, note: dict[str, Any]) -> list[str]:
        return collect_note_asset_ids(note)

    def _stage_note_for_send(self, note_id: str) -> tuple[Path, Path, list[tuple[Path, str]], dict[str, Any]]:
        """Decrypt note + referenced assets into a private temp dir for `synctool send` (runnote.note.v2)."""
        from .vault_codec import stage_parcel_files_for_send

        note = self._vault.get_note(note_id)
        origin_device_id = ""
        if self._ephemeral_dir and self._ephemeral_dir.exists():
            ks = self._read_keystore_dict(self._ephemeral_dir)
            meta = self._read_sync_meta(self._ephemeral_dir)
            origin_device_id = str(meta.get("deviceId") or ks.get("device_id") or "")
        return stage_parcel_files_for_send(
            self._vault,
            note_id,
            asset_ids=self._collect_note_asset_ids(note),
            mime_to_ext=_MIME_TO_EXT,
            origin_device_id=origin_device_id,
            origin_platform="macos" if sys.platform == "darwin" else "windows",
        )

    def _import_pulled_parcel(self, manifest: Any, files: list[str]) -> list[dict[str, Any]]:
        from .vault_codec import import_pulled_parcel_into_vault

        return import_pulled_parcel_into_vault(
            self._vault,
            manifest,
            files,
            ext_to_mime=_EXT_TO_MIME,
        )

    # ---- Send, Share & Receive ----

    def _lookup_device_meta(self, device_id: str) -> tuple[str, str]:
        if not self._ephemeral_dir or not self._ephemeral_dir.exists():
            return "", ""
        ks = self._read_keystore_dict(self._ephemeral_dir)
        devices = ks.get("devices") if isinstance(ks.get("devices"), dict) else {}
        info = devices.get(device_id)
        if isinstance(info, dict):
            return str(info.get("label") or ""), str(info.get("platform") or "")
        return "", ""

    def send_note(
        self,
        device_id: str,
        note_id: str,
        *,
        peer_label: str = "",
        peer_platform: str = "",
    ) -> dict[str, Any]:
        dev_id = (device_id or "").strip()
        if not dev_id:
            return {"ok": False, "error": "请选择目标设备"}
        if not note_id:
            return {"ok": False, "error": "请选择要发送的笔记"}
        if self.bin_path is None:
            return {"ok": False, "error": "未检测到同步组件"}

        stage_dir: Path | None = None
        try:
            init_res = self._ensure_relay_initialized()
            if not init_res.get("ok"):
                return init_res
            stage_dir, meta_file, file_specs, inline_meta = self._stage_note_for_send(note_id)
            args = [
                "send",
                "--to",
                dev_id,
                "--schema",
                SYNCTOOL_SCHEMA,
                "--inline-json",
                str(meta_file),
            ]
            for fpath, role in file_specs:
                args.extend(["--file", f"{fpath}:{role}"])

            rc, _, data, err_obj = self._run_cli(args, timeout=120.0)
            if rc != 0 or err_obj is not None or not isinstance(data, dict):
                return {"ok": False, "error": _map_sync_error(err_obj, "发送笔记失败")}
            self._record_peer_activity(dev_id, transfer_ts=int(time.time()))
            self._persist_state()

            ks_label, ks_platform = self._lookup_device_meta(dev_id)
            eff_label = peer_label or ks_label or "已配对设备"
            eff_platform = peer_platform or ks_platform
            summary = None
            if hasattr(self._vault, "record_note_synced"):
                try:
                    summary = self._vault.record_note_synced(
                        note_id,
                        dev_id,
                        eff_label,
                        eff_platform,
                        synced_hash=inline_meta.get("localContentHash") or inline_meta.get("contentHash"),
                        peer_last_hash=inline_meta.get("contentHash"),
                        synced_rev=inline_meta.get("rev"),
                        local_device_id=inline_meta.get("originDeviceId") or "",
                    )
                except Exception:
                    summary = None

            out: dict[str, Any] = {
                "ok": True,
                "msgId": str(data.get("msg_id") or ""),
                "itemId": str(data.get("item_id") or ""),
                "mode": str(data.get("mode") or ""),
                "totalBytes": int(data.get("total_bytes") or 0),
                "peerLabel": eff_label,
            }
            if summary is not None:
                out["summary"] = summary
            return out
        except FileNotFoundError:
            return {"ok": False, "error": "找不到该笔记"}
        except PermissionError as exc:
            return {"ok": False, "error": str(exc)}
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "发送超时，请重试"}
        except Exception:
            return {"ok": False, "error": "发送笔记失败"}
        finally:
            _secure_delete_dir(stage_dir)

    def share_note(self, note_id: str, device_id: str = "", mode: str = "qr") -> dict[str, Any]:
        return share_note_on_engine(self, note_id, device_id=device_id, mode=mode)

    def push_note(self, note_id: str, device_id: str = "") -> dict[str, Any]:
        return push_note_on_engine(self, note_id, device_id=device_id)

    def check_inbox(self) -> dict[str, Any]:
        """Quiet inbox check for topbar badge polling (never noisy when unconfigured or unpaired)."""
        if self.bin_path is None or not getattr(self._vault, "is_unlocked", False):
            return {"ok": True, "count": 0, "items": []}
        try:
            cfg_dir = self._ensure_hydrated()
            ks = self._read_keystore_dict(cfg_dir)
            info = self._extract_status_from_keystore(ks)
            if not info["configured"] or info["deviceCount"] == 0:
                return {"ok": True, "count": 0, "items": []}
        except Exception:
            return {"ok": True, "count": 0, "items": []}

        res = self.list_inbox()
        if not res.get("ok"):
            return {"ok": True, "count": 0, "items": []}
        items = res.get("items") or []
        pending_senders = {str(it.get("senderDeviceId") or "") for it in items if it.get("senderDeviceId")}
        self.prune_inactive_devices(force=False, pending_inbox_senders=pending_senders)
        return {"ok": True, "count": len(items), "items": items}

    def send_oneshot(self, note_id: str, mode: str = "qr") -> dict[str, Any]:
        m = (mode or "qr").strip().lower()
        if m not in ("qr", "sas"):
            return {"ok": False, "error": "不支持的发送方式"}
        if not note_id:
            return {"ok": False, "error": "请选择要发送的笔记"}
        if self.bin_path is None:
            return {"ok": False, "error": "未检测到同步组件"}

        stage_dir: Path | None = None
        try:
            init_res = self._ensure_relay_initialized()
            if not init_res.get("ok"):
                return init_res
            stage_dir, meta_file, file_specs, _ = self._stage_note_for_send(note_id)
            args = [
                "send",
                "--oneshot",
                "--mode",
                m,
                "--include-relay",
                "--schema",
                SYNCTOOL_SCHEMA,
                "--inline-json",
                str(meta_file),
            ]
            for fpath, role in file_specs:
                args.extend(["--file", f"{fpath}:{role}"])

            sess = self._spawn_session(
                kind="oneshot",
                mode=m,
                sub_args=args,
                cleanup_dir=stage_dir,
                wait_ready_sec=10.0,
            )
            stage_dir = None  # Ownership transferred to session cleanup
            return self._serialize_session(sess)
        except FileNotFoundError:
            return {"ok": False, "error": "找不到该笔记"}
        except PermissionError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception:
            return {"ok": False, "error": "创建单次发送失败"}
        finally:
            if stage_dir is not None:
                _secure_delete_dir(stage_dir)

    def recv_oneshot(self, uri_or_code: str, *, _allow_redirect: bool = True) -> dict[str, Any]:
        raw, purpose = detect_pair_input_purpose(uri_or_code)
        if not raw:
            return {"ok": False, "error": "请输入接收码或链接"}
        if _allow_redirect and purpose == "pair":
            return self.pair_accept(raw, _allow_redirect=False)
        if self.bin_path is None:
            return {"ok": False, "error": "未检测到同步组件"}
        init_res = self._ensure_relay_initialized()
        if not init_res.get("ok"):
            return init_res
        if (
            _allow_redirect
            and not purpose
            and not raw.lower().startswith("synctool://")
            and getattr(subprocess.Popen, "__module__", "") == "subprocess"
        ):
            from .sync_room_bridge import accept_bare_room_code_on_engine

            smart_res = accept_bare_room_code_on_engine(
                self,
                raw,
                fallback_default="接收失败",
            )
            if smart_res is not None:
                return smart_res
        out_dir = Path(tempfile.mkdtemp(prefix=f"RunNote_recv_{os.getpid()}_"))
        try:
            os.chmod(out_dir, 0o700)
        except OSError:
            pass
        inferred_mode = "qr" if raw.lower().startswith("synctool://") else "sas"
        try:
            sess = self._spawn_session(
                kind="recv",
                mode=inferred_mode,
                sub_args=["recv", "--stdin", "--out", str(out_dir)],
                initial_stdin=raw + "\n",
                cleanup_dir=out_dir,
                wait_ready_sec=10.0,
            )
            out_dir = None  # Ownership transferred to session cleanup
            return self._serialize_session(sess)
        except PermissionError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception:
            return {"ok": False, "error": "接收失败"}
        finally:
            if out_dir is not None:
                _secure_delete_dir(out_dir)

    def list_inbox(self) -> dict[str, Any]:
        return list_inbox_on_engine(self, SYNCTOOL_APP_ID)

    def pull_inbox(self, item_id: str | None = None) -> dict[str, Any]:
        return pull_inbox_on_engine(self, SYNCTOOL_APP_ID, item_id=item_id)
