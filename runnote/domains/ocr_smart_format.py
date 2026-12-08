"""Pre-crop punctuation coalescing, CTC punctuation recovery, smart layout reflow, and context proofreading (`runnote/domains/ocr_smart_format.py`)."""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Sequence
from typing import Any

import numpy as np

from .ocr_layout_api import is_math_formula_text
from .ocr_preprocess import LineResult

_DELICATE_PUNCT_CHARS = frozenset("。，“”‘’\"'、：；？！（）《》【】「」『』·—….,:;?!")
_FW_ASCII_TRANS = str.maketrans(
    "０１２３４５６７８９ＡＢＣＤＥＦＧＨＩＪＫＬＭＮＯＰＱＲＳＴＵＶＷＸＹＺａｂｃｄｅｆｇｈｉｊｋｌｍｎｏｐｑｒｓｔｕｖｗｘｙｚ｡､･｢｣",
    "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz。、·「」",
)
_HIRAGANA_RE, _HANZI_RE = re.compile(r"[\u3040-\u309f]"), re.compile(r"[\u4e00-\u9fff]")
_STASH_SPAN_RE = re.compile(r"```[\s\S]*?```|`[^`\n]+`|\$\$[\s\S]*?\$\$|\$[^$\n]+\$|https?://[^\s)\]>\"']+|\][ \t]*\([^)\n]+\)")
_HEADING_TEXT_RE = re.compile(r"^(?:#{1,6}\s+\S|第[一二三四五六七八九十百零\d]+[章节篇部分条](?:[\s：:、]|$))")
_LIST_ITEM_RE = re.compile(r"^(?:[•·▪◦\-*+]\s+\S|\d{1,2}[.、)]\s*\S|[（(][\d一二三四五六七八九十]+[)）]\s*\S|[①-⑳]\s*\S|[一二三四五六七八九十]{1,3}[、.]\s*\S)")
_KV_LINE_RE = re.compile(r"^[\u4e00-\u9fffA-Za-z0-9_]{1,9}[：:]\s*\S")
_MD_RULE_OR_TABLE_RE = re.compile(r"^\s*(?:---+|\|.*\|)\s*$")
_CODE_SIGNAL_RE = re.compile(r"(?:^\s*(?:def |class |import |from |return |const |let |var |function |if\s*\(|for\s*\()|[{}();]{2,}|=>|::)")

_KATAKANA_ADJ_PAIRS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?<=[第统唯每某另同万千百十零])ー"), "一"), (re.compile(r"ー(?=[个定致些直般起样百千万亿年月日次点步部分条种名位番线层套切再二三四五六七八九十])"), "一"),
    (re.compile(r"(?<=[\u4e00-\u9fff])ー{2,}(?=[\u4e00-\u9fff])"), "——"), (re.compile(r"(?<=[\u4e00-\u9fff])ー(?=[\u4e00-\u9fff])"), "—"),
    (re.compile(r"(?<=[\u4e00-\u9fff])ニ|ニ(?=[\u4e00-\u9fff])"), "二"), (re.compile(r"(?<=[\u4e00-\u9fff])ロ|ロ(?=[\u4e00-\u9fff])"), "口"),
    (re.compile(r"(?<=[\u4e00-\u9fff])ハ|ハ(?=[\u4e00-\u9fff])"), "八"), (re.compile(r"(?<=[\u4e00-\u9fff])カ|カ(?=[\u4e00-\u9fff])"), "力"),
    (re.compile(r"(?<=[\u4e00-\u9fff])エ|エ(?=[\u4e00-\u9fff])"), "工"), (re.compile(r"(?<=[\u4e00-\u9fff])タ|タ(?=[\u4e00-\u9fff])"), "夕"),
    (re.compile(r"(?<=[\u4e00-\u9fff])ト|ト(?=[\u4e00-\u9fff])"), "卜"),
)

