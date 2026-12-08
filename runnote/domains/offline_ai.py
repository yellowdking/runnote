"""Built-in offline AI engine: WinRT/Vision OCR, SenseVoice ASR, Diarization/Denoise/TTS & NLLB MT (`runnote/domains/offline_ai.py`)."""

from __future__ import annotations

import contextlib, gc, io, json, os, re, shutil, subprocess, sys, tempfile, threading, time, urllib.request
from pathlib import Path
from typing import Any, Callable
from .voice_plus_api import decode_audio_to_16k_mono

ROOT = Path(__file__).resolve().parents[2]
SENSEVOICE_ARCHIVE_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17.tar.bz2"
PARAFORMER_ARCHIVE_URL = SENSEVOICE_ARCHIVE_URL
SILERO_VAD_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.int8.onnx"
PYANNOTE_SEG_ARCHIVE_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2"
SPEAKER_EMBED_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx"
GTCRN_DENOISER_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/speech-enhancement-models/gtcrn_simple.onnx"
KOKORO_TTS_ARCHIVE_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/kokoro-int8-multi-lang-v1_0.tar.bz2"
NLLB_BASE_URL = "https://huggingface.co/JustFrederik/nllb-200-distilled-600M-ct2-int8/resolve/main"
NLLB_FILES: tuple[str, ...] = ("config.json", "model.bin", "shared_vocabulary.txt", "tokenizer.json")
ASR_FILES: tuple[str, ...] = ("model.int8.onnx", "tokens.txt", "silero_vad.int8.onnx")
DIARIZATION_FILES: tuple[str, ...] = ("segmentation.int8.onnx", "embedding.onnx")
DENOISER_FILES: tuple[str, ...] = ("gtcrn_simple.onnx",)
TTS_FILES: tuple[str, ...] = ("model.int8.onnx", "voices.bin", "tokens.txt", "lexicon-us-en.txt", "lexicon-zh.txt", "phone-zh.fst", "date-zh.fst", "number-zh.fst")
OCR_FILES: tuple[str, ...] = ("PP-OCRv6_det_medium.onnx", "PP-OCRv6_rec_medium.onnx", "ch_PP-LCNet_x0_25_textline_ori_cls_mobile.onnx", "rapid_orientation.onnx", "layout_cdla.onnx", "slanet-plus.onnx")
NLLB_LANG_MAP: dict[str, str] = {"zh": "zho_Hans", "en": "eng_Latn", "ja": "jpn_Jpan", "ko": "kor_Hang"}
_CJK_CHAR_RE = re.compile(r"[\u3000-\u9fff\uf900-\ufaff\uff00-\uffef]")
_HANGUL_RE = re.compile(r"[\uac00-\ud7af\u1100-\u11ff\u3130-\u318f]")
_KANA_RE = re.compile(r"[\u3040-\u309f\u30a0-\u30ff\u31f0-\u31ff]")
_HAN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_SENT_SPLIT_RE = re.compile(r"(?<=[。！？!?；;])|(?<=\.)\s+")

