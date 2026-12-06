"""Zero-dependency OOXML (.docx / .xlsx / .pptx), legacy .doc / .rtf & text/CSV codec for RunNote."""

from __future__ import annotations

import csv
import io
import os
import posixpath
import re
import zipfile
from pathlib import Path
from typing import Any
import xml.etree.ElementTree as ET

from .office_legacy import (
    _OLE2_MAGIC,
    _RTF_SKIP_DESTS,
    _decode_text_Auto,
    _encrypted_doc_result,
    _extract_ole2_streams,
    _parse_html_doc_bytes,
    _parse_ms_doc_ole2,
    _strip_word_fields_and_controls,
    _word_raw_text_to_doc_result,
    is_encrypted_ole2,
    parse_doc_legacy_with_hooks,
    parse_rtf_bytes,
)

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PPTX_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
DOC_LEGACY_MIME = "application/msword"
XLS_LEGACY_MIME = "application/vnd.ms-excel"
PPT_LEGACY_MIME = "application/vnd.ms-powerpoint"

OFFICE_EXT_TO_MIME: dict[str, str] = {
    ".docx": DOCX_MIME,
    ".doc": DOC_LEGACY_MIME,
    ".xlsx": XLSX_MIME,
    ".xls": XLS_LEGACY_MIME,
    ".csv": "text/csv",
    ".tsv": "text/tab-separated-values",
    ".pptx": PPTX_MIME,
    ".ppt": PPT_LEGACY_MIME,
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".rtf": "application/rtf",
    ".pdf": "application/pdf",
}

OFFICE_MIME_TO_EXT: dict[str, str] = {
    DOCX_MIME: ".docx",
    DOC_LEGACY_MIME: ".doc",
    XLSX_MIME: ".xlsx",
    XLS_LEGACY_MIME: ".xls",
    "text/csv": ".csv",
    "application/csv": ".csv",
    "text/tab-separated-values": ".tsv",
    PPTX_MIME: ".pptx",
    PPT_LEGACY_MIME: ".ppt",
    "text/plain": ".txt",
    "text/markdown": ".md",
    "application/rtf": ".rtf",
    "text/rtf": ".rtf",
    "application/pdf": ".pdf",
}

MAX_OFFICE_RAW_BYTES = 40 * 1024 * 1024
MAX_XML_UNCOMPRESSED_BYTES = 24 * 1024 * 1024
MAX_SHEET_ROWS = 2000
MAX_SHEET_COLS = 100

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_XL_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
_P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
_REL_DOC_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_REL_PKG_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"

_CELL_REF_RE = re.compile(r"^([A-Za-z]+)(\d+)$")


def normalize_doc_mime_and_ext(file_name: str = "", mime: str = "") -> tuple[str, str]:
    ext = Path(file_name or "").suffix.lower()
    clean_mime = (mime or "").split(";")[0].strip().lower()
    if ext in OFFICE_EXT_TO_MIME:
        return OFFICE_EXT_TO_MIME[ext], ext
    if clean_mime in OFFICE_MIME_TO_EXT:
        resolved_ext = OFFICE_MIME_TO_EXT[clean_mime]
        return clean_mime, resolved_ext
    return (clean_mime or "application/octet-stream"), (ext or ".bin")


def classify_doc_kind(file_name: str = "", mime: str = "") -> str:
    norm_mime, ext = normalize_doc_mime_and_ext(file_name, mime)
    if ext == ".pdf" or norm_mime == "application/pdf":
        return "pdf"
    if ext in (".xlsx", ".xls", ".csv", ".tsv") or "spreadsheet" in norm_mime or "excel" in norm_mime or norm_mime in ("text/csv", "text/tab-separated-values"):
        return "sheet"
    if ext in (".pptx", ".ppt") or "presentation" in norm_mime or "powerpoint" in norm_mime:
        return "ppt"
    return "doc"


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _safe_parse_xml(xml_bytes: bytes) -> ET.Element:
    if len(xml_bytes) > MAX_XML_UNCOMPRESSED_BYTES:
        raise ValueError("文档内容超出上限")
    head = xml_bytes[:4096].upper()
    if b"<!ENTITY" in head or b"<!DOCTYPE" in head:
        raise ValueError("不支持的文档 XML 声明")
    return ET.fromstring(xml_bytes)


def _open_ooxml_zip(raw_bytes: bytes) -> zipfile.ZipFile:
    try:
        return zipfile.ZipFile(io.BytesIO(raw_bytes), "r")
    except zipfile.BadZipFile as exc:
        raise ValueError("无效的文档格式") from exc


def _read_zip_entry(zf: zipfile.ZipFile, name: str) -> bytes | None:
    try:
        info = zf.getinfo(name)
    except KeyError:
        return None
    if info.file_size > MAX_XML_UNCOMPRESSED_BYTES:
        raise ValueError("文档单页数据过大")
    with zf.open(info) as fp:
        data = fp.read(MAX_XML_UNCOMPRESSED_BYTES + 1)
    if len(data) > MAX_XML_UNCOMPRESSED_BYTES:
        raise ValueError("文档单页数据过大")
    return data


def _col_letters_to_index(letters: str) -> int:
    idx = 0
    for ch in letters.upper():
        if "A" <= ch <= "Z":
            idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(0, idx - 1)


def _col_index_to_letters(index: int) -> str:
    n = max(0, int(index)) + 1
    chars: list[str] = []
    while n > 0:
        n, rem = divmod(n - 1, 26)
        chars.append(chr(ord("A") + rem))
    return "".join(reversed(chars))