_COLLOCATION_FIXES: tuple[tuple[str, str], ...] = (
    ("迫不得己", "迫不得已"), ("不得己", "不得已"), ("本未倒置", "本末倒置"), ("一触既发", "一触即发"), ("己就绪", "已就绪"),
    ("自已", "自己"), ("知已", "知己"), ("克已", "克己"), ("律已", "律己"), ("己经", "已经"), ("己有", "已有"),
    ("己知", "已知"), ("己完", "已完"), ("己发", "已发"), ("而己", "而已"), ("周未", "周末"), ("未尾", "末尾"),
    ("期未", "期末"), ("岁未", "岁末"), ("月未", "月末"), ("年未", "年末"), ("末来", "未来"), ("末能", "未能"),
    ("末必", "未必"), ("末曾", "未曾"), ("末知", "未知"), ("尚末", "尚未"), ("从末", "从未"), ("末尝", "未尝"),
    ("既使", "即使"), ("立既", "立即"), ("既将", "即将"), ("即然", "既然"), ("即往", "既往"),
    ("时侯", "时候"), ("等侯", "等候"), ("气侯", "气候"), ("问侯", "问候"), ("侯选", "候选"), ("症侯", "症候"),
    ("拔打", "拨打"), ("调拔", "调拨"), ("拔款", "拨款"), ("点拔", "点拨"), ("海拨", "海拔"),
)