_WINRT_OCR_PS_SCRIPT = "\n".join([
    "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; $ErrorActionPreference = 'Stop'; Add-Type -AssemblyName System.Runtime.WindowsRuntime",
    "$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]; $null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime]; $null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics, ContentType = WindowsRuntime]; $null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]; $null = [Windows.Globalization.Language, Windows.Foundation, ContentType = WindowsRuntime]",
    "$eng = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages(); if ($null -eq $eng) { foreach ($tag in @('zh-Hans-CN', 'zh-CN', 'en-US')) { try { $l = New-Object Windows.Globalization.Language($tag); if ([Windows.Media.Ocr.OcrEngine]::IsLanguageSupported($l)) { $eng = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($l); if ($eng) { break } } } catch {} } }",
    "if ($null -eq $eng) { Write-Output '{\"ok\":false,\"code\":\"OCR_UNAVAILABLE\"}'; exit 0 }; if ($env:RUNNOTE_OCR_PROBE_ONLY -eq '1') { Write-Output '{\"ok\":true}'; exit 0 }",
    "$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]; function Await-Op($op, [Type]$t) { $k = $asTask.MakeGenericMethod($t).Invoke($null, @($op)); $k.Wait(-1) | Out-Null; return $k.Result }",
    "$file = Await-Op ([Windows.Storage.StorageFile]::GetFileFromPathAsync($env:RUNNOTE_OCR_IMAGE_PATH)) ([Windows.Storage.StorageFile]); $stream = Await-Op ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])",
    "try { $dec = Await-Op ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder]); $pw = [double][Math]::Max(1, $dec.PixelWidth); $ph = [double][Math]::Max(1, $dec.PixelHeight); $res = Await-Op ($eng.RecognizeAsync((Await-Op ($dec.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])))) ([Windows.Media.Ocr.OcrResult]); $lines = @(); $boxes = @()",
    "  foreach ($ln in $res.Lines) { $wArr = @($ln.Words); $lines += ,@($wArr | ForEach-Object { [string]$_.Text }); $cur = $null; foreach ($w in $wArr) { $r = $w.BoundingRect; $t = [string]$w.Text; if ($null -eq $cur) { $cur = @{ t = @($t); x = [double]$r.X; y = [double]$r.Y; r = [double]($r.X + $r.Width); b = [double]($r.Y + $r.Height) } } elseif (($r.X - $cur.r) -le [Math]::Max(14.0, ($cur.b - $cur.y) * 1.15)) { $cur.t += $t; if (($r.X + $r.Width) -gt $cur.r) { $cur.r = [double]($r.X + $r.Width) }; if ($r.Y -lt $cur.y) { $cur.y = [double]$r.Y }; if (($r.Y + $r.Height) -gt $cur.b) { $cur.b = [double]($r.Y + $r.Height) } } else { $boxes += @{ words = $cur.t; x = [Math]::Round($cur.x / $pw, 5); y = [Math]::Round($cur.y / $ph, 5); w = [Math]::Round(($cur.r - $cur.x) / $pw, 5); h = [Math]::Round(($cur.b - $cur.y) / $ph, 5) }; $cur = @{ t = @($t); x = [double]$r.X; y = [double]$r.Y; r = [double]($r.X + $r.Width); b = [double]($r.Y + $r.Height) } } }; if ($null -ne $cur) { $boxes += @{ words = $cur.t; x = [Math]::Round($cur.x / $pw, 5); y = [Math]::Round($cur.y / $ph, 5); w = [Math]::Round(($cur.r - $cur.x) / $pw, 5); h = [Math]::Round(($cur.b - $cur.y) / $ph, 5) } } }",
    "  ConvertTo-Json @{ ok = $true; width = [int]$pw; height = [int]$ph; lines = $lines; boxes = $boxes } -Compress -Depth 5 } finally { if ($null -ne $stream) { $stream.Dispose() } }",
])

_ENGINE_LOCK = threading.RLock()
_asr_cache: dict[str, Any] = {"dir": None, "recognizer": None, "vad_path": None}
_mt_cache: dict[str, Any] = {"dir": None, "translator": None, "tokenizer": None}
_last_used_mono, _idle_timer, _warmup_thread, _win32_ocr_ready_cache = 0.0, None, None, None
_ocr_provider_override: Callable[[bytes, str], dict[str, Any]] | None = None
_asr_provider_override: Callable[[list[float], int], tuple[str, list[dict[str, Any]]]] | None = None
_mt_factory_override: Callable[[Path], tuple[Any, Any]] | None = None

def _user_cache_models_dir() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "RunNote" / "offline_models"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "RunNote" / "offline_models"
    return Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share")) / "runnote" / "offline_models"

def resolve_offline_models_dir() -> Path:
    if env_dir := os.environ.get("RUNNOTE_MODELS_DIR", "").strip():
        return Path(env_dir).expanduser()
    exe_dir = Path(sys.executable).resolve().parent
    for cand in (exe_dir / "models", exe_dir.parent / "Resources" / "models", ROOT / "vendor" / "offline_models"):
        if cand.is_dir():
            return cand.resolve() if ".." in str(cand) or cand.name == "models" and cand.parent.name == "Resources" else cand
    return _user_cache_models_dir()

def _sub_ready(mdir: Path | str | None, sub: str, files: tuple[str, ...]) -> bool:
    d = Path(mdir) if mdir is not None else resolve_offline_models_dir()
    return all((d / sub / fn).is_file() and (d / sub / fn).stat().st_size > 0 for fn in files)

def offline_models_ready(models_dir: Path | str | None = None) -> bool:
    return _sub_ready(models_dir, "asr", ASR_FILES) and _sub_ready(models_dir, "nllb", NLLB_FILES)

