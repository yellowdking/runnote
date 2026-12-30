"""Markdown <-> RunNote editor HTML conversion & GFM table / image wrap codecs."""

from __future__ import annotations

import contextlib
import html
import re

TAG_RE = re.compile(r"<[^>]+>")
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,96}$")


def _split_gfm_row(raw_line: str) -> list[str] | None:
    s = raw_line.strip()
    if "|" not in s:
        return None
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        bs = 0
        k = len(s) - 2
        while k >= 0 and s[k] == "\\":
            bs += 1
            k -= 1
        if bs % 2 == 0:
            s = s[:-1]
    cells: list[str] = []
    buf: list[str] = []
    in_wiki = 0
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "\\" and i + 1 < n and s[i + 1] == "|":
            buf.append("|")
            i += 2
            continue
        if ch == "[" and i + 1 < n and s[i + 1] == "[":
            in_wiki += 1
            buf.append("[[")
            i += 2
            continue
        if ch == "]" and i + 1 < n and s[i + 1] == "]" and in_wiki > 0:
            in_wiki -= 1
            buf.append("]]")
            i += 2
            continue
        if ch == "|" and in_wiki == 0:
            cells.append("".join(buf).strip())
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    cells.append("".join(buf).strip())
    return cells


def _parse_gfm_delimiter(raw_line: str) -> list[str | None] | None:
    s = raw_line.strip()
    if "|" not in s or "-" not in s or r"\|" in s:
        return None
    parts = _split_gfm_row(s)
    if not parts:
        return None
    aligns: list[str | None] = []
    for part in parts:
        c = part.strip()
        if not re.match(r"^:?-+:?$", c):
            return None
        l_col, r_col = c.startswith(":"), c.endswith(":")
        aligns.append("center" if (l_col and r_col) else ("left" if l_col else ("right" if r_col else None)))
    return aligns


def parse_image_alt_meta_full(raw_alt: str) -> tuple[str, int, str, float | None, int | None]:
    s = (raw_alt or "").strip()
    if "|" not in s:
        return (s or "图片"), 100, "none", None, None
    base, meta = s.rsplit("|", 1)
    w_val, wrap_val, x_val, y_val, matched = None, "none", None, None, False
    for token in meta.split(","):
        tok = token.strip().lower()
        if tok.startswith("w=") and tok[2:].isdigit():
            w_val, matched = max(20, min(100, int(tok[2:]))), True
        elif tok.startswith("wrap=") and tok[5:] in ("none", "left", "right", "around"):
            wv = tok[5:]
            wrap_val, matched = ("left" if wv == "around" else wv), True
            if wv == "around" and x_val is None:
                x_val = 27.5
        elif tok.startswith("x="):
            with contextlib.suppress(ValueError):
                if 0.0 <= (xv := float(tok[2:])) <= 85.0:
                    x_val, matched = round(xv, 1), True
        elif tok.startswith("y="):
            with contextlib.suppress(ValueError):
                if 0.0 <= (yv := float(tok[2:])) <= 50000.0:
                    y_val, matched = int(round(yv)), True
    if not matched:
        return (s or "图片"), 100, "none", None, None
    eff_w = w_val if w_val is not None else (45 if wrap_val in ("left", "right") else 100)
    if wrap_val == "none":
        x_val, y_val = None, None
    elif x_val is not None:
        x_val = min(float(100 - eff_w), x_val)
    return (base.strip() or "图片"), eff_w, wrap_val, x_val, y_val


def parse_image_alt_meta(raw_alt: str) -> tuple[str, int, str]:
    alt, w, wr, _x, _y = parse_image_alt_meta_full(raw_alt)
    return alt, w, wr


def format_image_alt_meta(base_alt: str, width: int = 100, wrap: str = "none", x: float | None = None, y: int | None = None) -> str:
    clean_base = (base_alt or "").split("|")[0].replace("]", "").strip() or "图片"
    w = max(20, min(100, int(width or 100)))
    wr = "left" if wrap == "around" else (wrap if wrap in ("left", "right") else "none")
    parts = ([f"w={w}"] if w != 100 else []) + ([f"wrap={wr}"] if wr != "none" else [])
    if wr != "none" and (x is not None or (y is not None and int(y) > 0)):
        eff_x = max(0.0, min(float(100 - w), round(float(x), 1))) if x is not None else (float(100 - w) if wr == "right" else 0.0)
        eff_y = max(0, int(round(float(y)))) if y is not None else 0
        if not (eff_y == 0 and ((wr == "left" and eff_x <= 0.5) or (wr == "right" and abs(eff_x - float(100 - w)) <= 0.5))):
            parts.append(f"x={int(eff_x) if eff_x == int(eff_x) else f'{eff_x:.1f}'}")
            if eff_y > 0:
                parts.append(f"y={eff_y}")
    return f"{clean_base}|{','.join(parts)}" if parts else clean_base


