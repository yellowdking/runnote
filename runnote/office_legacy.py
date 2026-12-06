"""Legacy MS-DOC (OLE2 Word 97-2003 / 6-95), RTF, Word 2003 XML & HTML-as-DOC reader for RunNote."""

from __future__ import annotations

import html as _html_mod
import quopri
import re
import struct
from typing import Any, Callable

MAX_LEGACY_RAW_BYTES = 40 * 1024 * 1024
_OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

_RTF_SKIP_DESTS = frozenset({
    "fonttbl", "colortbl", "stylesheet", "info", "pict", "object",
    "header", "footer", "headerl", "headerr", "headerf", "footerl", "footerr", "footerf",
    "ftnsep", "ftnsepc", "aftnsep", "aftnsepc", "shpinst", "themedata",
    "colorschememapping", "latentstyles", "datastore", "xmlopen", "mmathPr",
})


def _decode_text_Auto(raw_bytes: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "utf-16", "gb18030"):
        try:
            return raw_bytes.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("utf-8", errors="replace")


def _encrypted_doc_result(kind: str = "doc", fmt: str = "doc") -> dict[str, Any]:
    return {
        "docKind": kind,
        "format": fmt,
        "editable": False,
        "externalOnly": True,
        "summary": "加密文档",
    }


def _strip_word_fields_and_controls(raw_text: str) -> str:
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

        tbl_rows: list[list[str]] = []
        while pos < total:
            c_idx = cleaned.find("\x07", pos)
            if c_idx < 0:
                break
            r_idx = cleaned.find("\r", pos)
            if 0 <= r_idx < c_idx:
                break
            row_end = cleaned.find("\x07\x07", pos)
            if row_end < 0:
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
    head = raw_bytes[:1024]
    m_cpg = re.search(rb"\\ansicpg(\d+)", head)
    if m_cpg:
        cpg = int(m_cpg.group(1))
    elif re.search(rb"\\mac(?![a-zA-Z])", head):
        cpg = 10000
    else:
        cpg = 936
    cpg_map = {
        936: "gb18030",
        950: "big5",
        932: "cp932",
        949: "cp949",
        65001: "utf-8",
        1252: "cp1252",
        10000: "mac_roman",
    }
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

            if word == "bin" and num_str.lstrip("-").isdigit():
                _flush_hex()
                if skip_chars > 0:
                    skip_chars -= 1
                bin_len = max(0, int(num_str))
                i = min(n, k + bin_len)
                continue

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
                elif word in ("cell", "nestcell", "row", "nestrow"):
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

        if ord(ch) >= 0x80:
            if skip_chars > 0:
                skip_chars -= 1
            elif not ignoring:
                hex_buf.append(ord(ch))
            i += 1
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
    for f_sid in difat:
        blk = _sec_bytes(f_sid)
        if len(blk) < 4:
            continue
        cnt = len(blk) // 4
        fat.extend(struct.unpack_from(f"<{cnt}i", blk, 0))
        if len(fat) * 4 > MAX_LEGACY_RAW_BYTES * 2:
            break

    def _read_chain(start_sec: int, max_len: int = MAX_LEGACY_RAW_BYTES) -> bytes:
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
        return b"".join(parts)[:max_len]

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
        entries.append((name, obj_type, start_sec, min(int(size), MAX_LEGACY_RAW_BYTES)))

    mini_stream = b""
    for _name, obj_type, start_sec, size in entries:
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
    enc_markers = {"encryptedpackage", "encryptioninfo"}
    streams: dict[str, bytes] = {}
    for name, obj_type, start_sec, size in entries:
        low = name.lower()
        if obj_type == 2 and low in enc_markers:
            streams[low] = b"\x01"
        elif obj_type == 2 and low in wanted and size > 0:
            if size < mini_cutoff and mini_stream:
                streams[low] = _read_mini_chain(start_sec, size)
            else:
                streams[low] = _read_chain(start_sec, size)
    return streams


def is_encrypted_ole2(raw_bytes: bytes) -> bool:
    if len(raw_bytes) < 512 or raw_bytes[:8] != _OLE2_MAGIC:
        return False
    try:
        streams = _extract_ole2_streams(raw_bytes)
    except Exception:
        return False
    if "encryptedpackage" in streams or "encryptioninfo" in streams:
        return True
    wdoc = streams.get("worddocument")
    if wdoc and len(wdoc) >= 12:
        flags = struct.unpack_from("<H", wdoc, 0x0A)[0]
        if flags & 0x0100:
            return True
    return False


def _parse_ms_doc_ole2(raw_bytes: bytes) -> dict[str, Any]:
    streams = _extract_ole2_streams(raw_bytes)
    if "encryptedpackage" in streams or "encryptioninfo" in streams:
        return _encrypted_doc_result("doc", "doc")
    word_doc = streams.get("worddocument")
    if not word_doc or len(word_doc) < 68:
        raise ValueError("未找到 WordDocument 正文流")

    n_fib = struct.unpack_from("<H", word_doc, 0x02)[0]
    flags = struct.unpack_from("<H", word_doc, 0x0A)[0]
    if flags & 0x0100:
        return _encrypted_doc_result("doc", "doc")
    tbl_key = "1table" if (flags & 0x0200) else "0table"
    tbl_stream = streams.get(tbl_key) or streams.get("1table") or streams.get("0table")

    extracted_text: str | None = None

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


def parse_doc_legacy_with_hooks(
    raw_bytes: bytes,
    *,
    parse_docx_fn: Callable[[bytes], dict[str, Any]],
    safe_parse_xml_fn: Callable[[bytes], Any],
    parse_word_xml_root_fn: Callable[[Any, str], dict[str, Any]],
) -> dict[str, Any]:
    if not raw_bytes:
        return {"docKind": "doc", "format": "doc", "editable": True, "blocks": [], "editableText": ""}
    if raw_bytes[:4] == b"PK\x03\x04":
        return parse_docx_fn(raw_bytes)
    if raw_bytes[:8] == _OLE2_MAGIC:
        return _parse_ms_doc_ole2(raw_bytes)
    stripped = raw_bytes.lstrip()
    if stripped[:5].lower().startswith(b"{\\rtf"):
        return parse_rtf_bytes(raw_bytes)
    head_low = stripped[:2048].lower()
    if stripped.startswith(b"<?xml") or b"<w:worddocument" in head_low or b"<pkg:package" in head_low:
        root = safe_parse_xml_fn(stripped)
        return parse_word_xml_root_fn(root, "doc")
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
