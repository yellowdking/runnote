"""Stateless Pillow note renderer and smart-whitespace A4 page slicer (`runnote/domains/note_export_render.py`)."""

from __future__ import annotations

import contextlib, html as html_lib, io, os, re, sys
from pathlib import Path
from typing import Any

A4_WIDTH_PX = 1240
A4_HEIGHT_PX = 1754
A4_DPI = 150.0
PAGE_SLICE_BAND_PX = 80
WARM_PAPER_RGB = (252, 251, 248)
WARM_FRAME_RGB = (244, 242, 236)
INK_DARK_RGB = (35, 43, 39)
INK_MUTED_RGB = (91, 104, 98)
JADE_RGB = (75, 139, 120)
TABLE_HEAD_BG = (238, 243, 239)
TABLE_BORDER_RGB = (212, 219, 214)

_MORANDI_RGB: dict[str, tuple[int, int, int]] = {
    "red": (217, 75, 75), "amber": (224, 138, 46), "jade": (75, 139, 120),
    "blue": (59, 125, 216), "ink": (35, 43, 39), "purple": (123, 97, 255), "yellow": (242, 196, 56),
}
_FONT_CACHE: dict[tuple[int, bool], Any] = {}
_TAG_STRIP_RE = re.compile(r"<[^>]+>")
_LATEX_READABLE_MAP: tuple[tuple[str, str], ...] = (
    (r"\sum", "∑"), (r"\int", "∫"), (r"\le", "≤"), (r"\ge", "≥"), (r"\ne", "≠"),
    (r"\pm", "±"), (r"\times", "×"), (r"\div", "÷"), (r"\approx", "≈"), (r"\infty", "∞"),
    (r"\alpha", "α"), (r"\beta", "β"), (r"\gamma", "γ"), (r"\delta", "δ"), (r"\theta", "θ"),
    (r"\lambda", "λ"), (r"\mu", "μ"), (r"\pi", "π"), (r"\sigma", "σ"), (r"\omega", "ω"),
    (r"\Delta", "Δ"), (r"\Sigma", "Σ"), (r"\Omega", "Ω"), (r"\to", "→"), (r"\Rightarrow", "⇒"),
)
_SUP_DIGITS = str.maketrans("0123456789+-=()n", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿ")
_SUB_DIGITS = str.maketrans("0123456789+-=()", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎")


def _format_latex_readable(text: str) -> str:
    s = (text or "").strip()
    if s.startswith("$$") and s.endswith("$$") and len(s) > 4:
        s = s[2:-2].strip()
    elif s.startswith("$") and s.endswith("$") and len(s) > 2:
        s = s[1:-1].strip()
    s = re.sub(r"\\frac\{([^{}]+)\}\{([^{}]+)\}", r"(\1)/(\2)", s)
    s = re.sub(r"\\sqrt\{([^{}]+)\}", r"√(\1)", s)
    s = re.sub(r"\^\{([0-9+\-=()n]+)\}", lambda m: m.group(1).translate(_SUP_DIGITS), s)
    s = re.sub(r"_\{([0-9+\-=()]+)\}", lambda m: m.group(1).translate(_SUB_DIGITS), s)
    for k, v in _LATEX_READABLE_MAP:
        s = s.replace(k, v)
    return s


def _fmt_mmss(ms: Any) -> str:
    sec = max(0, int(round(float(ms or 0) / 1000.0)))
    return f"{sec // 60:02d}:{sec % 60:02d}"


def parse_rgb_color(color_val: Any) -> tuple[int, int, int]:
    s = str(color_val or "").strip().lower()
    if s in _MORANDI_RGB:
        return _MORANDI_RGB[s]
    if s.startswith("#"):
        h = s[1:]
        if len(h) == 3 and all(c in "0123456789abcdef" for c in h):
            return (int(h[0] * 2, 16), int(h[1] * 2, 16), int(h[2] * 2, 16))
        if len(h) >= 6 and all(c in "0123456789abcdef" for c in h[:6]):
            return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    if m := re.match(r"^rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)", s):
        return tuple(max(0, min(255, int(m.group(i)))) for i in (1, 2, 3))  # type: ignore[return-value]
    return _MORANDI_RGB["red"]


def _load_cjk_font(size: int, bold: bool = False) -> Any:
    from PIL import ImageFont

    key = (int(size), bool(bold))
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    if sys.platform == "win32":
        fdir = Path(os.environ.get("WINDIR") or r"C:\Windows") / "Fonts"
        cands = [str(fdir / n) for n in (("msyhbd.ttc", "msyh.ttc", "simhei.ttf", "segoeui.ttf") if bold else ("msyh.ttc", "simsun.ttc", "segoeui.ttf"))]
    elif sys.platform == "darwin":
        cands = [
            "/System/Library/Fonts/PingFang.ttc",
            "/System/Library/Fonts/Supplemental/PingFang.ttc",
            "/System/Library/Fonts/Hiragino Sans GB.ttc",
            "/System/Library/Fonts/STHeiti Medium.ttc",
            "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
        ]
    else:
        cands = ["/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]
    font = None
    for fp in cands:
        if os.path.isfile(fp):
            with contextlib.suppress(Exception):
                font = ImageFont.truetype(fp, size=size)
                break
    if font is None:
        with contextlib.suppress(Exception):
            font = ImageFont.load_default(size=size)
        font = font or ImageFont.load_default()
    _FONT_CACHE[key] = font
    return font


def _wrap_text_lines(draw: Any, text: str, font: Any, max_width: int) -> list[str]:
    out: list[str] = []
    for raw_para in (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if not raw_para:
            out.append("")
            continue
        cur = ""
        for ch in raw_para:
            if cur and draw.textlength(cur + ch, font=font) > max_width:
                out.append(cur)
                cur = ch
            else:
                cur += ch
        out.append(cur)
    return out or [""]


def _parse_html_table_rows(table_inner: str) -> list[list[str]]:
    rows: list[list[str]] = []
    for tr_m in re.finditer(r"<tr[^>]*>(.*?)</tr>", table_inner, re.I | re.S):
        cells = [
            _format_latex_readable(re.sub(r"\s+", " ", html_lib.unescape(_TAG_STRIP_RE.sub(" ", c_m.group(1)))).strip())
            for c_m in re.finditer(r"<t[hd][^>]*>(.*?)</t[hd]>", tr_m.group(1), re.I | re.S)
        ]
        if cells:
            rows.append(cells)
    return rows


def _append_video_blocks(vid: dict[str, Any], blocks: list[tuple[str, Any]]) -> None:
    vname = str(vid.get("fileName") or vid.get("title") or "视频").strip()
    dur_txt = f" · {_fmt_mmss(vid.get('durationMs'))}" if vid.get("durationMs") else ""
    blocks.append(("quote", f"[视频] {vname}{dur_txt}"))
    if vid.get("posterAssetId"):
        blocks.append(("asset_img", str(vid["posterAssetId"]).strip().lower()))
    for mk in vid.get("markers") or []:
        if isinstance(mk, dict) and str(mk.get("text") or mk.get("label") or "").strip():
            blocks.append(("li", f"[{_fmt_mmss(mk.get('timestampMs'))}] {str(mk.get('text') or mk.get('label')).strip()}"))
    segs = vid.get("segments") or vid.get("transcriptSegments") or []
    if segs:
        for s in segs:
            if isinstance(s, dict) and str(s.get("text") or "").strip():
                spk = f"{s['speaker']}：" if s.get("speaker") else ""
                blocks.append(("p", f"[{_fmt_mmss(s.get('startMs'))}] {spk}{str(s['text']).strip()}"))
    elif str(vid.get("transcript") or "").strip():
        blocks.append(("p", str(vid["transcript"]).strip()))


def _extract_render_blocks(note: dict[str, Any]) -> list[tuple[str, Any]]:
    ntype = str(note.get("type") or "text")
    content = note.get("content") if isinstance(note.get("content"), dict) else {}
    blocks: list[tuple[str, Any]] = []
    if ntype == "text":
        html_src = str(content.get("html") or content.get("bodyHtml") or "")
        md_src = str(content.get("markdown") or content.get("body") or "")
        rendered_vids: set[str] = set()
        if html_src and "<" in html_src:
            token_re = re.compile(r"<(table|h1|h2|h3|blockquote|pre|p|li|figure|div)([^>]*)>(.*?)</\1>", re.I | re.S)
            for m in token_re.finditer(html_src):
                tag, attrs, inner = m.group(1).lower(), m.group(2) or "", m.group(3) or ""
                if tag == "table":
                    t_rows = _parse_html_table_rows(inner)
                    if t_rows:
                        blocks.append(("table", t_rows))
                    continue
                if tag == "figure":
                    if m_aid := re.search(r'data-asset-id=["\']([a-f0-9]{64})["\']', attrs + inner, re.I):
                        blocks.append(("asset_img", m_aid.group(1).lower()))
                    continue
                if tag == "div":
                    a_low = attrs.lower()
                    if "data-doc-id" in a_low:
                        m_did = re.search(r'data-doc-id=["\']([^"\']+)["\']', attrs, re.I)
                        att = next((d for d in (content.get("docAttachments") or []) if isinstance(d, dict) and d.get("id") == (m_did.group(1) if m_did else "")), None)
                        if att:
                            blocks.append(("quote", f"[{str(att.get('docKind') or 'doc').upper()}] {att.get('fileName') or '文档'}"))
                        continue
                    if "data-video-id" in a_low:
                        m_vid = re.search(r'data-video-id=["\']([^"\']+)["\']', attrs, re.I)
                        vid_id = m_vid.group(1) if m_vid else ""
                        v_att = next((v for v in (content.get("videoAttachments") or []) if isinstance(v, dict) and v.get("id") == vid_id), None)
                        if v_att:
                            rendered_vids.add(vid_id)
                            _append_video_blocks(v_att, blocks)
                        continue
                    if "data-voice-id" in a_low:
                        m_vc = re.search(r'data-voice-id=["\']([^"\']+)["\']', attrs, re.I)
                        vc_obj = next((c for c in (content.get("voiceClips") or []) if isinstance(c, dict) and c.get("id") == (m_vc.group(1) if m_vc else "")), None)
                        if vc_obj:
                            blocks.append(("quote", f"[语音 · {_fmt_mmss(vc_obj.get('durationMs'))}]"))
                            for vs in vc_obj.get("transcriptSegments") or []:
                                if isinstance(vs, dict) and vs.get("text"):
                                    spk = f"{vs['speaker']}：" if vs.get("speaker") else ""
                                    blocks.append(("p", f"[{_fmt_mmss(vs.get('startMs'))}] {spk}{vs['text']}"))
                        continue
                clean = html_lib.unescape(_TAG_STRIP_RE.sub(" ", inner)).strip()
                if tag != "pre":
                    clean = re.sub(r"\s+", " ", clean).strip()
                if not clean:
                    continue
                if "rn-formula" in attrs.lower() or (clean.startswith("$") and clean.endswith("$")):
                    blocks.append(("formula", _format_latex_readable(clean)))
                else:
                    blocks.append((tag if tag in ("h1", "h2", "h3", "pre") else ("quote" if tag == "blockquote" else ("li" if tag == "li" else "p")), _format_latex_readable(clean)))
        if not blocks and md_src.strip():
            for ln in md_src.replace("\r\n", "\n").split("\n"):
                s = ln.strip()
                if not s:
                    blocks.append(("spacer", ""))
                elif s.startswith(("### ", "## ", "# ")):
                    lvl = len(s.split(" ", 1)[0])
                    blocks.append((f"h{lvl}", s[lvl + 1 :].strip()))
                elif s.startswith(">"):
                    blocks.append(("quote", s.lstrip(">").strip()))
                elif s.startswith(("- ", "* ")):
                    blocks.append(("li", s[2:].strip()))
                elif s.startswith("$") and s.endswith("$"):
                    blocks.append(("formula", _format_latex_readable(s)))
                else:
                    blocks.append(("p", _format_latex_readable(ln)))
        for v_att in content.get("videoAttachments") or []:
            if isinstance(v_att, dict) and str(v_att.get("id") or "") not in rendered_vids:
                _append_video_blocks(v_att, blocks)
    elif ntype == "mindmap":
        nodes = content.get("nodes") if isinstance(content.get("nodes"), dict) else {}
        visited: set[str] = set()

        def _walk(nid: str, depth: int) -> None:
            if nid in visited or not isinstance(nodes.get(nid), dict):
                return
            visited.add(nid)
            blocks.append(("h2" if depth == 0 else ("h3" if depth == 1 else "li"), ("  " * max(0, depth - 2)) + str(nodes[nid].get("text") or "节点").strip()))
            for k in sorted((v for v in nodes.values() if isinstance(v, dict) and v.get("parentId") == nid), key=lambda x: (float(x.get("order") or 0), str(x.get("id") or ""))):
                _walk(str(k.get("id") or ""), depth + 1)

        _walk(str(content.get("rootId") or "root"), 0)
        for nid in nodes:
            _walk(str(nid), 1)
    elif ntype == "topology":
        for g in content.get("groups") or []:
            if isinstance(g, dict):
                blocks.append(("h3", f"{g.get('title') or '分组'}  {g.get('subnet') or ''}".strip()))
        for n in content.get("nodes") or []:
            if isinstance(n, dict):
                blocks.append(("li", " · ".join(x for x in (str(n.get("name") or "设备"), str(n.get("ip") or ""), str(n.get("role") or "")) if x)))
        for lnk in content.get("links") or []:
            if isinstance(lnk, dict) and any(lnk.get(k) for k in ("bandwidth", "vlan", "label")):
                blocks.append(("quote", " · ".join(str(lnk[k]) for k in ("bandwidth", "vlan", "label") if lnk.get(k))))
    elif ntype == "voice":
        blocks.append(("quote", f"时长 {_fmt_mmss(content.get('durationMs'))}"))
        for ann in content.get("annotations") or []:
            if isinstance(ann, dict) and ann.get("text"):
                blocks.append(("li", f"[{_fmt_mmss(ann.get('timestampMs'))}] {ann['text']}"))
        t_segs = [s for s in (content.get("transcriptSegments") or []) if isinstance(s, dict) and s.get("text")]
        if t_segs and any(s.get("speaker") for s in t_segs):
            blocks.append(("h2", "转文字"))
            for s in t_segs:
                spk = f"{s['speaker']}：" if s.get("speaker") else ""
                blocks.append(("p", f"[{_fmt_mmss(s.get('startMs'))}] {spk}{s['text']}"))
        elif content.get("transcript"):
            blocks.extend([("h2", "转文字"), ("p", str(content["transcript"]))])
        if content.get("summaryNote"):
            blocks.extend([("h2", "纪要"), ("p", str(content["summaryNote"]))])
        if isinstance(content.get("translation"), dict) and content["translation"].get("text"):
            blocks.extend([("h2", "翻译"), ("p", str(content["translation"]["text"]))])
    return blocks


def _render_sketch_box(w: int, h: int, strokes: list[Any], shapes: list[Any]) -> Any:
    from PIL import Image, ImageDraw

    box = Image.new("RGBA", (w, h), (*WARM_FRAME_RGB, 255))
    pts_x, pts_y = [], []
    for st in strokes:
        if isinstance(st, dict):
            for pt in st.get("points") or []:
                if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                    pts_x.append(float(pt[0])); pts_y.append(float(pt[1]))
    for sh in shapes:
        if isinstance(sh, dict):
            for kx, ky in (("x", "y"), ("x1", "y1"), ("x2", "y2")):
                if kx in sh and ky in sh:
                    pts_x.append(float(sh[kx])); pts_y.append(float(sh[ky]))
    xs, ys = (pts_x, pts_y) if (pts_x and pts_y) else ([0.0, float(w)], [0.0, float(h)])
    min_x, max_x, min_y, max_y = min(xs), max(xs), min(ys), max(ys)
    span_x, span_y = max(80.0, max_x - min_x), max(80.0, max_y - min_y)
    scale = min((w - 64) / span_x, (h - 64) / span_y, 2.0)
    ox, oy = (w - span_x * scale) * 0.5 - min_x * scale, (h - span_y * scale) * 0.5 - min_y * scale
    for st in strokes:
        if not isinstance(st, dict):
            continue
        pts = [(float(p[0]) * scale + ox, float(p[1]) * scale + oy) for p in (st.get("points") or []) if isinstance(p, (list, tuple)) and len(p) >= 2]
        if not pts:
            continue
        is_hl = st.get("tool") == "highlighter"
        r, g, b = parse_rgb_color(st.get("color") or "ink")
        layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        ld = ImageDraw.Draw(layer)
        pw = max(2, int(round(float(st.get("width") or (14 if is_hl else 3.5)) * scale)))
        if len(pts) >= 2:
            ld.line(pts, fill=(r, g, b, 92 if is_hl else 245), width=pw)
        else:
            ld.ellipse((pts[0][0] - pw, pts[0][1] - pw, pts[0][0] + pw, pts[0][1] + pw), fill=(r, g, b, 245))
        box = Image.alpha_composite(box, layer)
    d = ImageDraw.Draw(box)
    f_lbl = _load_cjk_font(18)
    for sh in shapes:
        if not isinstance(sh, dict):
            continue
        col = (*parse_rgb_color(sh.get("color") or "ink"), 240)
        kind = str(sh.get("kind") or "rect")
        if kind in ("line", "arrow"):
            d.line([(float(sh.get("x1", 0)) * scale + ox, float(sh.get("y1", 0)) * scale + oy), (float(sh.get("x2", 0)) * scale + ox, float(sh.get("y2", 0)) * scale + oy)], fill=col, width=3)
        elif kind == "text" and sh.get("text"):
            d.text((float(sh.get("x", 0)) * scale + ox, float(sh.get("y", 0)) * scale + oy), str(sh["text"]), font=f_lbl, fill=col)
        else:
            x0, y0 = float(sh.get("x", 0)) * scale + ox, float(sh.get("y", 0)) * scale + oy
            x1, y1 = x0 + float(sh.get("w", 80)) * scale, y0 + float(sh.get("h", 60)) * scale
            bx = (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
            (d.ellipse if kind == "ellipse" else lambda b, **kw: d.rounded_rectangle(b, radius=10, **kw))(bx, outline=col, width=3)
    return box.convert("RGB")


def render_note_long_pil(note: dict[str, Any], vault: Any = None) -> Any:
    from PIL import Image, ImageDraw

    pad_x = 72
    content_w = A4_WIDTH_PX - pad_x * 2
    mdraw = ImageDraw.Draw(Image.new("RGB", (16, 16), WARM_PAPER_RGB))
    f_title, f_h1, f_h2, f_h3 = _load_cjk_font(38, True), _load_cjk_font(30, True), _load_cjk_font(25, True), _load_cjk_font(22, True)
    f_body, f_bold, f_meta = _load_cjk_font(20, False), _load_cjk_font(19, True), _load_cjk_font(16, False)

    ops: list[tuple[str, Any]] = []
    cur_y = 68
    for tl in _wrap_text_lines(mdraw, str(note.get("title") or "无标题"), f_title, content_w):
        ops.append(("text", (pad_x, cur_y, tl, f_title, INK_DARK_RGB)))
        cur_y += 52
    if tags_str := "  ".join(f"#{t}" for t in (note.get("tags") or []) if str(t).strip()):
        ops.append(("text", (pad_x, cur_y + 4, tags_str, f_meta, JADE_RGB)))
        cur_y += 34
    ops.append(("rule", cur_y + 14))
    cur_y += 42

    if str(note.get("type") or "") == "sketch":
        sc = note.get("content") if isinstance(note.get("content"), dict) else {}
        ops.append(("sketch", (pad_x, cur_y, content_w, 680, sc.get("strokes") or [], sc.get("shapes") or [])))
        cur_y += 704

    for bkind, bval in _extract_render_blocks(note):
        if bkind == "spacer":
            cur_y += 18
            continue
        if bkind == "table" and isinstance(bval, list) and bval:
            n_cols = max(1, max(len(r) for r in bval))
            col_w = content_w // n_cols
            cur_y += 8
            for r_idx, row in enumerate(bval):
                cell_lines = [
                    _wrap_text_lines(mdraw, row[c_i] if c_i < len(row) else "", f_bold if r_idx == 0 else f_body, max(48, col_w - 24))
                    for c_i in range(n_cols)
                ]
                row_h = max(1, max(len(cl) for cl in cell_lines)) * 30 + 18
                ops.append(("trow", (pad_x, cur_y, n_cols, col_w, row_h, r_idx == 0, cell_lines, f_bold if r_idx == 0 else f_body)))
                cur_y += row_h
            cur_y += 18
            continue
        if bkind == "asset_img" and vault is not None:
            with contextlib.suppress(Exception):
                raw_img, _ = vault.get_asset_bytes(bval)
                im = Image.open(io.BytesIO(raw_img)).convert("RGB")
                sc_ratio = min(1.0, content_w / max(1, im.width))
                nw, nh = max(1, int(round(im.width * sc_ratio))), max(1, int(round(im.height * sc_ratio)))
                if (nw, nh) != im.size:
                    im = im.resize((nw, nh), Image.Resampling.LANCZOS)
                ops.append(("image", (pad_x, cur_y + 8, im)))
                cur_y += nh + 28
            continue
        font, lh, gap_top, gap_bot, col, indent = f_body, 36, 0, 14, INK_DARK_RGB, 0
        if bkind == "h1":
            font, lh, gap_top, gap_bot = f_h1, 44, 16, 12
        elif bkind == "h2":
            font, lh, gap_top, gap_bot = f_h2, 38, 14, 10
        elif bkind == "h3":
            font, lh, gap_top, gap_bot = f_h3, 34, 10, 8
        elif bkind == "formula":
            font, lh, gap_top, gap_bot, col, indent = f_h3, 36, 8, 14, JADE_RGB, 24
        elif bkind in ("quote", "pre"):
            col, indent, gap_top, gap_bot = INK_MUTED_RGB, 24, 6, 14
        elif bkind == "li":
            bval, indent, gap_bot = f"• {bval}", 14, 10
        cur_y += gap_top
        start_y = cur_y
        for ln in _wrap_text_lines(mdraw, str(bval), font, content_w - indent):
            ops.append(("text", (pad_x + indent, cur_y, ln, font, col)))
            cur_y += lh
        if bkind in ("quote", "formula"):
            ops.append(("qbar", (pad_x + 6, start_y + 2, max(start_y + 20, cur_y - 8))))
        cur_y += gap_bot

    canvas = Image.new("RGB", (A4_WIDTH_PX, max(620, cur_y + 68)), WARM_PAPER_RGB)
    draw = ImageDraw.Draw(canvas)
    for kind, data in ops:
        if kind == "text" and data[2]:
            draw.text((data[0], data[1]), data[2], font=data[3], fill=data[4])
        elif kind == "rule":
            draw.line([(pad_x, data), (A4_WIDTH_PX - pad_x, data)], fill=(228, 224, 214), width=2)
        elif kind == "qbar":
            draw.rounded_rectangle((data[0], data[1], data[0] + 5, data[2]), radius=2, fill=JADE_RGB)
        elif kind == "trow":
            rx, ry, nc, cw, rh, is_hdr, clines, cfont = data
            for ci in range(nc):
                cx0 = rx + ci * cw
                draw.rectangle((cx0, ry, cx0 + cw, ry + rh), fill=TABLE_HEAD_BG if is_hdr else WARM_PAPER_RGB, outline=TABLE_BORDER_RGB, width=1)
                for li_idx, cln in enumerate(clines[ci]):
                    if cln:
                        draw.text((cx0 + 12, ry + 9 + li_idx * 30), cln, font=cfont, fill=INK_DARK_RGB)
        elif kind == "image":
            canvas.paste(data[2], (data[0], data[1]))
        elif kind == "sketch":
            canvas.paste(_render_sketch_box(data[2], data[3], data[4], data[5]), (data[0], data[1]))
    return canvas


def slice_long_image_to_a4_pages(src_img: Any) -> list[Any]:
    from PIL import Image

    img = src_img.convert("RGB")
    if img.width != A4_WIDTH_PX:
        img = img.resize((A4_WIDTH_PX, max(1, int(round(img.height * (A4_WIDTH_PX / max(1, img.width)))))), Image.Resampling.LANCZOS)
    samples = [img.getpixel((x, min(4, img.height - 1))) for x in (min(4, img.width - 1), max(0, img.width - 5), img.width // 2)]
    bg_rgb = (sorted(p[0] for p in samples)[1], sorted(p[1] for p in samples)[1], sorted(p[2] for p in samples)[1])
    if img.height <= A4_HEIGHT_PX:
        page = Image.new("RGB", (A4_WIDTH_PX, A4_HEIGHT_PX), bg_rgb)
        page.paste(img, (0, min(44, max(0, (A4_HEIGHT_PX - img.height) // 2))))
        return [page]

    pad_y = 44
    nominal_step = A4_HEIGHT_PX - pad_y * 2 - PAGE_SLICE_BAND_PX
    pages: list[Any] = []
    cursor_y = 0
    while cursor_y < img.height:
        rem = img.height - cursor_y
        if rem <= A4_HEIGHT_PX - pad_y * 2:
            chunk = img.crop((0, cursor_y, A4_WIDTH_PX, img.height))
            if pages and rem < 48:
                raw_tail = chunk.tobytes()
                if all(abs(raw_tail[k] - bg_rgb[0]) + abs(raw_tail[k + 1] - bg_rgb[1]) + abs(raw_tail[k + 2] - bg_rgb[2]) <= 18 for k in range(0, len(raw_tail), 12)):
                    break
            page = Image.new("RGB", (A4_WIDTH_PX, A4_HEIGHT_PX), bg_rgb)
            page.paste(chunk, (0, pad_y if pages else 24))
            pages.append(page)
            break

        nom_y = cursor_y + nominal_step
        lo_y, hi_y = max(cursor_y + 240, nom_y - PAGE_SLICE_BAND_PX), min(img.height - 2, nom_y + PAGE_SLICE_BAND_PX)
        band_top, band_bot = max(0, lo_y - 1), min(img.height, hi_y + 2)
        band_bytes = img.crop((0, band_top, A4_WIDTH_PX, band_bot)).tobytes()
        stride = A4_WIDTH_PX * 3
        br, bg_g, bb = bg_rgb
        row_ink = [
            sum(
                diff
                for px in range(r_i * stride, (r_i + 1) * stride, 3)
                if (diff := abs(band_bytes[px] - br) + abs(band_bytes[px + 1] - bg_g) + abs(band_bytes[px + 2] - bb)) > 18
            )
            for r_i in range(band_bot - band_top)
        ]
        n_b = len(row_ink)
        best_y = min(
            range(lo_y, hi_y + 1),
            key=lambda y: (row_ink[max(0, y - band_top - 1)] + 2 * row_ink[y - band_top] + row_ink[min(n_b - 1, y - band_top + 1)]) + abs(y - nom_y) * 0.25,
        )
        page = Image.new("RGB", (A4_WIDTH_PX, A4_HEIGHT_PX), bg_rgb)
        page.paste(img.crop((0, cursor_y, A4_WIDTH_PX, best_y)), (0, pad_y if pages else 24))
        pages.append(page)
        cursor_y = best_y
    return pages or [Image.new("RGB", (A4_WIDTH_PX, A4_HEIGHT_PX), bg_rgb)]