def markdown_to_html(md_text: str) -> str:
    """Convert clean Markdown (including GFM pipe tables) to sanitized RunNote text-editor HTML."""
    lines = (md_text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out: list[str] = []
    in_code = False
    code_lines: list[str] = []
    list_mode: str | None = None

    def _close_list():
        nonlocal list_mode
        if list_mode == "ol":
            out.append("</ol>")
        elif list_mode in ("ul", "checklist"):
            out.append("</ul>")
        list_mode = None

    def _inline(text: str) -> str:
        stashed: list[str] = []

        def _put_stash(frag: str) -> str:
            tok = f"\x00RNINL_{len(stashed)}\x00"
            stashed.append(frag)
            return tok

        def _wiki_repl(m: re.Match) -> str:
            raw_inner = m.group(1).strip()
            if not raw_inner:
                return html.escape(m.group(0))
            nid, ntitle = "", raw_inner
            if "|" in raw_inner:
                cand_id, cand_title = raw_inner.split("|", 1)
                if SAFE_ID_RE.match(cand_id.strip()) and cand_title.strip():
                    nid, ntitle = cand_id.strip(), cand_title.strip()
            esc_id = html.escape(nid, quote=True)
            esc_title = html.escape(ntitle, quote=True)
            esc_disp = html.escape(ntitle)
            return _put_stash(f'<a class="rn-wikilink" data-note-id="{esc_id}" data-note-title="{esc_title}">[[{esc_disp}]]</a>')

        work = re.sub(r"`([^`]+)`", lambda m: _put_stash(f"<code>{html.escape(m.group(1))}</code>"), text)
        work = re.sub(r"\[\[([^\[\]\r\n]+?)\]\]", _wiki_repl, work)
        esc = html.escape(work)
        esc = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", esc)
        esc = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", esc)
        esc = re.sub(r"==([^=]+)==", r"<mark>\1</mark>", esc)
        for s_idx, frag in enumerate(stashed):
            esc = esc.replace(f"\x00RNINL_{s_idx}\x00", frag)
        return esc

    idx = 0
    n_lines = len(lines)
    while idx < n_lines:
        raw_line = lines[idx]
        stripped = raw_line.strip()
        if stripped.startswith("```"):
            _close_list()
            if in_code:
                out.append("<pre><code>" + html.escape("\n".join(code_lines)) + "</code></pre>")
                code_lines, in_code = [], False
            else:
                in_code = True
            idx += 1
            continue
        if in_code:
            code_lines.append(raw_line)
            idx += 1
            continue
        if not stripped:
            _close_list()
            idx += 1
            continue

        if "|" in stripped and idx + 1 < n_lines:
            aligns = _parse_gfm_delimiter(lines[idx + 1])
            hdr_cells = _split_gfm_row(raw_line) if aligns is not None else None
            if aligns is not None and hdr_cells is not None and len(hdr_cells) == len(aligns) and len(hdr_cells) >= 1:
                _close_list()
                col_count = len(hdr_cells)
                idx += 2
                body_rows: list[list[str]] = []
                while idx < n_lines:
                    b_raw = lines[idx]
                    b_strip = b_raw.strip()
                    if not b_strip or b_strip.startswith("```") or "|" not in b_strip:
                        break
                    if not b_strip.startswith("|") and re.match(r"^(#{1,3}\s+|>\s*|[-*+]\s+|\d+\.\s+)", b_strip):
                        break
                    r_cells = _split_gfm_row(b_raw)
                    if r_cells is None:
                        break
                    r_cells = (r_cells + [""] * (col_count - len(r_cells))) if len(r_cells) < col_count else r_cells[:col_count]
                    body_rows.append(r_cells)
                    idx += 1
                th_parts = [f'<th{f" align=\"{aligns[c]}\"" if aligns[c] else ""}>{_inline(v)}</th>' for c, v in enumerate(hdr_cells)]
                tb_parts = [
                    "<tr>" + "".join(f'<td{f" align=\"{aligns[c]}\"" if aligns[c] else ""}>{_inline(v)}</td>' for c, v in enumerate(rc)) + "</tr>"
                    for rc in body_rows
                ]
                out.append("<table><thead><tr>" + "".join(th_parts) + "</tr></thead><tbody>" + "".join(tb_parts) + "</tbody></table>")
                continue

        if m_h := re.match(r"^(#{1,3})\s+(.*)$", stripped):
            _close_list()
            lvl = len(m_h.group(1))
            out.append(f"<h{lvl}>{_inline(m_h.group(2).strip())}</h{lvl}>")
            idx += 1
            continue

        if m_chk := re.match(r"^[-*]\s+\[([ xX])\]\s*(.*)$", stripped):
            if list_mode != "checklist":
                _close_list()
                out.append('<ul class="checklist">')
                list_mode = "checklist"
            checked = "true" if m_chk.group(1).lower() == "x" else "false"
            out.append(f'<li data-checked="{checked}">{_inline(m_chk.group(2).strip())}</li>')
            idx += 1
            continue

        if m_ul := re.match(r"^[-*+]\s+(.*)$", stripped):
            if list_mode != "ul":
                _close_list()
                out.append("<ul>")
                list_mode = "ul"
            out.append(f"<li>{_inline(m_ul.group(1).strip())}</li>")
            idx += 1
            continue

        if m_ol := re.match(r"^\d+\.\s+(.*)$", stripped):
            if list_mode != "ol":
                _close_list()
                out.append("<ol>")
                list_mode = "ol"
            out.append(f"<li>{_inline(m_ol.group(1).strip())}</li>")
            idx += 1
            continue

        if m_voice := re.match(r"^!\[[^\]]*\]\(voice://([A-Za-z0-9_-]{1,96})\)$", stripped):
            _close_list()
            out.append(f'<div class="rn-voice-block" contenteditable="false" data-voice-id="{html.escape(m_voice.group(1), quote=True)}"></div>')
            idx += 1
            continue

        if m_doc := re.match(r"^!\[[^\]]*\]\(doc://([A-Za-z0-9_-]{1,96})\)$", stripped):
            _close_list()
            out.append(f'<div class="rn-doc-block" contenteditable="false" data-doc-id="{html.escape(m_doc.group(1), quote=True)}"></div>')
            idx += 1
            continue

        if m_img := re.match(r"^!\[([^\]]*)\]\(asset://([a-fA-F0-9]{64})\)$", stripped):
            _close_list()
            base_alt, img_w, img_wrap, img_x, img_y = parse_image_alt_meta_full(m_img.group(1))
            alt_esc = html.escape(base_alt, quote=True)
            aid = m_img.group(2).lower()
            wrap_attr = f' data-wrap="{img_wrap}"' if img_wrap in ("left", "right") else ""
            x_attr = y_attr = ""
            if img_wrap in ("left", "right"):
                if img_x is not None:
                    x_attr = f' data-x="{int(img_x) if img_x == int(img_x) else f"{img_x:.1f}"}"'
                if img_y is not None and img_y > 0:
                    y_attr = f' data-y="{img_y}"'
            out.append(
                f'<figure class="rn-image-block" contenteditable="false" data-asset-id="{aid}" data-width="{img_w}"{wrap_attr}{x_attr}{y_attr}>'
                f'<img data-asset-id="{aid}" alt="{alt_esc}" /></figure>'
            )
            idx += 1
            continue

        if stripped.startswith(">"):
            _close_list()
            out.append(f"<blockquote>{_inline(stripped.lstrip('>').strip())}</blockquote>")
            idx += 1
            continue

        _close_list()
        out.append(f"<p>{_inline(stripped)}</p>")
        idx += 1

    if in_code:
        out.append("<pre><code>" + html.escape("\n".join(code_lines)) + "</code></pre>")
    _close_list()
    return "".join(out) or "<p></p>"


def _wikilink_anchors_to_md(fragment: str) -> str:
    def _repl(m: re.Match) -> str:
        attrs, inner = m.group(1), m.group(2)
        id_m = re.search(r'\bdata-note-id\s*=\s*["\']([^"\']*)["\']', attrs, re.IGNORECASE)
        title_m = re.search(r'\bdata-note-title\s*=\s*["\']([^"\']*)["\']', attrs, re.IGNORECASE)
        nid = html.unescape(id_m.group(1)).strip() if id_m else ""
        if nid and not SAFE_ID_RE.match(nid):
            nid = ""
        ntitle = html.unescape(title_m.group(1)).strip() if title_m else ""
        if not ntitle:
            raw_txt = html.unescape(TAG_RE.sub("", inner)).strip()
            if raw_txt.startswith("[[") and raw_txt.endswith("]]"):
                raw_txt = raw_txt[2:-2].strip()
            ntitle = raw_txt
        if not ntitle:
            return ""
        return f"[[{nid}|{ntitle}]]" if nid else f"[[{ntitle}]]"

    return re.sub(
        r"<a\b([^>]*?(?:\brn-wikilink\b|\bdata-note-(?:id|title)\s*=)[^>]*?)>(.*?)</a>",
        _repl,
        fragment or "",
        flags=re.IGNORECASE | re.DOTALL,
    )


def _inline_html_to_md(fragment: str) -> str:
    s = _wikilink_anchors_to_md(fragment)
    s = re.sub(r"<(?:strong|b)[^>]*>(.*?)</(?:strong|b)>", r"**\1**", s, flags=re.IGNORECASE | re.DOTALL)
    s = re.sub(r"<(?:em|i)[^>]*>(.*?)</(?:em|i)>", r"*\1*", s, flags=re.IGNORECASE | re.DOTALL)
    s = re.sub(r"<code[^>]*>(.*?)</code>", r"`\1`", s, flags=re.IGNORECASE | re.DOTALL)
    s = re.sub(r"<mark[^>]*>(.*?)</mark>", r"==\1==", s, flags=re.IGNORECASE | re.DOTALL)
    return html.unescape(TAG_RE.sub("", s)).strip()


def _html_table_to_md(table_inner: str) -> str:
    from ..voice_client import html_table_to_markdown

    return html_table_to_markdown(table_inner, _inline_html_to_md)


def html_to_markdown(html_text: str) -> str:
    """Convert RunNote text-editor HTML into clean canonical Markdown for cross-platform sync."""
    if not html_text:
        return ""
    s = html_text.replace("\r\n", "\n")
    protected_blocks: list[str] = []

    def _stash_block(text_block: str) -> str:
        idx = len(protected_blocks)
        protected_blocks.append(text_block)
        return f"\n\n\x00RNBLK_{idx}\x00\n\n"

    def _code_block(m: re.Match) -> str:
        return _stash_block(f"```\n{html.unescape(TAG_RE.sub('', m.group(1)))}\n```")

    def _table_block(m: re.Match) -> str:
        tbl_md = _html_table_to_md(m.group(1))
        return _stash_block(tbl_md) if tbl_md else ""

    s = re.sub(r"<pre[^>]*><code[^>]*>(.*?)</code></pre>", _code_block, s, flags=re.IGNORECASE | re.DOTALL)
    s = re.sub(r"<table[^>]*>(.*?)</table>", _table_block, s, flags=re.IGNORECASE | re.DOTALL)
    for lvl in (1, 2, 3):
        prefix = "#" * lvl
        s = re.sub(
            rf"<h{lvl}[^>]*>(.*?)</h{lvl}>",
            lambda m, p=prefix: f"\n{p} {_inline_html_to_md(m.group(1))}\n",
            s,
            flags=re.IGNORECASE | re.DOTALL,
        )
    s = re.sub(
        r"<blockquote[^>]*>(.*?)</blockquote>",
        lambda m: "\n> " + _inline_html_to_md(m.group(1)) + "\n",
        s,
        flags=re.IGNORECASE | re.DOTALL,
    )

    def _todo_div_to_md(m: re.Match) -> str:
        open_tag, inner = m.group(1), m.group(2)
        chk = bool(
            re.search(r'<input\b[^>]*\bchecked\b', inner, re.IGNORECASE)
            or re.search(r'\bdata-checked=["\']true["\']', open_tag, re.IGNORECASE)
        )
        sp_m = re.search(r'<span\b[^>]*\btext-todo-text\b[^>]*>(.*?)</span>', inner, re.IGNORECASE | re.DOTALL)
        txt = _inline_html_to_md(sp_m.group(1) if sp_m else inner)
        due_m = re.search(r'\bdata-due=["\']([^"\']+)["\']', open_tag, re.IGNORECASE)
        if due_m and not re.search(r"@\d{4}-\d{2}-\d{2}", txt):
            due_v = html.unescape(due_m.group(1)).strip()
            if due_v:
                txt = f"{txt} @{due_v}".strip()
        return f"\n- [{'x' if chk else ' '}] {txt}\n"

    s = re.sub(
        r'(<div\b[^>]*(?:\bclass=["\'][^"\']*\b(?:text-todo-item|todo-line)\b[^"\']*["\']|\bdata-todo=["\'][^"\']+["\'])[^>]*>)(.*?)</div>',
        _todo_div_to_md,
        s,
        flags=re.IGNORECASE | re.DOTALL,
    )
    for pat, rep in (
        (r'<li[^>]*data-checked=["\']true["\'][^>]*>(.*?)</li>', lambda m: f"\n- [x] {_inline_html_to_md(m.group(1))}"),
        (r'<li[^>]*data-checked=["\']false["\'][^>]*>(.*?)</li>', lambda m: f"\n- [ ] {_inline_html_to_md(m.group(1))}"),
        (r"<li[^>]*>(.*?)</li>", lambda m: f"\n- {_inline_html_to_md(m.group(1))}"),
    ):
        s = re.sub(pat, rep, s, flags=re.IGNORECASE | re.DOTALL)
    s = re.sub(r'<span[^>]*\brn-wrap-strut\b[^>]*>.*?</span>', "", s, flags=re.IGNORECASE | re.DOTALL)

    def _figure_to_md(m: re.Match) -> str:
        ff, aid = m.group(0), m.group(1).lower()
        m_w = re.search(r'data-width=["\'](\d+)["\']', ff, re.IGNORECASE)
        m_wr = re.search(r'data-wrap=["\'](none|left|right|around)["\']', ff, re.IGNORECASE)
        m_x = re.search(r'data-x=["\'](\d+(?:\.\d+)?)["\']', ff, re.IGNORECASE)
        m_y = re.search(r'data-y=["\'](\d+(?:\.\d+)?)["\']', ff, re.IGNORECASE)
        m_alt = re.search(r'<img[^>]*\balt=["\']([^"\']*)["\']', ff, re.IGNORECASE)
        _, pw, pwr, px, py = parse_image_alt_meta_full(html.unescape(m_alt.group(1)) if m_alt else "image")
        return f"\n![{format_image_alt_meta('image', int(m_w.group(1)) if m_w else pw, m_wr.group(1).lower() if m_wr else pwr, float(m_x.group(1)) if m_x else px, int(round(float(m_y.group(1)))) if m_y else py)}](asset://{aid})\n"

    for kind_attr, label, scheme in (("voice", "语音", "voice"), ("doc", "文档", "doc"), ("video", "视频", "video")):
        s = re.sub(rf'<div[^>]*data-{kind_attr}-id=["\']([A-Za-z0-9_-]{{1,96}})["\'][^>]*>.*?</div>', rf"\n![{label}]({scheme}://\1)\n", s, flags=re.IGNORECASE | re.DOTALL)
    s = re.sub(r'<figure[^>]*data-asset-id=["\']([a-f0-9]{64})["\'][^>]*>.*?</figure>', _figure_to_md, s, flags=re.IGNORECASE | re.DOTALL)
    s = re.sub(r'<img[^>]*data-asset-id=["\']([a-f0-9]{64})["\'][^>]*/?>', r"\n![image](asset://\1)\n", s, flags=re.IGNORECASE)
    s = re.sub(r"<p[^>]*>(.*?)</p>", lambda m: "\n" + _inline_html_to_md(m.group(1)) + "\n", s, flags=re.IGNORECASE | re.DOTALL)
    s = _wikilink_anchors_to_md(s)
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.IGNORECASE)
    s = html.unescape(TAG_RE.sub("", s))
    for idx, blk in enumerate(protected_blocks):
        s = s.replace(f"\x00RNBLK_{idx}\x00", blk)
    lines = [ln.rstrip() for ln in s.splitlines()]
    cleaned: list[str] = []
    blanks = 0
    for ln in lines:
        if not ln.strip():
            blanks += 1
            if blanks <= 1 and cleaned:
                cleaned.append("")
        else:
            blanks = 0
            cleaned.append(ln)
    return "\n".join(cleaned).strip()
