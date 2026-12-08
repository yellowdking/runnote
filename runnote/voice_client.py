"""Pure on-device local Voice ASR/Translation client & voice-note helpers (`runnote/voice_client.py`).

Routes 100% of speech recognition and 4-language (`zh`, `en`, `ja`, `ko`) translation
directly to `runnote.domains.offline_ai` with zero remote network calls.
"""

from __future__ import annotations

import contextlib
import re
from typing import Any

DEFAULT_VOICE_PORT = 0
MAX_VOICE_SEGMENT_BYTES = 32 * 1024 * 1024
SUPPORTED_TRANSLATE_LANGS = ("zh", "en", "ja", "ko")


class VoiceClientError(RuntimeError):
    def __init__(self, message: str, *, code: str = "VOICE_ERROR", status_code: int = 0) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


def clear_voice_session_cache() -> None:
    """Compatibility no-op (no remote VHP session tickets exist in v4.4+)."""


def redact_builtin_voice(text: str) -> str:
    """Compatibility pass-through (no built-in remote voice endpoint exists in v4.4+)."""
    return str(text or "")


def voice_ping(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
    """Probe the built-in local offline ASR & translation models."""
    from .domains.offline_ai import offline_voice_ping

    return offline_voice_ping()


def voice_transcribe_bytes(
    audio_bytes: bytes,
    *,
    lang: str = "zh",
    diarize: bool = True,
    **_kwargs: Any,
) -> dict[str, Any]:
    """Transcribe audio bytes locally via `offline_transcribe_bytes`."""
    if not audio_bytes:
        return {"ok": False, "code": "BAD_REQUEST", "error": "音频内容为空"}
    if len(audio_bytes) > MAX_VOICE_SEGMENT_BYTES:
        return {"ok": False, "code": "PAYLOAD_TOO_LARGE", "error": "音频单段体积过大"}
    from .domains.offline_ai import offline_transcribe_bytes

    eff_lang = (lang or "zh").strip() or "zh"
    return offline_transcribe_bytes(bytes(audio_bytes), lang=eff_lang, diarize=diarize)


def voice_translate_text(
    text: str,
    *,
    target_lang: str,
    source_lang: str = "auto",
    **_kwargs: Any,
) -> dict[str, Any]:
    """Translate text across `zh`, `en`, `ja`, `ko` locally via `offline_translate_text`."""
    clean_text = (text or "").strip()
    if not clean_text:
        return {"ok": False, "code": "BAD_REQUEST", "error": "待翻译内容为空"}
    tgt = (target_lang or "").strip().lower()
    if tgt not in SUPPORTED_TRANSLATE_LANGS:
        return {"ok": False, "code": "BAD_REQUEST", "error": "不支持的目标语言"}
    if len(clean_text) > 24000:
        clean_text = clean_text[:24000]
    from .domains.offline_ai import offline_translate_text

    return offline_translate_text(clean_text, target_lang=tgt, source_lang=(source_lang or "auto").strip().lower())


class VoiceClient:
    """Pure-local on-device Voice & Translation client delegating directly to `offline_ai`."""

    def __init__(self, *_args: Any, **_kwargs: Any) -> None:
        pass

    def ping(self, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return voice_ping()

    def transcribe_bytes(
        self,
        audio_bytes: bytes,
        *,
        lang: str = "zh",
        diarize: bool = True,
        **_kwargs: Any,
    ) -> dict[str, Any]:
        return voice_transcribe_bytes(audio_bytes, lang=lang, diarize=diarize)

    def translate_text(
        self,
        text: str,
        *,
        target_lang: str = "en",
        source_lang: str = "auto",
        **_kwargs: Any,
    ) -> dict[str, Any]:
        return voice_translate_text(text, target_lang=target_lang, source_lang=source_lang)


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


def migrate_voice_config_dict(loaded_voice: Any) -> tuple[dict[str, Any], bool]:
    """Normalize any legacy `voice` config dict to `{'mode': 'offline'}`."""
    normalized = {"mode": "offline"}
    return normalized, (loaded_voice != normalized)


def get_voice_public_config(_raw_voice: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return minimalist public Voice config (always pure local `offline` & `configured=True`)."""
    return {
        "mode": "offline",
        "configured": True,
        "statusText": "已就绪",
    }


def normalize_voice_config_for_save(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
    """Persist pure-local Voice config (`{'mode': 'offline'}`)."""
    return {"mode": "offline"}


def enable_windows_webview2_microphone(window: Any) -> None:
    """Auto-grant Microphone `getUserMedia` permission for local RunNote WebView2 on Windows (STA-safe)."""
    if window is None:
        return

    def _hook_on_sta() -> None:
        with contextlib.suppress(Exception):
            native = getattr(window, "native", None)
            wv_ctrl = getattr(native, "webview", None) if native is not None else None
            core = getattr(wv_ctrl, "CoreWebView2", None) if wv_ctrl is not None else None
            if core is None or getattr(core, "_runnote_mic_hooked", False):
                return

            def _on_perm(_sender: Any, args: Any) -> None:
                with contextlib.suppress(Exception):
                    kind_val = int(getattr(args, "PermissionKind", 0))
                    if kind_val == 1:
                        args.State = 1

            core.PermissionRequested += _on_perm
            setattr(core, "_runnote_mic_hooked", True)
            setattr(core, "_runnote_mic_handler", _on_perm)

    from .win_dwm import call_on_winforms_ui

    call_on_winforms_ui(window, _hook_on_sta)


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