def coalesce_and_pad_det_boxes(
    dt_boxes: np.ndarray | None, dt_scores: Sequence[float] | None, img_w: int, img_h: int
) -> tuple[np.ndarray | None, list[float]]:
    """Absorb split same-line satellite punctuation boxes and add safe horizontal breathing cushion."""
    if dt_boxes is None or len(dt_boxes) == 0:
        return dt_boxes, list(dt_scores or [])
    boxes = np.asarray(dt_boxes, dtype=np.float32).copy()
    n = int(boxes.shape[0])
    scores = [float(s) for s in (dt_scores if dt_scores is not None and len(dt_scores) == n else [1.0] * n)]
    active = [True] * n

    def _orient_basis(q: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, float, float]:
        p0, p1, _p2, p3 = q
        dx, dy = float(p1[0] - p0[0]), float(p1[1] - p0[1])
        w_o = max(1e-4, math.hypot(dx, dy))
        h_o = max(1e-4, math.hypot(float(p3[0] - p0[0]), float(p3[1] - p0[1])))
        u = np.array([dx / w_o, dy / w_o], dtype=np.float32)
        v = np.array([-u[1], u[0]], dtype=np.float32)
        if float(np.dot(p3 - p0, v)) < 0.0:
            v = -v
        return p0, u, v, w_o, h_o

    for _pass in range(2):
        merged_any = False
        for s in range(n):
            if not active[s]:
                continue
            qs = boxes[s]
            xs0, ys0 = float(np.min(qs[:, 0])), float(np.min(qs[:, 1]))
            xs1, ys1 = float(np.max(qs[:, 0])), float(np.max(qs[:, 1]))
            ws, hs = xs1 - xs0, ys1 - ys0
            best_m, best_gap = -1, 1e9
            best_quad: np.ndarray | None = None
            for m in range(n):
                if m == s or not active[m]:
                    continue
                qm = boxes[m]
                p0, u, v, wm, hm = _orient_basis(qm)
                if wm < 1.25 * hm or float(u[0]) < 0.88:
                    continue
                if ws > 1.65 * hm or hs > 1.02 * hm or ws >= 0.48 * wm:
                    continue
                rel_m, rel_s = qm - p0, qs - p0
                um, vm = rel_m @ u, rel_m @ v
                us, vs = rel_s @ u, rel_s @ v
                um0, um1, vm0, vm1 = float(np.min(um)), float(np.max(um)), float(np.min(vm)), float(np.max(vm))
                us0, us1, vs0, vs1 = float(np.min(us)), float(np.max(us)), float(np.min(vs)), float(np.max(vs))
                hms = max(1.0, vm1 - vm0)
                hss = max(1.0, vs1 - vs0)
                v_ov = min(vm1 + 0.16 * hms, vs1) - max(vm0 - 0.16 * hms, vs0)
                if v_ov < 0.45 * hss or vs0 < vm0 - 0.30 * hms or vs1 > vm1 + 0.30 * hms:
                    continue
                gap_r, gap_l = us0 - um1, um0 - us1
                if -0.45 * hms <= gap_r <= 1.12 * hms:
                    gap = abs(gap_r)
                elif -0.45 * hms <= gap_l <= 0.85 * hms:
                    gap = abs(gap_l)
                else:
                    continue
                # Ensure no third active box sits horizontally between m and s on this row
                span_l, span_r = min(um1, us1), max(um0, us0)
                blocked = False
                for k in range(n):
                    if k in (m, s) or not active[k]:
                        continue
                    rel_k = boxes[k] - p0
                    uk, vk = rel_k @ u, rel_k @ v
                    if min(vm1, float(np.max(vk))) - max(vm0, float(np.min(vk))) > 0.25 * hms:
                        if float(np.max(uk)) > span_l + 1.0 and float(np.min(uk)) < span_r - 1.0:
                            blocked = True
                            break
                if blocked or gap >= best_gap:
                    continue
                nu0, nu1, nv0, nv1 = min(um0, us0), max(um1, us1), min(vm0, vs0), max(vm1, vs1)
                cand_q = np.stack([p0 + nu0 * u + nv0 * v, p0 + nu1 * u + nv0 * v, p0 + nu1 * u + nv1 * v, p0 + nu0 * u + nv1 * v], axis=0)
                cand_q[:, 0] = np.clip(cand_q[:, 0], 0.0, float(max(1, img_w)))
                cand_q[:, 1] = np.clip(cand_q[:, 1], 0.0, float(max(1, img_h)))
                best_m, best_gap, best_quad = m, gap, cand_q
            if best_m >= 0 and best_quad is not None:
                boxes[best_m] = best_quad
                scores[best_m] = max(scores[best_m], scores[s])
                active[s] = False
                merged_any = True
        if not merged_any:
            break

    kept_idx = [i for i in range(n) if active[i]]
    out_boxes, out_scores, m_cnt = boxes[kept_idx], [scores[i] for i in kept_idx], len(kept_idx)
    aabbs = [(float(np.min(b[:, 0])), float(np.min(b[:, 1])), float(np.max(b[:, 0])), float(np.max(b[:, 1]))) for b in out_boxes]
    padded = out_boxes.copy()
    for i in range(m_cnt):
        q = out_boxes[i]
        p0, u, v, wo, ho = _orient_basis(q)
        if wo < 0.75 * ho or float(u[0]) < 0.85:
            continue
        x0, y0, x1, y1 = aabbs[i]
        free_l, free_r = x0, max(0.0, float(img_w) - x1)
        for j in range(m_cnt):
            if i == j:
                continue
            jx0, jy0, jx1, jy1 = aabbs[j]
            if min(y1, jy1) - max(y0, jy0) > 0.20 * min(max(1.0, y1 - y0), max(1.0, jy1 - jy0)):
                if jx1 <= x0 + 2.0:
                    free_l = min(free_l, max(0.0, x0 - jx1))
                elif jx0 >= x1 - 2.0:
                    free_r = min(free_r, max(0.0, jx0 - x1))
        pad_l = min(0.30 * ho, 0.44 * free_l)
        pad_r = min(0.68 * ho if free_r >= 2.2 * ho else 0.36 * ho, 0.44 * free_r)
        pad_v = min(2.0, 0.05 * ho)
        nq = np.stack([q[0] - pad_l * u - pad_v * v, q[1] + pad_r * u - pad_v * v, q[2] + pad_r * u + pad_v * v, q[3] - pad_l * u + pad_v * v], axis=0)
        nq[:, 0] = np.clip(nq[:, 0], 0.0, float(max(1, img_w)))
        nq[:, 1] = np.clip(nq[:, 1], 0.0, float(max(1, img_h)))
        padded[i] = nq

    return padded.astype(np.float32, copy=False), out_scores


