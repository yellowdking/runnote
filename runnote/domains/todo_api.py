"""Global Todo Aggregation, Two-Way Write-Back & Local Scheduled Reminders (`runnote/domains/todo_api.py`)."""

from __future__ import annotations

import collections
import html as html_lib
import json
import re
import threading
from datetime import datetime, timedelta
from typing import Any, Callable

from ..vault_codec import TAG_RE, WS_RE, html_to_markdown, markdown_to_html
from .diag import _err, diag_logger

DEFAULT_TODO_NOTE_TITLE = "待办清单"
REMINDER_WINDOW_HOURS = 24
REMINDER_INTERVAL_SEC = 15.0

INLINE_DUE_RE = re.compile(r"@(\d{4}-\d{2}-\d{2})(?:[ T](\d{2}:\d{2}))?(?::\d{2})?(?!\d)")
PRE_BLOCK_RE = re.compile(r"<pre\b[^>]*>.*?</pre>", re.IGNORECASE | re.DOTALL)
HTML_TODO_BLOCK_RE = re.compile(
    r'(?P<div_open><div\b[^>]*(?:\bclass=["\'][^"\']*\b(?:text-todo-item|todo-line)\b[^"\']*["\']|\bdata-todo=["\'][^"\']+["\'])[^>]*>)(?P<div_body>.*?)</div>'
    r'|(?P<li_open><li\b[^>]*\bdata-checked=["\'](?:true|false)["\'][^>]*>)(?P<li_body>.*?)</li>'
    r'|(?P<li_cb_open><li\b[^>]*>)(?P<li_cb_body>\s*<input\b[^>]*\btype=["\']checkbox["\'][^>]*>.*?)</li>',
    re.IGNORECASE | re.DOTALL,
)
SPAN_TEXT_RE = re.compile(r'(<span\b[^>]*\bclass=["\'][^"\']*\btext-todo-text\b[^"\']*["\'][^>]*>)(.*?)(</span>)', re.I | re.S)
INPUT_TAG_RE = re.compile(r"<input\b[^>]*>", re.IGNORECASE)
DATA_DUE_ATTR_RE = re.compile(r'\s*\bdata-due\s*=\s*["\']([^"\']*)["\']', re.IGNORECASE)
DATA_CHECKED_ATTR_RE = re.compile(r'\bdata-checked\s*=\s*["\'](true|false)["\']', re.IGNORECASE)
CLASS_ATTR_RE = re.compile(r'\bclass\s*=\s*(["\'])(.*?)\1', re.IGNORECASE | re.DOTALL)
CHECKED_ATTR_RE = re.compile(r'\s*\bchecked(?:\s*=\s*(?:["\'][^"\']*["\']|[^\s>]+))?', re.IGNORECASE)
MD_TODO_LINE_RE = re.compile(r"^(?P<indent>\s*)(?P<bullet>[-*+])\s+\[(?P<mark>[ xX])\]\s*(?P<body>.*)$")


def normalize_due_at(raw_due: str | None, *, strict: bool = True) -> str:
    s = str(raw_due or "").strip().lstrip("@").strip().replace("T", " ")
    if not s:
        return ""
    m = re.match(r"^(\d{4}-\d{2}-\d{2})(?:\s+(\d{2}:\d{2})(?::\d{2})?)?$", s)
    if not m:
        if strict:
            raise ValueError("无效的截止时间格式")
        return ""
    fmt, cand = ("%Y-%m-%d %H:%M", f"{m.group(1)} {m.group(2)}") if m.group(2) else ("%Y-%m-%d", m.group(1))
    try:
        datetime.strptime(cand, fmt)
        return cand
    except ValueError as exc:
        if strict:
            raise ValueError("无效的截止日期或时间") from exc
        return ""


def split_inline_due(raw_text: str) -> tuple[str, str]:
    found_due = ""

    def _repl(m: re.Match) -> str:
        nonlocal found_due
        norm = normalize_due_at(f"{m.group(1)} {m.group(2)}" if m.group(2) else m.group(1), strict=False)
        if norm and not found_due:
            found_due = norm
            return " "
        return m.group(0)

    return WS_RE.sub(" ", INLINE_DUE_RE.sub(_repl, raw_text or "")).strip(), found_due


