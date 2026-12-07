"""Adaptive image decoding, dark-mode inversion, shadow photo enhancement, and `<64px` upscaling (`runnote/domains/ocr_preprocess.py`)."""

from __future__ import annotations

import contextlib
import math
import struct
from collections.abc import Sequence
from dataclasses import dataclass
from io import BytesIO

import cv2
import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError

DEFAULT_PADDING_PX = 16
MIN_TARGET_HEIGHT_PX = 64
MAX_UPSCALE_FACTOR = 2.5


class InvalidImageError(ValueError):
    """Raised when input image/PDF bytes or ROI parameters are invalid."""


@dataclass(slots=True)
class LineResult:
    """Single recognized text line with 4-point polygon and bounding rectangle."""

    text: str
    score: float
    box: list[list[float]]
    rect: list[int]
    page: int = 1


@dataclass(slots=True)
class PreparedImage:
    """Preprocessed BGR image together with inverse coordinate mapping metadata."""

    image: np.ndarray
    orig_width: int
    orig_height: int
    crop_x: int
    crop_y: int
    crop_width: int
    crop_height: int
    scale_x: float
    scale_y: float
    pad_top: int
    pad_left: int

    def map_box(self, raw_box: Sequence[Sequence[float]] | np.ndarray) -> tuple[list[list[float]], list[int]]:
        """Map a 4-point polygon from prepared image space back to original pixel space."""
        pts = np.asarray(raw_box, dtype=np.float64)
        if pts.ndim != 2 or pts.shape[1] != 2 or pts.shape[0] == 0:
            raise InvalidImageError(f"Unexpected box shape: {pts.shape}")
        if pts.shape[0] != 4:
            x0, y0 = float(np.min(pts[:, 0])), float(np.min(pts[:, 1]))
            x1, y1 = float(np.max(pts[:, 0])), float(np.max(pts[:, 1]))
            pts = np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], dtype=np.float64)

        mapped: list[list[float]] = []
        for px, py in pts:
            cx = min(max(0.0, (float(px) - self.pad_left) / self.scale_x), float(self.crop_width))
            cy = min(max(0.0, (float(py) - self.pad_top) / self.scale_y), float(self.crop_height))
            ox = min(max(0.0, cx + self.crop_x), float(self.orig_width))
            oy = min(max(0.0, cy + self.crop_y), float(self.orig_height))
            mapped.append([round(ox, 2), round(oy, 2)])

        return mapped, xyxy_to_rect(box_xyxy(mapped), self.orig_width, self.orig_height)


def box_xyxy(box: Sequence[Sequence[float]]) -> tuple[float, float, float, float]:
    xs = [float(pt[0]) for pt in box]
    ys = [float(pt[1]) for pt in box]
    return min(xs), min(ys), max(xs), max(ys)


def xyxy_to_rect(xyxy: Sequence[float], max_w: int, max_h: int) -> list[int]:
    if max_w <= 0 or max_h <= 0:
        return [0, 0, 0, 0]
    x1 = max(0, min(max_w - 1, math.floor(xyxy[0])))
    y1 = max(0, min(max_h - 1, math.floor(xyxy[1])))
    x2 = max(x1 + 1, min(max_w, math.ceil(xyxy[2])))
    y2 = max(y1 + 1, min(max_h, math.ceil(xyxy[3])))
    return [x1, y1, x2 - x1, y2 - y1]


def sniff_supported_magic(data: bytes) -> bool:
    if len(data) < 4:
        return False
    if data.startswith(
        (
            b"\x89PNG\r\n\x1a\n",
            b"\xff\xd8\xff",
            b"GIF87a",
            b"GIF89a",
            b"BM",
            b"II*\x00",
            b"MM\x00*",
            b"%PDF-",
            b"\x00\x00\x01\x00",
            b"\x00\x00\x02\x00",
        )
    ):
        return True
    if len(data) >= 12 and data[4:8] == b"ftyp":
        return True
    return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"