def make_punct_aware_ctc_postprocess(orig_post: Any) -> Callable[..., Any]:
    """Wrap RapidOCR CTCLabelDecode to recover delicate punctuation swallowed by uncertain CTC blanks."""
    chars = getattr(orig_post, "character", None)
    if not chars:
        return orig_post
    punct_mask = np.array([idx > 0 and ch in _DELICATE_PUNCT_CHARS for idx, ch in enumerate(chars)], dtype=bool)
    thin_sq_mask = np.array([idx > 0 and ch in ("'", "‘", "’") for idx, ch in enumerate(chars)], dtype=bool)
    if not bool(np.any(punct_mask)):
        return orig_post

    def _wrapped(preds: np.ndarray, return_word_box: bool = False, **kwargs: Any) -> Any:
        if isinstance(preds, np.ndarray) and preds.ndim == 3 and preds.shape[2] == len(punct_mask):
            blank_p = preds[:, :, 0]
            cb, ct = np.where((blank_p > 0.30) & (blank_p < 0.90))
            if cb.size > 0:
                sub = preds[cb, ct, 1:]
                top_rel = np.argmax(sub, axis=1)
                top_c, top_p, b_vals = top_rel + 1, sub[np.arange(cb.size), top_rel], blank_p[cb, ct]
                keep = ((top_p >= 0.19) & (b_vals < 0.82) & punct_mask[top_c]) | ((top_p >= 0.12) & (b_vals < 0.90) & thin_sq_mask[top_c])
                if bool(np.any(keep)):
                    work = preds.copy()
                    t_len = work.shape[1]
                    for bi, ti, ci, pi in zip(cb[keep].tolist(), ct[keep].tolist(), top_c[keep].tolist(), top_p[keep].tolist()):
                        if (ti > 0 and pi < float(preds[bi, ti - 1, ci])) or (ti + 1 < t_len and pi < float(preds[bi, ti + 1, ci])):
                            continue
                        if (ti > 0 and int(np.argmax(work[bi, ti - 1])) == ci) or (ti + 1 < t_len and int(np.argmax(work[bi, ti + 1])) == ci):
                            continue
                        work[bi, ti, ci] = max(float(work[bi, ti, 0]) + 0.02, float(pi))
                    preds = work
        return orig_post(preds, return_word_box, **kwargs)

    for attr in ("character", "dict"):
        if hasattr(orig_post, attr):
            setattr(_wrapped, attr, getattr(orig_post, attr))
    return _wrapped


