"""Global quick-capture floating popup controller, OS clipboard reader, and capture persistence (`runnote/domains/quick_capture.py`)."""

from __future__ import annotations

import base64
import contextlib
import ctypes
import html as html_lib
import json
import re
import subprocess
import sys
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from ..mac_window import apply_macos_window_theme, call_on_main_thread, enable_macos_wkwebview_microphone
from ..vault import VaultLockedError
from ..vault_codec import html_to_markdown, utc_now_iso
from ..voice_client import default_voice_content, enable_windows_webview2_microphone
from ..win_dwm import apply_webview_window_theme, apply_window_theme, call_on_winforms_ui, get_webview_hwnd
from .diag import _err, diag_logger
from .relay_gate import RelayGate

QC_WINDOW_WIDTH, QC_WINDOW_HEIGHT, QC_MIN_SIZE = 520, 300, (420, 240)
_FENCED_CODE_RE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_URL_RE = re.compile(r"(?:[a-zA-Z][a-zA-Z0-9+.-]*://|www\.)\S+")
_ATX_HEADING_RE = re.compile(r"^\s*#{1,6}(?:\s+|$)")
_INLINE_TAG_RE = re.compile(
    r"(?<![A-Za-z0-9_:/?&=.\-#])#([A-Za-z0-9_\u4e00-\u9fff\u3400-\u4dbf\u3040-\u30ff\uac00-\ud7af]"
    r"[A-Za-z0-9_\-\u4e00-\u9fff\u3400-\u4dbf\u3040-\u30ff\uac00-\ud7af]{0,31})(?!#)"
)
_WIN_CLIPBOARD_PS_SCRIPT = (
    "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8;"
    "Add-Type -AssemblyName System.Windows.Forms;Add-Type -AssemblyName System.Drawing;"
    "if([System.Windows.Forms.Clipboard]::ContainsImage()){$img=[System.Windows.Forms.Clipboard]::GetImage();"
    "if($null -ne $img){$ms=New-Object System.IO.MemoryStream;$img.Save($ms,[System.Drawing.Imaging.ImageFormat]::Png);"
    "$b64=[Convert]::ToBase64String($ms.ToArray());$ms.Dispose();$img.Dispose();Write-Output ('IMAGE:'+$b64);exit 0}}"
    "if([System.Windows.Forms.Clipboard]::ContainsText()){"
    "$txt=[System.Windows.Forms.Clipboard]::GetText([System.Windows.Forms.TextDataFormat]::UnicodeText);"
    "if($txt.Length -gt 0){$tb64=[Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($txt));"
    "Write-Output ('TEXT:'+$tb64);exit 0}}Write-Output 'EMPTY'"
)


def extract_inline_tags(text: str) -> list[str]:
    """Extract `#标签` tokens (CJK & ASCII) while ignoring Markdown headings, code spans, and URL `#anchor`s."""
    if not text:
        return []
    cleaned = _URL_RE.sub(" ", _INLINE_CODE_RE.sub(" ", _FENCED_CODE_RE.sub(" ", str(text).replace("\r\n", "\n"))))
    found: list[str] = []
    for raw_line in cleaned.split("\n"):
        for m in _INLINE_TAG_RE.finditer(_ATX_HEADING_RE.sub("", raw_line)):
            tok = m.group(1).strip()
            if tok and tok not in found:
                found.append(tok)
    return found


def _strip_inline_tags_for_title(line: str) -> str:
    return re.sub(r"\s+", " ", _INLINE_TAG_RE.sub("", line or "")).strip()


def _normalize_clipboard_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        if raw.get("ok") is False:
            return dict(raw)
        kind = str(raw.get("kind") or "empty").strip().lower()
        txt, durl = str(raw.get("text") or ""), str(raw.get("dataUrl") or "").strip()
        if kind == "image" and durl:
            return {"ok": True, "kind": "image", "text": "", "dataUrl": durl}
        if kind == "text" and txt:
            return {"ok": True, "kind": "text", "text": txt, "dataUrl": ""}
    return {"ok": True, "kind": "empty", "text": "", "dataUrl": ""}