def _xml_escape(val: str) -> str:
    clean = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(val or ""))
    return (
        clean.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


# ---------------------------------------------------------------------------
# DOCX Reader & Writer
# ---------------------------------------------------------------------------

def _extract_docx_p_text(p_el: ET.Element) -> tuple[str, str]:
    style_kind = "p"
    p_pr = p_el.find(f"{{{_W_NS}}}pPr")
    if p_pr is not None:
        p_style = p_pr.find(f"{{{_W_NS}}}pStyle")
        if p_style is not None:
            sval = (p_style.attrib.get(f"{{{_W_NS}}}val") or p_style.attrib.get("val") or "").lower()
            if sval in ("heading1", "1", "title", "标题1", "标题 1"):
                style_kind = "h1"
            elif sval in ("heading2", "2", "subtitle", "标题2", "标题 2"):
                style_kind = "h2"
            elif sval.startswith("heading"):
                style_kind = "h3"
    chunks: list[str] = []
    for elem in p_el.iter():
        lt = _local_tag(elem.tag)
        if lt == "t" and elem.text:
            chunks.append(elem.text)
        elif lt == "tab":
            chunks.append("\t")
        elif lt in ("br", "cr"):
            chunks.append("\n")
    return style_kind, "".join(chunks)


def _parse_word_xml_root(root: ET.Element, fmt: str = "docx") -> dict[str, Any]:
    body = None
    for el in root.iter():
        if _local_tag(el.tag) == "body":
            body = el
            break
    if body is None:
        body = root

    blocks: list[dict[str, Any]] = []
    edit_lines: list[str] = []

    def _extract_any_p(p_node: ET.Element) -> tuple[str, str]:
        style_kind = "p"
        for sub in p_node:
            if _local_tag(sub.tag) == "pPr":
                for pr_child in sub:
                    if _local_tag(pr_child.tag) == "pStyle":
                        sval = ""
                        for attr_k, attr_v in pr_child.attrib.items():
                            if _local_tag(attr_k) == "val":
                                sval = (attr_v or "").lower()
                                break
                        if sval in ("heading1", "1", "title", "标题1", "标题 1"):
                            style_kind = "h1"
                        elif sval in ("heading2", "2", "subtitle", "标题2", "标题 2"):
                            style_kind = "h2"
                        elif sval.startswith("heading"):
                            style_kind = "h3"
        chunks: list[str] = []
        for elem in p_node.iter():
            lt = _local_tag(elem.tag)
            if lt == "t" and elem.text:
                chunks.append(elem.text)
            elif lt == "tab":
                chunks.append("\t")
            elif lt in ("br", "cr"):
                chunks.append("\n")
        return style_kind, "".join(chunks)

    for child in list(body):
        lt = _local_tag(child.tag)
        if lt == "p":
            skind, txt = _extract_any_p(child)
            blocks.append({"type": skind, "text": txt})
            if skind == "h1":
                edit_lines.append(f"# {txt}".rstrip())
            elif skind == "h2":
                edit_lines.append(f"## {txt}".rstrip())
            elif skind == "h3":
                edit_lines.append(f"### {txt}".rstrip())
            else:
                edit_lines.append(txt)
        elif lt == "tbl":
            rows: list[list[str]] = []
            for tr in child.iter():
                if _local_tag(tr.tag) != "tr":
                    continue
                row_cells: list[str] = []
                for tc in list(tr):
                    if _local_tag(tc.tag) != "tc":
                        continue
                    cell_parts = [_extract_any_p(p)[1].strip() for p in list(tc) if _local_tag(p.tag) == "p"]
                    row_cells.append(" ".join(x for x in cell_parts if x))
                if row_cells:
                    rows.append(row_cells)
            if rows:
                col_n = max(len(r) for r in rows)
                norm_rows = [r + [""] * (col_n - len(r)) for r in rows]
                blocks.append({"type": "table", "rows": norm_rows})
                if edit_lines and edit_lines[-1] != "":
                    edit_lines.append("")
                hdr = [c.replace("|", "\\|") for c in norm_rows[0]]
                edit_lines.append("| " + " | ".join(hdr) + " |")
                edit_lines.append("| " + " | ".join(["---"] * col_n) + " |")
                for r in norm_rows[1:]:
                    edit_lines.append("| " + " | ".join(c.replace("|", "\\|") for r_c in [r] for c in r_c) + " |")
                edit_lines.append("")

    editable_text = "\n".join(edit_lines).strip()
    return {
        "docKind": "doc",
        "format": fmt,
        "editable": True,
        "blocks": blocks,
        "editableText": editable_text,
    }


def parse_docx_bytes(raw_bytes: bytes) -> dict[str, Any]:
    if is_encrypted_ole2(raw_bytes):
        return _encrypted_doc_result("doc", "docx")
    with _open_ooxml_zip(raw_bytes) as zf:
        doc_xml = _read_zip_entry(zf, "word/document.xml")
        if not doc_xml:
            raise ValueError("无效的 Word 文档")
    root = _safe_parse_xml(doc_xml)
    return _parse_word_xml_root(root, fmt="docx")


def parse_doc_legacy_bytes(raw_bytes: bytes) -> dict[str, Any]:
    return parse_doc_legacy_with_hooks(
        raw_bytes,
        parse_docx_fn=parse_docx_bytes,
        safe_parse_xml_fn=_safe_parse_xml,
        parse_word_xml_root_fn=_parse_word_xml_root,
    )


def _split_md_table_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    out: list[str] = []
    cur: list[str] = []
    i = 0
    while i < len(s):
        if s[i] == "\\" and i + 1 < len(s) and s[i + 1] == "|":
            cur.append("|")
            i += 2
            continue
        if s[i] == "|":
            out.append("".join(cur).strip())
            cur = []
            i += 1
            continue
        cur.append(s[i])
        i += 1
    out.append("".join(cur).strip())
    return out


def _is_md_table_sep(line: str) -> bool:
    s = line.strip()
    if "|" not in s or "-" not in s:
        return False
    cells = _split_md_table_row(s)
    return bool(cells) and all(bool(re.match(r"^:?-+:?$", c.strip())) for c in cells)


def build_docx_bytes(editable_text: str) -> bytes:
    lines = (editable_text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    body_xml_parts: list[str] = []
    idx = 0
    n = len(lines)

    def _p_xml(text: str, style: str = "") -> str:
        ppr = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
        if not text:
            return f"<w:p>{ppr}</w:p>"
        return f'<w:p>{ppr}<w:r><w:t xml:space="preserve">{_xml_escape(text)}</w:t></w:r></w:p>'

    while idx < n:
        line = lines[idx]
        stripped = line.strip()
        if "|" in stripped and idx + 1 < n and _is_md_table_sep(lines[idx + 1]):
            tbl_rows = [_split_md_table_row(stripped)]
            idx += 2
            while idx < n and "|" in lines[idx]:
                tbl_rows.append(_split_md_table_row(lines[idx]))
                idx += 1
            col_n = max(1, max(len(r) for r in tbl_rows))
            tr_xml: list[str] = []
            for r_i, row in enumerate(tbl_rows):
                padded = row + [""] * (col_n - len(row))
                tcs: list[str] = []
                for cell in padded[:col_n]:
                    rpr = "<w:rPr><w:b/></w:rPr>" if r_i == 0 else ""
                    tcs.append(
                        "<w:tc><w:tcPr><w:tcW w:w=\"2400\" w:type=\"dxa\"/></w:tcPr>"
                        f"<w:p><w:r>{rpr}<w:t xml:space=\"preserve\">{_xml_escape(cell)}</w:t></w:r></w:p></w:tc>"
                    )
                tr_xml.append("<w:tr>" + "".join(tcs) + "</w:tr>")
            body_xml_parts.append(
                "<w:tbl><w:tblPr><w:tblBorders>"
                "<w:top w:val=\"single\" w:sz=\"4\" w:space=\"0\" w:color=\"BFBFBF\"/>"
                "<w:left w:val=\"single\" w:sz=\"4\" w:space=\"0\" w:color=\"BFBFBF\"/>"
                "<w:bottom w:val=\"single\" w:sz=\"4\" w:space=\"0\" w:color=\"BFBFBF\"/>"
                "<w:right w:val=\"single\" w:sz=\"4\" w:space=\"0\" w:color=\"BFBFBF\"/>"
                "<w:insideH w:val=\"single\" w:sz=\"4\" w:space=\"0\" w:color=\"D9D9D9\"/>"
                "<w:insideV w:val=\"single\" w:sz=\"4\" w:space=\"0\" w:color=\"D9D9D9\"/>"
                "</w:tblBorders></w:tblPr>"
                + "".join(tr_xml)
                + "</w:tbl>"
            )
            continue

        if stripped.startswith("### "):
            body_xml_parts.append(_p_xml(stripped[4:].strip(), "Heading3"))
        elif stripped.startswith("## "):
            body_xml_parts.append(_p_xml(stripped[3:].strip(), "Heading2"))
        elif stripped.startswith("# "):
            body_xml_parts.append(_p_xml(stripped[2:].strip(), "Heading1"))
        else:
            body_xml_parts.append(_p_xml(line))
        idx += 1

    if not body_xml_parts:
        body_xml_parts.append("<w:p/>")

    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        f'<Override PartName="/word/document.xml" ContentType="{DOCX_MIME}.main+xml"/>'
        '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
        "</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{_REL_PKG_NS}">'
        f'<Relationship Id="rId1" Type="{_REL_DOC_NS}/officeDocument" Target="word/document.xml"/>'
        "</Relationships>"
    )
    doc_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{_REL_PKG_NS}">'
        f'<Relationship Id="rId1" Type="{_REL_DOC_NS}/styles" Target="styles.xml"/>'
        "</Relationships>"
    )
    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:styles xmlns:w="{_W_NS}">'
        '<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:rPr><w:b/><w:sz w:val="36"/></w:rPr></w:style>'
        '<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:rPr><w:b/><w:sz w:val="28"/></w:rPr></w:style>'
        '<w:style w:type="paragraph" w:styleId="Heading3"><w:name w:val="heading 3"/><w:rPr><w:b/><w:sz w:val="24"/></w:rPr></w:style>'
        "</w:styles>"
    )
    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{_W_NS}">'
        "<w:body>"
        + "".join(body_xml_parts)
        + '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440"/></w:sectPr>'
        "</w:body></w:document>"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("word/_rels/document.xml.rels", doc_rels)
        zf.writestr("word/styles.xml", styles_xml)
        zf.writestr("word/document.xml", document_xml)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# XLSX / CSV Reader & Writer