def _pair_cjk_quotes_in_paragraph(para: str) -> str:
    if not _HANZI_RE.search(para):
        return para
    s = re.sub(r"(?<=[\u4e00-\u9fff：:，、。！？；\s])(?:'{2}|‘{2}|’{2}|＂|″)", '"', para)
    s = re.sub(r"(?:'{2}|‘{2}|’{2}|＂|″)(?=[\u4e00-\u9fff，、。！？；）》】\s]|$)", '"', s)
    dq_total = sum(1 for ch in s if ch in ('"', "“", "”"))
    chars = list(s)
    n = len(chars)
    open_dq = False
    open_sq = False

    def _prev_non_ws(idx: int) -> str:
        j = idx - 1
        while j >= 0 and chars[j] in (" ", "\t"):
            j -= 1
        return chars[j] if j >= 0 and chars[j] != "\n" else ""

    def _next_non_ws(idx: int) -> str:
        j = idx + 1
        while j < n and chars[j] in (" ", "\t"):
            j += 1
        return chars[j] if j < n and chars[j] != "\n" else ""

    dq_positions = [idx for idx, c in enumerate(chars) if c in ('"', "“", "”") and not (c == '"' and (idx > 0 and chars[idx - 1] == "="))]
    dq_rank = {pos: r for r, pos in enumerate(dq_positions)}
    forced_sq: dict[int, str] = {}
    open_dq_pos = -1
    open_sq_pos = -1
    conj_set = {"与", "和", "及", "或", "至", "到", "对", "跟", "同", "并", "以及", "或者", "还是"}

    for i, ch in enumerate(chars):
        if i in forced_sq:
            chars[i] = forced_sq[i]
            if forced_sq[i] == "’":
                open_sq, open_sq_pos = False, -1
            continue
        if ch in ('"', "“", "”"):
            prv, nxt = _prev_non_ws(i), _next_non_ws(i)
            if ch == '"' and (prv == "=" or (dq_total == 1 and prv.isdigit())):
                continue
            rk = dq_rank.get(i, -1)
            if (
                open_dq and open_dq_pos >= 0 and rk >= 0 and rk + 1 < len(dq_positions)
                and ("\u4e00" <= prv <= "\u9fff") and ("\u4e00" <= nxt <= "\u9fff")
            ):
                p_nx = dq_positions[rk + 1]
                if (open_sq and open_sq_pos > open_dq_pos and 1 <= (i - open_sq_pos - 1) <= 16 and not any(c in ("'", "‘", "’") for c in chars[i + 1 : p_nx])) or (
                    "\n" not in chars[i : p_nx + 1] and _prev_non_ws(p_nx) in "。！？" and not _next_non_ws(p_nx)
                    and any(k in "".join(chars[open_dq_pos + 1 : i]) for k in ("双引号", "单引号", "引号"))
                ):
                    chars[i], open_sq, open_sq_pos = "’", False, -1
                    continue
            if open_dq and open_dq_pos >= 0 and rk >= 0 and rk + 2 < len(dq_positions) and ("\u4e00" <= prv <= "\u9fff") and ("\u4e00" <= nxt <= "\u9fff"):
                p1, p2 = dq_positions[rk + 1], dq_positions[rk + 2]
                inner, tail = "".join(chars[i + 1 : p1]), "".join(chars[p1 + 1 : p2])
                outer_prv = _prev_non_ws(open_dq_pos)
                outer_span = "".join(chars[open_dq_pos + 1 : p2])
                nxt_p1, prv_p2, nxt_p2 = _next_non_ws(p1), _prev_non_ws(p2), _next_non_ws(p2)
                if (
                    1 <= len(inner) <= 16 and inner.strip() not in conj_set and not any(x in inner for x in "\n。！？；：、")
                    and (outer_prv in "：:" or any(x in outer_span for x in "。！？，；")) and outer_prv not in "、与和及或"
                    and ("\u4e00" <= nxt_p1 <= "\u9fff") and not any(x in tail for x in "\n：:")
                    and (prv_p2 in "。！？" or not nxt_p2 or nxt_p2 in "，。！？；、）》】")
                ):
                    chars[i] = "‘"
                    forced_sq[p1] = "’"
                    continue
            if not open_dq or (prv in "：:（《【「" and nxt and nxt not in "，。！？；：、）》】”’"):
                chars[i], open_dq, open_dq_pos = "“", True, i
            else:
                chars[i], open_dq, open_dq_pos = "”", False, -1
        elif ch in ("'", "‘", "’"):
            if i > 0 and i + 1 < n and chars[i - 1].isascii() and chars[i - 1].isalnum() and chars[i + 1].isascii() and chars[i + 1].isalpha():
                continue
            prv, nxt = _prev_non_ws(i), _next_non_ws(i)
            if ch == "'" and not open_sq:
                touches_cjk = bool((prv and (prv in "：:“（《【，、" or "\u4e00" <= prv <= "\u9fff")) or (nxt and "\u4e00" <= nxt <= "\u9fff"))
                if not touches_cjk:
                    continue
            if not open_sq or (prv in "：:“（《【" and nxt and nxt not in "，。！？；：、）》】”’"):
                chars[i], open_sq, open_sq_pos = "‘", True, i
            else:
                chars[i], open_sq, open_sq_pos = "’", False, -1
    return re.sub(r"(“[^”\n]*?(?:双引号|单引号|引号))([\u4e00-\u9fff]{1,6})[‘’]([^‘’”\n]*”)", r"\1‘\2’\3", "".join(chars))


