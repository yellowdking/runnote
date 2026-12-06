"""Built-in offline AI engine: WinRT/Vision OCR, Paraformer ASR, and NLLB 4-lang MT (`runnote/domains/offline_ai.py`)."""

from __future__ import annotations

import array, contextlib, gc, io, json, os, re, shutil, subprocess, sys, tarfile, tempfile, threading, time, urllib.request, wave
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[2]
IDLE_UNLOAD_SECONDS = 180.0
PARAFORMER_ARCHIVE_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-paraformer-zh-small-2024-03-09.tar.bz2"
SILERO_VAD_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.int8.onnx"
NLLB_BASE_URL = "https://huggingface.co/JustFrederik/nllb-200-distilled-600M-ct2-int8/resolve/main"
NLLB_FILES: tuple[str, ...] = ("config.json", "model.bin", "shared_vocabulary.txt", "tokenizer.json")
ASR_FILES: tuple[str, ...] = ("model.int8.onnx", "tokens.txt", "silero_vad.int8.onnx")
NLLB_LANG_MAP: dict[str, str] = {"zh": "zho_Hans", "en": "eng_Latn", "ja": "jpn_Jpan", "ko": "kor_Hang"}

_CJK_CHAR_RE = re.compile(r"[\u3000-\u9fff\uf900-\ufaff\uff00-\uffef]")
_HANGUL_RE = re.compile(r"[\uac00-\ud7af\u1100-\u11ff\u3130-\u318f]")
_KANA_RE = re.compile(r"[\u3040-\u309f\u30a0-\u30ff\u31f0-\u31ff]")
_HAN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_SENT_SPLIT_RE = re.compile(r"(?<=[。！？!?；;])|(?<=\.)\s+")

