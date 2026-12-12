"""Regression suite for RunNote v3.9.0 Global Todo Aggregation Board, Calendar View & Local Scheduled Reminders."""

from __future__ import annotations

import json
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import runnote
from runnote.api import RunNoteApi, TodoApiMixin, TodoReminderScheduler
from runnote.domains.todo_api import (
    DEFAULT_TODO_NOTE_TITLE,
    extract_note_todos,
    normalize_due_at,
)
from runnote.tray import NIF_INFO, RunNoteTray
from runnote.vault import VaultManager

FAST_KDF = {
    "algorithm": "argon2id",
    "memory_cost": 8192,
    "iterations": 1,
    "lanes": 1,
    "key_len": 32,
}


class V390TodoAndRemindersTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self._tmp.name)
        self.vm = VaultManager(self.root / "RunNoteConfig", kdf_params=FAST_KDF)
        self.vm.init_vault("password", "TodoPass390")
        # Clear default seed notes so todo counts in unit tests are deterministic
        for s in list(self.vm.list_notes({"trashed": False})):
            self.vm.delete_note(s["id"], permanent=True)
        self.api = RunNoteApi(self.vm)

    def tearDown(self) -> None:
        self.api.shutdown()
        self._tmp.cleanup()

    def test_01_extract_html_and_markdown_todos_deadlines_and_filters(self) -> None:
        now = datetime.now()
        today_str = now.strftime("%Y-%m-%d")
        future_today = (now + timedelta(hours=2)).strftime("%Y-%m-%d %H:%M")
        # If +2h crossed midnight, clamp to 23:59 today for deterministic isToday assertion
        if not future_today.startswith(today_str):
            future_today = f"{today_str} 23:59"
        overdue_str = (now - timedelta(hours=3)).strftime("%Y-%m-%d %H:%M")

        # Note A: text-editor.js `<div class="text-todo-item"...>` + `<pre><code>` false-positive guard
        n_html = self.api.create_note(
            {
                "type": "text",
                "title": "版本发布检查单",
                "content": {
                    "html": (
                        f'<div class="text-todo-item" data-todo="1">'
                        f'<input type="checkbox" class="text-todo-checkbox" />'
                        f'<span class="text-todo-text">打包桌面端安装包 @{future_today}</span></div>'
                        f'<div class="text-todo-item done" data-todo="1" data-due="{today_str} 08:00">'
                        f'<input type="checkbox" class="text-todo-checkbox" checked="checked" />'
                        f'<span class="text-todo-text">更新变更日志</span></div>'
                        f'<pre><code>- [ ] 代码块内示例不应被提取</code></pre>'
                    ),
                    "embeds": [],
                },
            }
        )["note"]

        # Note B: pure Markdown `- [ ]` / `- [x]` + fenced code block guard
        n_md = self.api.create_note(
            {
                "type": "text",
                "title": "运维巡检",
                "content": {
                    "html": "",
                    "markdown": (
                        f"# 巡检计划\n"
                        f"- [ ] 续签网关证书 @{overdue_str}\n"
                        f"- [ ] 清理冷备快照\n"
                        f"```markdown\n- [ ] fenced code todo ignored\n```\n"
                    ),
                    "embeds": [],
                },
            }
        )["note"]

        # Note C: checklist `<ul class="checklist"><li data-checked="...">` in Trash (must be ignored!)
        n_trashed = self.api.create_note(
            {
                "type": "text",
                "title": "废弃清单",
                "content": {
                    "html": '<ul class="checklist"><li data-checked="false">已删除任务 @2026-12-01 09:00</li></ul>',
                    "embeds": [],
                },
            }
        )["note"]
        self.api.delete_note(n_trashed["id"], permanent=False)

        res_all = self.api.list_global_todos("all")
        self.assertTrue(res_all["ok"])
        self.assertEqual(len(res_all["items"]), 4)
        self.assertEqual(res_all["counts"]["pending"], 3)
        self.assertEqual(res_all["counts"]["completed"], 1)
        self.assertEqual(res_all["counts"]["overdue"], 1)
        self.assertGreaterEqual(res_all["counts"]["today"], 1)

        by_text = {it["text"]: it for it in res_all["items"]}
        self.assertNotIn("已删除任务", by_text)
        self.assertNotIn("代码块内示例不应被提取", by_text)

        cert_item = by_text["续签网关证书"]
        self.assertEqual(cert_item["noteId"], n_md["id"])
        self.assertEqual(cert_item["itemIndex"], 0)
        self.assertEqual(cert_item["dueAt"], overdue_str)
        self.assertTrue(cert_item["isOverdue"])
        self.assertFalse(cert_item["checked"])

        pkg_item = by_text["打包桌面端安装包"]
        self.assertEqual(pkg_item["noteId"], n_html["id"])
        self.assertEqual(pkg_item["itemIndex"], 0)
        self.assertEqual(pkg_item["dueAt"], future_today)
        self.assertTrue(pkg_item["isToday"])
        self.assertFalse(pkg_item["checked"])

        done_item = by_text["更新变更日志"]
        self.assertTrue(done_item["checked"])
        self.assertEqual(done_item["dueAt"], f"{today_str} 08:00")
        self.assertFalse(done_item["isOverdue"])

        # Filter modes return filtered items while preserving global counts
        self.assertEqual(len(self.api.list_global_todos("pending")["items"]), 3)
        self.assertEqual(len(self.api.list_global_todos("overdue")["items"]), 1)
        self.assertEqual(len(self.api.list_global_todos("completed")["items"]), 1)
        self.assertGreaterEqual(len(self.api.list_global_todos("today")["items"]), 1)

    def test_02_two_way_write_back_toggle_and_set_due_across_html_and_markdown(self) -> None:
        note = self.api.create_note(
            {
                "type": "text",
                "title": "双写测试笔记",
                "content": {
                    "html": (
                        '<div class="text-todo-item" data-todo="1">'
                        '<input type="checkbox" class="text-todo-checkbox" />'
                        '<span class="text-todo-text">完成接口联调</span></div>'
                        '<ul class="checklist"><li data-checked="false">编写压测脚本</li></ul>'
                    ),
                    "markdown": "- [ ] 完成接口联调\n- [ ] 编写压测脚本",
                    "embeds": [],
                },
            }
        )["note"]
        nid = note["id"]

        # 1. Set deadline on item 0
        due_target = "2027-05-20 14:30"
        r_due = self.api.todo_set_due(nid, 0, "2027-05-20T14:30")
        self.assertTrue(r_due["ok"])
        self.assertEqual(r_due["item"]["dueAt"], due_target)
        self.assertEqual(r_due["item"]["text"], "完成接口联调")

        disk_note = self.vm.get_note(nid)
        self.assertIn(f'data-due="{due_target}"', disk_note["content"]["html"])
        self.assertIn(f"@{due_target}", disk_note["content"]["html"])
        self.assertIn(f"- [ ] 完成接口联调 @{due_target}", disk_note["content"]["markdown"])

        # 2. Toggle item 0 -> checked=True, and item 1 (`<li data-checked="false">`) -> checked=True
        r_tog0 = self.api.todo_toggle_item(nid, 0, True)
        self.assertTrue(r_tog0["ok"])
        self.assertTrue(r_tog0["item"]["checked"])
        self.assertEqual(r_tog0["counts"], {"pending": 1, "today": 0, "overdue": 0, "completed": 1})

        r_tog1 = self.api.todo_toggle_item(nid, 1, True)
        self.assertTrue(r_tog1["ok"])
        self.assertEqual(r_tog1["counts"], {"pending": 0, "today": 0, "overdue": 0, "completed": 2})

        disk_note2 = self.vm.get_note(nid)
        self.assertIn('checked="checked"', disk_note2["content"]["html"])
        self.assertIn('data-checked="true"', disk_note2["content"]["html"])
        self.assertIn(f"- [x] 完成接口联调 @{due_target}", disk_note2["content"]["markdown"])
        self.assertIn("- [x] 编写压测脚本", disk_note2["content"]["markdown"])

        # 3. Clear deadline on item 0 & uncheck item 0
        r_clear = self.api.todo_set_due(nid, 0, "")
        self.assertTrue(r_clear["ok"])
        self.assertEqual(r_clear["item"]["dueAt"], "")
        r_uncheck = self.api.todo_toggle_item(nid, 0, False)
        self.assertTrue(r_uncheck["ok"])
        self.assertFalse(r_uncheck["item"]["checked"])
        disk_note3 = self.vm.get_note(nid)
        self.assertNotIn("data-due=", disk_note3["content"]["html"])
        self.assertNotIn("@2027-05-20", disk_note3["content"]["markdown"])
        self.assertIn("- [ ] 完成接口联调", disk_note3["content"]["markdown"])

        # 4. Invalid arguments rejected cleanly
        bad_idx = self.api.todo_toggle_item(nid, 99, True)
        self.assertFalse(bad_idx["ok"])
        self.assertEqual(bad_idx["code"], "INVALID_ARGUMENT")

        bad_due = self.api.todo_set_due(nid, 0, "not-a-date")
        self.assertFalse(bad_due["ok"])
        self.assertEqual(bad_due["code"], "INVALID_ARGUMENT")
        with self.assertRaises(ValueError):
            normalize_due_at("2026-02-30 12:00", strict=True)

    def test_03_todo_quick_add_creates_and_appends_to_default_todo_note(self) -> None:
        # First quick-add creates `"待办清单"` note automatically
        add1 = self.api.todo_quick_add("购买固态硬盘", "2027-06-01 10:00")
        self.assertTrue(add1["ok"])
        self.assertEqual(add1["noteTitle"], DEFAULT_TODO_NOTE_TITLE)
        self.assertEqual(add1["item"]["text"], "购买固态硬盘")
        self.assertEqual(add1["item"]["dueAt"], "2027-06-01 10:00")
        self.assertEqual(add1["item"]["itemIndex"], 0)
        self.assertEqual(add1["counts"]["pending"], 1)
        todo_note_id = add1["noteId"]

        # Second quick-add appends to the same `"待办清单"` note and parses inline `@YYYY-MM-DD HH:MM`
        add2 = self.api.todo_quick_add("备份加密密钥库 @2027-06-02 18:30")
        self.assertTrue(add2["ok"])
        self.assertEqual(add2["noteId"], todo_note_id)
        self.assertEqual(add2["item"]["itemIndex"], 1)
        self.assertEqual(add2["item"]["text"], "备份加密密钥库")
        self.assertEqual(add2["item"]["dueAt"], "2027-06-02 18:30")
        self.assertEqual(add2["counts"]["pending"], 2)

        saved = self.vm.get_note(todo_note_id)
        extracted = extract_note_todos(saved)
        self.assertEqual([x["text"] for x in extracted], ["购买固态硬盘", "备份加密密钥库"])
        self.assertEqual(self.api.todo_quick_add("   ")["code"], "INVALID_ARGUMENT")

    def test_04_reminder_scheduler_tray_override_dedup_checked_and_lock_guards(self) -> None:
        self.assertEqual(NIF_INFO, 0x00000010)
        tray_events: list[tuple[str, str]] = []
        tray = RunNoteTray(auto_start=False, _notify_override=lambda t, b: tray_events.append((t, b)))
        self.assertTrue(tray.show_notification("测试标题", "测试内容"))
        self.assertEqual(tray_events, [("测试标题", "测试内容")])
        tray_events.clear()
        self.api.attach_tray(tray)

        js_calls: list[str] = []
        self.api.attach_window(types.SimpleNamespace(evaluate_js=lambda code: js_calls.append(code)))

        fake_now = [datetime(2026, 12, 6, 15, 0, 0)]
        sched = TodoReminderScheduler(
            self.api,
            interval_sec=60.0,
            now_fn=lambda: fake_now[0],
            auto_start=False,
        )
        self.api._todo_scheduler.stop()
        self.api._todo_scheduler = sched

        # Add:
        #   idx 0: due in 10 min (15:10) -> should NOT fire at 15:00, SHOULD fire at 15:10 once
        #   idx 1: already checked at 14:55 -> should NEVER fire
        #   idx 2: ancient overdue > 24h ago (2026-12-04 10:00) -> should NEVER spam on startup
        self.api.todo_quick_add("准时参加架构评审", "2026-12-06 15:10")
        r_chk = self.api.todo_quick_add("已完成的历史提醒", "2026-12-06 14:55")
        self.api.todo_toggle_item(r_chk["noteId"], 1, True)
        self.api.todo_quick_add("两天前的陈旧任务", "2026-12-04 10:00")

        # At 15:00: nothing fires
        self.assertEqual(sched.check_once(), [])
        self.assertEqual(tray_events, [])

        # Advance clock to 15:11 -> idx 0 reaches dueAt and fires ONCE!
        fake_now[0] = datetime(2026, 12, 6, 15, 11, 0)
        fired1 = sched.check_once()
        self.assertEqual(len(fired1), 1)
        self.assertEqual(fired1[0]["text"], "准时参加架构评审")
        self.assertEqual(len(tray_events), 1)
        self.assertEqual(tray_events[0][0], "待办提醒")
        self.assertIn("准时参加架构评审", tray_events[0][1])
        self.assertTrue(any("__runnoteOnTodoReminder" in c for c in js_calls))

        polled = self.api.todo_poll_due_alerts()
        self.assertTrue(polled["ok"])
        self.assertEqual(len(polled["alerts"]), 1)
        self.assertEqual(polled["alerts"][0]["text"], "准时参加架构评审")
        # Polling drains queue
        self.assertEqual(self.api.todo_poll_due_alerts()["alerts"], [])

        # Re-checking at 15:12 does NOT duplicate notification for the same (noteId, itemIndex, dueAt)
        self.assertEqual(sched.check_once(), [])
        self.assertEqual(len(tray_events), 1)

        # Updating dueAt to 15:20 and locking the vault -> must NOT fire while vault is locked!
        self.api.todo_set_due(r_chk["noteId"], 0, "2026-12-06 15:20")
        self.assertTrue(self.api.lock_vault()["ok"])
        fake_now[0] = datetime(2026, 12, 6, 15, 25, 0)
        self.assertEqual(sched.check_once(), [])
        self.assertEqual(len(tray_events), 1)
        self.assertFalse(self.api.list_global_todos("all")["ok"])

        # Unlocking vault allows the rescheduled 15:20 reminder to fire once
        self.assertTrue(self.api.unlock_vault("TodoPass390")["ok"])
        fired2 = sched.check_once()
        self.assertEqual(len(fired2), 1)
        self.assertEqual(fired2[0]["dueAt"], "2026-12-06 15:20")
        self.assertEqual(len(tray_events), 2)

    def test_05_version_line_counts_pure_lf_and_minimalist_frontend_copy(self) -> None:
        self.assertEqual(runnote.__version__, "4.9.10")
        self.assertEqual((REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip(), "4.9.10")
        self.assertTrue(issubclass(RunNoteApi, TodoApiMixin))

        todo_domain = REPO_ROOT / "runnote" / "domains" / "todo_api.py"
        todo_lines = len(todo_domain.read_text(encoding="utf-8").splitlines())
        self.assertLess(todo_lines, 460, f"todo_api.py must be < 460 lines, got {todo_lines}")

        for df in sorted((REPO_ROOT / "runnote" / "domains").glob("*.py")):
            raw = df.read_bytes()
            self.assertNotIn(b"\r", raw, f"CR byte found in {df.name}")
            n_lines = len(raw.decode("utf-8").splitlines())
            self.assertLess(n_lines, 500, f"runnote/domains/{df.name} must be < 500 lines, got {n_lines}")

        checked_files = [
            REPO_ROOT / "VERSION",
            REPO_ROOT / "runnote" / "__init__.py",
            REPO_ROOT / "runnote" / "api.py",
            REPO_ROOT / "runnote" / "app.py",
            REPO_ROOT / "runnote" / "tray.py",
            REPO_ROOT / "runnote" / "vault_codec.py",
            REPO_ROOT / "runnote" / "domains" / "__init__.py",
            REPO_ROOT / "runnote" / "domains" / "notes_api.py",
            REPO_ROOT / "runnote" / "domains" / "todo_api.py",
            REPO_ROOT / "web" / "js" / "todo_board.js",
            REPO_ROOT / "web" / "js" / "app.js",
            REPO_ROOT / "web" / "js" / "bridge.js",
            REPO_ROOT / "web" / "js" / "editors" / "text-editor.js",
            REPO_ROOT / "web" / "styles" / "app.css",
            Path(__file__).resolve(),
        ]
        for fp in checked_files:
            self.assertTrue(fp.is_file(), f"Missing {fp}")
            raw = fp.read_bytes()
            self.assertNotIn(b"\r", raw, f"CRLF or bare CR found in {fp.name}")
            self.assertTrue(raw.endswith(b"\n"), f"Missing trailing LF in {fp.name}")

        board_src = (REPO_ROOT / "web" / "js" / "todo_board.js").read_text(encoding="utf-8")
        for label in ("待完成", "今日", "逾期", "已完成", "看板", "日历", "新增待办…", "设提醒", "上月", "下月"):
            self.assertIn(label, board_src)

        app_src = (REPO_ROOT / "web" / "js" / "app.js").read_text(encoding="utf-8")
        self.assertIn('data-action="open-todos"', app_src)
        self.assertIn("<span>待办</span>", app_src)

        bridge_src = (REPO_ROOT / "web" / "js" / "bridge.js").read_text(encoding="utf-8")
        for method in ("listGlobalTodos", "todoToggleItem", "todoSetDue", "todoQuickAdd", "todoPollDueAlerts"):
            self.assertIn(method, bridge_src)


if __name__ == "__main__":
    unittest.main()