# ---------------------------------------------------------------------------

def parse_xlsx_bytes(raw_bytes: bytes) -> dict[str, Any]:
    if is_encrypted_ole2(raw_bytes):
        return _encrypted_doc_result("sheet", "xlsx")
    truncated = False
    with _open_ooxml_zip(raw_bytes) as zf:
        shared_strings: list[str] = []
        ss_raw = _read_zip_entry(zf, "xl/sharedStrings.xml")
        if ss_raw:
            ss_root = _safe_parse_xml(ss_raw)
            for si in ss_root.findall(f".//{{{_XL_NS}}}si"):
                parts = [t.text or "" for t in si.findall(f".//{{{_XL_NS}}}t")]
                shared_strings.append("".join(parts))

        rels_map: dict[str, str] = {}
        rels_raw = _read_zip_entry(zf, "xl/_rels/workbook.xml.rels")
        if rels_raw:
            rels_root = _safe_parse_xml(rels_raw)
            for rel in rels_root:
                rid = rel.attrib.get("Id") or ""
                tgt = (rel.attrib.get("Target") or "").lstrip("/")
                if rid and tgt:
                    if not tgt.startswith("xl/"):
                        tgt = posixpath.normpath(posixpath.join("xl", tgt))
                    rels_map[rid] = tgt

        sheet_Specs: list[tuple[str, str]] = []
        wb_raw = _read_zip_entry(zf, "xl/workbook.xml")
        if wb_raw:
            wb_root = _safe_parse_xml(wb_raw)
            for idx, sh in enumerate(wb_root.findall(f".//{{{_XL_NS}}}sheet"), 1):
                name = sh.attrib.get("name") or f"Sheet{idx}"
                rid = sh.attrib.get(f"{{{_REL_DOC_NS}}}id") or sh.attrib.get("id") or ""
                path = rels_map.get(rid) or f"xl/worksheets/sheet{idx}.xml"
                sheet_Specs.append((name, path))

        if not sheet_Specs:
            ws_names = sorted(n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
            sheet_Specs = [(f"Sheet{i + 1}", p) for i, p in enumerate(ws_names)]

        sheets_out: list[dict[str, Any]] = []
        for s_name, s_path in sheet_Specs:
            ws_raw = _read_zip_entry(zf, s_path)
            if not ws_raw:
                continue
            ws_root = _safe_parse_xml(ws_raw)
            grid_map: dict[tuple[int, int], str] = {}
            max_r = -1
            max_c = -1
            for r_idx_fallback, row_el in enumerate(ws_root.findall(f".//{{{_XL_NS}}}row")):
                r_num_str = row_el.attrib.get("r")
                r_idx = (int(r_num_str) - 1) if (r_num_str and r_num_str.isdigit()) else r_idx_fallback
                c_cursor = 0
                stop_rows = False
                for c_el in row_el.findall(f"./{{{_XL_NS}}}c"):
                    ref = c_el.attrib.get("r") or ""
                    m = _CELL_REF_RE.match(ref)
                    if m:
                        c_idx = _col_letters_to_index(m.group(1))
                        r_idx = int(m.group(2)) - 1
                        c_cursor = c_idx + 1
                    else:
                        c_idx = c_cursor
                        c_cursor += 1

                    ctype = c_el.attrib.get("t") or ""
                    val = ""
                    if ctype == "inlineStr":
                        val = "".join(t.text or "" for t in c_el.findall(f".//{{{_XL_NS}}}t"))
                    else:
                        v_el = c_el.find(f"./{{{_XL_NS}}}v")
                        raw_v = (v_el.text or "") if v_el is not None else ""
                        if ctype == "s":
                            try:
                                s_i = int(raw_v)
                                val = shared_strings[s_i] if 0 <= s_i < len(shared_strings) else raw_v
                            except ValueError:
                                val = raw_v
                        elif ctype == "b":
                            val = "TRUE" if raw_v == "1" else "FALSE"
                        else:
                            val = raw_v
                    if r_idx >= MAX_SHEET_ROWS:
                        if val != "":
                            truncated = True
                            max_r = max(max_r, MAX_SHEET_ROWS - 1)
                            stop_rows = True
                            break
                        continue
                    if c_idx >= MAX_SHEET_COLS:
                        if val != "":
                            truncated = True
                            max_c = max(max_c, MAX_SHEET_COLS - 1)
                        continue
                    if val != "" or (r_idx <= 60 and c_idx <= 20):
                        grid_map[(r_idx, c_idx)] = val
                        if val != "":
                            max_r = max(max_r, r_idx)
                            max_c = max(max_c, c_idx)
                if stop_rows:
                    break

            row_count = min(MAX_SHEET_ROWS, max(max_r + 1, 1))
            col_count = min(MAX_SHEET_COLS, max(max_c + 1, 1))
            rows_2d = [
                [grid_map.get((r, c), "") for c in range(col_count)]
                for r in range(row_count)
            ]
            sheets_out.append({"name": s_name, "rows": rows_2d})

    if not sheets_out:
        sheets_out.append({"name": "Sheet1", "rows": [[""]]})
    out: dict[str, Any] = {
        "docKind": "sheet",
        "format": "xlsx",
        "editable": not truncated,
        "sheets": sheets_out,
    }
    if truncated:
        out["truncated"] = True
    return out


def parse_delimited_bytes(raw_bytes: bytes, delimiter: str = ",", sheet_name: str = "Sheet1") -> dict[str, Any]:
    text = _decode_text_Auto(raw_bytes).replace("\r\n", "\n").replace("\r", "\n")
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows: list[list[str]] = []
    truncated = False
    for r in reader:
        if len(rows) >= MAX_SHEET_ROWS:
            truncated = True
            break
        if len(r) > MAX_SHEET_COLS:
            truncated = True
            rows.append(list(r[:MAX_SHEET_COLS]))
        else:
            rows.append(list(r))
    if not rows:
        rows = [[""]]
    col_n = min(MAX_SHEET_COLS, max(1, max(len(r) for r in rows)))
    norm_rows = [r[:col_n] + [""] * (col_n - len(r[:col_n])) for r in rows]
    out: dict[str, Any] = {
        "docKind": "sheet",
        "format": "tsv" if delimiter == "\t" else "csv",
        "editable": not truncated,
        "sheets": [{"name": sheet_name or "Sheet1", "rows": norm_rows}],
    }
    if truncated:
        out["truncated"] = True
    return out


def build_delimited_bytes(sheets: list[dict[str, Any]], delimiter: str = ",") -> bytes:
    rows = (sheets[0].get("rows") if sheets else None) or [[""]]
    sio = io.StringIO()
    writer = csv.writer(sio, delimiter=delimiter, lineterminator="\n")
    for r in rows:
        writer.writerow([str(c or "") for c in r])
    return sio.getvalue().encode("utf-8")


def build_xlsx_bytes(sheets: list[dict[str, Any]]) -> bytes:
    clean_sheets = sheets if sheets else [{"name": "Sheet1", "rows": [["", ""], ["", ""]]}]
    override_parts: list[str] = []
    wb_sheets_xml: list[str] = []
    wb_rels_xml: list[str] = []
    ws_files: list[tuple[str, str]] = []

    used_names: set[str] = set()
    for idx, sh in enumerate(clean_sheets, 1):
        raw_name = re.sub(r"[:\\/?*\[\]]", "_", str(sh.get("name") or f"Sheet{idx}").strip())[:31] or f"Sheet{idx}"
        name = raw_name
        suffix = 2
        while name.lower() in used_names:
            name = f"{raw_name[:27]}_{suffix}"
            suffix += 1
        used_names.add(name.lower())

        rid = f"rId{idx}"
        wb_sheets_xml.append(f'<sheet name="{_xml_escape(name)}" sheetId="{idx}" r:id="{rid}"/>')
        wb_rels_xml.append(f'<Relationship Id="{rid}" Type="{_REL_DOC_NS}/worksheet" Target="worksheets/sheet{idx}.xml"/>')
        override_parts.append(
            f'<Override PartName="/xl/worksheets/sheet{idx}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        )

        rows = sh.get("rows") or [[""]]
        row_xml_list: list[str] = []
        for r_i, row in enumerate(rows, 1):
            c_xml_list: list[str] = []
            for c_i, val in enumerate(row):
                sval = str(val if val is not None else "")
                if sval == "":
                    continue
                ref = f"{_col_index_to_letters(c_i)}{r_i}"
                if re.match(r"^-?(?:0|[1-9]\d*)(?:\.\d+)?$", sval):
                    c_xml_list.append(f'<c r="{ref}"><v>{sval}</v></c>')
                else:
                    c_xml_list.append(
                        f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{_xml_escape(sval)}</t></is></c>'
                    )
            if c_xml_list:
                row_xml_list.append(f'<row r="{r_i}">{"".join(c_xml_list)}</row>')

        ws_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<worksheet xmlns="{_XL_NS}"><sheetData>{"".join(row_xml_list)}</sheetData></worksheet>'
        )
        ws_files.append((f"xl/worksheets/sheet{idx}.xml", ws_xml))

    styles_rid = f"rId{len(clean_sheets) + 1}"
    wb_rels_xml.append(f'<Relationship Id="{styles_rid}" Type="{_REL_DOC_NS}/styles" Target="styles.xml"/>')
    override_parts.append(
        '<Override PartName="/xl/styles.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
    )

    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        f'<Override PartName="/xl/workbook.xml" ContentType="{XLSX_MIME}.main+xml"/>'
        + "".join(override_parts)
        + "</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{_REL_PKG_NS}">'
        f'<Relationship Id="rId1" Type="{_REL_DOC_NS}/officeDocument" Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<workbook xmlns="{_XL_NS}" xmlns:r="{_REL_DOC_NS}"><sheets>{"".join(wb_sheets_xml)}</sheets></workbook>'
    )
    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{_REL_PKG_NS}">{"".join(wb_rels_xml)}</Relationships>'
    )
    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<styleSheet xmlns="{_XL_NS}">'
        '<fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>'
        '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
        '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/></cellXfs>'
        "</styleSheet>"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        zf.writestr("xl/styles.xml", styles_xml)
        for path, xml_str in ws_files:
            zf.writestr(path, xml_str)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# PPTX Reader & Writer