def _proofread_plain_chunk(chunk: str, *, pair_quotes: bool = True) -> str:
    if not chunk:
        return chunk
    s = chunk.translate(_FW_ASCII_TRANS)
    has_hanzi = bool(_HANZI_RE.search(s))
    if has_hanzi and not _HIRAGANA_RE.search(s):
        for pat, rep in _KATAKANA_ADJ_PAIRS:
            s = pat.sub(rep, s)

    if has_hanzi:
        # 1. CJK parentheses & brackets FIRST so trailing ASCII punctuation sees ）/】
        s = re.sub(r"(?<![A-Za-z0-9_])\(([^()\n]*[\u4e00-\u9fff][^()\n]*)\)", r"（\1）", s)
        s = re.sub(r"(?<![!\[A-Za-z0-9_])\[([^\[\]\n]*[\u4e00-\u9fff][^\[\]\n]*)\](?![\(\]])", r"【\1】", s)

        # 2. Ellipsis & em-dash before single period
        s = re.sub(r"(?<=[\u4e00-\u9fff])(?:\.{3,}|。{3,}|·{3,})", "……", s)
        s = re.sub(r"(?:\.{3,}|。{3,}|·{3,})(?=[\u4e00-\u9fff])", "……", s)
        s = re.sub(r"(?<=[\u4e00-\u9fff])--(?=[\u4e00-\u9fff])", "——", s)

        # 3. Period & trailing o/O/0 misread recovery
        s = re.sub(r"(?<=[\u4e00-\u9fff])[.．](?![0-9A-Za-z_])", "。", s)
        s = re.sub(r"(?<=[”’）》】」])[.．](?![0-9A-Za-z_])", "。", s)
        s = re.sub(r"(?<=[\u4e00-\u9fff][\"'])[.](?![0-9A-Za-z_])", "。", s)
        s = re.sub(r"(?<=[\u4e00-\u9fff])[oO](?=(?:[”’）》】\"']\s*)?(?:$|\n)|[”’\"'][，、；！？])", "。", s)
        s = re.sub(r"(?<=[\u4e00-\u9fff])[·•](?=(?:[”’）》】\"']\s*)?(?:$|\n))", "。", s)
        s = re.sub(r"(?<=[\u4e00-\u9fff][”’）》】」])0(?=[ \t]*(?:$|\n))", "。", s)
        s = re.sub(r"(?<=[\u4e00-\u9fff]{2})(?<![零一二三四五六七八九十百千万第号版代型等于为从至到比占达超近约满破])0(?=[”’][ \t]*(?:$|\n))", "。", s)

        # 4. Comma, colon, semicolon, question, exclamation in CJK context
        for pat_s, rep_s in (
            (r"(?<=[\u4e00-\u9fff]),(?=[\u4e00-\u9fff0-9A-Za-z“”‘’\"'（【《\s]|$)", "，"), (r"(?<=[”’）》】」]),", "，"),
            (r"(?<=[0-9A-Za-z%]),[ ]?(?=[\u4e00-\u9fff“‘])", "，"),
            (r"(?<=[\u4e00-\u9fff]);", "；"), (r"(?<=[”’）》】」]);", "；"),
            (r"(?<=[\u4e00-\u9fff]):(?!//)", "："), (r"(?<=[”’）》】」]):(?!//)", "："),
            (r"(?<=[\u4e00-\u9fff])\?", "？"), (r"(?<=[”’）》】」])\?", "？"),
            (r"(?<=[\u4e00-\u9fff])!", "！"), (r"(?<=[”’）》】」])!", "！"),
        ):
            s = re.sub(pat_s, rep_s, s)

        # 5. Remove single spurious OCR space between CJK / fullwidth CJK punctuation (preserving 2+ space table gaps & chapter titles)
        s = re.sub(r"(?m)^(#*\s*第[一二三四五六七八九十百零\d]+[章节篇部分条]) (?=[\u4e00-\u9fff])", lambda m: m.group(1) + "\x01", s)
        s = re.sub(r"(?<=[\u4e00-\u9fff])(?<! ) (?! )(?=[\u4e00-\u9fff，。！？；：、“”‘’（《【）》】」』])", "", s)
        s = re.sub(r"(?<=[，。！？；：、“‘（《【「『])(?<! ) (?! )(?=[\u4e00-\u9fff])", "", s)
        s = re.sub(r"(?<=[，、])(?<! ) (?! )(?=[0-9“‘（《【])", "", s)
        s = re.sub(r"(?<=[”’）》】」』])(?<! ) (?! )(?=[，。！？；：、\u4e00-\u9fff])", "", s)
        s = s.replace("\x01", " ")

        # Numeric/unit lookalikes & Chinese year
        for _ in range(2):
            s = re.sub(r"(?<=\d)[Oo](?=\d|[年月日号%元秒分时天个次页条万亿]|(?:\.\d))", "0", s)
        s = re.sub(r"(?<![A-Za-z\d])[Oo](?=\.\d)", "0", s)
        s = re.sub(r"(?<![A-Za-z\d])[lI](?=\d0\b|\d{1,2}[%元年月日号秒分时])", "1", s)
        s = re.sub(r"二[口0O]二([零一二三四五六七八九十])(?=年)", r"二〇二\1", s)

        for wrong, right in _COLLOCATION_FIXES:
            if wrong in s:
                s = s.replace(wrong, right)

        if pair_quotes:
            s = "\n\n".join(_pair_cjk_quotes_in_paragraph(p) for p in s.split("\n\n"))
            # Re-clean period right before/after newly paired closing quote (e.g. "跨行引用.” -> “跨行引用。”)
            s = re.sub(r"(?<=[\u4e00-\u9fff])[.．](?=[”’）》】])", "。", s)
            s = re.sub(r"(?<=[\u4e00-\u9fff][”’）》】])[.．](?![0-9A-Za-z_])", "。", s)
    return s


