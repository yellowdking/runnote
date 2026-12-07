"""Regression suite for RunNote v3.4.0 inline Office documents (.docx / .xlsx / .pptx / .csv / .pdf)."""

from __future__ import annotations

import struct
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

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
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

    @staticmethod
    def _build_synthetic_ole2_ms_doc(ascii_part: str, unicode_part: str) -> bytes:
        # Build Clx in 1Table (< 4096 bytes -> exercises OLE2 mini-stream + MiniFAT!)
        cp0 = 0
        cp1 = len(ascii_part)
        cp2 = cp1 + len(unicode_part)

        # Place piece 0 at offset 2048 (compressed CP1252 -> fc = 2048 * 2 | 0x40000000)
        # Place piece 1 at offset 2560 (UTF-16LE -> fc = 2560)
        word_stream = bytearray(4608)
        struct.pack_into("<HH", word_stream, 0x00, 0xA5EC, 0x00C1)
        struct.pack_into("<H", word_stream, 0x0A, 0x0200)  # fWhichTblStm = 1 (1Table)
        # csw = 14 at 0x20 -> 0x3E; cslw = 22 at 0x3E -> lw_start = 0x40, ccpText at 0x4C
        struct.pack_into("<H", word_stream, 0x20, 14)
        struct.pack_into("<H", word_stream, 0x3E, 22)
        struct.pack_into("<i", word_stream, 0x4C, cp2)
        # cbRgFcLcb = 93 at 0x98 -> fclcb_start = 0x9A; fcClx/lcbClx at index 33 (0x1A2)
        struct.pack_into("<H", word_stream, 0x98, 93)

        b_ascii = ascii_part.encode("cp1252")
        word_stream[2048 : 2048 + len(b_ascii)] = b_ascii
        b_uni = unicode_part.encode("utf-16-le")
        word_stream[2560 : 2560 + len(b_uni)] = b_uni

        fc0 = (2048 * 2) | 0x40000000
        fc1 = 2560
        pcd0 = b"\x00\x00" + struct.pack("<I", fc0) + b"\x00\x00"
        pcd1 = b"\x00\x00" + struct.pack("<I", fc1) + b"\x00\x00"
        plc_pcd = struct.pack("<III", cp0, cp1, cp2) + pcd0 + pcd1
        clx = b"\x02" + struct.pack("<I", len(plc_pcd)) + plc_pcd
        tbl_stream = b"\x00" * 64 + clx
        struct.pack_into("<II", word_stream, 0x1A2, 64, len(clx))

        # Pack into 512-byte sector OLE2 CFB:
        # Sec 0: FAT
        # Sec 1: Directory (Root Entry, WordDocument, 1Table)
        # Sec 2: MiniFAT
        # Sec 3: MiniStream container (holds 1Table)
        # Sec 4..12: WordDocument (4608 bytes = 9 sectors)
        sec_size = 512
        mini_stream = tbl_stream.ljust(sec_size, b"\x00")
        n_mini_secs = (len(tbl_stream) + 63) // 64
        minifat = bytearray(sec_size)
        for m in range(n_mini_secs):
            nxt = (m + 1) if (m + 1 < n_mini_secs) else -2
            struct.pack_into("<i", minifat, m * 4, nxt)

        fat = [-1] * (sec_size // 4)
        fat[0] = -3  # FATSECT
        fat[1] = -2  # Dir end
        fat[2] = -2  # MiniFAT end
        fat[3] = -2  # MiniStream end
        for s in range(4, 13):
            fat[s] = (s + 1) if s < 12 else -2
        fat_bytes = struct.pack(f"<{len(fat)}i", *fat)

        def _dir_entry(name: str, obj_type: int, start_sec: int, size: int) -> bytes:
            ent = bytearray(128)
            nb = (name + "\x00").encode("utf-16-le")
            ent[0 : len(nb)] = nb
            struct.pack_into("<H", ent, 0x40, len(nb))
            ent[0x42] = obj_type
            ent[0x43] = 1
            struct.pack_into("<iii", ent, 0x44, -1, -1, 1 if obj_type == 5 else -1)
            struct.pack_into("<iI", ent, 0x74, start_sec, size)
            return bytes(ent)

        dir_sec = (
            _dir_entry("Root Entry", 5, 3, len(mini_stream))
            + _dir_entry("WordDocument", 2, 4, len(word_stream))
            + _dir_entry("1Table", 2, 0, len(tbl_stream))
            + bytes(128)
        )

        hdr = bytearray(sec_size)
        hdr[0:8] = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
        struct.pack_into("<HH", hdr, 0x18, 0x003E, 0x0003)
        struct.pack_into("<HH", hdr, 0x1C, 0xFFFE, 9)  # sector shift = 9 (512)
        struct.pack_into("<H", hdr, 0x20, 6)  # mini sector shift = 6 (64)
        struct.pack_into("<II", hdr, 0x2C, 1, 1)  # 1 FAT sec, dir at sec 1
        struct.pack_into("<I", hdr, 0x38, 4096)  # mini cutoff
        struct.pack_into("<iI", hdr, 0x3C, 2, 1)  # MiniFAT at sec 2, count 1
        struct.pack_into("<iI", hdr, 0x44, -2, 0)  # no extra DIFAT
        for k in range(109):
            struct.pack_into("<i", hdr, 0x4C + k * 4, 0 if k == 0 else -1)

        return bytes(hdr) + fat_bytes + dir_sec + bytes(minifat) + mini_stream + bytes(word_stream)

    def test_legacy_doc_ole2_rtf_xml_html_and_edit_upgrade(self) -> None:
        ole_doc = self._build_synthetic_ole2_ms_doc(
            "Quarterly Report\r",
            "项目说明：\x13 HYPERLINK \"https://example.com\" \x14官方文档\x15\r模块\x07状态\x07\x07内核\x07已上线\x07\x07收尾备注\r",
        )
        parsed = parse_office_bytes(ole_doc, "历史方案.doc", "application/msword")
        self.assertTrue(parsed["editable"])
        self.assertFalse(parsed.get("externalOnly", False))
        self.assertEqual(parsed["docKind"], "doc")
        self.assertIn("Quarterly Report", parsed["editableText"])
        self.assertIn("项目说明：官方文档", parsed["editableText"])
        self.assertNotIn("HYPERLINK", parsed["editableText"])
        self.assertIn("收尾备注", parsed["editableText"])
        tbl = next(b for b in parsed["blocks"] if b["type"] == "table")
        self.assertEqual(tbl["rows"], [["模块", "状态"], ["内核", "已上线"]])

        # Editing a legacy .doc upgrades cleanly to .docx
        upgraded_bytes, upgraded_mime, upgraded_name = build_office_bytes(
            {"docKind": "doc", "editableText": parsed["editableText"] + "\n\n新增批注"},
            "历史方案.doc",
            "application/msword",
        )
        self.assertEqual(upgraded_mime, DOCX_MIME)
        self.assertEqual(upgraded_name, "历史方案.docx")
        reparsed = parse_office_bytes(upgraded_bytes, upgraded_name, upgraded_mime)
        self.assertIn("新增批注", reparsed["editableText"])

        # RTF saved as .rtf or .doc (GBK hex + Unicode \uN + destination skip)
        rtf_bytes = (
            b"{\\rtf1\\ansi\\ansicpg936{\\fonttbl{\\f0 SimSun;}}"
            b"\\pard \\'d6\\'d0\\'ce\\'c4\\u27979?\\u35797?\\par Second line\\par}"
        )
        parsed_rtf = parse_office_bytes(rtf_bytes, "说明.doc", "application/msword")
        self.assertTrue(parsed_rtf["editable"])
        self.assertIn("中文测试", parsed_rtf["editableText"])
        self.assertIn("Second line", parsed_rtf["editableText"])
        self.assertNotIn("SimSun", parsed_rtf["editableText"])

        # Word 2003 XML saved as .doc
        wxml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<w:wordDocument xmlns:w="http://schemas.microsoft.com/office/word/2003/wordml">'
            "<w:body><w:p><w:r><w:t>XML 格式旧版文档</w:t></w:r></w:p></w:body></w:wordDocument>"
        ).encode("utf-8")
        parsed_wxml = parse_office_bytes(wxml, "导出通知.doc", "application/msword")
        self.assertTrue(parsed_wxml["editable"])
        self.assertIn("XML 格式旧版文档", parsed_wxml["editableText"])

        # HTML saved as .doc
        html_doc = "<html><head><style>body{font-size:12pt}</style></head><body><p>网页导出公文</p></body></html>".encode("utf-8")
        parsed_html = parse_office_bytes(html_doc, "审批单.doc", "application/msword")
        self.assertTrue(parsed_html["editable"])
        self.assertIn("网页导出公文", parsed_html["editableText"])
        self.assertNotIn("font-size", parsed_html["editableText"])


if __name__ == "__main__":
    unittest.main()
