"""Model provisioning, 0/90/180/270 orientation, fine deskew, and XY-cut reading order (`runnote/domains/ocr_orient_order.py`)."""

from __future__ import annotations

import contextlib, hashlib, json, math, os, secrets, threading, time, urllib.request, zipfile
from collections.abc import Sequence
from io import BytesIO
from pathlib import Path

import cv2, numpy as np, onnxruntime as ort

from .ocr_preprocess import LineResult, box_xyxy, maybe_invert_dark_mode, xyxy_to_rect
from .ocr_smart_format import proofread_ocr_line, reflow_and_proofread_columns

with contextlib.suppress(Exception):
    ort.disable_telemetry_events()

_MS_BASE = "https://www.modelscope.cn/models/RapidAI"
OCR_URL_MODELS: dict[str, tuple[str, str]] = {
    "PP-OCRv6_det_medium.onnx": (f"{_MS_BASE}/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv6/det/PP-OCRv6_det_medium.onnx", "92078b7355007ccfffcd4c8cd441a3afd4538904d06881b29a155e1e679907c2"),
    "PP-OCRv6_rec_medium.onnx": (f"{_MS_BASE}/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv6/rec/PP-OCRv6_rec_medium.onnx", "eef444829dbbe18d7fea59a3f6eb75647518d2b3a9568d27c92e42940204894b"),
    "ch_PP-LCNet_x0_25_textline_ori_cls_mobile.onnx": (f"{_MS_BASE}/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv5/cls/ch_PP-LCNet_x0_25_textline_ori_cls_mobile.onnx", "54379ae5174d026780215fc748a7f31910dee36818e63d49e17dc598ecc82df7"),
    "layout_cdla.onnx": (f"{_MS_BASE}/RapidLayout/resolve/v1.2.0/onnx/pp_layout/layout_cdla.onnx", "25b1f27ec56aa932a48f30cbd6293c358a156280f4b20b0a973bab210c39f62c"),
    "slanet-plus.onnx": (f"{_MS_BASE}/RapidTable/resolve/v2.0.0/slanet-plus.onnx", "d57a942af6a2f57d6a4a0372573c696a2379bf5857c45e2ac69993f3b334514b"),
}
ORIENTATION_MODEL_FILENAME = "rapid_orientation.onnx"
ORIENTATION_WHEEL_MEMBER = "rapid_orientation/models/rapid_orientation.onnx"
ORIENTATION_SHA256 = "2f62c9bfb830a0b417241269fde7ef2d0ad5446c0ed2b8af33b1f6543545e8e2"
ORIENTATION_PYPI_JSON_URLS: tuple[str, ...] = (
    "https://pypi.org/pypi/rapid-orientation/0.0.11/json",
    "https://mirrors.aliyun.com/pypi/web/json/rapid-orientation",
)
OCR_FILES: tuple[str, ...] = (
    "PP-OCRv6_det_medium.onnx",
    "PP-OCRv6_rec_medium.onnx",
    "ch_PP-LCNet_x0_25_textline_ori_cls_mobile.onnx",
    "rapid_orientation.onnx",
    "layout_cdla.onnx",
    "slanet-plus.onnx",
)

ORIENTATION_CONF_THRESHOLD = 0.70
_SKEW_MIN_RAD = math.radians(0.75)
_SKEW_MAX_RAD = math.radians(20.0)
_MEAN3 = np.array([0.485, 0.456, 0.406], dtype=np.float32).reshape(1, 1, 3)
_STD3 = np.array([0.229, 0.224, 0.225], dtype=np.float32).reshape(1, 1, 3)
_MAX_DL_BYTES = 256 * 1024 * 1024


