"""Zero-dependency OOXML (.docx / .xlsx / .pptx), legacy .doc / .rtf & text/CSV codec for RunNote."""

from __future__ import annotations

import csv
import html as _html_mod
import io
import os
import posixpath
import quopri
import re
import struct
import zipfile
from pathlib import Path
from typing import Any
import xml.etree.ElementTree as ET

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
    "application/pdf": "application/pdf",
}
OFFICE_MIME_TO_EXT["application/pdf"] = ".pdf"

MAX_OFFICE_RAW_BYTES = 40 * 1024 * 1024
MAX_XML_UNCOMPRESSED_BYTES = 24 * 1024 * 1024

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


def _read_zip_entry(zf: zipfile.ZipFile, name: str) -> bytes | None:
    try:
        info = zf.getinfo(name)
    except KeyError:
        return None
    if info.file_size > MAX_XML_UNCOMPRESSED_BYTES:
        raise ValueError("文档单页数据过大")
    return zf.read(name)


def _decode_text_Auto(raw_bytes: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "utf-16", "gb18030"):
        try:
            return raw_bytes.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("utf-8", errors="replace")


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
    with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
        doc_xml = _read_zip_entry(zf, "word/document.xml")
        if not doc_xml:
            raise ValueError("无效的 Word 文档")
    root = _safe_parse_xml(doc_xml)
    return _parse_word_xml_root(root, fmt="docx")


# ---------------------------------------------------------------------------
# Legacy MS-DOC (OLE2 Word 97-2003 / Word 6-95 / RTF / WordXML / HTML) Reader
# ---------------------------------------------------------------------------

_OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_RTF_SKIP_DESTS = frozenset({
    "fonttbl", "colortbl", "stylesheet", "info", "pict", "object",
    "header", "footer", "headerl", "headerr", "headerf", "footerl", "footerr", "footerf",
    "ftnsep", "ftnsepc", "aftnsep", "aftnsepc", "shpinst", "themedata",
    "colorschememapping", "latentstyles", "datastore", "xmlopen", "mmathPr",
})


def _strip_word_fields_and_controls(raw_text: str) -> str:
    # Handle Word fields: \x13 (begin) ... \x14 (sep) visible \x15 (end)
    out: list[str] = []
    field_depth = 0
    in_result: list[bool] = []
    for ch in raw_text:
        code = ord(ch)
        if code == 0x13:
            field_depth += 1
            in_result.append(False)
            continue
        if code == 0x14:
            if in_result:
                in_result[-1] = True
            continue
        if code == 0x15:
            if in_result:
                in_result.pop()
            if field_depth > 0:
                field_depth -= 1
            continue
        if field_depth > 0 and not all(in_result):
            continue
        if code == 0x1E:
            out.append("-")
        elif code in (0x0B, 0x0C):
            out.append("\n")
        elif code in (0x07, 0x09, 0x0A, 0x0D) or code >= 0x20:
            if code != 0xFFFC and code != 0xFFFD:
                out.append(ch)
    return "".join(out)