def compute_due_flags(due_at: str, checked: bool, now: datetime) -> tuple[bool, bool, datetime | None]:
    if not due_at:
        return False, False, None
    try:
        if " " in due_at:
            dt = datetime.strptime(due_at, "%Y-%m-%d %H:%M")
            return bool(not checked and dt < now), dt.date() == now.date(), dt
        d = datetime.strptime(due_at, "%Y-%m-%d").date()
        return bool(not checked and d < now.date()), d == now.date(), datetime(d.year, d.month, d.day, 9, 0)
    except ValueError:
        return False, False, None


def _plain_html(fragment: str) -> str:
    return WS_RE.sub(" ", html_lib.unescape(TAG_RE.sub(" ", fragment or ""))).strip()

def _strip_md_inline(md_line: str) -> str:
    s = re.sub(r"`([^`]+)`|\*\*([^*]+)\*\*|(?<!\*)\*([^*]+)\*(?!\*)|==([^=]+)==", lambda m: next(g for g in m.groups() if g is not None), md_line)
    return WS_RE.sub(" ", s).strip()

def _html_todo_spans(html_str: str) -> list[re.Match]:
    return list(HTML_TODO_BLOCK_RE.finditer(PRE_BLOCK_RE.sub(lambda m: " " * len(m.group(0)), html_str))) if html_str else []

def _md_todo_line_indices(md_str: str) -> list[tuple[int, re.Match]]:
    in_fence, hits = False, []
    for idx, raw in enumerate((md_str or "").replace("\r\n", "\n").split("\n")):
        if raw.strip().startswith("```"):
            in_fence = not in_fence
        elif not in_fence and (m := MD_TODO_LINE_RE.match(raw)):
            hits.append((idx, m))
    return hits


def extract_note_todos(note: dict[str, Any], *, now: datetime | None = None) -> list[dict[str, Any]]:
    if not isinstance(note, dict) or note.get("trashed") or not isinstance(note.get("content"), dict):
        return []
    content, ref_now = note["content"], now or datetime.now()
    note_id = str(note.get("id") or "")
    note_title = str(note.get("title") or "无标题笔记").strip() or "无标题笔记"
    updated_at = str(note.get("updatedAt") or "")
    html_str = str(content.get("html") or content.get("bodyHtml") or "")
    spans = _html_todo_spans(html_str)

    raw_items: list[tuple[bool, str, str]] = []
    if spans:
        for m in spans:
            if m.group("div_open") is not None:
                open_tag, body_part = html_str[m.start("div_open") : m.end("div_open")], html_str[m.start("div_body") : m.end("div_body")]
                inp_m, cls_m, dc_m = INPUT_TAG_RE.search(body_part), CLASS_ATTR_RE.search(open_tag), DATA_CHECKED_ATTR_RE.search(open_tag)
                checked = bool(CHECKED_ATTR_RE.search(inp_m.group(0))) if inp_m else bool((dc_m and dc_m.group(1).lower() == "true") or (cls_m and "done" in cls_m.group(2).split()))
                sp_m = SPAN_TEXT_RE.search(body_part)
                raw_txt = _plain_html(sp_m.group(2) if sp_m else body_part)
            elif m.group("li_open") is not None:
                open_tag, body_part = html_str[m.start("li_open") : m.end("li_open")], html_str[m.start("li_body") : m.end("li_body")]
                dc_m = DATA_CHECKED_ATTR_RE.search(open_tag)
                checked, raw_txt = bool(dc_m and dc_m.group(1).lower() == "true"), _plain_html(body_part)
            else:
                open_tag, body_part = html_str[m.start("li_cb_open") : m.end("li_cb_open")], html_str[m.start("li_cb_body") : m.end("li_cb_body")]
                inp_m = INPUT_TAG_RE.search(body_part)
                checked, raw_txt = bool(inp_m and CHECKED_ATTR_RE.search(inp_m.group(0))), _plain_html(INPUT_TAG_RE.sub(" ", body_part, count=1))
            due_m = DATA_DUE_ATTR_RE.search(open_tag)
            attr_due = normalize_due_at(html_lib.unescape(due_m.group(1)), strict=False) if due_m else ""
            clean_txt, inline_due = split_inline_due(raw_txt)
            raw_items.append((checked, clean_txt or raw_txt or "待办", inline_due or attr_due))
    else:
        for _lno, m in _md_todo_line_indices(str(content.get("markdown") or content.get("body") or "")):
            plain_line = _strip_md_inline(m.group("body"))
            clean_txt, inline_due = split_inline_due(plain_line)
            raw_items.append((m.group("mark").lower() == "x", clean_txt or plain_line, inline_due))

    out: list[dict[str, Any]] = []
    for idx, (checked, text, due_at) in enumerate(raw_items):
        is_overdue, is_today, _ = compute_due_flags(due_at, checked, ref_now)
        out.append({"id": f"{note_id}:{idx}", "noteId": note_id, "noteTitle": note_title, "itemIndex": idx, "text": text, "checked": bool(checked), "dueAt": due_at, "isOverdue": is_overdue, "isToday": is_today, "updatedAt": updated_at})
    return out


