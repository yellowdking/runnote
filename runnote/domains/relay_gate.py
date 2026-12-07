"""Unified relay mode, passcode verification, and network-block gate (`runnote/domains/relay_gate.py`)."""

from __future__ import annotations

from typing import Any

from ..qr_codec import verify_cn_relay_passcode

RELAY_SERVICES: tuple[str, ...] = ("ocr", "sync", "voice")
RELAY_MODES: tuple[str, ...] = ("offline", "builtin", "builtin_cn", "custom")

_DISABLED_CODES: dict[str, str] = {
    "ocr": "OCR_DISABLED",
    "sync": "RELAY_DISABLED",
    "voice": "VOICE_DISABLED",
}


class RelayGate:
    """Centralized mode normalization, 7-tap CN passcode verification, and network block policy."""

    SERVICES = RELAY_SERVICES
    MODES = RELAY_MODES

    @classmethod
    def normalize_service(cls, service: str) -> str:
        clean = str(service or "").strip().lower()
        if clean not in cls.SERVICES:
            raise ValueError(f"不支持的中继服务类型: {service}")
        return clean

    @classmethod
    def normalize_mode(
        cls,
        mode: str | None,
        *,
        has_custom_target: bool = False,
        default: str = "builtin",
    ) -> str:
        raw = str(mode or "").strip().lower()
        if raw in cls.MODES:
            return raw
        if has_custom_target:
            return "custom"
        fb = str(default or "builtin").strip().lower()
        return fb if fb in cls.MODES else "builtin"

    @classmethod
    def is_network_blocked(cls, mode: str | None) -> bool:
        """Return True when relay network traffic is disallowed (`builtin` decoy or `offline` mode)."""
        norm = cls.normalize_mode(mode)
        return norm == "builtin" or norm == "offline"

    @staticmethod
    def verify_passcode(passcode: str) -> bool:
        """Verify 7-tap relay passcode via `qr_codec.verify_cn_relay_passcode`."""
        return bool(verify_cn_relay_passcode(passcode))

    @classmethod
    def verify_seven_tap_passcode(cls, passcode: str) -> tuple[bool, str]:
        if cls.verify_passcode(passcode):
            return True, "builtin_cn"
        return False, "口令错误"

    @classmethod
    def status_label(
        cls,
        mode: str | None,
        custom_target: str = "",
        *,
        configured: bool | None = None,
    ) -> str:
        target = str(custom_target or "").strip()
        norm = cls.normalize_mode(mode, has_custom_target=bool(target))
        if norm == "offline":
            return "本地离线"
        if norm == "builtin":
            return "官方中继"
        if norm == "builtin_cn":
            return "真·官方中继"
        if target:
            return f"自定义中继: {target}"
        if configured:
            return "自定义中继"
        return "未配置自定义中继"

    @classmethod
    def disabled_error_code(cls, service: str) -> str:
        svc = cls.normalize_service(service)
        return _DISABLED_CODES[svc]

    @classmethod
    def describe_state(
        cls,
        service: str,
        mode: str | None,
        *,
        custom_target: str = "",
        configured: bool | None = None,
    ) -> dict[str, Any]:
        svc = cls.normalize_service(service)
        target = str(custom_target or "").strip()
        norm_mode = cls.normalize_mode(mode, has_custom_target=bool(target))
        blocked = cls.is_network_blocked(norm_mode)
        eff_configured = (
            bool(configured)
            if configured is not None
            else (norm_mode in ("offline", "builtin_cn") or (norm_mode == "custom" and bool(target)))
        )
        return {
            "service": svc,
            "mode": norm_mode,
            "networkBlocked": blocked,
            "configured": eff_configured,
            "statusText": cls.status_label(norm_mode, target, configured=eff_configured),
            "disabledCode": _DISABLED_CODES[svc],
        }