# ---------------------------------------------------------------------------

def parse_pptx_bytes(raw_bytes: bytes) -> dict[str, Any]:
    if is_encrypted_ole2(raw_bytes):
        return _encrypted_doc_result("ppt", "pptx")
    with _open_ooxml_zip(raw_bytes) as zf:
        rels_map: dict[str, str] = {}
        rels_raw = _read_zip_entry(zf, "ppt/_rels/presentation.xml.rels")
        if rels_raw:
            rels_root = _safe_parse_xml(rels_raw)
            for rel in rels_root:
                rid = rel.attrib.get("Id") or ""
                tgt = (rel.attrib.get("Target") or "").lstrip("/")
                if rid and tgt:
                    if not tgt.startswith("ppt/"):
                        tgt = posixpath.normpath(posixpath.join("ppt", tgt))
                    rels_map[rid] = tgt

        slide_paths: list[str] = []
        pres_raw = _read_zip_entry(zf, "ppt/presentation.xml")
        if pres_raw:
            pres_root = _safe_parse_xml(pres_raw)
            for sld_id in pres_root.findall(f".//{{{_P_NS}}}sldId"):
                rid = sld_id.attrib.get(f"{{{_REL_DOC_NS}}}id") or sld_id.attrib.get("id") or ""
                if rid in rels_map:
                    slide_paths.append(rels_map[rid])

        if not slide_paths:
            def _slide_sort_key(p: str) -> int:
                m = re.search(r"slide(\d+)\.xml$", p)
                return int(m.group(1)) if m else 9999
            slide_paths = sorted(
                (n for n in zf.namelist() if re.match(r"^ppt/slides/slide\d+\.xml$", n)),
                key=_slide_sort_key,
            )

        slides_out: list[dict[str, Any]] = []
        for sp in slide_paths:
            s_raw = _read_zip_entry(zf, sp)
            if not s_raw:
                continue
            s_root = _safe_parse_xml(s_raw)
            title_text = ""
            body_paras: list[str] = []

            for sp_el in s_root.findall(f".//{{{_P_NS}}}sp"):
                is_title = False
                ph = sp_el.find(f".//{{{_P_NS}}}ph")
                if ph is not None:
                    ph_type = (ph.attrib.get("type") or "").lower()
                    if ph_type in ("title", "ctrtitle"):
                        is_title = True

                shape_lines: list[str] = []
                for a_p in sp_el.findall(f".//{{{_A_NS}}}p"):
                    runs = [t.text or "" for t in a_p.findall(f".//{{{_A_NS}}}t")]
                    line_str = "".join(runs).strip()
                    if line_str:
                        shape_lines.append(line_str)

                if not shape_lines:
                    continue
                if is_title and not title_text:
                    title_text = " ".join(shape_lines)
                else:
                    body_paras.extend(shape_lines)

            if not title_text and body_paras:
                title_text = body_paras.pop(0)

            slides_out.append({
                "title": title_text,
                "body": "\n".join(body_paras),
            })

    if not slides_out:
        slides_out.append({"title": "", "body": ""})
    return {
        "docKind": "ppt",
        "format": "pptx",
        "editable": True,
        "slides": slides_out,
    }