def read_system_clipboard() -> dict[str, Any]:
    """Read current OS clipboard image (`data:image/png;base64,...`) or Unicode text."""
    if sys.platform == "win32":
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        with contextlib.suppress(Exception):
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Sta", "-ExecutionPolicy", "Bypass", "-Command", _WIN_CLIPBOARD_PS_SCRIPT],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5, creationflags=flags,
            )
            out = (proc.stdout or "").strip()
            if out.startswith("IMAGE:") and out[6:].strip():
                return {"ok": True, "kind": "image", "text": "", "dataUrl": f"data:image/png;base64,{out[6:].strip()}"}
            if out.startswith("TEXT:") and out[5:].strip():
                decoded = base64.b64decode(out[5:].strip()).decode("utf-8", errors="replace").replace("\r\n", "\n")
                if decoded:
                    return {"ok": True, "kind": "text", "text": decoded, "dataUrl": ""}
        return {"ok": True, "kind": "empty", "text": "", "dataUrl": ""}

    if sys.platform == "darwin":
        with contextlib.suppress(Exception):
            import AppKit  # type: ignore[import-not-found]

            pb = AppKit.NSPasteboard.generalPasteboard()
            if pb is not None:
                png_data = pb.dataForType_("public.png")
                if png_data is None and (tiff_data := pb.dataForType_("public.tiff")) is not None:
                    rep = AppKit.NSBitmapImageRep.imageRepWithData_(tiff_data)
                    png_data = rep.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, {}) if rep is not None else None
                if png_data is not None and len(png_data) > 0:
                    return {"ok": True, "kind": "image", "text": "", "dataUrl": f"data:image/png;base64,{base64.b64encode(bytes(png_data)).decode('ascii')}"}
                if str_val := pb.stringForType_("public.utf8-plain-text"):
                    return {"ok": True, "kind": "text", "text": str(str_val).replace("\r\n", "\n"), "dataUrl": ""}
        with contextlib.suppress(Exception):
            proc = subprocess.run(["pbpaste"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3)
            if proc.returncode == 0 and proc.stdout:
                return {"ok": True, "kind": "text", "text": proc.stdout.replace("\r\n", "\n"), "dataUrl": ""}
    return {"ok": True, "kind": "empty", "text": "", "dataUrl": ""}


def _ui_dispatch(fn: Callable[[], None], win: Any = None) -> None:
    if sys.platform == "darwin":
        call_on_main_thread(fn)
    elif sys.platform == "win32" and win is not None:
        call_on_winforms_ui(win, fn)
    else:
        with contextlib.suppress(Exception):
            fn()


class QuickCaptureWindowController:
    """Lifecycle controller for the compact topmost `520 x 300` quick-capture floating window."""

    def __init__(self, api_ref: Any, *, window_factory: Callable[..., Any] | None = None, web_dir_resolver: Callable[[], Path] | None = None) -> None:
        self._api, self._window_factory, self._web_dir_resolver = api_ref, window_factory, web_dir_resolver
        self._lock, self._window, self._visible, self._destroying = threading.RLock(), None, False, False

    @property
    def is_visible(self) -> bool:
        return self._visible and self._window is not None and not self._destroying

    def _resolve_qc_html(self) -> Path:
        if self._web_dir_resolver is not None:
            return self._web_dir_resolver() / "quick_capture.html"
        from ..app import resolve_web_dir
        return resolve_web_dir() / "quick_capture.html"

    def _apply_native_chrome(self, win: Any, theme: str) -> None:
        if sys.platform == "win32":
            apply_webview_window_theme(win, theme)
            enable_windows_webview2_microphone(win)
        elif sys.platform == "darwin":
            apply_macos_window_theme(win, theme)
            enable_macos_wkwebview_microphone(win)

    def _focus_floating_only(self, win: Any) -> None:
        if sys.platform == "darwin":
            def _mac_front() -> None:
                with contextlib.suppress(Exception):
                    win.show()
                if (ns_win := getattr(win, "native", None)) is not None:
                    for op in (lambda: ns_win.setLevel_(3), ns_win.orderFrontRegardless, ns_win.makeKeyWindow):
                        with contextlib.suppress(Exception):
                            op()
            call_on_main_thread(_mac_front)
            return
        for act in (win.restore, win.show):
            with contextlib.suppress(Exception):
                act()
        if sys.platform == "win32" and (hwnd := get_webview_hwnd(win)):
            with contextlib.suppress(Exception):
                user32 = ctypes.windll.user32
                user32.ShowWindow(ctypes.c_void_p(hwnd), 9)
                user32.SetWindowPos(ctypes.c_void_p(hwnd), ctypes.c_void_p(-1), 0, 0, 0, 0, 0x0043)
                user32.SetForegroundWindow(ctypes.c_void_p(hwnd))

    def _create_window(self, theme: str) -> Any:
        factory = self._window_factory
        if factory is None:
            import webview
            factory = webview.create_window
        win = factory(
            title="速记", url=str(self._resolve_qc_html()), js_api=self._api,
            width=QC_WINDOW_WIDTH, height=QC_WINDOW_HEIGHT, min_size=QC_MIN_SIZE,
            on_top=True, background_color="#161B19" if theme == "dark" else "#F4F2EC", text_select=True,
        )

        def _on_closing():
            with self._lock:
                if self._destroying:
                    return True
                self._visible = False
            _ui_dispatch(win.hide, win)
            return False

        def _on_ready():
            cur_theme = getattr(self._api, "_current_theme", "light")
            self._apply_native_chrome(win, cur_theme)
            with contextlib.suppress(Exception):
                win.evaluate_js(f"window.__qcOnShow && window.__qcOnShow({json.dumps(cur_theme)})")

        if (events := getattr(win, "events", None)) is not None:
            for evt_name, handler in (("closing", _on_closing), ("shown", _on_ready), ("loaded", _on_ready)):
                with contextlib.suppress(Exception):
                    evt = getattr(events, evt_name)
                    evt += handler
        return win

    def show(self, theme: str = "light") -> dict[str, Any]:
        eff_theme = "dark" if theme == "dark" else "light"
        with self._lock:
            if self._destroying:
                return _err("正在退出", code="SHUTTING_DOWN")
            if created_now := (self._window is None):
                self._window = self._create_window(eff_theme)
            win, self._visible = self._window, True
        if not created_now:
            self._apply_native_chrome(win, eff_theme)
        self._focus_floating_only(win)
        with contextlib.suppress(Exception):
            win.evaluate_js(f"window.__qcOnShow && window.__qcOnShow({json.dumps(eff_theme)})")
        return {"ok": True, "visible": True, "action": "shown"}

    def hide(self, *, reset: bool = False) -> dict[str, Any]:
        with self._lock:
            win, self._visible = self._window, False
        if win is not None:
            if reset:
                with contextlib.suppress(Exception):
                    win.evaluate_js("window.__qcReset && window.__qcReset()")
            _ui_dispatch(win.hide, win)
        return {"ok": True, "visible": False, "action": "hidden"}

    def toggle(self, theme: str = "light") -> dict[str, Any]:
        with self._lock:
            vis = self.is_visible
        return self.hide(reset=False) if vis else self.show(theme=theme)

    def sync_theme(self, theme: str = "light") -> None:
        with self._lock:
            win = self._window
        if win is not None:
            eff = "dark" if theme == "dark" else "light"
            self._apply_native_chrome(win, eff)
            with contextlib.suppress(Exception):
                win.evaluate_js(f"window.__qcSetTheme && window.__qcSetTheme({json.dumps(eff)})")

    def destroy(self) -> None:
        with self._lock:
            self._destroying, self._visible = True, False
            win, self._window = self._window, None
        if win is not None:
            _ui_dispatch(win.destroy, win)


class QuickCaptureApiMixin:
    """Floating quick-capture popup controls, OS clipboard capture, and daily/standalone note creation."""

    _vault: Any
    _lock: threading.RLock
    _window: Any
    _current_theme: str
    _qc_controller: QuickCaptureWindowController | None
    _clipboard_provider_override: Callable[[], dict[str, Any]] | None

    def _ensure_qc_controller(self) -> QuickCaptureWindowController:
        with self._lock:
            if getattr(self, "_qc_controller", None) is None:
                self._qc_controller = QuickCaptureWindowController(self)
            return self._qc_controller  # type: ignore[return-value]

    def trigger_global_quick_capture(self, bring_main_front_fn: Callable[[], None] | None = None) -> dict[str, Any]:
        with self._lock:
            unlocked, theme = bool(self._vault.is_unlocked), getattr(self, "_current_theme", "light")
        if not unlocked:
            self.quick_capture_hide(reset=True)
            if bring_main_front_fn is not None:
                with contextlib.suppress(Exception):
                    bring_main_front_fn()
            if self._window is not None:
                with contextlib.suppress(Exception):
                    self._window.evaluate_js("window.__runnoteOpenQuickCapture && window.__runnoteOpenQuickCapture()")
            return {"ok": True, "visible": False, "action": "unlock_required"}
        return self._ensure_qc_controller().toggle(theme=theme)

    def quick_capture_toggle(self) -> dict[str, Any]:
        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")
            theme = getattr(self, "_current_theme", "light")
        return self._ensure_qc_controller().toggle(theme=theme)

    def quick_capture_hide(self, reset: bool = False) -> dict[str, Any]:
        ctrl = getattr(self, "_qc_controller", None)
        return ctrl.hide(reset=bool(reset)) if ctrl is not None else {"ok": True, "visible": False, "action": "hidden"}

    def quick_capture_destroy(self) -> None:
        if (ctrl := getattr(self, "_qc_controller", None)) is not None:
            ctrl.destroy()

    def quick_capture_read_clipboard(self) -> dict[str, Any]:
        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")
            override = getattr(self, "_clipboard_provider_override", None)
        if callable(override):
            try:
                return _normalize_clipboard_dict(override())
            except Exception as exc:
                return _err(f"读取剪贴板失败：{exc}", code="CLIPBOARD_ERROR")
        return _normalize_clipboard_dict(read_system_clipboard())

    def _notify_main_window_vault_changed(self, note_id: str = "") -> None:
        if (win := self._window) is None:
            return

        def _eval() -> None:
            with contextlib.suppress(Exception):
                win.evaluate_js(f"window.__runnoteOnExternalVaultChange && window.__runnoteOnExternalVaultChange({json.dumps(str(note_id or ''))})")

        threading.Thread(target=_eval, daemon=True).start()

    def quick_capture_submit(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        p = payload if isinstance(payload, dict) else {}
        raw_text = str(p.get("text") or "").replace("\r\n", "\n").strip()
        raw_images = [str(u).strip() for u in (p.get("images") or []) if isinstance(u, str) and str(u).strip().startswith("data:image/")]
        audio_data_url = str(p.get("audioDataUrl") or p.get("audio_data_url") or "").strip()
        has_audio = audio_data_url.startswith("data:")
        audio_mime = str(p.get("audioMime") or p.get("audio_mime") or "audio/webm").strip() or "audio/webm"
        audio_dur_ms = 0
        with contextlib.suppress(TypeError, ValueError):
            audio_dur_ms = max(0, int(round(float(p.get("audioDurationMs") or p.get("audio_duration_ms") or 0))))
        append_daily = bool(p.get("appendToDaily") or p.get("append_to_daily"))
        if not raw_text and not raw_images and not has_audio:
            return _err("请输入内容", code="INVALID_ARGUMENT")

        explicit_tags = [str(t).lstrip("#").strip() for t in (p.get("tags") or []) if str(t).lstrip("#").strip()]
        clean_tags = list(dict.fromkeys([*explicit_tags, *extract_inline_tags(raw_text), "速记"]))
        saved_img_ids: list[str] = []
        should_auto_ocr = False

        def _run() -> dict[str, Any]:
            nonlocal should_auto_ocr
            if not self._vault.is_unlocked:
                raise VaultLockedError("尚未解锁")
            saved_img_ids.extend(self._vault.save_asset(u, mime="image/png")[0] for u in raw_images)
            eff_dur_ms = audio_dur_ms if audio_dur_ms > 0 else 1000
            audio_aid, saved_audio_mime = self._vault.save_asset(audio_data_url, mime=audio_mime) if has_audio else ("", audio_mime)
            nbs = self._vault.get_config().get("notebooks") or []
            default_nb = nbs[0]["id"] if nbs else None
            now_dt = datetime.now()
            hh_mm = now_dt.strftime("%H:%M")
            if saved_img_ids:
                ocr_pub = self._vault.get_ocr_public_config()
                ocr_mode = str(ocr_pub.get("mode") or "")
                should_auto_ocr = bool(ocr_pub.get("autoIndex") and ocr_pub.get("configured") and (ocr_mode == "offline" or not RelayGate.is_network_blocked(ocr_mode)))

            clip_obj: dict[str, Any] | None = None
            voice_block_html = ""
            if has_audio and (append_daily or raw_text or saved_img_ids):
                clip_id = f"vc-{uuid.uuid4().hex[:10]}"
                clip_obj = {
                    "id": clip_id, "durationMs": eff_dur_ms, "annotations": [], "transcript": "", "transcriptSegments": [], "translation": None,
                    "segments": [{"assetId": audio_aid, "mime": saved_audio_mime, "durationMs": eff_dur_ms, "createdAt": utc_now_iso()}],
                }
                voice_block_html = f'<div class="rn-voice-block" contenteditable="false" data-voice-id="{clip_id}"></div>'
            imgs_html = "".join(
                f'<figure class="text-image-wrap rn-image-block" contenteditable="false" data-asset-id="{aid}" data-width="100"><img data-asset-id="{aid}" alt="图片" /></figure>'
                for aid in saved_img_ids
            )
            lines = [ln.strip() for ln in raw_text.split("\n") if ln.strip()]
            appended = False
            if append_daily:
                daily_title = f"速记 · {now_dt.strftime('%Y-%m-%d')}"
                text_part = f"<p><strong>{hh_mm}</strong> {html_lib.escape(lines[0])}</p>" + "".join(f"<p>{html_lib.escape(ln)}</p>" for ln in lines[1:]) if lines else f"<p><strong>{hh_mm}</strong></p>"
                entry_html = text_part + imgs_html + voice_block_html
                existing_sum = next((n for n in self._vault.list_notes({"trashed": False, "type": "text"}) if (n.get("title") or "").strip() == daily_title), None)
                if existing_sum is not None:
                    appended = True
                    existing = self._vault.get_note(existing_sum["id"])
                    existing["tags"] = list(dict.fromkeys([*(existing.get("tags") or []), *clean_tags]))
                    cur_c = dict(existing.get("content") or {})
                    prev_html = str(cur_c.get("html") or "").strip()
                    next_html = entry_html if prev_html in ("", "<p></p>", "<p><br></p>") else (prev_html + entry_html)
                    cur_c.update({"html": next_html, "markdown": html_to_markdown(next_html)})
                    cur_c.setdefault("embeds", [])
                    if clip_obj is not None:
                        cur_c["voiceClips"] = [*(cur_c.get("voiceClips") or []), clip_obj]
                    existing["content"] = cur_c
                    _, summary, _ = self._vault.save_note_full(existing)
                    saved_note = self._vault.get_note(existing["id"])
                    self._schedule_autopush_if_needed(saved_note["id"], summary)
                else:
                    c_dict: dict[str, Any] = {"html": entry_html, "markdown": html_to_markdown(entry_html), "embeds": [], **({"voiceClips": [clip_obj]} if clip_obj else {})}
                    saved_note, summary = self._vault.create_note({"type": "text", "title": daily_title, "notebookId": default_nb, "tags": clean_tags, "content": c_dict})
            elif has_audio and not raw_text and not saved_img_ids:
                v_content = {**default_voice_content(), "durationMs": eff_dur_ms, "segments": [{"assetId": audio_aid, "mime": saved_audio_mime, "durationMs": eff_dur_ms, "createdAt": utc_now_iso()}]}
                saved_note, summary = self._vault.create_note({"type": "voice", "title": f"速记 {hh_mm}", "notebookId": default_nb, "tags": clean_tags, "content": v_content})
            else:
                title = ((_strip_inline_tags_for_title(lines[0]) or lines[0])[:36] or "速记") if lines else f"速记 {hh_mm}"
                full_html = ("".join(f"<p>{html_lib.escape(ln)}</p>" for ln in lines) + imgs_html + voice_block_html) or "<p></p>"
                c_dict = {"html": full_html, "markdown": html_to_markdown(full_html), "embeds": [], **({"voiceClips": [clip_obj]} if clip_obj else {})}
                saved_note, summary = self._vault.create_note({"type": "text", "title": title, "notebookId": default_nb, "tags": clean_tags, "content": c_dict})

            diag_logger.record("NOTE", "NOTE-QUICK_CAPTURE", "quick_capture_submit", ok=True, detail=f"type={summary.get('type')},daily={append_daily}")
            return {"ok": True, "note": saved_note, "summary": summary, "appended": appended}

        res = self._safe_call(_run)
        if res.get("ok"):
            note_id = str((res.get("note") or {}).get("id") or "")
            if should_auto_ocr and note_id:
                for aid in saved_img_ids:
                    self.ocr_enqueue_auto_index(aid, note_id)
            self._notify_main_window_vault_changed(note_id)
            self.quick_capture_hide(reset=True)
        return res
