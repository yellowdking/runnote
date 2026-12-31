"""Relay discovery, binary resolution, and relay configuration helpers (`runnote/domains/sync_relay.py`)."""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import os
import platform
import secrets
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Any

from ..crypto import replace_with_win_retry
from ..qr_codec import (
    _extract_uri_endpoint,
    _map_sync_error,
    clamp_device_label,
    extract_relay_uri,
    redact_secrets,
    unseal_cn_builtin_relay_uri,
    verify_cn_relay_passcode,
)

SYNCTOOL_VERSION = "v0.5.0"
SYNCTOOL_FALLBACK_TAG = SYNCTOOL_VERSION
SYNCTOOL_APP_ID = "com.yellowdking.runnote"
SYNCTOOL_SCHEMA = "runnote.note.v2"
SYNCTOOL_SPACE_SCHEMA = "runnote.space.v1"
_SYNC_META_FILENAME = "runnote_sync_meta.json"
_BUILTIN_RELAY_DOMAIN = b"runnote:builtin-relay:v1"
_BUILTIN_RELAY_SEALED_HEX = ""
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if sys.platform == "win32" else 0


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
DEFAULT_DEVICE_LABEL = default_device_label()


def _unseal_builtin_relay_uri() -> str:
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
        return uri if uri.lower().startswith("synctool://relay") else ""
    except Exception:
        return ""


def _has_builtin_relay() -> bool:
    return bool(unseal_cn_builtin_relay_uri())


def _app_root_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent.parent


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
            if eff_plat != "win32" and not os.access(cand, os.X_OK):
                continue
            return cand.resolve()

    if root_dir is None:
        for nm in names:
            on_path = shutil.which(nm)
            if on_path:
                p_bin = Path(on_path)
                if sys.platform != "win32" and not os.access(p_bin, os.X_OK):
                    continue
                return p_bin.resolve()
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


def download_synctool_binary(
    dest_path: str | Path | None = None,
    timeout: float = 45.0,
    *,
    force: bool = False,
    urlopen_fn: Any = None,
    app_root_fn: Any = None,
    macos_bin_fn: Any = None,
) -> Path:
    """Download platform `synctool` binary from GitHub Release into `vendor/` (or macOS user support dir)."""
    eff_root_fn = app_root_fn or _app_root_dir
    eff_mac_fn = macos_bin_fn or _macos_user_bin_dir
    local_name = "synctool.exe" if sys.platform == "win32" else "synctool"
    if dest_path:
        target = Path(dest_path)
    elif sys.platform == "darwin" and (getattr(sys, "frozen", False) or ".app/Contents" in eff_root_fn().as_posix()):
        target = eff_mac_fn() / local_name
    else:
        target = eff_root_fn() / "vendor" / local_name
    if not force and target.is_file() and target.stat().st_size > 100_000 and _check_binary_version(target, SYNCTOOL_VERSION):
        return target.resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + f".{secrets.token_hex(4)}.tmp")
    dl_url = f"https://github.com/yellowdking/synctool/releases/download/{SYNCTOOL_VERSION}/{resolve_synctool_asset_name()}"
    req = urllib.request.Request(dl_url, headers={"User-Agent": "RunNote-Sync/3.0"})
    eff_urlopen = urlopen_fn or urllib.request.urlopen
    try:
        with eff_urlopen(req, timeout=timeout) as resp, open(tmp, "wb") as out:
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


def resolve_relay_mode_on_engine(engine: Any, ks: dict[str, Any], meta: dict[str, Any], *, cn_uri_fn: Any) -> str:
    saved_mode = str(meta.get("relayMode") or "").strip().lower()
    if saved_mode in ("builtin", "builtin_cn", "custom"):
        return saved_mode
    info = engine._extract_status_from_keystore(ks)
    if info["configured"]:
        builtin_ep = _extract_uri_endpoint(_unseal_builtin_relay_uri())
        cn_ep = _extract_uri_endpoint(cn_uri_fn())
        cur_ep = str(info.get("endpoint") or "").strip().rstrip("/").lower()
        if cn_ep and cur_ep and cur_ep == cn_ep:
            return "builtin_cn"
        if builtin_ep and cur_ep and cur_ep == builtin_ep:
            return "builtin"
        return "custom"
    return "builtin" if bool(cn_uri_fn()) else "custom"


def get_status_on_engine(engine: Any, *, cn_uri_fn: Any) -> dict[str, Any]:
    binary = engine.bin_path
    available = binary is not None
    has_builtin = bool(cn_uri_fn())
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
    if not getattr(engine._vault, "is_unlocked", False):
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
        cfg_dir = engine._ensure_hydrated()
        ks = engine._read_keystore_dict(cfg_dir)
        meta = engine._read_sync_meta(cfg_dir)
        info = engine._extract_status_from_keystore(ks)
        relay_mode = engine._resolve_relay_mode(ks, meta)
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
            status_text = "官方默认中继"
        elif relay_mode == "builtin":
            status_text = "未配置中继"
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