def _build_pptx_slide_xml(title: str, body: str) -> str:
    body_lines = [ln for ln in (body or "").replace("\r\n", "\n").split("\n")]
    if not body_lines:
        body_lines = [""]
    body_a_ps = "".join(
        f'<a:p><a:r><a:rPr lang="zh-CN" sz="2000" dirty="0"/><a:t>{_xml_escape(ln)}</a:t></a:r></a:p>'
        for ln in body_lines
    )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<p:sld xmlns:a="{_A_NS}" xmlns:r="{_REL_DOC_NS}" xmlns:p="{_P_NS}">'
        "<p:cSld><p:spTree>"
        '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
        "<p:sp>"
        '<p:nvSpPr><p:cNvPr id="2" name="Title 1"/><p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr><p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr>'
        '<p:spPr><a:xfrm><a:off x="838200" y="548640"/><a:ext cx="10515600" cy="1143000"/></a:xfrm></p:spPr>'
        "<p:txBody><a:bodyPr/><a:lstStyle/>"
        f'<a:p><a:r><a:rPr lang="zh-CN" sz="3200" b="1" dirty="0"/><a:t>{_xml_escape(title)}</a:t></a:r></a:p>'
        "</p:txBody></p:sp>"
        "<p:sp>"
        '<p:nvSpPr><p:cNvPr id="3" name="Content 2"/><p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr><p:nvPr><p:ph idx="1"/></p:nvPr></p:nvSpPr>'
        '<p:spPr><a:xfrm><a:off x="838200" y="1920240"/><a:ext cx="10515600" cy="4343400"/></a:xfrm></p:spPr>'
        f"<p:txBody><a:bodyPr/><a:lstStyle/>{body_a_ps}</p:txBody></p:sp>"
        "</p:spTree></p:cSld>"
        '<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>'
        "</p:sld>"
    )


