"""Regression suite for RunNote v3.4.0 inline Office documents (.docx / .xlsx / .pptx / .csv / .pdf)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from runnote.api import RunNoteApi
from runnote.office_codec import (
    DOCX_MIME,
    PPTX_MIME,
    XLSX_MIME,
    build_docx_bytes,
    build_office_bytes,
    build_pptx_bytes,
    build_xlsx_bytes,
    classify_doc_kind,
    create_blank_office_bytes,
    parse_office_bytes,
)
from runnote.qr_codec import _EXT_TO_MIME, _MIME_TO_EXT, collect_note_asset_ids
from runnote.vault import VaultManager
from runnote.vault_codec import extract_search_and_excerpt, html_to_markdown, markdown_to_html

REPO_ROOT = Path(__file__).resolve().parents[1]


class V340OfficeDocsTests(unittest.TestCase):
    def test_docx_roundtrip_headings_paragraphs_and_tables(self) -> None:
        md_like = "# 季度规划\n\n第一段说明文字。\n\n## 资源分配\n\n| 模块 | 负责人 |\n| --- | --- |\n| 桌面端 | 张三 |\n| 移动端 | 李四 |"
        raw = build_docx_bytes(md_like)
        parsed = parse_office_bytes(raw, "季度规划.docx", DOCX_MIME)
        self.assertTrue(parsed["editable"])
        self.assertEqual(parsed["docKind"], "doc")
        types = [b["type"] for b in parsed["blocks"]]
        self.assertIn("h1", types)
        self.assertIn("h2", types)
        self.assertIn("table", types)
        tbl = next(b for b in parsed["blocks"] if b["type"] == "table")
        self.assertEqual(tbl["rows"][0], ["模块", "负责人"])
        self.assertEqual(tbl["rows"][1], ["桌面端", "张三"])

    def test_xlsx_and_csv_multisheet_roundtrip(self) -> None:
        sheets = [
            {"name": "预算表", "rows": [["科目", "金额"], ["研发", "12500.5"], ["运维", "3200"]]},
            {"name": "排期", "rows": [["阶段", "状态"], ["v3.4", "已完成"]]},
        ]
        raw = build_xlsx_bytes(sheets)
        parsed = parse_office_bytes(raw, "财务预算.xlsx", XLSX_MIME)
        self.assertTrue(parsed["editable"])
        self.assertEqual(parsed["docKind"], "sheet")
        self.assertEqual(len(parsed["sheets"]), 2)
        self.assertEqual(parsed["sheets"][0]["name"], "预算表")
        self.assertEqual(parsed["sheets"][0]["rows"][1], ["研发", "12500.5"])
        self.assertEqual(parsed["sheets"][1]["rows"][1], ["v3.4", "已完成"])

        csv_raw, csv_mime, csv_name = build_office_bytes({"docKind": "sheet", "sheets": [sheets[0]]}, "导出.csv", "text/csv")
        self.assertEqual(csv_mime, "text/csv")
        parsed_csv = parse_office_bytes(csv_raw, csv_name, csv_mime)
        self.assertEqual(parsed_csv["sheets"][0]["rows"][2], ["运维", "3200"])

    def test_pptx_multislide_roundtrip(self) -> None:
        slides = [
            {"title": "项目总览", "body": "核心目标\n关键里程碑"},
            {"title": "架构演进", "body": "端到端加密\n四端实时同步"},
        ]
        raw = build_pptx_bytes(slides)
        parsed = parse_office_bytes(raw, "汇报演示.pptx", PPTX_MIME)
        self.assertTrue(parsed["editable"])
        self.assertEqual(parsed["docKind"], "ppt")
        self.assertEqual(len(parsed["slides"]), 2)
        self.assertEqual(parsed["slides"][0]["title"], "项目总览")
        self.assertIn("关键里程碑", parsed["slides"][0]["body"])
        self.assertEqual(parsed["slides"][1]["title"], "架构演进")

    def test_markdown_html_sync_and_api_edit_flow(self) -> None:
        for ext in (".docx", ".xlsx", ".pptx", ".csv", ".txt", ".md"):
            self.assertIn(ext, _EXT_TO_MIME)
            self.assertEqual(_MIME_TO_EXT[_EXT_TO_MIME[ext]], ext)

        md = "上文说明\n\n![文档](doc://doc-abc123)\n\n下文补充"
        html = markdown_to_html(md)
        self.assertIn('class="rn-doc-block"', html)
        self.assertIn('data-doc-id="doc-abc123"', html)
        md_back = html_to_markdown(html)
        self.assertIn("![文档](doc://doc-abc123)", md_back)

        with tempfile.TemporaryDirectory() as tmp:
            v = VaultManager(Path(tmp))
            v.init_vault("local", "")
            api = RunNoteApi(v)

            created = api.office_create_blank("sheet")
            self.assertTrue(created["ok"])
            aid1 = created["assetId"]
            self.assertEqual(created["docKind"], "sheet")

            parsed1 = api.office_parse_asset(aid1, created["fileName"], created["mime"])
            self.assertTrue(parsed1["ok"])
            self.assertTrue(parsed1["editable"])

            edited = api.office_save_edited(
                {"docKind": "sheet", "sheets": [{"name": "Sheet1", "rows": [["姓名", "得分"], ["王五", "98"]]}]},
                "成绩单.xlsx",
                created["mime"],
            )
            self.assertTrue(edited["ok"])
            aid2 = edited["assetId"]
            self.assertNotEqual(aid1, aid2)

            note_obj = {
                "id": "n-doc-1",
                "type": "text",
                "title": "会议材料",
                "content": {
                    "html": html,
                    "markdown": md,
                    "docAttachments": [
                        {
                            "id": "doc-abc123",
                            "assetId": aid2,
                            "fileName": "成绩单.xlsx",
                            "mime": edited["mime"],
                            "docKind": "sheet",
                            "sizeBytes": edited["sizeBytes"],
                        }
                    ],
                },
            }
            self.assertIn(aid2, collect_note_asset_ids(note_obj))
            search_txt, _ = extract_search_and_excerpt(note_obj)
            self.assertIn("成绩单.xlsx", search_txt)
            self.assertEqual(classify_doc_kind("周报.pptx", ""), "ppt")


if __name__ == "__main__":
    unittest.main()