def _composite_to_rgb(img: Image.Image) -> Image.Image:
    """Composite transparent images onto white RGB, auto-inverting pure light-ink-on-transparent sketches."""
    if img.mode.startswith(("I", "F")):
        arr_f = np.asarray(img, dtype=np.float32)
        trans_val = img.info.get("transparency")
        trans_mask = (
            (arr_f == float(trans_val))
            if (isinstance(trans_val, (int, float)) and not isinstance(trans_val, bool) and math.isfinite(float(trans_val)))
            else None
        )
        finite_mask = np.isfinite(arr_f)
        min_v = float(np.min(arr_f[finite_mask])) if np.any(finite_mask) else 0.0
        max_v = float(np.max(arr_f[finite_mask])) if np.any(finite_mask) else 0.0
        arr_f = np.nan_to_num(arr_f, nan=255.0, posinf=255.0, neginf=0.0)
        if img.mode == "F" and 0.0 < max_v <= 1.0 and min_v >= 0.0:
            arr_f = np.where(finite_mask, arr_f * 255.0, arr_f)
        elif img.mode.startswith("I;16") and max_v <= 65535.0:
            arr_f = np.where(finite_mask, arr_f * (255.0 / 65535.0), arr_f)
        elif max_v > 255.0:
            arr_f = np.where(finite_mask, arr_f * (255.0 / max_v), arr_f)
        if trans_mask is not None:
            arr_f = np.where(trans_mask, 255.0, arr_f)
        return Image.fromarray(np.clip(arr_f, 0.0, 255.0).astype(np.uint8), mode="L").convert("RGB")

    if img.mode in ("RGBA", "LA", "PA", "RGBa", "La") or "transparency" in img.info:
        rgba = img.convert("RGBA")
        arr = np.asarray(rgba, dtype=np.uint8)
        alpha = arr[:, :, 3]
        opaque_mask = alpha >= 32
        opaque_px = int(np.count_nonzero(opaque_mask))
        if alpha.size > 0 and 0 < opaque_px < int(alpha.size * 0.45):
            fg_rgb = arr[:, :, :3][opaque_mask].astype(np.float32)
            lum = 0.299 * fg_rgb[:, 0] + 0.587 * fg_rgb[:, 1] + 0.114 * fg_rgb[:, 2]
            if (
                float(np.mean(lum)) > 215.0
                and float(np.percentile(lum, 10)) > 190.0
                and float(np.mean(lum < 100.0)) < 0.002
                and float(np.percentile(lum, 2)) > 150.0
            ):
                on_black = Image.alpha_composite(Image.new("RGBA", rgba.size, (0, 0, 0, 255)), rgba).convert("RGB")
                return ImageOps.invert(on_black)
        return Image.alpha_composite(Image.new("RGBA", rgba.size, (255, 255, 255, 255)), rgba).convert("RGB")

    return img.convert("RGB") if img.mode != "RGB" else img