def proofread_ocr_text(text: str, *, pair_quotes: bool = True) -> str:
    """Context-aware CJK punctuation, quote pairing, and lexical disambiguation preserving code/URLs/numbers."""
    if not text:
        return ""
    stashed: list[str] = []

    def _stash(m: re.Match[str]) -> str:
        tok = f"\x00RNSTASH{len(stashed)}\x00"
        stashed.append(m.group(0))
        return tok

    work = _STASH_SPAN_RE.sub(_stash, text)
    work = _proofread_plain_chunk(work, pair_quotes=pair_quotes)
    if stashed:
        work = re.sub(r"\x00RNSTASH(\d+)\x00", lambda m: stashed[int(m.group(1))], work)
    return work


def proofread_ocr_line(text: str) -> str:
    """Proofread a single OCR box/cell text (pairing quotes only when self-contained in the box)."""
    if not text:
        return ""
    dq_cnt, sq_cnt = sum(1 for c in text if c in ('"', "“", "”")), sum(1 for c in text if c in ("‘", "’"))
    return proofread_ocr_text(text, pair_quotes=(dq_cnt % 2 == 0 and sq_cnt % 2 == 0))


def _join_soft_wrapped_text(prev_txt: str, curr_txt: str) -> str:
    a, b = prev_txt.rstrip(), curr_txt.lstrip()
    if not a or not b:
        return b or a
    if len(a) >= 2 and a[-1] == "-" and a[-2].isascii() and a[-2].isalpha() and b[0].isascii() and b[0].islower():
        return a[:-1] + b
    is_cjk = lambda c: ("\u3000" <= c <= "\u9fff") or ("\uff00" <= c <= "\uffef") or c in "“”‘’—…"
    return (a + b) if (is_cjk(a[-1]) or is_cjk(b[0])) else f"{a} {b}"


def _has_unclosed_cjk_open(txt: str) -> bool:
    return any(txt.count(op) > txt.count(cl) for op, cl in (("“", "”"), ("‘", "’"), ("（", "）"), ("《", "》"), ("【", "】"), ("「", "」"))) or (txt.count('"') % 2 == 1)