def _set_input_checked(inp_tag: str, checked: bool) -> str:
    clean = CHECKED_ATTR_RE.sub("", inp_tag)
    return clean if not checked else ((clean[:-2].rstrip() + ' checked="checked" />') if clean.endswith("/>") else (clean[:-1].rstrip() + ' checked="checked">'))

def _set_open_tag_due(open_tag: str, due_at: str) -> str:
    clean = DATA_DUE_ATTR_RE.sub("", open_tag)
    return (clean[:-1].rstrip() + f' data-due="{html_lib.escape(due_at, quote=True)}">') if due_at else clean

def _set_open_tag_done_class(open_tag: str, checked: bool) -> str:
    m = CLASS_ATTR_RE.search(open_tag)
    if not m:
        return open_tag
    tokens = [t for t in m.group(2).split() if t != "done"] + (["done"] if checked else [])
    return f"{open_tag[:m.start()]}class={m.group(1)}{' '.join(tokens)}{m.group(1)}{open_tag[m.end():]}"

def _update_fragment_due(inner_html: str, due_at: str) -> str:
    stripped = re.sub(r"(?:<br\s*/?>|\s)+$", "", INLINE_DUE_RE.sub("", inner_html), flags=re.I).strip()
    return (f"{stripped} @{html_lib.escape(due_at)}" if stripped else f"@{html_lib.escape(due_at)}") if due_at else (stripped or "<br>")

def _mutate_md_line(md_str: str, line_no: int, lm: re.Match, checked: bool | None, due_at: str | None) -> str:
    lines = md_str.replace("\r\n", "\n").split("\n")
    mark = ("x" if checked else " ") if checked is not None else ("x" if lm.group("mark").lower() == "x" else " ")
    body_md = lm.group("body")
    if due_at is not None:
        base_md = INLINE_DUE_RE.sub("", body_md).strip()
        body_md = f"{base_md} @{due_at}".strip() if due_at else base_md
    lines[line_no] = f"{lm.group('indent')}{lm.group('bullet')} [{mark}] {body_md}".rstrip()
    return "\n".join(lines)

def _render_md_to_editor_html(md_text: str) -> str:
    def _ul_to_divs(m: re.Match) -> str:
        divs: list[str] = []
        for li_m in re.finditer(r'<li\b[^>]*data-checked=["\'](true|false)["\'][^>]*>(.*?)</li>', m.group(1), re.I | re.S):
            chk, body = li_m.group(1).lower() == "true", li_m.group(2)
            _, inl_due = split_inline_due(_plain_html(body))
            due_attr = f' data-due="{html_lib.escape(inl_due, quote=True)}"' if inl_due else ""
            divs.append(f'<div class="text-todo-item{" done" if chk else ""}" data-todo="1"{due_attr}><input type="checkbox" class="text-todo-checkbox"{" checked=\"checked\"" if chk else ""} /><span class="text-todo-text">{body}</span></div>')
        return "".join(divs)

    return re.sub(r'<ul\b[^>]*class=["\']checklist["\'][^>]*>(.*?)</ul>', _ul_to_divs, markdown_to_html(md_text), flags=re.I | re.S)