_WINRT_OCR_PS_SCRIPT = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; $ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics, ContentType = WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Foundation, ContentType = WindowsRuntime]
$eng = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $eng) { foreach ($tag in @('zh-Hans-CN', 'zh-CN', 'en-US')) { try { $l = New-Object Windows.Globalization.Language($tag); if ([Windows.Media.Ocr.OcrEngine]::IsLanguageSupported($l)) { $eng = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($l); if ($eng) { break } } } catch {} } }
if ($null -eq $eng) { Write-Output '{"ok":false,"code":"OCR_UNAVAILABLE"}'; exit 0 }
if ($env:RUNNOTE_OCR_PROBE_ONLY -eq '1') { Write-Output '{"ok":true}'; exit 0 }
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await-Op($op, [Type]$t) { $k = $asTask.MakeGenericMethod($t).Invoke($null, @($op)); $k.Wait(-1) | Out-Null; return $k.Result }
$file = Await-Op ([Windows.Storage.StorageFile]::GetFileFromPathAsync($env:RUNNOTE_OCR_IMAGE_PATH)) ([Windows.Storage.StorageFile])
$stream = Await-Op ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
try {
  $dec = Await-Op ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
  $res = Await-Op ($eng.RecognizeAsync((Await-Op ($dec.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])))) ([Windows.Media.Ocr.OcrResult])
  $lines = @(); foreach ($ln in $res.Lines) { $lines += ,@($ln.Words | ForEach-Object { [string]$_.Text }) }
  ConvertTo-Json @{ ok = $true; lines = $lines } -Compress -Depth 4
} finally { if ($null -ne $stream) { $stream.Dispose() } }
""".strip()

_ENGINE_LOCK = threading.RLock()
_asr_cache: dict[str, Any] = {"dir": None, "recognizer": None, "vad_path": None}
_mt_cache: dict[str, Any] = {"dir": None, "translator": None, "tokenizer": None}
_last_used_mono: float = 0.0
_idle_timer: threading.Timer | None = None
_win32_ocr_ready_cache: bool | None = None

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
    """Resolve offline ASR/MT model directory in strict priority order."""
    if env_dir := os.environ.get("RUNNOTE_MODELS_DIR", "").strip():
        return Path(env_dir).expanduser()
    exe_dir = Path(sys.executable).resolve().parent
    for cand in (exe_dir / "models", exe_dir.parent / "Resources" / "models", ROOT / "vendor" / "offline_models"):
        if cand.is_dir():
            return cand.resolve() if ".." in str(cand) or cand.name == "models" and cand.parent.name == "Resources" else cand
    return _user_cache_models_dir()

def offline_models_ready(models_dir: Path | str | None = None) -> bool:
    mdir = Path(models_dir) if models_dir is not None else resolve_offline_models_dir()
    return all((mdir / sub / fn).is_file() and (mdir / sub / fn).stat().st_size > 0 for sub, files in (("asr", ASR_FILES), ("nllb", NLLB_FILES)) for fn in files)

def _download_file(url: str, dest: Path, timeout: float = 180.0) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    headers = {"User-Agent": "RunNote-OfflineProvisioner/3.6"}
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
    """Download and unpack Paraformer-zh-small int8 + Silero VAD + NLLB-600M int8 models if missing."""
    base_dir = Path(target_dir) if target_dir is not None else resolve_offline_models_dir()
    try:
        base_dir.mkdir(parents=True, exist_ok=True)
    except PermissionError:
        base_dir = _user_cache_models_dir()
        base_dir.mkdir(parents=True, exist_ok=True)
    asr_dir, nllb_dir = base_dir / "asr", base_dir / "nllb"
    asr_dir.mkdir(parents=True, exist_ok=True)
    nllb_dir.mkdir(parents=True, exist_ok=True)
    if not ((asr_dir / "model.int8.onnx").is_file() and (asr_dir / "tokens.txt").is_file()):
        archive_tmp = asr_dir / f".paraformer.{os.getpid()}.tar.bz2"
        try:
            _download_file(PARAFORMER_ARCHIVE_URL, archive_tmp, timeout=240.0)
            with tarfile.open(archive_tmp, "r:bz2") as tf:
                for member in tf.getmembers():
                    leaf = Path(member.name).name if member.isfile() else ""
                    if leaf in ("model.int8.onnx", "tokens.txt") and (src_f := tf.extractfile(member)) is not None:
                        tmp_out = asr_dir / f".{leaf}.{os.getpid()}.tmp"
                        with src_f, open(tmp_out, "wb") as dst_f:
                            shutil.copyfileobj(src_f, dst_f, length=256 * 1024)
                        os.replace(tmp_out, asr_dir / leaf)
        finally:
            with contextlib.suppress(OSError):
                archive_tmp.unlink(missing_ok=True)
    if not (asr_dir / "silero_vad.int8.onnx").is_file():
        _download_file(SILERO_VAD_URL, asr_dir / "silero_vad.int8.onnx", timeout=120.0)
    for fn in NLLB_FILES:
        dest = nllb_dir / fn
        if not dest.is_file() or dest.stat().st_size <= 0:
            _download_file(f"{NLLB_BASE_URL}/{fn}", dest, timeout=600.0)
    return base_dir

def unload_offline_models() -> None:
    """Release cached ASR & MT engines from memory."""
    global _idle_timer
    with _ENGINE_LOCK:
        if _idle_timer is not None:
            _idle_timer.cancel()
            _idle_timer = None
        had = _asr_cache["recognizer"] is not None or _mt_cache["translator"] is not None
        _asr_cache.update({"dir": None, "recognizer": None, "vad_path": None})
        _mt_cache.update({"dir": None, "translator": None, "tokenizer": None})
    if had:
        gc.collect()

def _touch_engine_activity() -> None:
    global _last_used_mono, _idle_timer
    _last_used_mono = time.monotonic()
    if _idle_timer is not None:
        _idle_timer.cancel()
    t = threading.Timer(IDLE_UNLOAD_SECONDS, lambda: unload_offline_models() if (time.monotonic() - _last_used_mono) >= (IDLE_UNLOAD_SECONDS - 0.5) else None)
    t.daemon = True
    t.start()
    _idle_timer = t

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
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _WINRT_OCR_PS_SCRIPT],
        env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=35.0, creationflags=flags,
    )
    raw_out = (proc.stdout or "").strip()
    if proc.returncode != 0 or not raw_out:
        return {"ok": False, "code": "OCR_ERROR", "error": "本地识别失败"}
    data = json.loads(raw_out.splitlines()[-1].strip())
    return data if isinstance(data, dict) else {"ok": False, "code": "OCR_ERROR", "error": "本地识别失败"}

def offline_ocr_ping() -> dict[str, Any]:
    """Zero-network readiness check for local OS-native OCR engine."""
    global _win32_ocr_ready_cache
    t0 = time.perf_counter()
    if _ocr_provider_override is not None:
        return {"ok": True, "latencyMs": 1, "statusText": "已就绪"}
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

def _ocr_single_image_bytes(image_bytes: bytes, mime_type: str = "image/png") -> tuple[bool, list[str], str]:
    ext, m_low, out_bytes = ".png", (mime_type or "").lower(), bytes(image_bytes)
    if "jpeg" in m_low or "jpg" in m_low or out_bytes[:2] == b"\xff\xd8":
        ext = ".jpg"
    elif "bmp" in m_low or out_bytes[:2] == b"BM":
        ext = ".bmp"
    elif out_bytes[:8] != b"\x89PNG\r\n\x1a\n":
        with contextlib.suppress(Exception):
            from PIL import Image  # type: ignore
            with Image.open(io.BytesIO(out_bytes)) as im:
                buf = io.BytesIO()
                im.convert("RGB").save(buf, format="PNG")
                out_bytes, ext = buf.getvalue(), ".png"
    fd, tmp_str = tempfile.mkstemp(prefix=f"RunNote_ocr_{os.getpid()}_", suffix=ext)
    tmp_path = Path(tmp_str)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(out_bytes)
        if sys.platform == "win32":
            res = _run_win32_powershell_ocr(tmp_path)
            if not res.get("ok"):
                return False, [], str(res.get("error") or "本地识别不可用")
            return True, [ln for ln in (_join_ocr_words(it if isinstance(it, list) else [str(it)]) for it in (res.get("lines") or [])) if ln], ""
        if sys.platform == "darwin" and (helper := _find_macos_vision_helper()) is not None:
            proc = subprocess.run([str(helper), str(tmp_path)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=35.0)
            if proc.returncode != 0:
                return False, [], "本地识别失败"
            parsed = json.loads((proc.stdout or "{}").strip() or "{}")
            return True, [str(x).strip() for x in (parsed.get("lines") or []) if str(x).strip()], ""
        return False, [], "本地识别不可用"
    except Exception:
        return False, [], "本地识别失败"
    finally:
        with contextlib.suppress(OSError):
            if tmp_path.is_file():
                tmp_path.write_bytes(b"\x00" * min(len(out_bytes), 65536))
            tmp_path.unlink(missing_ok=True)

def offline_ocr_recognize_bytes(image_bytes: bytes, mime_type: str = "image/png") -> dict[str, Any]:
    """Recognize text locally from image or PDF bytes with zero network calls."""
    if not isinstance(image_bytes, (bytes, bytearray, memoryview)) or len(image_bytes) == 0:
        return {"ok": False, "code": "INVALID_IMAGE", "error": "图片数据无效"}
    raw, t0 = bytes(image_bytes), time.perf_counter()
    if _ocr_provider_override is not None:
        return _ocr_provider_override(raw, mime_type)
    if "pdf" in (mime_type or "").lower() or raw[:5] == b"%PDF-":
        try:
            import pypdfium2 as pdfium
            from ..pdf_tools import encode_rgb_png
            doc, page_texts, all_lines = pdfium.PdfDocument(raw), [], []
            try:
                for idx in range(len(doc)):
                    page = doc[idx]
                    w_pt, h_pt = page.get_size()
                    bmp = page.render(scale=max(0.5, min(3.5, 2000.0 / max(w_pt, h_pt, 1.0))), rev_byteorder=True)
                    png_b = encode_rgb_png(bytes(bmp.buffer), int(bmp.width), int(bmp.height), int(bmp.stride))
                    bmp.close()
                    page.close()
                    ok_p, p_lines, err_p = _ocr_single_image_bytes(png_b, "image/png")
                    if not ok_p:
                        return {"ok": False, "code": "OCR_ERROR", "error": err_p or "本地识别失败"}
                    if p_lines:
                        page_texts.append("\n".join(p_lines))
                        all_lines.extend({"text": ln, "page": idx + 1} for ln in p_lines)
            finally:
                doc.close()
            return {"ok": True, "text": "\n\n".join(page_texts).strip(), "lines": all_lines, "elapsedMs": max(1, int(round((time.perf_counter() - t0) * 1000)))}
        except Exception:
            return {"ok": False, "code": "OCR_ERROR", "error": "本地识别失败"}
    ok, lines, err_msg = _ocr_single_image_bytes(raw, mime_type)
    if not ok:
        return {"ok": False, "code": "OCR_UNAVAILABLE" if "不可用" in err_msg else "OCR_ERROR", "error": err_msg}
    return {"ok": True, "text": "\n".join(lines).strip(), "lines": [{"text": ln} for ln in lines], "elapsedMs": max(1, int(round((time.perf_counter() - t0) * 1000)))}

def _decode_wav_stdlib(audio_bytes: bytes) -> list[float]:
    with wave.open(io.BytesIO(audio_bytes), "rb") as wf:
        n_ch, sw, rate, raw = max(1, wf.getnchannels()), wf.getsampwidth(), wf.getframerate(), wf.readframes(wf.getnframes())
    if sw == 1:
        mono_all = [(b - 128) / 128.0 for b in raw]
    elif sw in (2, 4):
        arr = array.array("h" if sw == 2 else "i")
        arr.frombytes(raw[: (len(raw) // sw) * sw])
        if sys.byteorder != "little":
            arr.byteswap()
        scale = 32768.0 if sw == 2 else 2147483648.0
        mono_all = [v / scale for v in arr]
    elif sw == 3:
        mono_all = [int.from_bytes(raw[i : i + 3], "little", signed=True) / 8388608.0 for i in range(0, (len(raw) // 3) * 3, 3)]
    else:
        raise ValueError("不支持的 WAV 位深")
    mono = [sum(mono_all[i * n_ch : (i + 1) * n_ch]) / n_ch for i in range(len(mono_all) // n_ch)] if n_ch > 1 else mono_all
    if rate <= 0 or not mono or rate == 16000:
        return mono
    out_len, last = max(1, int(round(len(mono) * 16000.0 / rate))), len(mono) - 1
    return [mono[lo] * (1.0 - (pos - lo)) + mono[min(last, lo + 1)] * (pos - lo) for idx in range(out_len) for pos in (idx * (rate / 16000.0),) for lo in (min(last, int(pos)),)]

def decode_audio_to_16k_mono(audio_bytes: bytes) -> list[float]:
    """Decode `.wav` via stdlib or `.m4a/.webm/.ogg/.mp3` via PyAV to 16kHz float32 mono PCM."""
    if len(audio_bytes) >= 12 and audio_bytes[:4] == b"RIFF" and audio_bytes[8:12] == b"WAVE":
        with contextlib.suppress(Exception):
            return _decode_wav_stdlib(audio_bytes)
    import av  # type: ignore
    samples: list[float] = []
    with av.open(io.BytesIO(audio_bytes)) as container:
        resampler = av.AudioResampler(format="fltp", layout="mono", rate=16000)
        for frame in container.decode(audio=0):
            out_frames = resampler.resample(frame)
            for of in (out_frames if isinstance(out_frames, list) else ([out_frames] if out_frames else [])):
                samples.extend(of.to_ndarray()[0].tolist())
        for of in resampler.resample(None) or []:
            samples.extend(of.to_ndarray()[0].tolist())
    return samples

def offline_voice_ping(models_dir: Path | str | None = None) -> dict[str, Any]:
    """Zero-network readiness check for local offline ASR + NLLB translation models."""
    t0 = time.perf_counter()
    if _asr_provider_override is not None or _mt_factory_override is not None or offline_models_ready(models_dir):
        return {"ok": True, "latencyMs": max(1, int(round((time.perf_counter() - t0) * 1000))), "statusText": "已就绪"}
    return {"ok": False, "code": "OFFLINE_MODELS_MISSING", "error": "未安装离线包"}

def _get_asr_engine(models_dir: Path) -> tuple[Any, Path]:
    import sherpa_onnx  # type: ignore
    asr_dir = models_dir / "asr"
    with _ENGINE_LOCK:
        if _asr_cache["recognizer"] is None or _asr_cache["dir"] != asr_dir:
            _asr_cache["recognizer"] = sherpa_onnx.OfflineRecognizer.from_paraformer(
                paraformer=str(asr_dir / "model.int8.onnx"), tokens=str(asr_dir / "tokens.txt"),
                num_threads=2, sample_rate=16000, feature_dim=80, decoding_method="greedy_search",
            )
            _asr_cache.update({"vad_path": asr_dir / "silero_vad.int8.onnx", "dir": asr_dir})
        _touch_engine_activity()
        return _asr_cache["recognizer"], _asr_cache["vad_path"]

def _decode_stream_text(recognizer: Any, samples_slice: Any) -> str:
    stream = recognizer.create_stream()
    stream.accept_waveform(16000, samples_slice)
    recognizer.decode_stream(stream)
    res_obj = getattr(stream, "result", None) or (recognizer.get_result(stream) if hasattr(recognizer, "get_result") else "")
    return str(getattr(res_obj, "text", res_obj) or "").strip()

def offline_transcribe_bytes(audio_bytes: bytes, lang: str = "zh") -> dict[str, Any]:
    """Offline Mandarin speech-to-text with VAD segmentation and zero network sockets."""
    if not audio_bytes:
        return {"ok": False, "code": "BAD_REQUEST", "error": "音频内容为空"}
    t0 = time.perf_counter()
    try:
        samples = decode_audio_to_16k_mono(bytes(audio_bytes))
    except Exception:
        return {"ok": False, "code": "VOICE_ERROR", "error": "音频解码失败"}
    dur_sec = len(samples) / 16000.0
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
        {"start": round(float(s.get("start", 0.0)), 3), "end": round(float(s.get("end", 0.0)), 3),
         "startMs": max(0, int(round(float(s.get("start", 0.0)) * 1000))),
         "endMs": max(0, int(round(float(s.get("end", 0.0)) * 1000))), "text": str(s.get("text") or "").strip()}
        for s in raw_segs if str(s.get("text") or "").strip()
    ]
    return {"ok": True, "text": str(full_text or "").strip(), "segments": norm_segs, "durationSec": round(dur_sec, 3), "durationMs": max(0, int(round(dur_sec * 1000))), "elapsedMs": max(1, int(round((time.perf_counter() - t0) * 1000)))}

def detect_script_lang(text: str) -> str:
    """Auto-detect dominant language script among `zh`, `en`, `ja`, `ko`."""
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
    """Translate text locally across `zh/en/ja/ko` using CTranslate2 NLLB-200 int8 + `tokenizers`."""
    clean_text, tgt = (text or "").strip(), (target_lang or "").strip().lower()
    if not clean_text:
        return {"ok": False, "code": "BAD_REQUEST", "error": "待翻译内容为空"}
    if tgt not in NLLB_LANG_MAP:
        return {"ok": False, "code": "BAD_REQUEST", "error": "不支持的目标语言"}
    raw_src = (source_lang or "auto").strip().lower()
    src = raw_src if raw_src in NLLB_LANG_MAP else detect_script_lang(clean_text)
    clean_text, mdir = clean_text[:24000], resolve_offline_models_dir()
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
                chunks = _split_paragraph_chunks(para)
                batch = [[src_code] + list(tok.encode(ch, add_special_tokens=False).tokens) + ["</s>"] for ch in chunks]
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