def reflow_column_blocks(rows: Sequence[Sequence[LineResult]], *, join_row_fn: Callable[[Sequence[LineResult]], str], span_fn: Callable[[LineResult], tuple[float, float, float, float, float]]) -> list[tuple[str, str, float, int]]:
    """Reflow visual rows within a single reading-order column into semantic blocks `(kind, text, y_top, lines_merged)`."""
    row_infos: list[dict[str, Any]] = []
    for row in rows:
        if raw := join_row_fn(row).strip():
            sps = [span_fn(seg) for seg in row]
            row_infos.append({"text": raw, "xl": min(s[0] for s in sps), "xr": max(s[1] for s in sps), "yt": min(s[2] for s in sps), "yb": max(s[3] for s in sps), "h": max(1.0, float(np.median([s[4] for s in sps]))), "wide_gap": "  " in raw})
    if not row_infos:
        return []
    if len(row_infos) == 1:
        only = row_infos[0]
        t0 = proofread_ocr_text(only["text"])
        k0 = "formula" if is_math_formula_text(t0) else ("heading" if _HEADING_TEXT_RE.match(t0) else "para")
        return [(k0, t0, float(only["yt"]), 1)]

    xls = np.array([r["xl"] for r in row_infos], dtype=np.float64)
    xrs = np.array([r["xr"] for r in row_infos], dtype=np.float64)
    med_h = max(1.0, float(np.median([r["h"] for r in row_infos])))
    col_left, col_right = float(np.percentile(xls, 15)), float(np.percentile(xrs, 85))
    col_w = max(1.0, col_right - col_left)
    pos_gaps = [float(row_infos[i]["yt"] - row_infos[i - 1]["yb"]) for i in range(1, len(row_infos)) if -0.25 * med_h <= (row_infos[i]["yt"] - row_infos[i - 1]["yb"]) <= 3.0 * med_h]
    med_gap = float(np.median(pos_gaps)) if pos_gaps else 0.45 * med_h

    for r in row_infos:
        txt, rw = r["text"], r["xr"] - r["xl"]
        centered_short = (
            len(row_infos) >= 3 and col_w >= 8.0 * med_h and (r["xl"] - col_left) >= 0.14 * col_w
            and (col_right - r["xr"]) >= 0.14 * col_w and rw <= 0.74 * col_w and len(txt) <= 32
            and not txt.endswith(("。", "，", "；", "、", ",", "."))
        )
        if _MD_RULE_OR_TABLE_RE.match(txt) or r["wide_gap"]:
            r["kind"] = "kv"
        elif is_math_formula_text(txt):
            r["kind"] = "formula"
        elif _CODE_SIGNAL_RE.search(txt):
            r["kind"] = "code"
        elif r["h"] >= 1.28 * med_h or centered_short or _HEADING_TEXT_RE.match(txt):
            r["kind"] = "heading"
        elif _LIST_ITEM_RE.match(txt):
            r["kind"] = "list"
        elif _KV_LINE_RE.match(txt) and (r["xr"] - col_left) < 0.84 * col_w:
            r["kind"] = "kv"
        else:
            r["kind"] = "para"
    merged: list[dict[str, Any]] = [dict(row_infos[0], lines_merged=1)]
    max_soft_gap = max(med_h * 0.85, min(med_h * 1.15, med_gap * 1.68))
    for curr in row_infos[1:]:
        prev = merged[-1]
        v_gap, prev_fill, curr_indent = float(curr["yt"] - prev["yb"]), (float(prev["xr"]) - col_left) / col_w, float(curr["xl"]) - col_left
        if (
            col_w >= 7.2 * med_h and prev["kind"] in ("para", "list") and curr["kind"] == "para"
            and -0.35 * med_h <= v_gap <= max_soft_gap and curr_indent < 1.35 * med_h and not _KV_LINE_RE.match(prev["text"])
        ):
            ptxt = prev["text"]
            unclosed = _has_unclosed_cjk_open(ptxt)
            ends_term = ptxt.endswith(("。", "！", "？", ".", "!", "?", "；", ";"))
            if not ptxt.endswith(("：", ":")) and ((unclosed and prev_fill >= 0.62) or (not ends_term and prev_fill >= 0.74) or (ends_term and prev_fill >= 0.88 and curr_indent < 0.85 * med_h)):
                prev["text"] = _join_soft_wrapped_text(ptxt, curr["text"])
                prev["yb"], prev["xr"], prev["lines_merged"] = max(float(prev["yb"]), float(curr["yb"])), float(curr["xr"]), int(prev["lines_merged"]) + 1
                continue
        merged.append(dict(curr, lines_merged=1))
    return [(str(b["kind"]), proofread_ocr_text(str(b["text"])), float(b["yt"]), int(b["lines_merged"])) for b in merged]


def format_reflowed_column_text(blocks_with_meta: Sequence[tuple[str, str, float, int]]) -> str:
    """Format semantic blocks within a column using clean paragraph/line separators."""
    if not blocks_with_meta:
        return ""
    multi_line_prose = any(b[3] >= 2 for b in blocks_with_meta)
    parts: list[str] = [blocks_with_meta[0][1]]
    for idx in range(1, len(blocks_with_meta)):
        prev_k = blocks_with_meta[idx - 1][0]
        curr_k, curr_t, _, _ = blocks_with_meta[idx]
        if prev_k == "heading" or curr_k == "heading" or (multi_line_prose and "para" in (prev_k, curr_k)):
            sep = "\n\n"
        else:
            sep = "\n"
        parts.append(sep + curr_t)
    return "".join(parts)


def reflow_and_proofread_columns(
    columns: Sequence[Sequence[Sequence[LineResult]]], *, join_row_fn: Callable[[Sequence[LineResult]], str], span_fn: Callable[[LineResult], tuple[float, float, float, float, float]],
) -> str:
    """Reflow each XY-cut column independently and join columns with double newline."""
    col_texts: list[str] = []
    for col_rows in columns:
        if not col_rows:
            continue
        blocks = reflow_column_blocks(col_rows, join_row_fn=join_row_fn, span_fn=span_fn)
        txt = format_reflowed_column_text(blocks).strip()
        if txt:
            col_texts.append(txt)
    return "\n\n".join(col_texts)