def mutate_note_todo_content(note: dict[str, Any], item_index: int, *, checked: bool | None = None, due_at: str | None = None) -> None:
    idx = int(item_index)
    content = note.setdefault("content", {})
    if idx < 0 or not isinstance(content, dict):
        raise ValueError("待办项索引或内容无效")

    html_str = str(content.get("html") or content.get("bodyHtml") or "")
    spans = _html_todo_spans(html_str)
    md_key = "markdown" if "markdown" in content or not content.get("body") else "body"
    md_str = str(content.get("markdown") or content.get("body") or "")
    md_hits = _md_todo_line_indices(md_str)

    if spans:
        if idx >= len(spans):
            raise ValueError("待办项不存在")
        m = spans[idx]
        if m.group("div_open") is not None:
            open_tag, body_part = html_str[m.start("div_open") : m.end("div_open")], html_str[m.start("div_body") : m.end("div_body")]
            if checked is not None:
                open_tag = DATA_CHECKED_ATTR_RE.sub(f'data-checked="{"true" if checked else "false"}"', _set_open_tag_done_class(open_tag, checked))
                body_part = INPUT_TAG_RE.sub(lambda im: _set_input_checked(im.group(0), checked), body_part, count=1)
            if due_at is not None:
                open_tag = _set_open_tag_due(open_tag, due_at)
                body_part = SPAN_TEXT_RE.sub(lambda sm: f"{sm.group(1)}{_update_fragment_due(sm.group(2), due_at)}{sm.group(3)}", body_part, count=1) if SPAN_TEXT_RE.search(body_part) else _update_fragment_due(body_part, due_at)
            replaced = f"{open_tag}{body_part}</div>"
        elif m.group("li_open") is not None:
            open_tag, body_part = html_str[m.start("li_open") : m.end("li_open")], html_str[m.start("li_body") : m.end("li_body")]
            if checked is not None:
                open_tag = DATA_CHECKED_ATTR_RE.sub(f'data-checked="{"true" if checked else "false"}"', open_tag)
            if due_at is not None:
                open_tag, body_part = _set_open_tag_due(open_tag, due_at), _update_fragment_due(body_part, due_at)
            replaced = f"{open_tag}{body_part}</li>"
        else:
            open_tag, body_part = html_str[m.start("li_cb_open") : m.end("li_cb_open")], html_str[m.start("li_cb_body") : m.end("li_cb_body")]
            if checked is not None:
                body_part = INPUT_TAG_RE.sub(lambda im: _set_input_checked(im.group(0), checked), body_part, count=1)
            if due_at is not None:
                open_tag = _set_open_tag_due(open_tag, due_at)
                if inp_m := INPUT_TAG_RE.search(body_part):
                    body_part = f"{body_part[:inp_m.end()]} {_update_fragment_due(body_part[inp_m.end():], due_at)}"
            replaced = f"{open_tag}{body_part}</li>"

        new_html = html_str[: m.start()] + replaced + html_str[m.end() :]
        content["html"] = new_html
        content["markdown"] = _mutate_md_line(md_str, *md_hits[idx], checked, due_at) if idx < len(md_hits) else html_to_markdown(new_html)
        if "body" in content and md_key != "body":
            content["body"] = _plain_html(new_html)
        return

    if idx >= len(md_hits):
        raise ValueError("待办项不存在")
    new_md = _mutate_md_line(md_str, *md_hits[idx], checked, due_at)
    content["markdown"] = new_md
    if "body" in content and md_key == "body":
        content["body"] = new_md
    content["html"] = _render_md_to_editor_html(new_md)


def summarize_todo_counts(all_items: list[dict[str, Any]]) -> dict[str, int]:
    return {"pending": sum(1 for it in all_items if not it["checked"]), "today": sum(1 for it in all_items if not it["checked"] and it["isToday"]), "overdue": sum(1 for it in all_items if not it["checked"] and it["isOverdue"]), "completed": sum(1 for it in all_items if it["checked"])}