def _frame_gradient_energy(rgb_img: Image.Image) -> float:
    """Estimate text/edge sharpness energy on a downsampled grayscale view of an RGB frame."""
    arr = np.asarray(rgb_img, dtype=np.uint8)
    if arr.ndim != 3 or arr.shape[0] < 2 or arr.shape[1] < 2:
        return 0.0
    sy = max(1, arr.shape[0] // 256)
    sx = max(1, arr.shape[1] // 256)
    sub = arr[::sy, ::sx]
    g = (
        0.299 * sub[:, :, 0].astype(np.float32)
        + 0.587 * sub[:, :, 1].astype(np.float32)
        + 0.114 * sub[:, :, 2].astype(np.float32)
    )
    dx_e = float(np.mean(np.abs(np.diff(g, axis=1)))) if g.shape[1] > 1 else 0.0
    dy_e = float(np.mean(np.abs(np.diff(g, axis=0)))) if g.shape[0] > 1 else 0.0
    return dx_e + dy_e


def decode_image_bytes(data: bytes) -> Image.Image:
    """Safely decode raw image bytes into an EXIF-oriented white-composited RGB PIL image."""
    if not data:
        raise InvalidImageError("图片数据无效")
    if not sniff_supported_magic(data):
        raise InvalidImageError("不支持的图像格式")
    try:
        with Image.open(BytesIO(data)) as raw_img:
            if (
                raw_img.width <= 0
                or raw_img.height <= 0
                or max(raw_img.width, raw_img.height) > 32768
                or (raw_img.width * raw_img.height) > 40_000_000
            ):
                raise InvalidImageError("图像尺寸过大")
            n_frames = int(getattr(raw_img, "n_frames", 1) or 1)
            if n_frames > 1:
                cand_indices = sorted({0, n_frames // 4, n_frames // 2, (3 * n_frames) // 4, n_frames - 1})
                best_rgb: Image.Image | None = None
                best_energy = -1.0
                for f_idx in cand_indices:
                    with contextlib.suppress(EOFError):
                        raw_img.seek(f_idx)
                        cand_rgb = _composite_to_rgb(raw_img.copy())
                        energy = _frame_gradient_energy(cand_rgb)
                        if best_rgb is None or energy > best_energy:
                            best_rgb = cand_rgb
                            best_energy = energy
                if best_rgb is not None:
                    rgb = best_rgb
                else:
                    raw_img.seek(0)
                    rgb = _composite_to_rgb(raw_img.copy())
            else:
                raw_img.load()
                with contextlib.suppress(Exception):
                    ImageOps.exif_transpose(raw_img, in_place=True)
                rgb = _composite_to_rgb(raw_img)
    except InvalidImageError:
        raise
    except (
        UnidentifiedImageError,
        OSError,
        ValueError,
        SyntaxError,
        EOFError,
        OverflowError,
        ZeroDivisionError,
        struct.error,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ) as exc:
        raise InvalidImageError(f"图片解码失败: {exc}") from exc
    if rgb.width <= 0 or rgb.height <= 0:
        raise InvalidImageError("图片尺寸无效")
    return rgb


def pil_to_bgr(img: Image.Image) -> np.ndarray:
    rgb = _composite_to_rgb(img)
    return cv2.cvtColor(np.asarray(rgb, dtype=np.uint8), cv2.COLOR_RGB2BGR)


def validate_and_crop_roi(bgr: np.ndarray, roi: Sequence[int] | None) -> tuple[np.ndarray, int, int]:
    if bgr.ndim < 2 or bgr.shape[0] <= 0 or bgr.shape[1] <= 0:
        raise InvalidImageError("图片尺寸无效")
    if roi is None:
        return bgr, 0, 0
    if isinstance(roi, (str, bytes)) or len(roi) != 4:
        raise InvalidImageError("ROI 参数无效")
    x, y, w, h = (int(v) for v in roi)
    orig_h, orig_w = bgr.shape[:2]
    if x < 0 or y < 0 or w <= 0 or h <= 0 or x >= orig_w or y >= orig_h:
        raise InvalidImageError("ROI 超出范围")
    x2, y2 = min(orig_w, x + w), min(orig_h, y + h)
    return np.ascontiguousarray(bgr[y:y2, x:x2]), x, y


def maybe_invert_dark_mode(bgr: np.ndarray) -> np.ndarray:
    """Invert opaque dark-background UI screenshots with light text before padding."""
    if bgr.ndim != 3 or bgr.shape[2] < 3 or bgr.size == 0:
        return bgr
    sample = bgr[::4, ::4] if (bgr.shape[0] >= 32 and bgr.shape[1] >= 32) else bgr
    luma = (
        0.114 * sample[:, :, 0].astype(np.float32)
        + 0.587 * sample[:, :, 1].astype(np.float32)
        + 0.299 * sample[:, :, 2].astype(np.float32)
    )
    median_luma = float(np.median(luma))
    if median_luma >= 75.0:
        return bgr
    if (float(np.percentile(luma, 98)) - median_luma) <= 65.0 or float(np.mean(luma < 90.0)) < 0.55:
        return bgr
    return np.ascontiguousarray(255 - bgr)


def enhance_shadowed_document_photo(bgr: np.ndarray) -> tuple[np.ndarray, bool]:
    """Normalize local illumination + CLAHE + subtle unsharp mask on shadowed/low-contrast photos."""
    if bgr.ndim != 3 or bgr.shape[2] < 3 or bgr.shape[0] < 24 or bgr.shape[1] < 24:
        return bgr, False
    sample = bgr[::4, ::4] if (bgr.shape[0] >= 64 and bgr.shape[1] >= 64) else bgr
    luma = (
        0.114 * sample[:, :, 0].astype(np.float32)
        + 0.587 * sample[:, :, 1].astype(np.float32)
        + 0.299 * sample[:, :, 2].astype(np.float32)
    )
    med_luma = float(np.median(luma))
    if not (85.0 <= med_luma <= 222.0) or float(np.max(luma) - np.min(luma)) < 8.0:
        return bgr, False

    sat = cv2.cvtColor(sample, cv2.COLOR_BGR2HSV)[:, :, 1]
    if float(np.median(sat)) >= 38.0 or float(np.mean(sat)) >= 48.0:
        return bgr, False

    p05, p95 = float(np.percentile(luma, 5)), float(np.percentile(luma, 95))
    low_contrast = (p95 - p05) < 115.0
    uneven_bg = False
    if not low_contrast:
        sh, sw = luma.shape[:2]
        gh, gw = min(8, max(2, sh // 8)), min(8, max(2, sw // 8))
        bgs = [
            float(np.percentile(blk, 85))
            for gy in range(gh)
            for gx in range(gw)
            if (blk := luma[(gy * sh) // gh : ((gy + 1) * sh) // gh, (gx * sw) // gw : ((gx + 1) * sw) // gw]).size > 0
        ]
        if len(bgs) >= 4:
            uneven_bg = (max(bgs) - min(bgs)) >= 22.0 and float(np.std(bgs)) >= 7.0

    if not (low_contrast or uneven_bg):
        return bgr, False

    h, w = bgr.shape[:2]
    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB)
    l_chan = lab[:, :, 0]
    ds_scale = min(1.0, 512.0 / float(max(h, w)))
    dw, dh = max(16, round(w * ds_scale)), max(16, round(h * ds_scale))
    l_small = cv2.resize(l_chan, (dw, dh), interpolation=cv2.INTER_AREA) if ds_scale < 1.0 else l_chan
    k_morph = max(15, (min(dw, dh) // 10) | 1)
    closed = cv2.morphologyEx(l_small, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k_morph, k_morph)))
    bg_small = cv2.GaussianBlur(closed, (0, 0), max(12.0, min(dw, dh) * 0.07))
    bg = cv2.resize(bg_small, (w, h), interpolation=cv2.INTER_LINEAR) if ds_scale < 1.0 else bg_small

    norm_f = np.clip((l_chan.astype(np.float32) / np.maximum(bg.astype(np.float32), 28.0)) * 250.0, 0.0, 255.0)
    p01 = min(115.0, float(np.percentile(norm_f, 1.0)))
    p92 = max(232.0, float(np.percentile(norm_f, 92.0)))
    t = np.clip((norm_f - p01) / max(16.0, p92 - p01), 0.0, 1.0)
    curved = np.clip(8.0 + np.power(t, 1.22) * 244.0, 0.0, 255.0).astype(np.uint8)
    sharp = cv2.addWeighted(curved, 1.26, cv2.GaussianBlur(curved, (0, 0), 0.95), -0.26, 0)
    lab[:, :, 0] = np.where(curved >= 245, curved, sharp)
    return np.ascontiguousarray(cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)), True


def prepare_bgr_image(
    bgr: np.ndarray,
    *,
    roi: Sequence[int] | None = None,
    preprocess: bool = True,
    max_image_side: int = 4096,
    invert_dark: bool = True,
    enhance_photo: bool = True,
) -> PreparedImage:
    """Apply ROI crop, dark-mode inversion, shadow enhancement, `<64px` 2.5x upscale, and `16px` white pad."""
    cropped, crop_x, crop_y = validate_and_crop_roi(bgr, roi)
    orig_h, orig_w = bgr.shape[:2]
    crop_h, crop_w = cropped.shape[:2]
    if not preprocess:
        return PreparedImage(cropped, orig_w, orig_h, crop_x, crop_y, crop_w, crop_h, 1.0, 1.0, 0, 0)

    work = maybe_invert_dark_mode(cropped) if invert_dark else cropped
    if enhance_photo and work is cropped:
        work, _ = enhance_shadowed_document_photo(work)

    pad = DEFAULT_PADDING_PX
    max_content_side = max(32, max(64, int(max_image_side)) - 2 * pad)
    scale = 1.0
    if crop_h < MIN_TARGET_HEIGHT_PX:
        scale = min(MAX_UPSCALE_FACTOR, float(MIN_TARGET_HEIGHT_PX) / float(crop_h))
    if max(crop_w, crop_h) * scale > max_content_side:
        scale = float(max_content_side) / float(max(crop_w, crop_h))

    if abs(scale - 1.0) > 1e-6:
        new_w = min(max_content_side, max(1, round(crop_w * scale)))
        new_h = min(max_content_side, max(1, round(crop_h * scale)))
        resized = cv2.resize(work, (new_w, new_h), interpolation=cv2.INTER_CUBIC if scale > 1.0 else cv2.INTER_AREA)
        scale_x, scale_y = float(new_w) / float(crop_w), float(new_h) / float(crop_h)
    else:
        resized, scale_x, scale_y = work, 1.0, 1.0

    padded = cv2.copyMakeBorder(resized, pad, pad, pad, pad, borderType=cv2.BORDER_CONSTANT, value=(255, 255, 255))
    return PreparedImage(padded, orig_w, orig_h, crop_x, crop_y, crop_w, crop_h, scale_x, scale_y, pad, pad)


def format_fallback_ocr_output(
    lines: Sequence[str],
    boxes: Sequence[dict[str, object]],
    width: int,
    height: int,
) -> tuple[str, list[str], list[dict[str, object]]]:
    """Proofread and reflow fallback WinRT/Vision OCR output using 2D boxes when available."""
    from .ocr_orient_order import sort_lines_reading_order
    from .ocr_smart_format import proofread_ocr_line, proofread_ocr_text

    p_lines = [proofread_ocr_line(str(ln)) for ln in lines if str(ln).strip()]
    p_boxes = [
        {**bx, "text": proofread_ocr_line(str(bx.get("text") or ""))}
        for bx in boxes
        if str(bx.get("text") or "").strip()
    ]
    if len(p_boxes) >= 2 and any(float(b.get("w", 0)) > 0 and float(b.get("h", 0)) > 0 for b in p_boxes):  # type: ignore[arg-type]
        pw, ph = float(max(1, width or 1000)), float(max(1, height or 1000))
        lrs: list[LineResult] = []
        for b in p_boxes:
            x1 = float(b.get("x", 0.0)) * pw  # type: ignore[arg-type]
            y1 = float(b.get("y", 0.0)) * ph  # type: ignore[arg-type]
            bw = max(1.0, float(b.get("w", 0.0)) * pw)  # type: ignore[arg-type]
            bh = max(1.0, float(b.get("h", 0.0)) * ph)  # type: ignore[arg-type]
            lrs.append(
                LineResult(
                    text=str(b["text"]),
                    score=1.0,
                    box=[[x1, y1], [x1 + bw, y1], [x1 + bw, y1 + bh], [x1, y1 + bh]],
                    rect=[int(x1), int(y1), max(1, int(bw)), max(1, int(bh))],
                )
            )
        _, txt = sort_lines_reading_order(lrs)
        return txt, [ln for ln in txt.splitlines() if ln.strip()] or p_lines, p_boxes
    return proofread_ocr_text("\n".join(p_lines).strip()), p_lines, p_boxes