def diarization_models_ready(models_dir: Path | str | None = None) -> bool:
    return _sub_ready(models_dir, "diarization", DIARIZATION_FILES)

def denoiser_models_ready(models_dir: Path | str | None = None) -> bool:
    return _sub_ready(models_dir, "denoiser", DENOISER_FILES)

def tts_models_ready(models_dir: Path | str | None = None) -> bool:
    return _sub_ready(models_dir, "tts", TTS_FILES)

def ocr_models_ready(models_dir: Path | str | None = None) -> bool:
    return _sub_ready(models_dir, "ocr", OCR_FILES)

def _download_file(url: str, dest: Path, timeout: float = 180.0) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    headers = {"User-Agent": "RunNote-OfflineProvisioner/4.3"}
    if (token := os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")) and "github.com" in url:
        headers["Authorization"] = f"Bearer {token}"
    last_exc: Exception | None = None
    for attempt in range(3):
        tmp = dest.with_name(f".{dest.name}.{os.getpid()}.tmp")
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as resp, open(tmp, "wb") as out:
                shutil.copyfileobj(resp, out, length=256 * 1024)
            os.replace(tmp, dest)
            return dest
        except Exception as exc:
            last_exc = exc
            with contextlib.suppress(OSError):
                tmp.unlink(missing_ok=True)
            if attempt < 2:
                time.sleep(1.0 * (attempt + 1))
    raise RuntimeError(f"下载离线模型失败: {dest.name}") from last_exc

def ensure_offline_models(target_dir: Path | str | None = None) -> Path:
    """Provision SenseVoice ASR + VAD + Diarization + GTCRN + Kokoro TTS + NLLB-600M + PP-OCRv6 suite."""
    from .ocr_orient_order import provision_ocr_models
    from .voice_plus_api import extract_tar_bz2_selected, provision_v430_speech_models
    base_dir = Path(target_dir) if target_dir is not None else resolve_offline_models_dir()
    try:
        base_dir.mkdir(parents=True, exist_ok=True)
    except PermissionError:
        base_dir = _user_cache_models_dir()
        base_dir.mkdir(parents=True, exist_ok=True)
    asr_dir, nllb_dir = base_dir / "asr", base_dir / "nllb"
    for d in (asr_dir, nllb_dir):
        d.mkdir(parents=True, exist_ok=True)
    if not ((asr_dir / "model.int8.onnx").is_file() and (asr_dir / "tokens.txt").is_file()):
        extract_tar_bz2_selected(_download_file, SENSEVOICE_ARCHIVE_URL, asr_dir, {"model.int8.onnx": "model.int8.onnx", "tokens.txt": "tokens.txt"})
    if not (asr_dir / "silero_vad.int8.onnx").is_file():
        _download_file(SILERO_VAD_URL, asr_dir / "silero_vad.int8.onnx", timeout=120.0)
    provision_v430_speech_models(base_dir, _download_file)
    for fn in NLLB_FILES:
        dest = nllb_dir / fn
        if not dest.is_file() or dest.stat().st_size <= 0:
            _download_file(f"{NLLB_BASE_URL}/{fn}", dest, timeout=600.0)
    provision_ocr_models(base_dir)
    return base_dir

def unload_offline_models() -> None:
    global _idle_timer
    with _ENGINE_LOCK:
        if _idle_timer is not None:
            _idle_timer.cancel()
            _idle_timer = None
        had = _asr_cache["recognizer"] is not None or _mt_cache["translator"] is not None
        _asr_cache.update({"dir": None, "recognizer": None, "vad_path": None})
        _mt_cache.update({"dir": None, "translator": None, "tokenizer": None})
    for mod_fn in (("voice_plus_api", "unload_voice_plus_engines"), ("tts_api", "unload_tts_engine"), ("ocr_ppocr", "unload_ppocr_engine")):
        with contextlib.suppress(Exception):
            getattr(__import__(f"{__package__}.{mod_fn[0]}", fromlist=[mod_fn[1]]), mod_fn[1])()
    if had:
        gc.collect()

unload_offline_engines = unload_offline_models

def _touch_engine_activity() -> None:
    global _last_used_mono
    _last_used_mono = time.monotonic()

def warmup_offline_voice_async(models_dir: Path | str | None = None, *, force: bool = False) -> bool:
    global _warmup_thread
    if not force and (os.environ.get("RUNNOTE_SELF_TEST", "").strip() == "1" or "--self-test" in sys.argv or (models_dir is None and "unittest" in sys.modules)):
        return False
    mdir = Path(models_dir) if models_dir is not None else resolve_offline_models_dir()
    has_voice, has_ocr = offline_models_ready(mdir), ocr_models_ready(mdir)
    if not has_voice and not has_ocr:
        return False
    from .ocr_ppocr import is_ppocr_loaded, warmup_ppocr_engine
    with _ENGINE_LOCK:
        v_ok = (not has_voice) or (_asr_cache["recognizer"] is not None and _asr_cache["dir"] == (mdir / "asr") and _mt_cache["translator"] is not None and _mt_cache["dir"] == (mdir / "nllb"))
        o_ok = (not has_ocr) or is_ppocr_loaded(mdir)
        if v_ok and o_ok:
            return False
        if _warmup_thread is not None and _warmup_thread.is_alive():
            return True
        def _load_worker(d: Path) -> None:
            if models_dir is None and not force: time.sleep(2.0)
            if has_voice:
                for loader in (_get_asr_engine, _get_mt_engine):
                    with contextlib.suppress(Exception):
                        loader(d)
            if has_ocr:
                with contextlib.suppress(Exception):
                    warmup_ppocr_engine(d)
        _warmup_thread = threading.Thread(target=_load_worker, args=(mdir,), name="runnote-offline-voice-warmup", daemon=True)
        _warmup_thread.start()
        return True

def _join_ocr_words(words: list[str]) -> str:
    tokens = [w.strip() for w in words if str(w).strip()]
    if not tokens:
        return ""
    out = tokens[0]
    for tok in tokens[1:]:
        out += tok if (_CJK_CHAR_RE.search(out[-1]) or _CJK_CHAR_RE.search(tok[0])) else f" {tok}"
    return out.strip()

def _find_macos_vision_helper() -> Path | None:
    exe_dir = Path(sys.executable).resolve().parent
    return next((c for c in (exe_dir / "runnote_vision_ocr", exe_dir.parent / "MacOS" / "runnote_vision_ocr", ROOT / "vendor" / "runnote_vision_ocr", ROOT / "build" / "runnote_vision_ocr") if c.is_file() and os.access(c, os.X_OK)), None)

def _run_win32_powershell_ocr(image_path: Path | None, *, probe_only: bool = False) -> dict[str, Any]:
    env = {**os.environ, "RUNNOTE_OCR_PROBE_ONLY": "1" if probe_only else "0", "RUNNOTE_OCR_IMAGE_PATH": str(image_path or "")}
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if sys.platform == "win32" else 0
    proc = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _WINRT_OCR_PS_SCRIPT], env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=35.0, creationflags=flags)
    raw_out = (proc.stdout or "").strip()
    if proc.returncode != 0 or not raw_out:
        return {"ok": False, "code": "OCR_ERROR", "error": "本地识别失败"}
    data = json.loads(raw_out.splitlines()[-1].strip())
    return data if isinstance(data, dict) else {"ok": False, "code": "OCR_ERROR", "error": "本地识别失败"}