class TodoReminderScheduler:
    """Lightweight local background scheduler firing OS notifications once per due todo item."""

    def __init__(self, api: Any, *, interval_sec: float = REMINDER_INTERVAL_SEC, notify_fn: Callable[[str, str], Any] | None = None, now_fn: Callable[[], datetime] | None = None, auto_start: bool = True) -> None:
        self._api, self._interval_sec = api, max(0.05, float(interval_sec))
        self._notify_fn, self._now_fn = notify_fn, now_fn or datetime.now
        self._sched_lock = threading.Lock()
        self._fired_keys: set[tuple[str, int, str]] = set()
        self._pending_alerts: collections.deque[dict[str, Any]] = collections.deque(maxlen=64)
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        if auto_start:
            self.start()

    def start(self) -> None:
        with self._sched_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._loop, name="RunNoteTodoReminder", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        with self._sched_lock:
            t, self._thread = self._thread, None
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.5)

    def clear_alerts(self) -> None:
        with self._sched_lock:
            self._pending_alerts.clear()

    def poll_alerts(self) -> list[dict[str, Any]]:
        with self._sched_lock:
            items = list(self._pending_alerts)
            self._pending_alerts.clear()
            return items

    def _loop(self) -> None:
        while not self._stop_event.wait(self._interval_sec):
            try:
                self.check_once()
            except Exception:
                pass

    def _emit_os_notification(self, title: str, body: str) -> None:
        for fn in (self._notify_fn, getattr(self._api, "_reminder_notify_cb", None)):
            if callable(fn):
                try:
                    fn(title, body)
                except Exception:
                    pass
                return
        if (tray := getattr(self._api, "_tray", None)) is not None and hasattr(tray, "show_notification"):
            try:
                tray.show_notification(title, body)
            except Exception:
                pass

    def check_once(self) -> list[dict[str, Any]]:
        vault = getattr(self._api, "_vault", None)
        if vault is None or not vault.is_unlocked:
            return []
        now = self._now_fn()
        try:
            items = self._api._collect_all_todos_unlocked(now=now)
        except Exception:
            return []
        window_delta = timedelta(hours=REMINDER_WINDOW_HOURS)
        fired: list[dict[str, Any]] = []
        for item in items:
            if item.get("checked") or not item.get("dueAt"):
                continue
            _, _, due_dt = compute_due_flags(item["dueAt"], False, now)
            if due_dt is None or now < due_dt or (now - due_dt) > window_delta:
                continue
            key = (item["noteId"], int(item["itemIndex"]), item["dueAt"])
            with self._sched_lock:
                if key in self._fired_keys:
                    continue
                self._fired_keys.add(key)
                alert = {"id": item["id"], "noteId": item["noteId"], "noteTitle": item["noteTitle"], "itemIndex": item["itemIndex"], "text": item["text"], "dueAt": item["dueAt"], "firedAt": now.isoformat(timespec="seconds")}
                self._pending_alerts.append(alert)
            fired.append(alert)
            self._emit_os_notification("待办提醒", f"{item['text']} · {item['noteTitle']}" if item.get("noteTitle") else item["text"])
            if (win := getattr(self._api, "_window", None)) is not None:
                try:
                    win.evaluate_js(f"window.__runnoteOnTodoReminder && window.__runnoteOnTodoReminder({json.dumps(alert, ensure_ascii=False)});")
                except Exception:
                    pass
        return fired