def _word_raw_text_to_doc_result(raw_text: str, fmt: str = "doc") -> dict[str, Any]:
    cleaned = _strip_word_fields_and_controls(raw_text).replace("\r\n", "\r").replace("\n", "\r")
    blocks: list[dict[str, Any]] = []
    edit_lines: list[str] = []

    def _emit_paragraph(p_str: str) -> None:
        s = p_str.strip("\x00")
        blocks.append({"type": "p", "text": s})
        edit_lines.append(s)

    def _emit_table(rows: list[list[str]]) -> None:
        if not rows:
            return
        col_n = max(1, max(len(r) for r in rows))
        norm_rows = [r + [""] * (col_n - len(r)) for r in rows]
        blocks.append({"type": "table", "rows": norm_rows})
        if edit_lines and edit_lines[-1] != "":
            edit_lines.append("")
        hdr = [c.replace("|", "\\|") for c in norm_rows[0]]
        edit_lines.append("| " + " | ".join(hdr) + " |")
        edit_lines.append("| " + " | ".join(["---"] * col_n) + " |")
        for r in norm_rows[1:]:
            edit_lines.append("| " + " | ".join(c.replace("|", "\\|") for c in r) + " |")
        edit_lines.append("")

    pos = 0
    total = len(cleaned)
    while pos < total:
        next_cell = cleaned.find("\x07", pos)
        if next_cell < 0:
            rem = cleaned[pos:]
            for ln in rem.split("\r"):
                _emit_paragraph(ln)
            break

        last_cr = cleaned.rfind("\r", pos, next_cell)
        if last_cr >= pos:
            prefix = cleaned[pos:last_cr]
            for ln in prefix.split("\r"):
                _emit_paragraph(ln)
            pos = last_cr + 1

        # Collect contiguous table rows ending with \x07\x07 (or \r\x07)
        tbl_rows: list[list[str]] = []
        while pos < total:
            c_idx = cleaned.find("\x07", pos)
            if c_idx < 0:
                break
            r_idx = cleaned.find("\r", pos)
            if 0 <= r_idx < c_idx:
                # Regular paragraph before next table
                break
            row_end = cleaned.find("\x07\x07", pos)
            if row_end < 0:
                # Single trailing \x07 without double marker
                cell_val = cleaned[pos:c_idx].replace("\r", " ").strip()
                if cell_val:
                    tbl_rows.append([cell_val])
                pos = c_idx + 1
                break
            row_chunk = cleaned[pos:row_end]
            cells = [c.replace("\r", " ").strip() for c in row_chunk.split("\x07")]
            tbl_rows.append(cells)
            pos = row_end + 2
            while pos < total and cleaned[pos] == "\r":
                # Skip lone \r immediately following row end if another row follows
                peek_c = cleaned.find("\x07", pos + 1)
                peek_r = cleaned.find("\r", pos + 1)
                if peek_c >= 0 and (peek_r < 0 or peek_c < peek_r):
                    pos += 1
                else:
                    pos += 1
                    break
        if tbl_rows:
            _emit_table(tbl_rows)

    while blocks and blocks[-1].get("type") == "p" and not blocks[-1].get("text"):
        blocks.pop()
    editable_text = "\n".join(edit_lines).strip()
    return {
        "docKind": "doc",
        "format": fmt,
        "editable": True,
        "blocks": blocks,
        "editableText": editable_text,
    }