def build_pptx_bytes(slides: list[dict[str, Any]]) -> bytes:
    clean_slides = slides if slides else [{"title": "演示标题", "body": ""}]
    override_parts: list[str] = [
        f'<Override PartName="/ppt/presentation.xml" ContentType="{PPTX_MIME}.main+xml"/>',
        '<Override PartName="/ppt/slideMasters/slideMaster1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideMaster+xml"/>',
        '<Override PartName="/ppt/slideLayouts/slideLayout1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"/>',
        '<Override PartName="/ppt/theme/theme1.xml" ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/>',
    ]
    pres_rels: list[str] = [
        f'<Relationship Id="rId1" Type="{_REL_DOC_NS}/slideMaster" Target="slideMasters/slideMaster1.xml"/>',
        f'<Relationship Id="rId2" Type="{_REL_DOC_NS}/theme" Target="theme/theme1.xml"/>',
    ]
    sld_ids_xml: list[str] = []
    slide_files: list[tuple[str, str]] = []

    slide_rel_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{_REL_PKG_NS}">'
        f'<Relationship Id="rId1" Type="{_REL_DOC_NS}/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>'
        "</Relationships>"
    )

    for idx, sld in enumerate(clean_slides, 1):
        rid = f"rId{idx + 2}"
        sld_id_num = 255 + idx
        sld_ids_xml.append(f'<p:sldId id="{sld_id_num}" r:id="{rid}"/>')
        pres_rels.append(f'<Relationship Id="{rid}" Type="{_REL_DOC_NS}/slide" Target="slides/slide{idx}.xml"/>')
        override_parts.append(
            f'<Override PartName="/ppt/slides/slide{idx}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
        )
        slide_files.append((f"ppt/slides/slide{idx}.xml", _build_pptx_slide_xml(str(sld.get("title") or ""), str(sld.get("body") or ""))))
        slide_files.append((f"ppt/slides/_rels/slide{idx}.xml.rels", slide_rel_xml))

    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        + "".join(override_parts)
        + "</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{_REL_PKG_NS}">'
        f'<Relationship Id="rId1" Type="{_REL_DOC_NS}/officeDocument" Target="ppt/presentation.xml"/>'
        "</Relationships>"
    )
    presentation_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<p:presentation xmlns:a="{_A_NS}" xmlns:r="{_REL_DOC_NS}" xmlns:p="{_P_NS}">'
        '<p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst>'
        f'<p:sldIdLst>{"".join(sld_ids_xml)}</p:sldIdLst>'
        '<p:sldSz cx="12192000" cy="6858000" type="screen16x9"/>'
        '<p:notesSz cx="6858000" cy="9144000"/>'
        "</p:presentation>"
    )
    pres_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{_REL_PKG_NS}">{"".join(pres_rels)}</Relationships>'
    )
    slide_master_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<p:sldMaster xmlns:a="{_A_NS}" xmlns:r="{_REL_DOC_NS}" xmlns:p="{_P_NS}">'
        '<p:cSld><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
        '</p:spTree></p:cSld>'
        '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>'
        '<p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/></p:sldLayoutIdLst>'
        "</p:sldMaster>"
    )
    slide_master_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{_REL_PKG_NS}">'
        f'<Relationship Id="rId1" Type="{_REL_DOC_NS}/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>'
        f'<Relationship Id="rId2" Type="{_REL_DOC_NS}/theme" Target="../theme/theme1.xml"/>'
        "</Relationships>"
    )
    slide_layout_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<p:sldLayout xmlns:a="{_A_NS}" xmlns:r="{_REL_DOC_NS}" xmlns:p="{_P_NS}" type="titleAndObj" preserve="1">'
        '<p:cSld name="Title and Content"><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
        '</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sldLayout>'
    )
    slide_layout_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{_REL_PKG_NS}">'
        f'<Relationship Id="rId1" Type="{_REL_DOC_NS}/slideMaster" Target="../slideMasters/slideMaster1.xml"/>'
        "</Relationships>"
    )
    theme_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<a:theme xmlns:a="{_A_NS}" name="RunNote">'
        '<a:themeElements>'
        '<a:clrScheme name="RunNote">'
        '<a:dk1><a:srgbClr val="232B27"/></a:dk1><a:lt1><a:srgbClr val="FFFFFF"/></a:lt1>'
        '<a:dk2><a:srgbClr val="3D4B44"/></a:dk2><a:lt2><a:srgbClr val="F4F2EC"/></a:lt2>'
        '<a:accent1><a:srgbClr val="4B8B78"/></a:accent1><a:accent2><a:srgbClr val="3B7DD8"/></a:accent2>'
        '<a:accent3><a:srgbClr val="E08A2E"/></a:accent3><a:accent4><a:srgbClr val="D94B4B"/></a:accent4>'
        '<a:accent5><a:srgbClr val="7B61FF"/></a:accent5><a:accent6><a:srgbClr val="2A9D8F"/></a:accent6>'
        '<a:hlink><a:srgbClr val="3B7DD8"/></a:hlink><a:folHlink><a:srgbClr val="6C757D"/></a:folHlink>'
        "</a:clrScheme>"
        '<a:fontScheme name="RunNote"><a:majorFont><a:latin typeface="Calibri"/><a:ea typeface="PingFang SC"/><a:cs typeface=""/></a:majorFont>'
        '<a:minorFont><a:latin typeface="Calibri"/><a:ea typeface="PingFang SC"/><a:cs typeface=""/></a:minorFont></a:fontScheme>'
        '<a:fmtScheme name="RunNote"><a:fillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:fillStyleLst>'
        '<a:lnStyleLst><a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln><a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln><a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln></a:lnStyleLst>'
        '<a:effectStyleLst><a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst/></a:effectStyle></a:effectStyleLst>'
        '<a:bgFillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:bgFillStyleLst></a:fmtScheme>'
        "</a:themeElements></a:theme>"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("ppt/presentation.xml", presentation_xml)
        zf.writestr("ppt/_rels/presentation.xml.rels", pres_rels_xml)
        zf.writestr("ppt/slideMasters/slideMaster1.xml", slide_master_xml)
        zf.writestr("ppt/slideMasters/_rels/slideMaster1.xml.rels", slide_master_rels)
        zf.writestr("ppt/slideLayouts/slideLayout1.xml", slide_layout_xml)
        zf.writestr("ppt/slideLayouts/_rels/slideLayout1.xml.rels", slide_layout_rels)
        zf.writestr("ppt/theme/theme1.xml", theme_xml)
        for path, xml_str in slide_files:
            zf.writestr(path, xml_str)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# PDF Metadata & Embedded Text Extractor