class TodoApiMixin:
    """JS bridge endpoints for Global Todo Board, Calendar View & local reminders."""

    _vault: Any
    _lock: threading.RLock

    def _collect_all_todos_unlocked(self, *, now: datetime | None = None) -> list[dict[str, Any]]:
        ref_now = now or datetime.now()
        with self._lock:
            if not self._vault.is_unlocked:
                return []
            all_items: list[dict[str, Any]] = []
            for sm in self._vault.list_notes({"trashed": False}):
                if self._vault.is_note_locked_effective(sm["id"]):
                    continue
                if sm.get("type") not in ("sketch", "mindmap", "topology", "voice"):
                    try:
                        all_items.extend(extract_note_todos(self._vault.get_note(sm["id"]), now=ref_now))
                    except Exception:
                        continue
            return all_items

    @staticmethod
    def _sort_todos(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return sorted(items, key=lambda it: (1 if it["checked"] else 0, 0 if it["isOverdue"] else 1, f"{0 if it['dueAt'] else 1}:{it['dueAt'] or '9999-99-99'}", it.get("updatedAt") or "", int(it["itemIndex"])))

    def list_global_todos(self, filter_mode: str = "all") -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            self._vault._require_unlocked()
            all_items = self._sort_todos(self._collect_all_todos_unlocked(now=datetime.now()))
            counts, mode = summarize_todo_counts(all_items), str(filter_mode or "all").strip().lower()
            pred = {"pending": lambda x: not x["checked"], "today": lambda x: not x["checked"] and x["isToday"], "overdue": lambda x: not x["checked"] and x["isOverdue"], "completed": lambda x: x["checked"], "done": lambda x: x["checked"]}.get(mode)
            return {"ok": True, "items": [it for it in all_items if pred(it)] if pred else all_items, "counts": counts}

        return self._safe_call(_run)

    todo_list_all = list_global_todos

    def _save_todo_mutation(self, note: dict[str, Any], idx: int) -> dict[str, Any]:
        updated_at, summary = self._vault.save_note(note)
        self._schedule_autopush_if_needed(summary["id"], summary)
        now = datetime.now()
        return {"ok": True, "item": extract_note_todos(self._vault.get_note(summary["id"]), now=now)[idx], "counts": summarize_todo_counts(self._collect_all_todos_unlocked(now=now)), "updatedAt": updated_at}

    def todo_toggle_item(self, note_id: str, item_index: int, checked: bool) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            if self._vault.is_note_locked_effective(str(note_id or "")): return _err("请先解锁该笔记", code="NOTE_LOCKED")
            note = self._vault.get_note(str(note_id or ""))
            if note.get("trashed"): raise ValueError("无法修改回收站中的待办")
            mutate_note_todo_content(note, int(item_index), checked=bool(checked))
            diag_logger.record("NOTE", "TODO-TOGGLE", "todo_toggle_item", ok=True, detail=f"checked={bool(checked)}")
            return self._save_todo_mutation(note, int(item_index))
        return self._safe_call(_run)

    def todo_set_due(self, note_id: str, item_index: int, due_at: str = "") -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            if self._vault.is_note_locked_effective(str(note_id or "")): return _err("请先解锁该笔记", code="NOTE_LOCKED")
            norm_due, note = normalize_due_at(due_at, strict=True), self._vault.get_note(str(note_id or ""))
            if note.get("trashed"): raise ValueError("无法修改回收站中的待办")
            mutate_note_todo_content(note, int(item_index), due_at=norm_due)
            return self._save_todo_mutation(note, int(item_index))
        return self._safe_call(_run)

    def todo_quick_add(self, text: str, due_at: str = "", note_id: str = "") -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            raw_text = str(text or "").replace("\r", " ").replace("\n", " ").strip()
            clean_text, inline_due = split_inline_due(raw_text)
            norm_due = normalize_due_at(due_at, strict=True) if str(due_at or "").strip() else inline_due
            final_text = clean_text or raw_text
            if not final_text:
                return _err("请输入待办内容", code="INVALID_ARGUMENT")
            target_id = str(note_id or "").strip()
            target_note: dict[str, Any] | None = None
            if target_id:
                if self._vault.is_note_locked_effective(target_id): return _err("请先解锁该笔记", code="NOTE_LOCKED")
                target_note = self._vault.get_note(target_id)
                if target_note.get("trashed") or target_note.get("type") != "text":
                    raise ValueError("目标笔记不可用")
            else:
                for sm in self._vault.list_notes({"trashed": False, "type": "text"}):
                    if (sm.get("title") or "").strip() == DEFAULT_TODO_NOTE_TITLE and not self._vault.is_note_locked_effective(sm["id"]):
                        target_note = self._vault.get_note(sm["id"])
                        break
            due_attr = f' data-due="{html_lib.escape(norm_due, quote=True)}"' if norm_due else ""
            disp_line = f"{final_text} @{norm_due}" if norm_due else final_text
            todo_div = f'<div class="text-todo-item" data-todo="1"{due_attr}><input type="checkbox" class="text-todo-checkbox" /><span class="text-todo-text">{html_lib.escape(disp_line)}</span></div>'
            todo_md = f"- [ ] {disp_line}"
            if target_note is None:
                nbs = self._vault.get_config().get("notebooks") or []
                saved_note, _ = self._vault.create_note({"type": "text", "title": DEFAULT_TODO_NOTE_TITLE, "notebookId": nbs[0]["id"] if nbs else None, "tags": ["待办"], "content": {"html": todo_div, "markdown": todo_md, "embeds": []}})
            else:
                content = target_note.setdefault("content", {})
                cur_html = str(content.get("html") or "").strip()
                content["html"] = todo_div if cur_html in ("", "<p></p>", "<p><br></p>", "<p><br /></p>") else (cur_html + todo_div)
                cur_md = str(content.get("markdown") or "").strip()
                content["markdown"] = f"{cur_md}\n{todo_md}" if cur_md else todo_md
                if "body" in content:
                    content["body"] = _plain_html(content["html"])
                _, summary = self._vault.save_note(target_note)
                self._schedule_autopush_if_needed(summary["id"], summary)
                saved_note = self._vault.get_note(summary["id"])
            now = datetime.now()
            return {"ok": True, "item": extract_note_todos(saved_note, now=now)[-1], "noteId": saved_note["id"], "noteTitle": saved_note["title"], "counts": summarize_todo_counts(self._collect_all_todos_unlocked(now=now))}

        return self._safe_call(_run)

    def todo_poll_due_alerts(self) -> dict[str, Any]:
        if not self._vault.is_unlocked:
            return {"ok": True, "alerts": []}
        sched = getattr(self, "_todo_scheduler", None)
        return {"ok": True, "alerts": sched.poll_alerts() if sched is not None else []}
