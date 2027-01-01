"""Vault authentication, notes CRUD, history, export, and tray/window mixin (`runnote/domains/notes_api.py`)."""

from __future__ import annotations

import base64
import contextlib
import html as html_lib
import re
import sys
import threading
from pathlib import Path
from typing import Any

from ..crypto import atomic_write_bytes
from ..mac_window import call_on_main_thread, clamp_macos_window_size
from ..templates import get_template_list
from ..vault import VaultLockedError
from ..vault_codec import extract_search_and_excerpt, html_to_markdown
from .diag import _err, diag_logger
from .note_lock_api import build_locked_note_payload


class NotesApiMixin:
    """Vault lifecycle, note/notebook/tag CRUD, version snapshots, file export, and window/tray controls."""

    _vault: Any
    _lock: threading.RLock
    _window: Any
    _on_tray_settings: Any
    _on_hide_to_tray: Any
    _window_size_restored: bool
    _sync_engine: Any
    _pdf_sessions: Any

    def _apply_tray_from_config(self, cfg: dict[str, Any]) -> None:
        if self._on_tray_settings and isinstance(cfg, dict):
            try:
                self._on_tray_settings(
                    bool(cfg.get("minimizeToTray", True)),
                    str(cfg.get("quickCaptureHotkey") or "Ctrl+Alt+N"),
                )
            except Exception:
                pass

    def persist_window_size(self, width: int, height: int) -> None:
        try:
            w = max(960, min(2560, int(width)))
            h = max(640, min(1600, int(height)))
        except (TypeError, ValueError):
            return
        with self._lock:
            if not self._vault.is_unlocked:
                return
            try:
                cur = self._vault.get_config()
                if cur.get("windowWidth") == w and cur.get("windowHeight") == h:
                    return
                self._vault.save_config({"windowWidth": w, "windowHeight": h})
            except Exception:
                pass

    # ---- Vault & Auth ----

    def get_vault_status(self) -> dict[str, Any]:
        return self._safe_call(lambda: {"ok": True, "platform": sys.platform, **self._vault.status()})

    def init_vault(self, mode: str = "local", password: str = "") -> dict[str, Any]:
        def _run():
            data = self._vault.init_vault(mode=mode or "local", password=password or "")
            self._apply_tray_from_config(data.get("config", {}))
            self.mark_user_activity()
            diag_logger.record("VAULT", "VAULT-INIT", "init_vault", ok=True, detail=f"mode={mode or 'local'}")
            return {"ok": True, **data}

        return self._safe_call(_run)

    def _restore_window_size_once(self, cfg: dict[str, Any] | None) -> None:
        with self._lock:
            if self._window_size_restored or self._window is None or not isinstance(cfg, dict):
                return
            self._window_size_restored = True
            win = self._window
        try:
            sw = int(cfg.get("windowWidth") or 1280)
            sh = int(cfg.get("windowHeight") or 820)
            if 960 <= sw <= 2560 and 640 <= sh <= 1600:
                cw, ch = clamp_macos_window_size(sw, sh) if getattr(win, "native", None) is not None else (sw, sh)
                if cw != 1280 or ch != 820:
                    if sys.platform == "darwin":
                        call_on_main_thread(lambda: win.resize(cw, ch))
                    else:
                        win.resize(cw, ch)
        except Exception:
            pass

    def unlock_vault(self, password: str = "") -> dict[str, Any]:
        def _run():
            data = self._vault.unlock(password=password or "")
            cfg = data.get("config", {})
            self._apply_tray_from_config(cfg)
            return {"ok": True, **data}

        res = self._safe_call(_run)
        diag_logger.record(
            "VAULT",
            "VAULT-UNLOCK",
            "unlock_vault",
            ok=bool(res.get("ok")),
            detail="" if res.get("ok") else str(res.get("code") or "ERR"),
        )
        if res.get("ok"):
            self.mark_user_activity()
            self._restore_window_size_once(res.get("config"))
            if self._vault.sync_state_path.is_file():
                threading.Thread(target=self._prune_sync_devices_bg, daemon=True).start()
                threading.Thread(target=self._start_sync_bg_watcher, daemon=True).start()
        return res

    def lock_vault(self) -> dict[str, Any]:
        def _run():
            self.quick_capture_hide(reset=True)
            self._cancel_all_autopush_timers()
            self._clear_auto_ocr_queue()
            self._pdf_sessions.close_all()
            self._cleanup_staged_doc_dirs()
            keep_bg_sync = False
            if self._sync_engine is not None:
                with contextlib.suppress(Exception):
                    keep_bg_sync = bool(self._sync_engine.has_bg_sync_targets())
            elif self._vault.sync_state_path.is_file():
                with contextlib.suppress(Exception):
                    keep_bg_sync = bool(self._get_sync_engine().has_bg_sync_targets())
            if self._sync_engine is not None:
                try:
                    self._sync_engine.lock(keep_bg_watch=keep_bg_sync)
                except Exception:
                    keep_bg_sync = False
            st = self._vault.lock(preserve_bg_sync=keep_bg_sync)
            diag_logger.record("VAULT", "VAULT-LOCK", "lock_vault", ok=True)
            return {"ok": True, "status": st}

        return self._safe_call(_run)

    def set_or_change_password(self, current_password: str = "", new_password: str = "") -> dict[str, Any]:
        def _run():
            st = self._vault.set_or_change_password(current_password or "", new_password or "")
            self.mark_user_activity()
            return {"ok": True, "status": st}

        return self._safe_call(_run)

    def remove_password(self, current_password: str = "") -> dict[str, Any]:
        return self._safe_call(lambda: {"ok": True, **self._vault.remove_password(current_password or "")})

    def get_config(self) -> dict[str, Any]:
        return self._safe_call(lambda: {"ok": True, "config": self._vault.get_public_config()})

    def save_config(self, cfg: dict[str, Any]) -> dict[str, Any]:
        def _run():
            saved = self._vault.save_config(cfg)
            if isinstance(cfg, dict):
                if "minimizeToTray" in cfg or "quickCaptureHotkey" in cfg:
                    self._apply_tray_from_config(saved)
                if "idleLockMin" in cfg or "lockOnMinimize" in cfg:
                    self.mark_user_activity()
            return {"ok": True, "config": saved}

        return self._safe_call(_run)

    def touch_activity(self) -> dict[str, Any]:
        self.mark_user_activity()
        return {"ok": True}

    # ---- Notes, Reordering, Markdown Import & Search ----

    def _resolve_local_device_id(self) -> str:
        if self._sync_engine is None:
            return ""
        with contextlib.suppress(Exception):
            from .sync_devices import get_local_device_id_on_engine
            return get_local_device_id_on_engine(self._sync_engine)
        return ""

    def list_notes(self, filters: dict[str, Any] | None = None) -> dict[str, Any]:
        from .space_notes import attach_shared_spaces
        return self._safe_call(lambda: {"ok": True, "notes": attach_shared_spaces(self._vault, self._vault.list_notes(filters), self._resolve_local_device_id())})

    def get_note(self, note_id: str) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            nid = str(note_id or "").strip()
            if self._vault.is_note_locked_effective(nid):
                summary = self._vault.get_note_summary(nid)
                return {"ok": True, "locked": True, "note": build_locked_note_payload(nid, summary), "summary": summary}
            from .space_notes import attach_shared_spaces
            note = self._vault.get_note(nid)
            attach_shared_spaces(self._vault, [note], self._resolve_local_device_id())
            return {"ok": True, "locked": False, "note": note}
        return self._safe_call(_run)

    def create_note(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        def _run():
            pl = dict(payload or {})
            if str(pl.get("notebookId") or "").strip().lower().startswith("space_") and not pl.get("spaceOwnerId"):
                with contextlib.suppress(Exception):
                    from .sync_devices import get_local_device_id_on_engine

                    local_id = get_local_device_id_on_engine(self._get_sync_engine())
                    if local_id:
                        pl["spaceOwnerId"] = local_id
            note, summary = self._vault.create_note(pl)
            self._schedule_autopush_if_needed(summary["id"], summary)
            diag_logger.record("NOTE", "NOTE-CREATE", "create_note", ok=True, detail=f"type={summary.get('type')}")
            return {"ok": True, "note": note, "summary": summary}

        return self._safe_call(_run)

    def import_markdown_note(
        self,
        title: str = "",
        markdown_text: str = "",
        notebook_id: str | None = None,
    ) -> dict[str, Any]:
        def _run():
            note, summary = self._vault.import_markdown_note(
                title=title or "",
                markdown_text=markdown_text or "",
                notebook_id=notebook_id,
            )
            return {"ok": True, "note": note, "summary": summary}

        return self._safe_call(_run)

    def reorder_note(
        self,
        note_id: str,
        before_id: str | None = None,
        after_id: str | None = None,
    ) -> dict[str, Any]:
        def _run():
            new_order, notes = self._vault.reorder_note(
                note_id,
                before_id=before_id or None,
                after_id=after_id or None,
            )
            return {"ok": True, "noteId": note_id, "sortOrder": new_order, "notes": notes}

        return self._safe_call(_run)

    def save_note(self, note: dict[str, Any]) -> dict[str, Any]:
        def _run():
            nid = str((note or {}).get("id") or "").strip() if isinstance(note, dict) else ""
            if nid and self._vault.is_note_locked_effective(nid):
                return _err("请先解锁该笔记", code="NOTE_LOCKED")
            if nid:
                existing = (getattr(self._vault, "_index", None) or {}).get(nid)
                if isinstance(existing, dict) and str(existing.get("notebookId") or "").strip().lower().startswith("space_"):
                    owner = str(existing.get("spaceOwnerId") or "").strip().lower()
                    if owner:
                        with contextlib.suppress(Exception):
                            from .sync_devices import get_local_device_id_on_engine

                            local_id = get_local_device_id_on_engine(self._get_sync_engine())
                            if local_id and owner != local_id:
                                return _err("只读共享笔记不可直接编辑，请复制到笔记本", code="READ_ONLY")
            updated_at, summary, sync_meta = self._vault.save_note_full(note)
            self._schedule_autopush_if_needed(summary["id"], summary)
            from .space_notes import attach_shared_spaces, sync_linked_space_copies_on_vault
            lid = self._resolve_local_device_id()
            for copy_sum in sync_linked_space_copies_on_vault(self._vault, summary["id"], local_device_id=lid):
                self._schedule_autopush_if_needed(copy_sum["id"], copy_sum)
            attach_shared_spaces(self._vault, [summary], lid)
            return {"ok": True, "updatedAt": updated_at, "summary": summary, "syncMeta": sync_meta}

        return self._safe_call(_run)

    def set_note_flags(self, note_id: str, pinned: bool | None = None, favorite: bool | None = None) -> dict[str, Any]:
        def _run():
            note = self._vault.get_note(str(note_id or "").strip())
            if pinned is not None:
                note["pinned"] = bool(pinned)
            if favorite is not None:
                note["favorite"] = bool(favorite)
            updated_at, summary, sync_meta = self._vault.save_note_full(note, skip_auto_history=True)
            self._schedule_autopush_if_needed(summary["id"], summary)
            return {"ok": True, "updatedAt": updated_at, "summary": summary, "syncMeta": sync_meta}

        return self._safe_call(_run)

    def delete_note(self, note_id: str, permanent: bool = False) -> dict[str, Any]:
        def _run():
            self._cancel_autopush_timer(note_id)
            self._vault.delete_note(note_id, permanent=bool(permanent))
            if not permanent:
                with contextlib.suppress(Exception):
                    self._schedule_autopush_if_needed(note_id, self._vault.get_note_summary(note_id))
            diag_logger.record("NOTE", "NOTE-DELETE", "delete_note", ok=True, detail=f"perm={bool(permanent)}")
            return {"ok": True}

        return self._safe_call(_run)

    def empty_trash(self) -> dict[str, Any]:
        def _run():
            for nid in self._vault.list_trashed_note_ids():
                self._cancel_autopush_timer(nid)
            removed = self._vault.empty_trash()
            return {"ok": True, "removedCount": removed}

        return self._safe_call(_run)

    def restore_note(self, note_id: str) -> dict[str, Any]:
        def _run():
            summary = self._vault.restore_note(note_id)
            self._schedule_autopush_if_needed(note_id, summary)
            return {"ok": True, "summary": summary}

        return self._safe_call(_run)

    def duplicate_note(self, note_id: str) -> dict[str, Any]:
        def _run():
            if self._vault.is_note_locked_effective(str(note_id or "").strip()):
                return _err("请先解锁该笔记", code="NOTE_LOCKED")
            note, summary = self._vault.duplicate_note(note_id)
            return {"ok": True, "note": note, "summary": summary}

        return self._safe_call(_run)

    def export_note_markdown(self, note_id: str) -> dict[str, Any]:
        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")
            nid = str(note_id or "").strip()
            if self._vault.is_note_locked_effective(nid):
                return _err("请先解锁该笔记", code="NOTE_LOCKED")
            try:
                note = self._vault.get_note(nid)
            except Exception as exc:
                return self._map_exception(exc)
        content = note.get("content") if isinstance(note.get("content"), dict) else {}
        title = str(note.get("title") or "未命名笔记").strip() or "未命名笔记"
        if note.get("type") == "text":
            body_md = str(content.get("markdown") or "").strip() or html_to_markdown(str(content.get("html") or ""))
        else:
            body_md, _ = extract_search_and_excerpt(note)
        md_text = f"# {title}\n\n{body_md}".strip() + "\n"
        if self._window is None:
            return {"ok": True, "markdown": md_text, "title": title}
        safe_title = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", title) or "润记导出"
        return self.export_file(f"{safe_title}.md", md_text, False)

    def search_notes(self, query: str = "", scope: str = "all") -> dict[str, Any]:
        return self._safe_call(lambda: {"ok": True, "results": self._vault.search_notes(query or "", scope=scope or "all")})

    # ---- Version History ----

    def list_note_history(self, note_id: str) -> dict[str, Any]:
        return self._safe_call(
            lambda: _err("请先解锁该笔记", code="NOTE_LOCKED")
            if self._vault.is_note_locked_effective(str(note_id or "").strip())
            else {"ok": True, "versions": self._vault.list_note_history(note_id)}
        )

    def get_note_version(self, note_id: str, version_id: str) -> dict[str, Any]:
        return self._safe_call(
            lambda: _err("请先解锁该笔记", code="NOTE_LOCKED")
            if self._vault.is_note_locked_effective(str(note_id or "").strip())
            else {"ok": True, "version": self._vault.get_note_version(note_id, version_id)}
        )

    def create_note_snapshot(self, note_id: str, label: str = "") -> dict[str, Any]:
        return self._safe_call(
            lambda: _err("请先解锁该笔记", code="NOTE_LOCKED")
            if self._vault.is_note_locked_effective(str(note_id or "").strip())
            else {"ok": True, "version": self._vault.create_note_snapshot(note_id, label=label or "")}
        )

    def restore_note_version(self, note_id: str, version_id: str) -> dict[str, Any]:
        def _run():
            if self._vault.is_note_locked_effective(str(note_id or "").strip()):
                return _err("请先解锁该笔记", code="NOTE_LOCKED")
            note, summary = self._vault.restore_note_version(note_id, version_id)
            self._schedule_autopush_if_needed(note_id, summary)
            return {"ok": True, "note": note, "summary": summary}

        return self._safe_call(_run)

    # ---- Templates, Quick Capture, Tray & Export ----

    def get_templates(self) -> dict[str, Any]:
        return {"ok": True, "templates": get_template_list()}

    def create_from_template(self, template_id: str, notebook_id: str | None = None) -> dict[str, Any]:
        def _run():
            note, summary = self._vault.create_from_template(template_id, notebook_id=notebook_id)
            return {"ok": True, "note": note, "summary": summary}

        return self._safe_call(_run)

    def quick_capture(self, text: str = "", tags: list[str] | None = None) -> dict[str, Any]:
        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="LOCKED")
            raw = (text or "").strip()
            if not raw:
                return _err("请输入内容", code="INVALID_ARGUMENT")
            lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
            title = (lines[0][:36] if lines else "速记") or "速记"
            body_html = "".join(f"<p>{html_lib.escape(ln)}</p>" for ln in raw.splitlines() if ln.strip()) or "<p></p>"
            cfg = self._vault.get_config()
            nbs = cfg.get("notebooks") or []
            default_nb = nbs[0]["id"] if nbs else None
            clean_tags = [str(t).lstrip("#").strip() for t in (tags or []) if str(t).lstrip("#").strip()]
            if "速记" not in clean_tags:
                clean_tags.append("速记")
            note, summary = self._vault.create_note(
                {
                    "type": "text",
                    "title": title,
                    "notebookId": default_nb,
                    "tags": clean_tags,
                    "content": {"html": body_html, "markdown": raw, "embeds": []},
                }
            )
            return {"ok": True, "note": note, "summary": summary}

    def update_tray_settings(self, minimize_to_tray: bool = True, hotkey: str = "Ctrl+Alt+N") -> dict[str, Any]:
        def _run():
            clean_min = bool(minimize_to_tray)
            clean_hk = (hotkey or "Ctrl+Alt+N").strip() or "Ctrl+Alt+N"
            if self._on_tray_settings:
                res = self._on_tray_settings(clean_min, clean_hk)
                if isinstance(res, dict) and not res.get("ok", True):
                    return _err(res.get("error") or "快捷键设置失败", code="HOTKEY_ERROR")
            saved = self._vault.save_config({"minimizeToTray": clean_min, "quickCaptureHotkey": clean_hk})
            return {
                "ok": True,
                "minimizeToTray": bool(saved.get("minimizeToTray", clean_min)),
                "quickCaptureHotkey": str(saved.get("quickCaptureHotkey", clean_hk)),
            }

        return self._safe_call(_run)

    def minimize_to_tray(self) -> dict[str, Any]:
        cb = getattr(self, "_on_hide_to_tray", None)
        if callable(cb):
            try:
                if bool(cb()):
                    return {"ok": True, "hidden": True}
            except Exception:
                pass
        win = self._window
        if win is not None and hasattr(win, "minimize"):
            try:
                win.minimize()
                return {"ok": True, "hidden": False, "minimized": True}
            except Exception:
                pass
        return {"ok": False, "hidden": False}

    def export_file(
        self,
        default_name: str,
        content_or_data_url: str,
        is_base64: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")

        ext = Path(default_name).suffix.lower()
        if ext == ".png":
            ftypes = ("PNG 图片 (*.png)", "所有文件 (*.*)")
        elif ext == ".svg":
            ftypes = ("SVG 矢量图 (*.svg)", "所有文件 (*.*)")
        elif ext == ".md":
            ftypes = ("Markdown 文档 (*.md)", "所有文件 (*.*)")
        elif ext in (".m4a", ".mp3", ".wav", ".webm", ".ogg"):
            ftypes = (f"音频文件 (*{ext})", "所有文件 (*.*)")
        else:
            ftypes = ("所有文件 (*.*)",)

        chosen = self._pick_save_path(default_name, ftypes)
        if not chosen:
            return _err("已取消导出", code="CANCELLED", cancelled=True)

        def _run():
            if not self._vault.is_unlocked:
                raise VaultLockedError("尚未解锁")
            target = Path(chosen)
            if is_base64 or content_or_data_url.startswith("data:"):
                b64_part = content_or_data_url
                if b64_part.startswith("data:"):
                    _, _, b64_part = b64_part.partition(",")
                raw_bytes = base64.b64decode(b64_part)
            else:
                raw_bytes = content_or_data_url.encode("utf-8")
            atomic_write_bytes(target, raw_bytes)
            return {"ok": True, "path": str(target)}

        return self._safe_call(_run)