def init_with_relay_uri_on_engine(engine: Any, uri: str, label: str, *, relay_mode: str, cn_uri_fn: Any) -> dict[str, Any]:
    clean_uri = extract_relay_uri(uri)
    if not clean_uri:
        return {"ok": False, "error": "请粘贴有效的中继链接"}
    if engine.bin_path is None:
        return {"ok": False, "error": "未检测到同步组件"}
    eff_label = (label or "").strip() or DEFAULT_DEVICE_LABEL
    try:
        rc, _, data, err_obj = engine._run_cli(
            ["init", "--stdin", "--label", eff_label],
            stdin_text=clean_uri + "\n",
            timeout=25.0,
        )
        if rc != 0 or err_obj is not None or not isinstance(data, dict):
            return {"ok": False, "error": _map_sync_error(err_obj, "中继配置失败")}
        cfg_dir = engine._ensure_hydrated()
        ms = int(data.get("rtt_ms") or 0)
        dev_id = str(data.get("device_id") or "")
        dev_label = str(data.get("label") or eff_label)
        engine._write_sync_meta(
            cfg_dir,
            {
                "relayMode": relay_mode,
                "deviceLabel": dev_label,
                "deviceId": dev_id,
            },
        )
        engine._persist_state()
        status_obj = engine.get_status()
        return {
            "ok": True,
            "relayMode": relay_mode,
            "hasBuiltinRelay": bool(cn_uri_fn()),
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


def configure_relay_on_engine(engine: Any, relay_uri: str = "", device_label: str = "") -> dict[str, Any]:
    if engine.bin_path is None:
        return {"ok": False, "error": "未检测到同步组件"}
    raw_uri = (relay_uri or "").strip()
    if not raw_uri:
        return engine.set_device_label(device_label)
    try:
        cfg_dir = engine._ensure_hydrated()
    except PermissionError as exc:
        return {"ok": False, "error": str(exc)}
    label = engine._resolve_device_label(cfg_dir, device_label)
    clean_uri = extract_relay_uri(raw_uri)
    if not clean_uri:
        return {"ok": False, "error": "请粘贴有效的中继链接"}
    return engine._init_with_relay_uri(clean_uri, label, relay_mode="custom")


def use_default_relay_on_engine(engine: Any, device_label: str = "", *, cn_uri_fn: Any) -> dict[str, Any]:
    if engine.bin_path is None:
        return {"ok": False, "error": "未检测到同步组件"}
    try:
        cfg_dir = engine._ensure_hydrated()
    except PermissionError as exc:
        return {"ok": False, "error": str(exc)}
    label = clamp_device_label(device_label, engine._resolve_device_label(cfg_dir))
    engine._update_keystore_local_label(cfg_dir, label)
    engine._write_sync_meta(cfg_dir, {"relayMode": "builtin", "deviceLabel": label})
    engine._persist_state()
    return {
        "ok": True,
        "relayMode": "builtin",
        "hasBuiltinRelay": bool(cn_uri_fn()),
        "deviceLabel": label,
        "statusText": "未配置中继",
        "status": engine.get_status(),
    }


def use_cn_relay_on_engine(engine: Any, passcode: str = "", device_label: str = "", *, cn_uri_fn: Any) -> dict[str, Any]:
    if not verify_cn_relay_passcode(passcode):
        return {"ok": False, "error": "口令错误"}
    if engine.bin_path is None:
        return {"ok": False, "error": "未检测到同步组件"}
    cn_uri = cn_uri_fn()
    if not cn_uri:
        return {"ok": False, "error": "未内置中继"}
    try:
        cfg_dir = engine._ensure_hydrated()
    except PermissionError as exc:
        return {"ok": False, "error": str(exc)}
    label = engine._resolve_device_label(cfg_dir, device_label)
    return engine._init_with_relay_uri(cn_uri, label, relay_mode="builtin_cn")


def ping_on_engine(engine: Any) -> dict[str, Any]:
    if engine.bin_path is None:
        return {"ok": False, "error": "未检测到同步组件"}
    init_res = engine._ensure_relay_initialized()
    if not init_res.get("ok"):
        return init_res
    if not init_res.get("alreadyConfigured") and init_res.get("latencyMs") is not None:
        ms = int(init_res.get("latencyMs") or 0)
        return {"ok": True, "latencyMs": ms, "statusText": f"已连通 {ms}ms"}
    try:
        rc, _, data, err_obj = engine._run_cli(["ping"], timeout=15.0)
        if rc != 0 or err_obj is not None or not isinstance(data, dict):
            return {"ok": False, "error": _map_sync_error(err_obj, "中继连接失败")}
        ms = int(data.get("rtt_ms") or 0)
        return {"ok": True, "latencyMs": ms, "statusText": f"已连通 {ms}ms"}
    except PermissionError as exc:
        return {"ok": False, "error": str(exc)}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "连接中继超时"}
    except Exception:
        return {"ok": False, "error": "中继连接失败"}