def parse_rtf_bytes(raw_bytes: bytes) -> dict[str, Any]:
    m_cpg = re.search(rb"\\ansicpg(\d+)", raw_bytes[:1024])
    cpg = int(m_cpg.group(1)) if m_cpg else 936
    cpg_map = {936: "gb18030", 950: "big5", 932: "cp932", 949: "cp949", 65001: "utf-8", 1252: "cp1252"}
    byte_enc = cpg_map.get(cpg, "gb18030")

    text_src = raw_bytes.decode("latin1")
    out: list[str] = []
    hex_buf = bytearray()

    def _flush_hex() -> None:
        if not hex_buf:
            return
        b_data = bytes(hex_buf)
        hex_buf.clear()
        for enc in (byte_enc, "gb18030", "utf-8", "cp1252"):
            try:
                out.append(b_data.decode(enc))
                return
            except UnicodeDecodeError:
                continue
        out.append(b_data.decode("latin1", errors="replace"))

    # Stack items: [uc_skip, ignore_flag]
    stack: list[list[Any]] = [[1, False]]
    i = 0
    n = len(text_src)
    skip_chars = 0

    while i < n:
        ch = text_src[i]
        if ch == "{":
            _flush_hex()
            cur = stack[-1]
            stack.append([cur[0], cur[1]])
            i += 1
            continue
        if ch == "}":
            _flush_hex()
            if len(stack) > 1:
                stack.pop()
            i += 1
            continue
        if ch in ("\r", "\n"):
            i += 1
            continue

        ignoring = bool(stack[-1][1])

        if ch == "\\":
            if i + 1 >= n:
                break
            nxt = text_src[i + 1]
            if nxt == "*":
                _flush_hex()
                stack[-1][1] = True
                i += 2
                continue
            if nxt in ("\\", "{", "}"):
                _flush_hex()
                if skip_chars > 0:
                    skip_chars -= 1
                elif not ignoring:
                    out.append(nxt)
                i += 2
                continue
            if nxt == "'":
                hex_str = text_src[i + 2 : i + 4]
                if len(hex_str) == 2 and all(c in "0123456789abcdefABCDEF" for c in hex_str):
                    if skip_chars > 0:
                        skip_chars -= 1
                    elif not ignoring:
                        hex_buf.append(int(hex_str, 16))
                    i += 4
                    continue
                i += 2
                continue
            if nxt == "~":
                _flush_hex()
                if not ignoring:
                    out.append(" ")
                i += 2
                continue
            if nxt in ("-", "_"):
                _flush_hex()
                if not ignoring and nxt == "_":
                    out.append("-")
                i += 2
                continue

            # Parse control word + optional signed numeric parameter
            j = i + 1
            while j < n and text_src[j].isalpha():
                j += 1
            word = text_src[i + 1 : j]
            k = j
            if k < n and text_src[k] == "-":
                k += 1
            while k < n and text_src[k].isdigit():
                k += 1
            num_str = text_src[j:k]
            if k < n and text_src[k] == " ":
                k += 1

            if word != "u":
                _flush_hex()

            if word in _RTF_SKIP_DESTS:
                stack[-1][1] = True
            elif word == "uc" and num_str.lstrip("-").isdigit():
                stack[-1][0] = max(0, int(num_str))
            elif word == "u" and num_str.lstrip("-").isdigit():
                _flush_hex()
                if not ignoring:
                    code_val = int(num_str)
                    if code_val < 0:
                        code_val += 65536
                    if 0 <= code_val <= 0x10FFFF:
                        out.append(chr(code_val))
                skip_chars = int(stack[-1][0])
            elif not ignoring:
                if word in ("par", "line", "sect", "page"):
                    out.append("\r")
                elif word == "tab":
                    out.append("\t")
                elif word in ("cell", "nestcell"):
                    out.append("\x07")
                elif word in ("row", "nestrow"):
                    out.append("\x07")
                elif word in ("emdash", "endash"):
                    out.append("—" if word == "emdash" else "–")
                elif word in ("lquote", "rquote"):
                    out.append("‘" if word == "lquote" else "’")
                elif word in ("ldblquote", "rdblquote"):
                    out.append("“" if word == "ldblquote" else "”")
                elif word == "bullet":
                    out.append("•")
            i = k
            continue

        _flush_hex()
        if skip_chars > 0:
            skip_chars -= 1
        elif not ignoring:
            out.append(ch)
        i += 1

    _flush_hex()
    joined = "".join(out).encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    return _word_raw_text_to_doc_result(joined, fmt="rtf")