# ---------------------------------------------------------------------------

def extract_pdf_metadata_and_text(raw_bytes: bytes, max_chars: int = 12000) -> dict[str, Any]:
    if not raw_bytes or not bytes(raw_bytes[:5]).startswith(b"%PDF-"):
        raise ValueError("无效的 PDF 文件")
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(raw_bytes)
    try:
        page_count = len(doc)
        if page_count <= 0:
            raise ValueError("PDF 无有效页面")
        chunks: list[str] = []
        used = 0
        for idx in range(page_count):
            if used >= max_chars:
                break
            page = doc[idx]
            try:
                tp = page.get_textpage()
                try:
                    txt = (tp.get_text_bounded() or "").replace("\r\n", "\n").replace("\r", "\n").strip()
                finally:
                    tp.close()
            finally:
                page.close()
            if txt:
                part = txt[: max_chars - used]
                chunks.append(part)
                used += len(part)
        return {
            "pageCount": page_count,
            "previewText": "\n\n".join(chunks).strip(),
        }
    finally:
        doc.close()


# ---------------------------------------------------------------------------
# Unified Dispatchers
# ---------------------------------------------------------------------------

def parse_office_bytes(raw_bytes: bytes, file_name: str = "", mime: str = "") -> dict[str, Any]:
    if len(raw_bytes) > MAX_OFFICE_RAW_BYTES:
        raise ValueError("文档体积超出上限")
    norm_mime, ext = normalize_doc_mime_and_ext(file_name, mime)
    kind = classify_doc_kind(file_name, norm_mime)

    if is_encrypted_ole2(raw_bytes):
        res = _encrypted_doc_result(kind, ext.lstrip(".") or kind)
    elif ext == ".docx":
        res = parse_docx_bytes(raw_bytes)
    elif ext == ".doc":
        res = parse_doc_legacy_bytes(raw_bytes)
    elif ext == ".rtf":
        res = parse_rtf_bytes(raw_bytes)
    elif ext == ".xlsx":
        res = parse_xlsx_bytes(raw_bytes)
    elif ext in (".csv", ".tsv"):
        stem = Path(file_name or "Sheet1").stem or "Sheet1"
        res = parse_delimited_bytes(raw_bytes, delimiter="\t" if ext == ".tsv" else ",", sheet_name=stem)
    elif ext == ".pptx":
        res = parse_pptx_bytes(raw_bytes)
    elif ext in (".txt", ".md"):
        txt = _decode_text_Auto(raw_bytes).replace("\r\n", "\n").replace("\r", "\n")
        blocks = [{"type": "p", "text": ln} for ln in txt.split("\n")]
        res = {
            "docKind": "doc",
            "format": ext.lstrip("."),
            "editable": True,
            "blocks": blocks,
            "editableText": txt,
        }
    elif kind == "pdf":
        pdf_meta = extract_pdf_metadata_and_text(raw_bytes)
        res = {
            "docKind": "pdf",
            "kind": "pdf",
            "format": "pdf",
            "editable": False,
            "pageCount": pdf_meta["pageCount"],
            "previewText": pdf_meta["previewText"],
        }
    else:
        res = {
            "docKind": kind,
            "format": ext.lstrip(".") or "bin",
            "editable": False,
            "externalOnly": True,
        }

    res["fileName"] = os.path.basename(file_name or f"文档{ext}")
    res["mime"] = norm_mime
    res["sizeBytes"] = len(raw_bytes)
    res["fileSize"] = len(raw_bytes)
    return res


