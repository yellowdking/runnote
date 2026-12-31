"""Encrypted multi-device sync engine facade powered by `yellowdking/synctool` CLI."""

from __future__ import annotations

import atexit
import contextlib
import json
import os
import secrets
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
from .domains.space_notes import (
    copy_space_note_to_local_on_engine,
    share_note_to_space_on_engine,
    unshare_space_note_on_engine,
)
from .domains.shared_spaces import (
    create_space_on_engine,
    invite_to_space_on_engine,
    leave_space_on_engine,
    list_spaces_on_engine,
    push_space_note_on_engine,
    reconcile_spaces_on_engine,
    respond_space_invite_on_engine,
)
from .domains.space_sync import (
    poll_inbox_controls_on_engine,
    run_bg_inbox_watcher_loop,
)
from .domains.sync_devices import (
    is_active_paired_device_on_engine,
    list_devices_on_engine,
    revoke_device_on_engine,
    share_note_strict_on_engine,
)
from .domains.sync_relay import (
    DEFAULT_DEVICE_LABEL,
    SYNCTOOL_APP_ID,
    SYNCTOOL_FALLBACK_TAG,
    SYNCTOOL_RELEASE_URL,
    SYNCTOOL_SCHEMA,
    SYNCTOOL_SPACE_SCHEMA,
    SYNCTOOL_VERSION,
    _BUILTIN_RELAY_DOMAIN,
    _BUILTIN_RELAY_SEALED_HEX,
    _CREATE_NO_WINDOW,
    _SYNC_META_FILENAME,
    _app_root_dir,
    _check_binary_version,
    _collect_macos_contents_dirs,
    _has_builtin_relay,
    _macos_user_bin_dir,
    _unseal_builtin_relay_uri,
    configure_relay_on_engine,
    default_device_label,
    download_synctool_binary as _download_synctool_binary_impl,
    find_synctool_binary,
    get_status_on_engine,
    init_with_relay_uri_on_engine,
    ping_on_engine,
    resolve_relay_mode_on_engine,
    resolve_synctool_asset_name,
    use_cn_relay_on_engine,
    use_default_relay_on_engine,
)
from .qr_codec import (
    INACTIVE_DEVICE_TTL_SEC,
    INACTIVE_PRUNE_THROTTLE_SEC,
    MIN_VALID_CLOCK_SEC,
    SYNCTOOL_PROFILE_SCHEMA,
    _ASSET_ID_RE,
    _ERROR_CODE_MAP,
    _EXT_TO_MIME,
    _GF_EXP,
    _GF_LOG,
    _HTML_ASSET_RE,
    _MIME_TO_EXT,
    _PAIR_URI_EXTRACT_RE,
    _QR_ALIGN_COORDS,
    _QR_M_SPECS,
    _RELAY_URI_EXTRACT_RE,
    _SECRET_FRAG_RE,
    _SECRET_URI_RE,
    _URI_TRIM_CHARS,
    _extract_relay_host,
    _extract_uri_endpoint,
    _gf_mul,
    _map_sync_error,
    _qr_format_bits,
    _qr_version_bits,
    _rs_generator_poly,
    _rs_remainder,
    _secure_delete_dir,
    _ts_to_iso,
    broadcast_device_rename_on_engine,
    burn_profile_items_on_engine,
    clamp_device_label,
    collect_note_asset_ids,
    detect_pair_input_purpose,
    encode_qr_matrix,
    encode_qr_svg,
    extract_manifest_peer_info,
    extract_pair_input,
    extract_relay_uri,
    generate_qr_svg,
    handle_session_message_on_engine,
    list_inbox_on_engine,
    observe_verified_manifest_on_engine,
    pack_state_zip_bytes,
    parse_ndjson_output,
    prune_inactive_devices_on_engine,
    pull_inbox_on_engine,
    push_note_on_engine,
    redact_secrets,
    serialize_session_dict,
    share_note_on_engine,
    unpack_state_zip,
    unseal_cn_builtin_relay_uri,
    verify_cn_relay_passcode,
)


def download_synctool_binary(dest_path: str | Path | None = None, timeout: float = 45.0, *, force: bool = False) -> Path:
    return _download_synctool_binary_impl(
        dest_path=dest_path,
        timeout=timeout,
        force=force,
        urlopen_fn=urllib.request.urlopen,
        app_root_fn=_app_root_dir,
        macos_bin_fn=_macos_user_bin_dir,
    )