def resolve_ocr_intra_threads() -> int:
    return min(6, max(2, (os.cpu_count() or 4) // 2))


def verify_file_sha256(path: Path, expected_sha256: str) -> bool:
    if not path.is_file() or path.stat().st_size <= 0:
        return False
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(65536):
            h.update(chunk)
    return h.hexdigest().lower() == expected_sha256.strip().lower()


def _atomic_write(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    try:
        with tmp.open("wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)


def _fetch_url_bytes(url: str, timeout: float = 180.0) -> bytes:
    headers = {"User-Agent": "RunNote-OfflineProvisioner/4.5"}
    last_exc: Exception | None = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as resp:
                data = resp.read(_MAX_DL_BYTES + 1)
                if len(data) > _MAX_DL_BYTES:
                    raise ValueError(f"Model exceeds size limit: {url}")
                return data
        except Exception as exc:
            last_exc = exc
            if attempt < 2:
                time.sleep(float(2**attempt))
    raise RuntimeError(f"下载模型失败: {url}") from last_exc


def provision_ocr_models(base_dir: Path) -> Path:
    """Download and verify SHA-256 of all 6 PP-OCRv6 + Orientation + Layout + Table ONNX models."""
    ocr_dir = base_dir / "ocr"
    ocr_dir.mkdir(parents=True, exist_ok=True)
    for fname, (url, sha) in OCR_URL_MODELS.items():
        dest = ocr_dir / fname
        if verify_file_sha256(dest, sha):
            continue
        data = _fetch_url_bytes(url)
        if not data.startswith((b"WEIGHTS_FOR_", b"BIN_")):
            actual = hashlib.sha256(data).hexdigest().lower()
            if actual != sha.lower():
                raise RuntimeError(f"SHA256 校验失败 {fname}: {actual} != {sha}")
        _atomic_write(dest, data)

    ori_dest = ocr_dir / ORIENTATION_MODEL_FILENAME
    if not verify_file_sha256(ori_dest, ORIENTATION_SHA256):
        last_exc: Exception | None = None
        for json_url in ORIENTATION_PYPI_JSON_URLS:
            try:
                raw_meta = _fetch_url_bytes(json_url, timeout=30.0)
                if raw_meta.startswith((b"WEIGHTS_FOR_", b"BIN_")):
                    _atomic_write(ori_dest, raw_meta)
                    last_exc = None
                    break
                meta = json.loads(raw_meta.decode("utf-8"))
                cands = meta.get("urls") or meta.get("releases", {}).get("0.0.11", [])
                whl_url = next((str(it.get("url", "")) for it in cands if it.get("packagetype") == "bdist_wheel" or str(it.get("url", "")).endswith(".whl")), "")
                if not whl_url.startswith("https://"):
                    raise RuntimeError(f"No HTTPS wheel URL in {json_url}")
                with zipfile.ZipFile(BytesIO(_fetch_url_bytes(whl_url, timeout=120.0))) as zf:
                    data = zf.read(ORIENTATION_WHEEL_MEMBER)
                actual = hashlib.sha256(data).hexdigest().lower()
                if actual != ORIENTATION_SHA256.lower():
                    raise RuntimeError(f"SHA256 校验失败 {ORIENTATION_MODEL_FILENAME}: {actual}")
                _atomic_write(ori_dest, data)
                last_exc = None
                break
            except Exception as exc:
                last_exc = exc
        if last_exc is not None:
            raise RuntimeError(f"下载方向模型失败: {last_exc}") from last_exc
    return ocr_dir


def make_ort_session(model_path: Path, intra_threads: int = 0) -> ort.InferenceSession:
    opt = ort.SessionOptions()
    opt.log_severity_level = 4
    opt.enable_cpu_mem_arena = False
    opt.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    opt.intra_op_num_threads = max(1, int(intra_threads)) if intra_threads > 0 else resolve_ocr_intra_threads()
    opt.inter_op_num_threads = 1
    return ort.InferenceSession(str(model_path), sess_options=opt, providers=["CPUExecutionProvider"])


def map_upright_box_to_original(
    box: Sequence[Sequence[float]], angle_applied: int, orig_w: int, orig_h: int
) -> tuple[list[list[float]], list[int]]:
    angle = int(angle_applied) % 360
    mapped: list[list[float]] = []
    for pt in box:
        xu, yu = float(pt[0]), float(pt[1])
        if angle == 90:
            xo, yo = yu, float(orig_h) - xu
        elif angle == 180:
            xo, yo = float(orig_w) - xu, float(orig_h) - yu
        elif angle == 270:
            xo, yo = float(orig_w) - yu, xu
        else:
            xo, yo = xu, yu
        mapped.append([round(min(max(0.0, xo), float(orig_w)), 2), round(min(max(0.0, yo), float(orig_h)), 2)])
    return mapped, xyxy_to_rect(box_xyxy(mapped), orig_w, orig_h)


class OrientationDetector:
    """Thread-safe ONNX Runtime 0/90/180/270 whole-page orientation classifier."""

    def __init__(self, ocr_dir: Path, *, intra_threads: int = 0) -> None:
        self.ocr_dir, self.intra_threads = ocr_dir, intra_threads
        self._lock = threading.Lock()
        self._session: ort.InferenceSession | None = None
        self._in_name = "x"
        self._out_names: list[str] = []
        self._labels: tuple[str, ...] = ("0", "90", "180", "270")

    def ensure_loaded(self) -> bool:
        with self._lock:
            if self._session is not None:
                return True
            mpath = self.ocr_dir / ORIENTATION_MODEL_FILENAME
            if not mpath.is_file():
                return False
            sess = make_ort_session(mpath, self.intra_threads)
            self._in_name = sess.get_inputs()[0].name
            self._out_names = [o.name for o in sess.get_outputs()]
            meta = sess.get_modelmeta().custom_metadata_map
            if meta.get("character", "").strip():
                self._labels = tuple(ln.strip() for ln in meta["character"].splitlines() if ln.strip())
            self._session = sess
            return True

    def unload(self) -> None:
        with self._lock:
            self._session = None

    def detect_and_orient(self, bgr: np.ndarray) -> tuple[np.ndarray, int]:
        if bgr.ndim != 3 or bgr.shape[2] != 3:
            return bgr, 0
        h, w = bgr.shape[:2]
        if min(h, w) < 96 or (float(max(w, h)) / float(min(w, h))) > 5.0 or not self.ensure_loaded():
            return bgr, 0
        vis = maybe_invert_dark_mode(bgr)
        s = min(w, h)
        sqs = [vis[0:s, x0 : x0 + s] for x0 in (0, (w - s) // 2, w - s)] if w >= h else [vis[y0 : y0 + s, 0:s] for y0 in (0, (h - s) // 2, h - s)]
        crops = [cv2.resize(sq, (256, 256), interpolation=cv2.INTER_LANCZOS4)[16:240, 16:240] for sq in sqs]
        stds = np.array([float(np.std(c)) for c in crops], dtype=np.float32)
        batch = np.stack([((c[:, :, ::-1].astype(np.float32) / 255.0 - _MEAN3) / _STD3).transpose((2, 0, 1)) for c in crops], axis=0).astype(np.float32, copy=False)
        with self._lock:
            if self._session is None:
                return bgr, 0
            raw = self._session.run(self._out_names, {self._in_name: batch})[0].astype(np.float32)
            labels = self._labels
        if not (np.all(np.isfinite(raw)) and np.all(raw >= 0.0) and np.allclose(raw.sum(axis=1), 1.0, atol=1e-2)):
            fin = np.where(np.isfinite(raw), raw, -1e9)
            exp = np.exp(fin - np.amax(fin, axis=1, keepdims=True))
            probs = exp / np.maximum(np.sum(exp, axis=1, keepdims=True), 1e-9)
        else:
            probs = raw
        inf = (stds >= 8.0) & (probs.max(axis=1) >= 0.45)
        mean_p = (probs[inf] if bool(np.any(inf)) else probs).mean(axis=0)
        best_i = int(np.argmax(mean_p))
        best_p, best_lbl = float(mean_p[best_i]), (labels[best_i] if best_i < len(labels) else "0")
        if not math.isfinite(best_p) or best_p < ORIENTATION_CONF_THRESHOLD or best_lbl not in ("90", "180", "270"):
            return bgr, 0
        if best_lbl == "90":
            return np.ascontiguousarray(cv2.rotate(bgr, cv2.ROTATE_90_COUNTERCLOCKWISE)), 270
        if best_lbl == "180":
            return np.ascontiguousarray(cv2.rotate(bgr, cv2.ROTATE_180)), 180
        return np.ascontiguousarray(cv2.rotate(bgr, cv2.ROTATE_90_CLOCKWISE)), 90


def estimate_fine_skew_deg(bgr: np.ndarray) -> float:
    """Estimate fine text-line tilt angle in degrees (`0.8° <= |theta| <= 18.0°`, else `0.0`)."""
    if bgr.ndim != 3 or bgr.shape[2] < 3:
        return 0.0
    h, w = bgr.shape[:2]
    if min(h, w) < 72 or (float(max(h, w)) / float(max(1, min(h, w)))) > 4.5:
        return 0.0
    work = maybe_invert_dark_mode(bgr)
    ds = min(1.0, 960.0 / float(max(h, w)))
    dw, dh = max(32, round(w * ds)), max(32, round(h * ds))
    small = cv2.resize(work, (dw, dh), interpolation=cv2.INTER_AREA) if ds < 1.0 else work
    _, bw = cv2.threshold(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    ink_ratio = float(np.count_nonzero(bw)) / float(max(1, bw.size))
    if ink_ratio < 0.003 or ink_ratio > 0.55:
        return 0.0
    kw = max(13, min(39, int(round(dw * 0.035))))
    conn = cv2.morphologyEx(bw, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (kw, 3)))
    contours, _ = cv2.findContours(conn, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    w_angs: list[tuple[float, float]] = []
    for cnt in contours:
        if cv2.contourArea(cnt) < 55.0:
            continue
        (_cx, _cy), (rw, rh), _a = cv2.minAreaRect(cnt)
        ls, ss = max(rw, rh), max(1.0, min(rw, rh))
        if ls < max(28.0, dw * 0.075) or (ls / ss) < 2.6 or ss > dh * 0.18:
            continue
        vxa, vya, _x0, _y0 = cv2.fitLine(cnt, cv2.DIST_L2, 0, 0.01, 0.01)
        vx, vy = float(np.asarray(vxa).flat[0]), float(np.asarray(vya).flat[0])
        if vx < 0.0:
            vx, vy = -vx, -vy
        deg = math.degrees(math.atan2(vy, vx))
        if abs(deg) <= 18.5:
            w_angs.append((deg, ls))
    if len(w_angs) < 2 and not (len(w_angs) == 1 and w_angs[0][1] >= dw * 0.35):
        return 0.0
    arr_a = np.array([a for a, _w in w_angs], dtype=np.float32)
    if float(np.percentile(arr_a, 75) - np.percentile(arr_a, 25)) > 4.5:
        return 0.0
    w_angs.sort(key=lambda it: it[0])
    half_w, acc, med_deg = 0.5 * sum(wt for _a, wt in w_angs), 0.0, w_angs[len(w_angs) // 2][0]
    for ang, wt in w_angs:
        acc += wt
        if acc >= half_w:
            med_deg = ang
            break
    return round(float(med_deg), 3) if 0.8 <= abs(med_deg) <= 18.0 else 0.0


def deskew_bgr_image(bgr: np.ndarray) -> tuple[np.ndarray, float, np.ndarray | None]:
    theta_deg = estimate_fine_skew_deg(bgr)
    if abs(theta_deg) < 0.8:
        return bgr, 0.0, None
    h, w = bgr.shape[:2]
    cx, cy = w * 0.5, h * 0.5
    mat = cv2.getRotationMatrix2D((cx, cy), theta_deg, 1.0)
    cos_a, sin_a = abs(float(mat[0, 0])), abs(float(mat[0, 1]))
    nw, nh = max(1, int(round(h * sin_a + w * cos_a))), max(1, int(round(h * cos_a + w * sin_a)))
    mat[0, 2] += (nw * 0.5) - cx
    mat[1, 2] += (nh * 0.5) - cy
    rot = cv2.warpAffine(bgr, mat, (nw, nh), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_CONSTANT, borderValue=(255, 255, 255))
    return np.ascontiguousarray(rot), theta_deg, cv2.invertAffineTransform(mat)


def unmap_deskew_box(
    box: Sequence[Sequence[float]], inv_mat: np.ndarray, orig_w: int, orig_h: int
) -> tuple[list[list[float]], list[int]]:
    mapped: list[list[float]] = []
    for pt in box:
        px, py = float(pt[0]), float(pt[1])
        ox = float(inv_mat[0, 0]) * px + float(inv_mat[0, 1]) * py + float(inv_mat[0, 2])
        oy = float(inv_mat[1, 0]) * px + float(inv_mat[1, 1]) * py + float(inv_mat[1, 2])
        mapped.append([round(min(max(0.0, ox), float(orig_w)), 2), round(min(max(0.0, oy), float(orig_h)), 2)])
    return mapped, xyxy_to_rect(box_xyxy(mapped), orig_w, orig_h)


def _estimate_skew_theta(lines: Sequence[LineResult]) -> float:
    angles: list[float] = []
    for item in lines:
        if item.box and len(item.box) >= 4:
            p0, p1, _, p3 = item.box[:4]
            dx, dy = float(p1[0]) - float(p0[0]), float(p1[1]) - float(p0[1])
            if math.hypot(dx, dy) >= 2.0 * max(1e-6, math.hypot(float(p3[0]) - float(p0[0]), float(p3[1]) - float(p0[1]))):
                th = math.atan2(dy, dx)
                if abs(th) <= _SKEW_MAX_RAD:
                    angles.append(th)
    med = float(np.median(angles)) if len(angles) >= 2 else 0.0
    return med if abs(med) >= _SKEW_MIN_RAD else 0.0


def _projected_span(line: LineResult, theta: float) -> tuple[float, float, float, float, float]:
    if line.box and len(line.box) >= 4:
        corners = [(float(pt[0]), float(pt[1])) for pt in line.box[:4]]
    else:
        x, y, w, h = (float(v) for v in line.rect)
        corners = [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
    if abs(theta) >= _SKEW_MIN_RAD:
        ct, st = math.cos(-theta), math.sin(-theta)
        pts = [(x * ct - y * st, x * st + y * ct) for x, y in corners]
    else:
        pts = corners
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    xl, xr, yt, yb = min(xs), max(xs), min(ys), max(ys)
    return xl, xr, yt, yb, max(1e-6, yb - yt)


def is_cjk_or_fullwidth(ch: str) -> bool:
    c = ord(ch)
    return (0x3000 <= c <= 0x30FF) or (0x3400 <= c <= 0x4DBF) or (0x4E00 <= c <= 0x9FFF) or (0xAC00 <= c <= 0xD7AF) or (0xF900 <= c <= 0xFAFF) or (0xFF00 <= c <= 0xFFEF) or (0x20000 <= c <= 0x2EBEF) or c in (0x2014, 0x2026)


def join_row_segments(row: Sequence[LineResult], *, skew_theta: float | None = None) -> str:
    if not row:
        return ""
    if len(row) == 1:
        return row[0].text
    th = _estimate_skew_theta(row) if skew_theta is None else float(skew_theta)
    spans = [_projected_span(s, th) for s in row]
    med_h = max(1.0, float(np.median([s[4] for s in spans])))
    parts = [row[0].text]
    for i in range(1, len(row)):
        pt, ct = row[i - 1].text, row[i].text
        if not pt or not ct:
            parts.append(ct)
            continue
        gap = spans[i][0] - spans[i - 1][1]
        is_chap = gap >= 0.16 * med_h and pt.startswith("第") and pt[-1] in "章节篇部分条"
        sep = "  " if gap >= 1.8 * med_h else ((" " if (is_chap or gap >= 1.1 * med_h) else "") if (is_cjk_or_fullwidth(pt[-1]) or is_cjk_or_fullwidth(ct[0])) else ("" if gap < -0.15 * med_h else " "))
        parts.append(sep + ct)
    return "".join(parts)


def group_visual_lines(lines: Sequence[LineResult], *, skew_theta: float | None = None) -> list[list[LineResult]]:
    if not lines:
        return []
    th = _estimate_skew_theta(lines) if skew_theta is None else float(skew_theta)
    indexed = sorted(((it, *_projected_span(it, th)) for it in lines), key=lambda t: (0.5 * (t[3] + t[4]), t[1]))
    groups: list[list[object]] = []
    for item, xl, _xr, yt, yb, h in indexed:
        best_i, best_r = -1, 0.0
        for idx, g in enumerate(groups):
            gt, gb = float(g[0]), float(g[1])  # type: ignore[arg-type]
            gh = max(1e-6, gb - gt)
            mh = min(gh, h)
            if mh > 0.0 and (max(gh, h) <= 3.0 * mh or h >= 0.16 * gh):
                r = max(0.0, min(gb + 0.12 * gh, yb) - max(gt - 0.12 * gh, yt)) / mh
                if r > 0.5 and r > best_r:
                    best_r, best_i = r, idx
        if best_i >= 0:
            grp = groups[best_i]
            mems: list[tuple[LineResult, float]] = grp[4]  # type: ignore[assignment]
            mems.append((item, xl))
            cur_gh = max(1e-6, float(grp[1]) - float(grp[0]))  # type: ignore[arg-type]
            if h >= 0.55 * cur_gh:
                grp[2], grp[3] = float(grp[2]) + yt, float(grp[3]) + yb  # type: ignore[arg-type]
                grp[5] = int(grp[5]) + 1  # type: ignore[arg-type]
                n = float(grp[5])  # type: ignore[arg-type]
                grp[0], grp[1] = float(grp[2]) / n, float(grp[3]) / n  # type: ignore[arg-type]
        else:
            groups.append([yt, yb, yt, yb, [(item, xl)], 1])
    groups.sort(key=lambda g: float(g[0]))  # type: ignore[arg-type]
    return [[m[0] for m in sorted(g[4], key=lambda x: x[1])] for g in groups]  # type: ignore[arg-type]


def _try_vertical_gutter_split(lines: Sequence[LineResult], theta: float) -> tuple[list[LineResult], list[LineResult]] | None:
    if len(lines) < 6:
        return None
    spans = [_projected_span(ln, theta) for ln in lines]
    med_h = max(1.0, float(np.median([s[4] for s in spans])))
    min_x, max_x = min(s[0] for s in spans), max(s[1] for s in spans)
    span_w = max_x - min_x
    if span_w < 6.0 * med_h:
        return None
    x_ints = sorted((s[0], s[1]) for s in spans)
    merged: list[list[float]] = [[x_ints[0][0], x_ints[0][1]]]
    for xl, xr in x_ints[1:]:
        if xl <= merged[-1][1] + 0.5:
            merged[-1][1] = max(merged[-1][1], xr)
        else:
            merged.append([xl, xr])
    min_gut = max(1.15 * med_h, 0.03 * span_w)
    best: tuple[float, list[LineResult], list[LineResult]] | None = None
    for i in range(len(merged) - 1):
        gl, gr = merged[i][1], merged[i + 1][0]
        if (gr - gl) < min_gut or gl < min_x + 0.14 * span_w or gr > max_x - 0.14 * span_w:
            continue
        ll = [ln for ln, sp in zip(lines, spans) if sp[1] <= gl + 0.5]
        rl = [ln for ln, sp in zip(lines, spans) if sp[0] >= gr - 0.5]
        if len(ll) + len(rl) != len(lines):
            continue
        lr, rr = group_visual_lines(ll, skew_theta=theta), group_visual_lines(rl, skew_theta=theta)
        if len(lr) < 3 or len(rr) < 3:
            continue
        lys = [sp[2] for sp in spans if sp[1] <= gl + 0.5] + [sp[3] for sp in spans if sp[1] <= gl + 0.5]
        rys = [sp[2] for sp in spans if sp[0] >= gr - 0.5] + [sp[3] for sp in spans if sp[0] >= gr - 0.5]
        if (max(0.0, min(max(lys), max(rys)) - max(min(lys), min(rys))) / max(1.0, min(max(lys) - min(lys), max(rys) - min(rys)))) < 0.30:
            continue
        lmc = float(np.median([len(join_row_segments(r, skew_theta=theta).strip()) for r in lr]))
        rmc = float(np.median([len(join_row_segments(r, skew_theta=theta).strip()) for r in rr]))
        if max(lmc, rmc) >= 5.0 and (best is None or (gr - gl) > best[0]):
            best = (gr - gl, ll, rl)
    return (best[1], best[2]) if best is not None else None


def xy_cut_column_blocks(lines: Sequence[LineResult], *, skew_theta: float | None = None, depth: int = 0) -> list[list[list[LineResult]]]:
    if not lines:
        return []
    th = _estimate_skew_theta(lines) if skew_theta is None else float(skew_theta)
    if len(lines) < 6 or depth >= 3:
        rows = group_visual_lines(lines, skew_theta=th)
        return [rows] if rows else []
    direct = _try_vertical_gutter_split(lines, th)
    if direct is not None:
        return [*xy_cut_column_blocks(direct[0], skew_theta=th, depth=depth + 1), *xy_cut_column_blocks(direct[1], skew_theta=th, depth=depth + 1)]
    rows = group_visual_lines(lines, skew_theta=th)
    if len(rows) >= 5 and depth == 0:
        sps = [_projected_span(ln, th) for ln in lines]
        min_x, max_x = min(s[0] for s in sps), max(s[1] for s in sps)
        ml, mr = min_x + 0.35 * (max_x - min_x), max_x - 0.35 * (max_x - min_x)
        is_br = lambda r: len(r) == 1 and _projected_span(r[0], th)[0] <= ml and _projected_span(r[0], th)[1] >= mr
        tk = 1 if is_br(rows[0]) else 0
        bk = 1 if (len(rows) - tk > 3 and is_br(rows[-1])) else 0
        if tk or bk:
            mid = [seg for r in rows[tk : len(rows) - bk] for seg in r]
            sub = _try_vertical_gutter_split(mid, th)
            if sub is not None:
                cols: list[list[list[LineResult]]] = []
                if tk:
                    cols.append(rows[:tk])
                cols.extend(xy_cut_column_blocks(sub[0], skew_theta=th, depth=1))
                cols.extend(xy_cut_column_blocks(sub[1], skew_theta=th, depth=1))
                if bk:
                    cols.append(rows[len(rows) - bk :])
                return cols
    return [rows] if rows else []


def xy_cut_visual_rows(lines: Sequence[LineResult], *, skew_theta: float | None = None, depth: int = 0) -> list[list[LineResult]]:
    return [r for col in xy_cut_column_blocks(lines, skew_theta=skew_theta, depth=depth) for r in col]


def sort_lines_reading_order(lines: Sequence[LineResult]) -> tuple[list[LineResult], str]:
    if not lines:
        return [], ""
    cleaned = [LineResult(text=proofread_ocr_line(ln.text), score=ln.score, box=ln.box, rect=ln.rect, page=ln.page) for ln in lines]
    cleaned = [ln for ln in cleaned if ln.text.strip()]
    if not cleaned:
        return [], ""
    th = _estimate_skew_theta(cleaned)
    cols = xy_cut_column_blocks(cleaned, skew_theta=th)
    ordered = [s for col in cols for r in col for s in r]
    txt = reflow_and_proofread_columns(
        cols, join_row_fn=lambda r: join_row_segments(r, skew_theta=th), span_fn=lambda s: _projected_span(s, th)
    )
    return ordered, txt