def offline_ocr_ping() -> dict[str, Any]:
    global _win32_ocr_ready_cache
    t0 = time.perf_counter()
    if _ocr_provider_override is not None or ocr_models_ready():
        return {"ok": True, "latencyMs": max(1, int(round((time.perf_counter() - t0) * 1000))), "statusText": "已就绪"}
    if sys.platform == "win32":
        if _win32_ocr_ready_cache is None:
            with contextlib.suppress(Exception):
                _win32_ocr_ready_cache = bool(_run_win32_powershell_ocr(None, probe_only=True).get("ok"))
            if _win32_ocr_ready_cache is None:
                _win32_ocr_ready_cache = False
        if _win32_ocr_ready_cache:
            return {"ok": True, "latencyMs": max(1, int(round((time.perf_counter() - t0) * 1000))), "statusText": "已就绪"}
    elif sys.platform == "darwin" and _find_macos_vision_helper() is not None:
        return {"ok": True, "latencyMs": max(1, int(round((time.perf_counter() - t0) * 1000))), "statusText": "已就绪"}
    return {"ok": False, "code": "OCR_UNAVAILABLE", "error": "本地识别不可用"}

def _norm_boxes(raw_boxes: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for b in raw_boxes or []:
        if isinstance(b, dict):
            txt = str(b.get("text") or "").strip() or (_join_ocr_words([str(w) for w in b["words"]]) if isinstance(b.get("words"), list) else "")
            if txt:
                out.append({"text": txt, "x": float(b.get("x", 0.0)), "y": float(b.get("y", 0.0)), "w": float(b.get("w", 0.0)), "h": float(b.get("h", 0.0))})
    return out

def _ocr_single_image_detailed(image_bytes: bytes, mime_type: str = "image/png") -> tuple[bool, list[str], list[dict[str, Any]], int, int, str]:
    ext, m_low, out_bytes = ".png", (mime_type or "").lower(), bytes(image_bytes)
    if "jpeg" in m_low or "jpg" in m_low or out_bytes[:2] == b"\xff\xd8":
        ext = ".jpg"
    elif "bmp" in m_low or out_bytes[:2] == b"BM":
        ext = ".bmp"
    elif out_bytes[:8] != b"\x89PNG\r\n\x1a\n":
        with contextlib.suppress(Exception):
            from .ocr_preprocess import decode_image_bytes
            buf = io.BytesIO(); decode_image_bytes(out_bytes).save(buf, format="PNG"); out_bytes, ext = buf.getvalue(), ".png"
    fd, tmp_str = tempfile.mkstemp(prefix=f"RunNote_ocr_{os.getpid()}_", suffix=ext)
    tmp_path = Path(tmp_str)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(out_bytes)
        if sys.platform == "win32":
            res = _run_win32_powershell_ocr(tmp_path)
            if not res.get("ok"):
                return False, [], [], 0, 0, str(res.get("error") or "本地识别不可用")
            lns = [ln for ln in (_join_ocr_words(it if isinstance(it, list) else [str(it)]) for it in (res.get("lines") or [])) if ln]
            return True, lns, _norm_boxes(res.get("boxes")), int(res.get("width") or 0), int(res.get("height") or 0), ""
        if sys.platform == "darwin" and (helper := _find_macos_vision_helper()) is not None:
            proc = subprocess.run([str(helper), str(tmp_path)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=35.0)
            if proc.returncode != 0:
                return False, [], [], 0, 0, "本地识别失败"
            parsed = json.loads((proc.stdout or "{}").strip() or "{}")
            return True, [str(x).strip() for x in (parsed.get("lines") or []) if str(x).strip()], _norm_boxes(parsed.get("boxes")), int(parsed.get("width") or 0), int(parsed.get("height") or 0), ""
        return False, [], [], 0, 0, "本地识别不可用"
    except Exception:
        return False, [], [], 0, 0, "本地识别失败"
    finally:
        with contextlib.suppress(OSError):
            if tmp_path.is_file():
                tmp_path.write_bytes(b"\x00" * min(len(out_bytes), 65536))
            tmp_path.unlink(missing_ok=True)

def offline_ocr_recognize_bytes(image_bytes: bytes, mime_type: str = "image/png", *, fmt: str = "text", want_structured: bool = False) -> dict[str, Any]:
    if not isinstance(image_bytes, (bytes, bytearray, memoryview)) or len(image_bytes) == 0:
        return {"ok": False, "code": "INVALID_IMAGE", "error": "图片数据无效"}
    raw, t0 = bytes(image_bytes), time.perf_counter()
    if _ocr_provider_override is not None:
        return _ocr_provider_override(raw, mime_type)
    mdir = resolve_offline_models_dir()
    if ocr_models_ready(mdir):
        from .ocr_ppocr import InvalidImageError, ppocr_recognize_bytes
        try:
            return ppocr_recognize_bytes(raw, mdir, fmt=fmt, want_structured=want_structured)
        except InvalidImageError as exc:
            return {"ok": False, "code": "INVALID_IMAGE", "error": str(exc) or "图片数据无效"}
        except Exception:
            return {"ok": False, "code": "OCR_ERROR", "error": "本地识别失败"}
    from .ocr_preprocess import format_fallback_ocr_output
    if "pdf" in (mime_type or "").lower() or raw[:5] == b"%PDF-":
        try:
            import pypdfium2 as pdfium
            from ..pdf_tools import encode_rgb_png
            doc, page_texts, all_lines, all_boxes = pdfium.PdfDocument(raw), [], [], []
            try:
                for idx in range(len(doc)):
                    page = doc[idx]
                    w_pt, h_pt = page.get_size()
                    bmp = page.render(scale=max(0.5, min(3.5, 2000.0 / max(w_pt, h_pt, 1.0))), rev_byteorder=True)
                    png_b = encode_rgb_png(bytes(bmp.buffer), int(bmp.width), int(bmp.height), int(bmp.stride))
                    bmp.close(), page.close()
                    ok_p, p_lines, p_boxes, pw, ph, err_p = _ocr_single_image_detailed(png_b, "image/png")
                    if not ok_p:
                        return {"ok": False, "code": "OCR_ERROR", "error": err_p or "本地识别失败"}
                    if p_lines:
                        p_txt, clean_lns, clean_bxs = format_fallback_ocr_output(p_lines, p_boxes, pw, ph)
                        page_texts.append(p_txt)
                        all_lines.extend({"text": ln, "page": idx + 1} for ln in clean_lns)
                        all_boxes.extend({**bx, "page": idx + 1} for bx in clean_bxs)
            finally:
                doc.close()
            return {"ok": True, "text": "\n\n".join(page_texts).strip(), "lines": all_lines, "boxes": all_boxes, "elapsedMs": max(1, int(round((time.perf_counter() - t0) * 1000)))}
        except Exception:
            return {"ok": False, "code": "OCR_ERROR", "error": "本地识别失败"}
    ok, lines, boxes, w, h, err_msg = _ocr_single_image_detailed(raw, mime_type)
    if not ok:
        return {"ok": False, "code": "OCR_UNAVAILABLE" if "不可用" in err_msg else "OCR_ERROR", "error": err_msg}
    txt_out, clean_lns, clean_bxs = format_fallback_ocr_output(lines, boxes, w, h)
    return {"ok": True, "text": txt_out, "lines": [{"text": ln} for ln in clean_lns], "boxes": clean_bxs, "width": w, "height": h, "elapsedMs": max(1, int(round((time.perf_counter() - t0) * 1000)))}

_DEFAULT_OFFLINE_OCR_FN = offline_ocr_recognize_bytes

def offline_voice_ping(models_dir: Path | str | None = None) -> dict[str, Any]:
    t0 = time.perf_counter()
    if _asr_provider_override is not None or _mt_factory_override is not None or offline_models_ready(models_dir):
        return {"ok": True, "latencyMs": max(1, int(round((time.perf_counter() - t0) * 1000))), "statusText": "已就绪"}
    return {"ok": False, "code": "OFFLINE_MODELS_MISSING", "error": "未安装离线包"}

def _get_asr_engine(models_dir: Path) -> tuple[Any, Path]:
    import sherpa_onnx  # type: ignore
    asr_dir = models_dir / "asr"
    m_str, t_str = str(asr_dir / "model.int8.onnx"), str(asr_dir / "tokens.txt")
    with _ENGINE_LOCK:
        if _asr_cache["recognizer"] is None or _asr_cache["dir"] != asr_dir:
            rec = None
            if callable(from_sv := getattr(sherpa_onnx.OfflineRecognizer, "from_sense_voice", None)):
                with contextlib.suppress(Exception):
                    rec = from_sv(model=m_str, tokens=t_str, use_itn=True, num_threads=2)
            if rec is None:
                rec = sherpa_onnx.OfflineRecognizer.from_paraformer(paraformer=m_str, tokens=t_str, num_threads=2, sample_rate=16000, feature_dim=80, decoding_method="greedy_search")
            _asr_cache.update({"recognizer": rec, "vad_path": asr_dir / "silero_vad.int8.onnx", "dir": asr_dir})
        _touch_engine_activity()
        return _asr_cache["recognizer"], _asr_cache["vad_path"]

def _decode_stream_text(recognizer: Any, samples_slice: Any) -> str:
    stream = recognizer.create_stream()
    stream.accept_waveform(16000, samples_slice)
    recognizer.decode_stream(stream)
    res_obj = getattr(stream, "result", None) or (recognizer.get_result(stream) if hasattr(recognizer, "get_result") else "")
    return str(getattr(res_obj, "text", res_obj) or "").strip()

def offline_transcribe_bytes(audio_bytes: bytes, lang: str = "zh", *, diarize: bool = True) -> dict[str, Any]:
    if not audio_bytes:
        return {"ok": False, "code": "BAD_REQUEST", "error": "音频内容为空"}
    t0 = time.perf_counter()
    try:
        samples = decode_audio_to_16k_mono(bytes(audio_bytes))
    except Exception:
        return {"ok": False, "code": "VOICE_ERROR", "error": "音频解码失败"}
    dur_sec, mdir = len(samples) / 16000.0, None
    if not samples:
        return {"ok": True, "text": "", "segments": [], "durationSec": 0.0, "durationMs": 0, "elapsedMs": 1}
    if _asr_provider_override is not None:
        full_text, raw_segs = _asr_provider_override(samples, 16000)
    else:
        mdir = resolve_offline_models_dir()
        if not offline_models_ready(mdir):
            return {"ok": False, "code": "OFFLINE_MODELS_MISSING", "error": "未安装离线包"}
        try:
            import sherpa_onnx  # type: ignore
            with _ENGINE_LOCK:
                recognizer, vad_path = _get_asr_engine(mdir)
                vad_cfg = sherpa_onnx.VadModelConfig()
                vad_cfg.silero_vad.model = str(vad_path)
                vad_cfg.silero_vad.threshold, vad_cfg.silero_vad.min_silence_duration, vad_cfg.silero_vad.min_speech_duration = 0.45, 0.35, 0.2
                vad_cfg.sample_rate = 16000
                win = int(getattr(vad_cfg.silero_vad, "window_size", 512) or 512)
                vad = sherpa_onnx.VoiceActivityDetector(vad_cfg, buffer_size_in_seconds=60)
                raw_segs: list[dict[str, Any]] = []
                def _drain_vad() -> None:
                    while not vad.empty():
                        seg = vad.front
                        s_sec = float(seg.start) / 16000.0
                        if txt := _decode_stream_text(recognizer, seg.samples):
                            raw_segs.append({"start": s_sec, "end": min(dur_sec, s_sec + len(seg.samples) / 16000.0), "text": txt})
                        vad.pop()
                pos = 0
                while pos + win <= len(samples):
                    vad.accept_waveform(samples[pos : pos + win])
                    pos += win
                    _drain_vad()
                if pos < len(samples):
                    vad.accept_waveform(samples[pos:] + [0.0] * (win - (len(samples) - pos)))
                vad.flush()
                _drain_vad()
                if not raw_segs:
                    for c_off in range(0, len(samples), 16000 * 25):
                        chunk = samples[c_off : c_off + 16000 * 25]
                        if txt := _decode_stream_text(recognizer, chunk):
                            raw_segs.append({"start": c_off / 16000.0, "end": min(dur_sec, (c_off + len(chunk)) / 16000.0), "text": txt})
                full_text = "".join(s["text"] for s in raw_segs).strip()
        except Exception:
            return {"ok": False, "code": "VOICE_ERROR", "error": "语音转文字失败"}
    norm_segs = [
        {"start": round(float(s.get("start", 0.0)), 3), "end": round(float(s.get("end", 0.0)), 3), "startMs": max(0, int(round(float(s.get("start", 0.0)) * 1000))), "endMs": max(0, int(round(float(s.get("end", 0.0)) * 1000))), "text": str(s.get("text") or "").strip(), **({"speaker": str(s["speaker"])} if s.get("speaker") else {}), **({"speakerId": int(s["speakerId"])} if s.get("speakerId") is not None else {})}
        for s in raw_segs if str(s.get("text") or "").strip()
    ]
    if diarize and norm_segs:
        from .voice_plus_api import assign_speakers_to_segments
        norm_segs = assign_speakers_to_segments(samples, 16000, norm_segs, models_dir=mdir)
    return {"ok": True, "text": str(full_text or "").strip(), "segments": norm_segs, "durationSec": round(dur_sec, 3), "durationMs": max(0, int(round(dur_sec * 1000))), "elapsedMs": max(1, int(round((time.perf_counter() - t0) * 1000)))}

def detect_script_lang(text: str) -> str:
    hangul, kana, han = len(_HANGUL_RE.findall(text)), len(_KANA_RE.findall(text)), len(_HAN_RE.findall(text))
    if hangul > 0 and hangul >= kana:
        return "ko"
    return "ja" if (kana > 0 and kana * 5 >= han) else ("zh" if han > 0 else "en")

def _split_paragraph_chunks(paragraph: str, max_chars: int = 300) -> list[str]:
    clean = paragraph.strip()
    if not clean or len(clean) <= max_chars:
        return [clean] if clean else []
    chunks, cur = [], ""
    for raw_part in (p.strip() for p in _SENT_SPLIT_RE.split(clean) if p and p.strip()):
        for part in (raw_part[i : i + max_chars] for i in range(0, len(raw_part), max_chars)):
            if not cur or len(cur) + len(part) + 1 <= max_chars:
                cur = part if not cur else (f"{cur} {part}" if cur[-1].isascii() and part[0].isascii() else f"{cur}{part}")
            else:
                chunks.append(cur)
                cur = part
    return chunks + ([cur] if cur else [])

def _get_mt_engine(models_dir: Path) -> tuple[Any, Any]:
    with _ENGINE_LOCK:
        nllb_dir = models_dir / "nllb"
        if _mt_cache["translator"] is None or _mt_cache["dir"] != nllb_dir:
            if _mt_factory_override is not None:
                translator, tokenizer = _mt_factory_override(nllb_dir)
            else:
                import ctranslate2, tokenizers  # type: ignore
                translator = ctranslate2.Translator(str(nllb_dir), compute_type="int8", inter_threads=1, intra_threads=2)
                tokenizer = tokenizers.Tokenizer.from_file(str(nllb_dir / "tokenizer.json"))
            _mt_cache.update({"dir": nllb_dir, "translator": translator, "tokenizer": tokenizer})
        _touch_engine_activity()
        return _mt_cache["translator"], _mt_cache["tokenizer"]

def offline_translate_text(text: str, target_lang: str, source_lang: str = "auto") -> dict[str, Any]:
    clean_text, tgt = (text or "").strip(), (target_lang or "").strip().lower()
    if not clean_text:
        return {"ok": False, "code": "BAD_REQUEST", "error": "待翻译内容为空"}
    if tgt not in NLLB_LANG_MAP:
        return {"ok": False, "code": "BAD_REQUEST", "error": "不支持的目标语言"}
    raw_src = (source_lang or "auto").strip().lower()
    src, clean_text, mdir = (raw_src if raw_src in NLLB_LANG_MAP else detect_script_lang(clean_text)), clean_text[:24000], resolve_offline_models_dir()
    if _mt_factory_override is None and not offline_models_ready(mdir):
        return {"ok": False, "code": "OFFLINE_MODELS_MISSING", "error": "未安装离线包"}
    t0 = time.perf_counter()
    if src == tgt:
        return {"ok": True, "text": clean_text, "sourceLang": src, "targetLang": tgt, "elapsedMs": 1}
    src_code, tgt_code = NLLB_LANG_MAP[src], NLLB_LANG_MAP[tgt]
    skip_tokens = {tgt_code, src_code, "<s>", "</s>", "<pad>", "<unk>"}
    try:
        with _ENGINE_LOCK:
            translator, tok = _get_mt_engine(mdir)
            out_paragraphs: list[str] = []
            for para in clean_text.splitlines():
                if not para.strip():
                    out_paragraphs.append("")
                    continue
                batch = [[src_code] + list(tok.encode(ch, add_special_tokens=False).tokens) + ["</s>"] for ch in _split_paragraph_chunks(para)]
                results = translator.translate_batch(batch, target_prefix=[[tgt_code]] * len(batch), beam_size=2, max_decoding_length=384)
                decoded_chunks: list[str] = []
                for res in results:
                    hyp = res.hypotheses[0] if getattr(res, "hypotheses", None) else []
                    ids = [tid for t in hyp if t not in skip_tokens and (tid := tok.token_to_id(t)) is not None]
                    try:
                        piece = tok.decode(ids, skip_special_tokens=True)
                    except TypeError:
                        piece = tok.decode(ids)
                    decoded_chunks.append(str(piece or "").strip())
                out_paragraphs.append((" " if tgt == "en" else "").join(c for c in decoded_chunks if c).strip())
    except Exception:
        return {"ok": False, "code": "TRANSLATE_ERROR", "error": "翻译失败"}
    return {"ok": True, "text": "\n".join(out_paragraphs).strip(), "sourceLang": src, "targetLang": tgt, "elapsedMs": max(1, int(round((time.perf_counter() - t0) * 1000)))}