@dataclass
class _SyncSession:
    session_id: str
    kind: str  # "pair_offer" | "pair_accept" | "oneshot" | "recv"
    mode: str  # "qr" | "sas"
    proc: subprocess.Popen[str] | None = None
    state: str = "starting"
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


class SyncEngine:
    """High-level encrypted multi-device sync engine backed by `synctool` CLI."""

    def __init__(self, vault: Any, bin_path: str | Path | None = None):
        self._vault = vault
        self._custom_bin_path = Path(bin_path) if bin_path else None
        self._lock = threading.RLock()
        self._cli_lock = threading.RLock()
        self._init_lock = threading.Lock()
        self._pull_lock = threading.RLock()
        self._ephemeral_dir: Path | None = None
        self._hydrated: bool = False
        self._closed_epoch: int = 0
        self._sessions: dict[str, _SyncSession] = {}
        self._last_device_prune_mono: float = 0.0
        self._burning_items: set[str] = set()
        self._processing_space_items: set[str] = set()
        self._bg_watch_stop: threading.Event | None = None
        self._bg_watch_thread: threading.Thread | None = None
        self._bg_watch_proc: subprocess.Popen[str] | None = None
        self._bg_watch_epoch: int = 0
        self._on_inbox_count: Any = None
        self._on_space_event: Any = None
        atexit.register(self._atexit_cleanup)

    def set_inbox_badge_callback(self, cb: Any) -> None:
        self._on_inbox_count = cb

    def set_space_event_callback(self, cb: Any) -> None:
        self._on_space_event = cb

    def _notify_space_event(self, kind: str, space_id: str = "") -> None:
        cb = self._on_space_event
        if callable(cb) and getattr(self._vault, "is_unlocked", False):
            with contextlib.suppress(Exception):
                cb(kind, space_id)

    def _notify_inbox_badge(self, count: int) -> None:
        cb = self._on_inbox_count
        if callable(cb) and getattr(self._vault, "is_unlocked", False):
            with contextlib.suppress(Exception):
                cb(max(0, int(count)))

    @property
    def bin_path(self) -> Path | None:
        return find_synctool_binary(self._custom_bin_path)

    def _atexit_cleanup(self) -> None:
        with contextlib.suppress(Exception):
            self.close()

    # ---- Ephemeral State Hydration / Persistence (UI & Locked BG Read-Only Mode) ----

    def _can_access_sync_state(self) -> bool:
        return bool(
            getattr(self._vault, "is_unlocked", False)
            or getattr(self._vault, "has_bg_sync_access", False)
        )

    def _ensure_ephemeral_dir(self) -> Path:
        if self._ephemeral_dir is None or not self._ephemeral_dir.exists():
            prefix = f"RunNote_sync_{os.getpid()}_{secrets.token_hex(4)}_"
            base = Path(tempfile.mkdtemp(prefix=prefix))
            with contextlib.suppress(OSError):
                os.chmod(base, 0o700)
            self._ephemeral_dir = base
        return self._ephemeral_dir

    def _ensure_hydrated(self, *, allow_bg: bool = False) -> Path:
        with self._lock:
            unlocked = bool(getattr(self._vault, "is_unlocked", False))
            has_bg = bool(allow_bg and getattr(self._vault, "has_bg_sync_access", False))
            if not unlocked and not has_bg:
                raise PermissionError("请先解锁润记")
            cfg_dir = self._ensure_ephemeral_dir()
            if not self._hydrated:
                blob = None
                if unlocked and hasattr(self._vault, "load_sync_state"):
                    blob = self._vault.load_sync_state()
                elif has_bg and hasattr(self._vault, "bg_load_sync_state"):
                    blob = self._vault.bg_load_sync_state()
                if blob:
                    self._unpack_state_zip(blob, cfg_dir)
                self._hydrated = True
            return cfg_dir

    @staticmethod
    def _unpack_state_zip(blob: bytes, dest_dir: Path) -> bool:
        return unpack_state_zip(blob, dest_dir)

    def _persist_state(self, *, allow_bg: bool = False) -> None:
        with self._lock:
            if not self._hydrated or self._ephemeral_dir is None or not self._ephemeral_dir.exists():
                return
            unlocked = bool(getattr(self._vault, "is_unlocked", False))
            if unlocked and hasattr(self._vault, "save_sync_state"):
                self._vault.save_sync_state(pack_state_zip_bytes(self._ephemeral_dir))
            elif allow_bg and getattr(self._vault, "has_bg_sync_access", False) and hasattr(self._vault, "bg_save_sync_state"):
                self._vault.bg_save_sync_state(pack_state_zip_bytes(self._ephemeral_dir))

    def has_bg_sync_targets(self) -> bool:
        """Return True iff relay is configured (not disabled) and at least 1 active paired device exists."""
        if self.bin_path is None or not self._can_access_sync_state():
            return False
        try:
            cfg_dir = self._ensure_hydrated(allow_bg=True)
            ks = self._read_keystore_dict(cfg_dir)
            meta = self._read_sync_meta(cfg_dir)
            if self._resolve_relay_mode(ks, meta) == "builtin":
                return False
            info = self._extract_status_from_keystore(ks)
            return bool(info["configured"] and info["deviceCount"] > 0)
        except Exception:
            return False

    def start_bg_watcher(self) -> bool:
        """Start background `synctool inbox watch` SSE daemon for instant peer-pull & mutual unpair."""
        if self.bin_path is None or not self.has_bg_sync_targets():
            return False
        if getattr(subprocess.Popen, "__module__", "") != "subprocess":
            return False
        with self._lock:
            if self._bg_watch_thread is not None and self._bg_watch_thread.is_alive():
                return True
            self._bg_watch_epoch += 1
            ep = self._bg_watch_epoch
            stop_ev = threading.Event()
            self._bg_watch_stop = stop_ev
            t = threading.Thread(target=run_bg_inbox_watcher_loop, args=(self, stop_ev, ep), daemon=True)
            self._bg_watch_thread = t
            t.start()
            return True

    def stop_bg_watcher(self) -> None:
        with self._lock:
            self._bg_watch_epoch += 1
            if self._bg_watch_stop is not None:
                self._bg_watch_stop.set()
            proc = self._bg_watch_proc
            self._bg_watch_proc = None
            self._bg_watch_thread = None
        if proc is not None:
            with contextlib.suppress(Exception):
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=1.5)
            self._close_proc_pipes(proc)

    def lock(self, *, keep_bg_watch: bool = False) -> None:
        """Terminate interactive sessions; keep background read-only responder alive only when requested & paired."""
        with self._lock:
            self._closed_epoch += 1
            for sid in list(self._sessions.keys()):
                self._terminate_session(self._sessions.pop(sid))
            self._last_device_prune_mono = 0.0
            self._burning_items.clear()
            keep_alive = bool(keep_bg_watch and self.has_bg_sync_targets())
            if not keep_alive:
                self.stop_bg_watcher()
                _secure_delete_dir(self._ephemeral_dir)
                self._ephemeral_dir = None
                self._hydrated = False
        if keep_alive:
            self.start_bg_watcher()

    def _prune_stale_sessions(self, max_age_sec: float = 120.0) -> None:
        now = time.monotonic()
        with self._lock:
            stale_ids = [
                sid for sid, s in self._sessions.items()
                if s.finished_at > 0.0 and (now - s.finished_at) > max_age_sec
            ]
            for sid in stale_ids:
                self._sessions.pop(sid, None)

    def close(self) -> None:
        self.lock(keep_bg_watch=False)

    # ---- Keystore & Meta Helpers ----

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
        active_devices = [d for d in devices.values() if isinstance(d, dict) and not d.get("revoked", False)]
        default_relay = None
        for prof in relays.values():
            if isinstance(prof, dict) and (prof.get("is_default") or default_relay is None):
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
        return resolve_relay_mode_on_engine(self, ks, meta, cn_uri_fn=lambda: unseal_cn_builtin_relay_uri())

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
        return meta_label or DEFAULT_DEVICE_LABEL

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
        return init_with_relay_uri_on_engine(self, uri, label, relay_mode=relay_mode, cn_uri_fn=lambda: unseal_cn_builtin_relay_uri())

    def _ensure_relay_initialized(self, label: str = "", *, allow_bg: bool = False) -> dict[str, Any]:
        if self.bin_path is None:
            return {"ok": False, "error": "未检测到同步组件"}
        with self._init_lock:
            try:
                cfg_dir = self._ensure_hydrated(allow_bg=allow_bg)
            except PermissionError as exc:
                return {"ok": False, "error": str(exc)}
            ks = self._read_keystore_dict(cfg_dir)
            meta = self._read_sync_meta(cfg_dir)
            relay_mode = self._resolve_relay_mode(ks, meta)
            if relay_mode == "builtin":
                return {"ok": False, "code": "RELAY_DISABLED", "error": "连接失败"}
            info = self._extract_status_from_keystore(ks)
            if info["configured"]:
                return {"ok": True, "alreadyConfigured": True}
            if relay_mode == "builtin_cn":
                cn_uri = unseal_cn_builtin_relay_uri()
                if not cn_uri:
                    return {"ok": False, "code": "RELAY_NOT_CONFIGURED", "error": "请先配置同步中继"}
                eff_label = self._resolve_device_label(cfg_dir, label)
                res = self._init_with_relay_uri(cn_uri, eff_label, relay_mode="builtin_cn")
                if res.get("ok"):
                    res["alreadyConfigured"] = False
                return res
            return {"ok": False, "code": "RELAY_NOT_CONFIGURED", "error": "请先配置同步中继"}

    # ---- Subprocess Helpers ----

    def _build_env(self, cfg_dir: Path, extra_env: dict[str, str] | None = None) -> dict[str, str]:
        env = dict(os.environ)
        env["SYNCTOOL_CONFIG"] = str(cfg_dir)
        env["SYNCTOOL_APP"] = SYNCTOOL_APP_ID
        if extra_env:
            env.update(extra_env)
        return env

    def _build_cmd(self, binary: Path, cfg_dir: Path, sub_args: list[str]) -> list[str]:
        return [str(binary), "--json", "--quiet", "--config", str(cfg_dir), "--app", SYNCTOOL_APP_ID, *sub_args]

    def _run_cli(
        self,
        sub_args: list[str],
        *,
        stdin_text: str | None = None,
        extra_env: dict[str, str] | None = None,
        timeout: float = 30.0,
        allow_bg: bool = False,
    ) -> tuple[int, list[dict[str, Any]], Any, dict[str, Any] | None]:
        binary = self.bin_path
        if binary is None:
            raise FileNotFoundError("未检测到同步组件")
        cfg_dir = self._ensure_hydrated(allow_bg=allow_bg)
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
                with contextlib.suppress(Exception):
                    stream.close()

    def _terminate_session(self, sess: _SyncSession, *, graceful_eof: bool = False) -> None:
        with sess.lock:
            try_eof = graceful_eof or (sess.state == "awaiting_sas" and sess.role == "initiator")
            cfn = sess.cancel_fn
            sess.cancel_fn = None
        if callable(cfn):
            with contextlib.suppress(Exception):
                cfn()
        if sess.proc is not None:
            with contextlib.suppress(Exception):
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
            self._close_proc_pipes(sess.proc)
        if sess.cleanup_dir:
            _secure_delete_dir(sess.cleanup_dir)
            sess.cleanup_dir = None

    # ---- Relay & Profile Public API ----

    def get_status(self) -> dict[str, Any]:
        return get_status_on_engine(self, cn_uri_fn=lambda: unseal_cn_builtin_relay_uri())

    def set_device_label(self, label: str, *, broadcast: bool = True, _sync_broadcast: bool = False) -> dict[str, Any]:
        try:
            cfg_dir = self._ensure_hydrated()
        except PermissionError as exc:
            return {"ok": False, "error": str(exc)}
        prev_label = self._resolve_device_label(cfg_dir)
        clean = clamp_device_label(label, prev_label or DEFAULT_DEVICE_LABEL)
        ks = self._read_keystore_dict(cfg_dir)
        meta = self._read_sync_meta(cfg_dir)
        info = self._extract_status_from_keystore(ks)
        relay_mode = self._resolve_relay_mode(ks, meta)
        if not info["configured"]:
            if relay_mode == "builtin_cn":
                cn_uri = unseal_cn_builtin_relay_uri()
                if cn_uri and self.bin_path is not None:
                    init_res = self._init_with_relay_uri(cn_uri, clean, relay_mode="builtin_cn")
                    if init_res.get("ok"):
                        return init_res
            self._write_sync_meta(cfg_dir, {"relayMode": relay_mode, "deviceLabel": clean})
            self._persist_state()
            st = self.get_status()
            return {"ok": True, "relayMode": st["relayMode"], "hasBuiltinRelay": st["hasBuiltinRelay"], "deviceId": st["deviceId"], "deviceLabel": clean, "relayHost": "", "status": st}

        self._update_keystore_local_label(cfg_dir, clean)
        self._write_sync_meta(cfg_dir, {"relayMode": relay_mode, "deviceLabel": clean})
        self._persist_state()
        st = self.get_status()
        if broadcast and relay_mode != "builtin" and clean != prev_label and self.bin_path is not None:
            devices_map = ks.get("devices") if isinstance(ks.get("devices"), dict) else {}
            peer_ids = [str(did) for did, card in devices_map.items() if did and isinstance(card, dict) and not card.get("revoked", False)]
            local_id = str(st.get("deviceId") or ks.get("device_id") or "")
            if peer_ids:
                with self._lock:
                    ep = self._closed_epoch
                if _sync_broadcast:
                    self._broadcast_device_rename(clean, peer_ids, local_id, ep)
                else:
                    threading.Thread(target=self._broadcast_device_rename, args=(clean, peer_ids, local_id, ep), daemon=True).start()
        return {"ok": True, "relayMode": relay_mode, "hasBuiltinRelay": st["hasBuiltinRelay"], "deviceId": st["deviceId"], "deviceLabel": clean, "relayHost": "", "status": st}

    def _broadcast_device_rename(self, new_label: str, peer_ids: list[str], local_id: str, epoch: int) -> int:
        return broadcast_device_rename_on_engine(
            self, new_label, peer_ids, local_id, epoch,
            app_id=SYNCTOOL_APP_ID, platform_name="macos" if sys.platform == "darwin" else "windows",
        )

    def configure_relay(self, relay_uri: str = "", device_label: str = "") -> dict[str, Any]:
        res = configure_relay_on_engine(self, relay_uri=relay_uri, device_label=device_label)
        if res.get("ok"):
            self.stop_bg_watcher()
            self.start_bg_watcher()
        return res

    def use_default_relay(self, device_label: str = "") -> dict[str, Any]:
        self.stop_bg_watcher()
        return use_default_relay_on_engine(self, device_label=device_label, cn_uri_fn=lambda: unseal_cn_builtin_relay_uri())

    def use_cn_relay(self, passcode: str = "", device_label: str = "") -> dict[str, Any]:
        res = use_cn_relay_on_engine(self, passcode=passcode, device_label=device_label, cn_uri_fn=lambda: unseal_cn_builtin_relay_uri())
        if res.get("ok"):
            self.stop_bg_watcher()
            self.start_bg_watcher()
        return res

    def ping(self) -> dict[str, Any]:
        return ping_on_engine(self)

    # ---- Async Pairing & One-Shot Session Management ----

    def _register_custom_session(self, *, kind: str, mode: str, cancel_fn: Any = None) -> _SyncSession:
        self._prune_stale_sessions()
        sid = uuid.uuid4().hex[:16]
        with self._lock:
            cur_epoch = self._closed_epoch
        sess = _SyncSession(session_id=sid, kind=kind, mode=mode, proc=None, state="waiting", cancel_fn=cancel_fn, epoch=cur_epoch)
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
            session_id=sid, kind=kind, mode=mode, proc=proc, state="waiting",
            cleanup_dir=cleanup_dir, cancel_fn=cancel_fn, pending_note_id=pending_note_id,
            phase=phase, epoch=cur_epoch,
        )
        with self._lock:
            self._sessions[sid] = sess
        if initial_stdin is not None and proc.stdin is not None:
            with contextlib.suppress(OSError):
                proc.stdin.write(initial_stdin)
                proc.stdin.flush()
        threading.Thread(target=self._session_reader_loop, args=(sess,), daemon=True).start()
        sess.ready_event.wait(timeout=wait_ready_sec)
        return sess

    def _session_reader_loop(self, sess: _SyncSession) -> None:
        if sess.proc is not None and sess.proc.stdout is not None:
            with contextlib.suppress(ValueError, OSError):
                for raw_line in sess.proc.stdout:
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        msg = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(msg, dict):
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

        with sess.lock:
            if sess.state in ("starting", "waiting", "awaiting_sas", "sending", "receiving"):
                if rc == 0:
                    if sess.kind in ("pair_offer", "pair_accept"):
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
            with contextlib.suppress(Exception):
                self._persist_state()
            if sess.kind in ("pair_offer", "pair_accept"):
                with contextlib.suppress(Exception):
                    self.start_bg_watcher()
        with sess.lock:
            sess.finished_at = time.monotonic()

    def _handle_session_message(self, sess: _SyncSession, msg: dict[str, Any]) -> None:
        handle_session_message_on_engine(self, sess, msg)

    def _serialize_session(self, sess: _SyncSession) -> dict[str, Any]:
        return serialize_session_dict(sess)

    # ---- Strict Mutual Pairing & One-Shot Transfers ----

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

    def pair_accept(self, uri_or_code: str, label: str | None = None, *, _allow_redirect: bool = False) -> dict[str, Any]:
        """Accept a mutual device pairing offer strictly (rejects one-shot note codes)."""
        raw, purpose = detect_pair_input_purpose(uri_or_code)
        if not raw:
            return {"ok": False, "error": "请输入配对码或链接"}
        if purpose == "oneshot":
            return {"ok": False, "code": "PURPOSE_MISMATCH", "error": "这是笔记接收码，请到接收页接收"}
        if self.bin_path is None:
            return {"ok": False, "error": "未检测到同步组件"}
        init_res = self._ensure_relay_initialized(label or "")
        if not init_res.get("ok"):
            return init_res
        if (
            not purpose
            and not raw.lower().startswith("synctool://")
            and getattr(subprocess.Popen, "__module__", "") == "subprocess"
        ):
            from .sync_room_bridge import accept_bare_room_code_on_engine

            smart_res = accept_bare_room_code_on_engine(
                self, raw, label=label or "", expected_purpose="pair", fallback_default="接受配对失败",
            )
            if smart_res is not None:
                return smart_res
        inferred_mode = "qr" if raw.lower().startswith("synctool://") else "sas"
        args = ["pair", "accept", "--stdin"]
        if label and label.strip():
            args.extend(["--label", label.strip()])
        try:
            sess = self._spawn_session(kind="pair_accept", mode=inferred_mode, sub_args=args, initial_stdin=raw + "\n", wait_ready_sec=10.0)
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

    # ---- Device Management ----

    def _has_active_session(self) -> bool:
        terminal = {"paired", "sent", "received", "failed", "cancelled"}
        with self._lock:
            return any(s.finished_at == 0.0 and s.state not in terminal for s in self._sessions.values())

    def _get_peer_known_assets(self, dev_id: str) -> set[str]:
        from .domains.incremental_sync import get_peer_known_assets_on_engine

        return get_peer_known_assets_on_engine(self, dev_id)

    def _record_peer_known_assets(self, dev_id: str, asset_ids: list[str] | set[str]) -> None:
        from .domains.incremental_sync import record_peer_known_assets_on_engine

        record_peer_known_assets_on_engine(self, dev_id, asset_ids)

    def _record_peer_activity(self, dev_id: str, *, transfer_ts: int | None = None, label_ts: int | None = None, allow_bg: bool = False) -> None:
        did = (dev_id or "").strip()
        if not did or not (self._can_access_sync_state() if allow_bg else getattr(self._vault, "is_unlocked", False)):
            return
        with contextlib.suppress(Exception):
            cfg_dir = self._ensure_hydrated(allow_bg=allow_bg)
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
            real_subproc = getattr(subprocess.run, "__module__", "") == "subprocess" and getattr(subprocess.Popen, "__module__", "") == "subprocess"
            use_cli = (real_subproc and bpath is not None and bpath.is_file() and bpath.stat().st_size > 100_000) if prefer_cli is None else bool(prefer_cli)
            if use_cli and bpath is not None:
                with contextlib.suppress(Exception):
                    rc, _, _, err_obj = self._run_cli(["device", "rename", dev_id, clean], timeout=8.0, allow_bg=True)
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

    def _observe_verified_manifest(self, manifest: Any, *, fallback_ts: Any = 0, is_note_transfer: bool = False, allow_bg: bool = False) -> dict[str, Any]:
        return observe_verified_manifest_on_engine(self, manifest, fallback_ts=fallback_ts, is_note_transfer=is_note_transfer, allow_bg=allow_bg)

    def _burn_profile_items(self, item_ids: list[str], epoch: int) -> None:
        burn_profile_items_on_engine(self, item_ids, epoch, SYNCTOOL_APP_ID)

    def prune_inactive_devices(self, *, force: bool = False, now_sec: int | None = None, pending_inbox_senders: set[str] | None = None) -> list[str]:
        return prune_inactive_devices_on_engine(self, app_id=SYNCTOOL_APP_ID, force=force, now_sec=now_sec, pending_inbox_senders=pending_inbox_senders)

    def list_devices(self) -> dict[str, Any]:
        return list_devices_on_engine(self)

    def revoke_device(self, device_id: str, *, notify_peer: bool = True, allow_bg: bool = False) -> dict[str, Any]:
        return revoke_device_on_engine(self, device_id, notify_peer=notify_peer, allow_bg=allow_bg)

    def handle_peer_token_revoked(self, device_id: str, *, allow_bg: bool = False) -> None:
        """Self-heal local trust store when relay returns ERR_UNAUTHORIZED_TOKEN (peer already unpaired us)."""
        with contextlib.suppress(Exception):
            self.revoke_device(device_id, notify_peer=False, allow_bg=allow_bg)

    # ---- Note Packing, Unpacking, Send, Receive & Peer-Pull ----

    def _collect_note_asset_ids(self, note: dict[str, Any]) -> list[str]:
        return collect_note_asset_ids(note)

    def _stage_note_for_send(
        self,
        note_id: str,
        peer_device_id: str = "",
        *,
        force_full: bool = False,
        pull_req_id: str = "",
        bg_read_mode: bool = False,
    ) -> tuple[Path, Path, list[tuple[Path, str]], dict[str, Any]]:
        from .vault_codec import stage_parcel_files_for_send

        note = self._vault.get_note(note_id)
        origin_device_id = ""
        if self._ephemeral_dir and self._ephemeral_dir.exists():
            ks = self._read_keystore_dict(self._ephemeral_dir)
            meta = self._read_sync_meta(self._ephemeral_dir)
            origin_device_id = str(meta.get("deviceId") or ks.get("device_id") or "")
        known_ids: set[str] | None = None
        clean_peer = (peer_device_id or "").strip()
        if clean_peer and not force_full:
            vault_known = (
                self._vault.get_peer_synced_asset_ids(note_id, clean_peer)
                if (not bg_read_mode and hasattr(self._vault, "get_peer_synced_asset_ids"))
                else set()
            )
            known_ids = set(vault_known) | self._get_peer_known_assets(clean_peer)
        return stage_parcel_files_for_send(
            self._vault,
            note_id,
            asset_ids=self._collect_note_asset_ids(note),
            mime_to_ext=_MIME_TO_EXT,
            origin_device_id=origin_device_id,
            origin_platform="macos" if sys.platform == "darwin" else "windows",
            known_asset_ids=known_ids,
            pull_req_id=pull_req_id,
            bg_read_mode=bg_read_mode,
        )

    def _import_pulled_parcel(self, manifest: Any, files: list[str]) -> list[dict[str, Any]]:
        from .vault_codec import import_pulled_parcel_into_vault

        sender_id = ""
        if isinstance(manifest, dict):
            sender = manifest.get("sender") if isinstance(manifest.get("sender"), dict) else {}
            inline = manifest.get("inline_payload") if isinstance(manifest.get("inline_payload"), dict) else {}
            sender_id = str(sender.get("device_id") or inline.get("originDeviceId") or "").strip()
        is_paired = bool(sender_id and is_active_paired_device_on_engine(self, sender_id))
        items = import_pulled_parcel_into_vault(
            self._vault, manifest, files, ext_to_mime=_EXT_TO_MIME, record_peer=is_paired,
        )
        if items and is_paired and sender_id and not sender_id.startswith("peer:"):
            present: list[str] = []
            for it in items:
                present.extend(it.get("presentAssetIds") or [])
            if present:
                self._record_peer_known_assets(sender_id, present)
        return items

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
        force_full: bool = False,
        pull_req_id: str = "",
        bg_read_mode: bool = False,
    ) -> dict[str, Any]:
        from .domains.incremental_sync import send_note_on_engine

        return send_note_on_engine(
            self, device_id, note_id, peer_label=peer_label, peer_platform=peer_platform,
            force_full=force_full, schema=SYNCTOOL_SCHEMA, pull_req_id=pull_req_id, bg_read_mode=bg_read_mode,
        )

    def share_note(self, note_id: str, device_id: str = "", mode: str = "qr") -> dict[str, Any]:
        return share_note_strict_on_engine(self, note_id, device_id=device_id, mode=mode)

    def push_note(self, note_id: str, device_id: str = "") -> dict[str, Any]:
        return push_note_on_engine(self, note_id, device_id=device_id)

    def list_spaces(self) -> dict[str, Any]:
        return list_spaces_on_engine(self)

    def create_space(self, name: str, *, color: str = "jade", device_ids: list[str] | None = None) -> dict[str, Any]:
        return create_space_on_engine(self, name, color=color, device_ids=device_ids)

    def invite_to_space(self, space_id: str, device_ids: list[str]) -> dict[str, Any]:
        return invite_to_space_on_engine(self, space_id, device_ids)

    def respond_space_invite(self, space_id: str, accept: bool) -> dict[str, Any]:
        return respond_space_invite_on_engine(self, space_id, accept)

    def leave_space(self, space_id: str, *, target_device_id: str = "") -> dict[str, Any]:
        return leave_space_on_engine(self, space_id, target_device_id=target_device_id)

    def push_space_note(self, note_id: str) -> dict[str, Any]:
        return push_space_note_on_engine(self, note_id)

    def reconcile_spaces(self, *, space_id: str | None = None) -> dict[str, Any]:
        return reconcile_spaces_on_engine(self, space_id=space_id)

    def share_note_to_space(self, note_id: str, space_id: str) -> dict[str, Any]:
        return share_note_to_space_on_engine(self, note_id, space_id)

    def unshare_space_note(self, note_id: str) -> dict[str, Any]:
        return unshare_space_note_on_engine(self, note_id)

    def copy_space_note_to_local(self, note_id: str, target_notebook_id: str = "") -> dict[str, Any]:
        return copy_space_note_to_local_on_engine(self, note_id, target_notebook_id)

    def poll_inbox_controls(self, *, allow_bg: bool = False) -> list[dict[str, Any]]:
        return poll_inbox_controls_on_engine(self, allow_bg=allow_bg)

    def check_inbox(self) -> dict[str, Any]:
        if self.bin_path is None or not getattr(self._vault, "is_unlocked", False) or self._has_active_session():
            return {"ok": True, "count": 0, "items": []}
        try:
            cfg_dir = self._ensure_hydrated()
            ks = self._read_keystore_dict(cfg_dir)
            meta = self._read_sync_meta(cfg_dir)
            if self._resolve_relay_mode(ks, meta) == "builtin":
                return {"ok": True, "count": 0, "items": []}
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
            args = ["send", "--oneshot", "--mode", m, "--include-relay", "--schema", SYNCTOOL_SCHEMA, "--inline-json", str(meta_file)]
            for fpath, role in file_specs:
                args.extend(["--file", f"{fpath}:{role}"])
            sess = self._spawn_session(kind="oneshot", mode=m, sub_args=args, cleanup_dir=stage_dir, wait_ready_sec=10.0)
            stage_dir = None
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

    def recv_oneshot(self, uri_or_code: str, *, _allow_redirect: bool = False) -> dict[str, Any]:
        """Receive a one-shot note strictly (rejects device pairing codes)."""
        raw, purpose = detect_pair_input_purpose(uri_or_code)
        if not raw:
            return {"ok": False, "error": "请输入接收码或链接"}
        if purpose == "pair":
            return {"ok": False, "code": "PURPOSE_MISMATCH", "error": "这是设备配对码，请到设备页配对"}
        if self.bin_path is None:
            return {"ok": False, "error": "未检测到同步组件"}
        init_res = self._ensure_relay_initialized()
        if not init_res.get("ok"):
            return init_res
        if (
            not purpose
            and not raw.lower().startswith("synctool://")
            and getattr(subprocess.Popen, "__module__", "") == "subprocess"
        ):
            from .sync_room_bridge import accept_bare_room_code_on_engine

            smart_res = accept_bare_room_code_on_engine(
                self, raw, expected_purpose="oneshot", fallback_default="接收失败",
            )
            if smart_res is not None:
                return smart_res
        out_dir = Path(tempfile.mkdtemp(prefix=f"RunNote_recv_{os.getpid()}_"))
        with contextlib.suppress(OSError):
            os.chmod(out_dir, 0o700)
        inferred_mode = "qr" if raw.lower().startswith("synctool://") else "sas"
        try:
            sess = self._spawn_session(kind="recv", mode=inferred_mode, sub_args=["recv", "--stdin", "--out", str(out_dir)], initial_stdin=raw + "\n", cleanup_dir=out_dir, wait_ready_sec=10.0)
            out_dir = None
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