def build_office_bytes(payload: dict[str, Any], file_name: str = "", mime: str = "") -> tuple[bytes, str, str]:
    norm_mime, ext = normalize_doc_mime_and_ext(file_name, mime)
    kind = str(payload.get("docKind") or classify_doc_kind(file_name, norm_mime))

    if ext in (".txt", ".md"):
        txt = str(payload.get("editableText") or "")
        return txt.encode("utf-8"), norm_mime, file_name or f"文档{ext}"
    if ext == ".csv":
        raw = build_delimited_bytes(payload.get("sheets") or [], delimiter=",")
        return raw, "text/csv", file_name or "表格.csv"
    if ext == ".tsv":
        raw = build_delimited_bytes(payload.get("sheets") or [], delimiter="\t")
        return raw, "text/tab-separated-values", file_name or "表格.tsv"
    if kind == "sheet" or ext == ".xlsx":
        raw = build_xlsx_bytes(payload.get("sheets") or [])
        out_name = file_name if file_name.lower().endswith(".xlsx") else (Path(file_name or "未命名表格").stem + ".xlsx")
        return raw, XLSX_MIME, out_name
    if kind == "ppt" or ext == ".pptx":
        raw = build_pptx_bytes(payload.get("slides") or [])
        out_name = file_name if file_name.lower().endswith(".pptx") else (Path(file_name or "未命名演示").stem + ".pptx")
        return raw, PPTX_MIME, out_name

    raw = build_docx_bytes(str(payload.get("editableText") or ""))
    out_name = file_name if file_name.lower().endswith(".docx") else (Path(file_name or "未命名文档").stem + ".docx")
    return raw, DOCX_MIME, out_name


def create_blank_office_bytes(kind: str) -> tuple[bytes, str, str, str]:
    k = (kind or "doc").strip().lower()
    if k == "sheet":
        raw = build_xlsx_bytes([{"name": "Sheet1", "rows": [["列 1", "列 2", "列 3"], ["", "", ""], ["", "", ""]]}])
        return raw, "未命名表格.xlsx", XLSX_MIME, "sheet"
    if k == "ppt":
        raw = build_pptx_bytes([{"title": "演示标题", "body": "要点一\n要点二"}])
        return raw, "未命名演示.pptx", PPTX_MIME, "ppt"
    raw = build_docx_bytes("# 文档标题\n\n在此输入正文内容")
    return raw, "未命名文档.docx", DOCX_MIME, "doc"