def _extract_ole2_streams(raw: bytes) -> dict[str, bytes]:
    if len(raw) < 512 or raw[:8] != _OLE2_MAGIC:
        raise ValueError("不是有效的 OLE2 文档")
    sector_shift = struct.unpack_from("<H", raw, 0x1E)[0]
    mini_shift = struct.unpack_from("<H", raw, 0x20)[0]
    if not (7 <= sector_shift <= 16) or not (4 <= mini_shift <= 12):
        raise ValueError("OLE2 扇区参数异常")
    sector_size = 1 << sector_shift
    mini_sector_size = 1 << mini_shift

    first_dir_sec = struct.unpack_from("<i", raw, 0x30)[0]
    mini_cutoff = struct.unpack_from("<I", raw, 0x38)[0] or 4096
    first_minifat_sec = struct.unpack_from("<i", raw, 0x3C)[0]
    num_minifat_secs = struct.unpack_from("<I", raw, 0x40)[0]
    first_difat_sec = struct.unpack_from("<i", raw, 0x44)[0]
    num_difat_secs = struct.unpack_from("<I", raw, 0x48)[0]

    def _sec_bytes(sec_id: int) -> bytes:
        if sec_id < 0:
            return b""
        off = (sec_id + 1) * sector_size
        if off < 0 or off >= len(raw):
            return b""
        return raw[off : min(len(raw), off + sector_size)]

    difat: list[int] = []
    for pos in range(0x4C, 0x200, 4):
        sid = struct.unpack_from("<i", raw, pos)[0]
        if sid >= 0:
            difat.append(sid)

    cur_difat = first_difat_sec
    steps = 0
    per_difat = (sector_size // 4) - 1
    while cur_difat >= 0 and steps < min(num_difat_secs + 4, 4096):
        blk = _sec_bytes(cur_difat)
        if len(blk) < sector_size:
            break
        for idx in range(per_difat):
            sid = struct.unpack_from("<i", blk, idx * 4)[0]
            if sid >= 0:
                difat.append(sid)
        cur_difat = struct.unpack_from("<i", blk, per_difat * 4)[0]
        steps += 1

    fat: list[int] = []
    ints_per_sec = sector_size // 4
    for f_sid in difat:
        blk = _sec_bytes(f_sid)
        if len(blk) < 4:
            continue
        cnt = len(blk) // 4
        fat.extend(struct.unpack_from(f"<{cnt}i", blk, 0))
        if len(fat) * 4 > MAX_OFFICE_RAW_BYTES * 2:
            break

    def _read_chain(start_sec: int, max_len: int = MAX_OFFICE_RAW_BYTES) -> bytes:
        if start_sec < 0 or max_len <= 0:
            return b""
        parts: list[bytes] = []
        total = 0
        cur = start_sec
        seen: set[int] = set()
        while cur >= 0 and cur not in seen and total < max_len:
            seen.add(cur)
            chunk = _sec_bytes(cur)
            if not chunk:
                break
            parts.append(chunk)
            total += len(chunk)
            cur = fat[cur] if cur < len(fat) else -2
        data = b"".join(parts)
        return data[:max_len]

    dir_bytes = _read_chain(first_dir_sec, 8 * 1024 * 1024)
    entries: list[tuple[str, int, int, int]] = []
    for off in range(0, len(dir_bytes) - 127, 128):
        name_cb = struct.unpack_from("<H", dir_bytes, off + 0x40)[0]
        obj_type = dir_bytes[off + 0x42]
        if obj_type == 0 or name_cb < 2:
            continue
        raw_name = dir_bytes[off : off + min(64, name_cb - 2)]
        name = raw_name.decode("utf-16-le", errors="ignore").rstrip("\x00")
        start_sec = struct.unpack_from("<i", dir_bytes, off + 0x74)[0]
        if sector_size == 4096:
            size = struct.unpack_from("<Q", dir_bytes, off + 0x78)[0]
        else:
            size = struct.unpack_from("<I", dir_bytes, off + 0x78)[0]
        entries.append((name, obj_type, start_sec, min(int(size), MAX_OFFICE_RAW_BYTES)))

    mini_stream = b""
    for name, obj_type, start_sec, size in entries:
        if obj_type == 5 and start_sec >= 0 and size > 0:
            mini_stream = _read_chain(start_sec, size)
            break

    mini_fat: list[int] = []
    if first_minifat_sec >= 0 and num_minifat_secs > 0:
        mf_bytes = _read_chain(first_minifat_sec, max(sector_size, num_minifat_secs * sector_size))
        cnt = len(mf_bytes) // 4
        if cnt > 0:
            mini_fat.extend(struct.unpack_from(f"<{cnt}i", mf_bytes, 0))

    def _read_mini_chain(start_msec: int, size: int) -> bytes:
        if start_msec < 0 or size <= 0 or not mini_stream:
            return b""
        parts: list[bytes] = []
        total = 0
        cur = start_msec
        seen: set[int] = set()
        while cur >= 0 and cur not in seen and total < size:
            seen.add(cur)
            off = cur * mini_sector_size
            if off >= len(mini_stream):
                break
            chunk = mini_stream[off : min(len(mini_stream), off + mini_sector_size)]
            parts.append(chunk)
            total += len(chunk)
            cur = mini_fat[cur] if cur < len(mini_fat) else -2
        return b"".join(parts)[:size]

    wanted = {"worddocument", "1table", "0table"}
    streams: dict[str, bytes] = {}
    for name, obj_type, start_sec, size in entries:
        low = name.lower()
        if obj_type == 2 and low in wanted and size > 0:
            if size < mini_cutoff and mini_stream:
                streams[low] = _read_mini_chain(start_sec, size)
            else:
                streams[low] = _read_chain(start_sec, size)
    return streams


def _parse_ms_doc_ole2(raw_bytes: bytes) -> dict[str, Any]:
    streams = _extract_ole2_streams(raw_bytes)
    word_doc = streams.get("worddocument")
    if not word_doc or len(word_doc) < 68:
        raise ValueError("未找到 WordDocument 正文流")

    n_fib = struct.unpack_from("<H", word_doc, 0x02)[0]
    flags = struct.unpack_from("<H", word_doc, 0x0A)[0]
    tbl_key = "1table" if (flags & 0x0200) else "0table"
    tbl_stream = streams.get(tbl_key) or streams.get("1table") or streams.get("0table")

    extracted_text: str | None = None

    # Modern Word 97-2003 FIB + Clx Piece Table
    if tbl_stream and len(word_doc) >= 156:
        try:
            pos = 32
            csw = struct.unpack_from("<H", word_doc, pos)[0]
            pos += 2 + csw * 2
            cslw = struct.unpack_from("<H", word_doc, pos)[0]
            lw_start = pos + 2
            ccp_text = struct.unpack_from("<i", word_doc, lw_start + 12)[0]
            pos = lw_start + cslw * 4
            cb_fclcb = struct.unpack_from("<H", word_doc, pos)[0]
            fclcb_start = pos + 2

            if cb_fclcb > 33 and fclcb_start + 34 * 8 <= len(word_doc) and ccp_text > 0:
                fc_clx, lcb_clx = struct.unpack_from("<II", word_doc, fclcb_start + 33 * 8)
                if 0 < lcb_clx <= len(tbl_stream) - fc_clx:
                    clx = tbl_stream[fc_clx : fc_clx + lcb_clx]
                    p = 0
                    while p < len(clx) and clx[p] == 0x01:
                        if p + 3 > len(clx):
                            break
                        cb_grpprl = struct.unpack_from("<H", clx, p + 1)[0]
                        p += 3 + cb_grpprl
                    if p + 5 <= len(clx) and clx[p] == 0x02:
                        lcb_pcd = struct.unpack_from("<I", clx, p + 1)[0]
                        plc = clx[p + 5 : p + 5 + lcb_pcd]
                        if len(plc) >= 16 and (len(plc) - 4) % 12 == 0:
                            n_pieces = (len(plc) - 4) // 12
                            cps = struct.unpack_from(f"<{n_pieces + 1}I", plc, 0)
                            pcd_base = (n_pieces + 1) * 4
                            pieces_out: list[str] = []
                            for idx in range(n_pieces):
                                cp0 = cps[idx]
                                cp1 = cps[idx + 1]
                                if cp0 >= ccp_text:
                                    break
                                if cp1 > ccp_text:
                                    cp1 = ccp_text
                                char_cnt = cp1 - cp0
                                if char_cnt <= 0:
                                    continue
                                fc_raw = struct.unpack_from("<I", plc, pcd_base + idx * 8 + 2)[0]
                                is_comp = (fc_raw & 0x40000000) != 0
                                fc_val = fc_raw & 0x3FFFFFFF
                                if is_comp:
                                    b_off = fc_val // 2
                                    chunk = word_doc[b_off : b_off + char_cnt]
                                    pieces_out.append(chunk.decode("cp1252", errors="replace"))
                                else:
                                    b_off = fc_val
                                    chunk = word_doc[b_off : b_off + char_cnt * 2]
                                    pieces_out.append(chunk.decode("utf-16-le", errors="replace"))
                            extracted_text = "".join(pieces_out)
        except struct.error:
            extracted_text = None

    # Word 6.0 / Word 95 or piece-table fallback via fcMin..fcMac
    if extracted_text is None:
        fc_min, fc_mac = struct.unpack_from("<II", word_doc, 0x18)
        if 0 < fc_min < fc_mac <= len(word_doc):
            raw_slice = word_doc[fc_min:fc_mac]
        else:
            raw_slice = word_doc[min(512, len(word_doc)) :]
        if n_fib >= 0x00C1 and len(raw_slice) >= 2 and raw_slice[1:2] == b"\x00":
            extracted_text = raw_slice.decode("utf-16-le", errors="replace")
        else:
            for enc in ("gb18030", "cp1252", "utf-16-le"):
                try:
                    extracted_text = raw_slice.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue
            if extracted_text is None:
                extracted_text = raw_slice.decode("gb18030", errors="replace")

    return _word_raw_text_to_doc_result(extracted_text or "", fmt="doc")


def _parse_html_doc_bytes(raw_bytes: bytes) -> dict[str, Any]:
    low_head = raw_bytes[:2048].lower()
    payload = raw_bytes
    if b"mime-version:" in low_head and b"quoted-printable" in low_head:
        try:
            payload = quopri.decodestring(raw_bytes)
        except Exception:
            payload = raw_bytes
    html_str = _decode_text_Auto(payload)
    # Extract HTML body if MHTML
    m_html = re.search(r"<body[^>]*>([\s\S]*?)</body>", html_str, flags=re.I)
    if m_html:
        html_str = m_html.group(1)
    html_str = re.sub(r"<(script|style|head|xml)[^>]*>[\s\S]*?</\1>", "", html_str, flags=re.I)
    html_str = re.sub(r"<br\s*/?>", "\n", html_str, flags=re.I)
    html_str = re.sub(r"</(p|div|h1|h2|h3|h4|li|tr)>", "\r", html_str, flags=re.I)
    html_str = re.sub(r"</(td|th)>", "\t", html_str, flags=re.I)
    html_str = re.sub(r"<[^>]+>", "", html_str)
    unescaped = _html_mod.unescape(html_str)
    return _word_raw_text_to_doc_result(unescaped, fmt="doc")


def parse_doc_legacy_bytes(raw_bytes: bytes) -> dict[str, Any]:
    if not raw_bytes:
        return {"docKind": "doc", "format": "doc", "editable": True, "blocks": [], "editableText": ""}
    if raw_bytes[:4] == b"PK\x03\x04":
        return parse_docx_bytes(raw_bytes)
    if raw_bytes[:8] == _OLE2_MAGIC:
        return _parse_ms_doc_ole2(raw_bytes)
    stripped = raw_bytes.lstrip()
    if stripped[:5].lower().startswith(b"{\\rtf"):
        return parse_rtf_bytes(raw_bytes)
    head_low = stripped[:2048].lower()
    if stripped.startswith(b"<?xml") or b"<w:worddocument" in head_low or b"<pkg:package" in head_low:
        root = _safe_parse_xml(stripped)
        return _parse_word_xml_root(root, fmt="doc")
    if b"<html" in head_low or b"<!doctype html" in head_low or head_low.startswith(b"mime-version:"):
        return _parse_html_doc_bytes(raw_bytes)
    txt = _decode_text_Auto(raw_bytes).replace("\r\n", "\n").replace("\r", "\n")
    blocks = [{"type": "p", "text": ln} for ln in txt.split("\n")]
    return {
        "docKind": "doc",
        "format": "doc",
        "editable": True,
        "blocks": blocks,
        "editableText": txt,
    }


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
    with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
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
                    if val != "" or (r_idx <= 60 and c_idx <= 20):
                        grid_map[(r_idx, c_idx)] = val
                        if val != "":
                            max_r = max(max_r, r_idx)
                            max_c = max(max_c, c_idx)

            row_count = max(max_r + 1, 1)
            col_count = max(max_c + 1, 1)
            rows_2d = [
                [grid_map.get((r, c), "") for c in range(col_count)]
                for r in range(row_count)
            ]
            sheets_out.append({"name": s_name, "rows": rows_2d})

    if not sheets_out:
        sheets_out.append({"name": "Sheet1", "rows": [[""]]})
    return {
        "docKind": "sheet",
        "format": "xlsx",
        "editable": True,
        "sheets": sheets_out,
    }


def parse_delimited_bytes(raw_bytes: bytes, delimiter: str = ",", sheet_name: str = "Sheet1") -> dict[str, Any]:
    text = _decode_text_Auto(raw_bytes).replace("\r\n", "\n").replace("\r", "\n")
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows = [list(r) for r in reader]
    if not rows:
        rows = [[""]]
    col_n = max(1, max(len(r) for r in rows))
    norm_rows = [r + [""] * (col_n - len(r)) for r in rows]
    return {
        "docKind": "sheet",
        "format": "tsv" if delimiter == "\t" else "csv",
        "editable": True,
        "sheets": [{"name": sheet_name or "Sheet1", "rows": norm_rows}],
    }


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
    with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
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
# Unified Dispatchers
# ---------------------------------------------------------------------------

def parse_office_bytes(raw_bytes: bytes, file_name: str = "", mime: str = "") -> dict[str, Any]:
    if len(raw_bytes) > MAX_OFFICE_RAW_BYTES:
        raise ValueError("文档体积超出上限")
    norm_mime, ext = normalize_doc_mime_and_ext(file_name, mime)
    kind = classify_doc_kind(file_name, norm_mime)

    if ext == ".docx":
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
        res = {
            "docKind": "pdf",
            "format": "pdf",
            "editable": False,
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
