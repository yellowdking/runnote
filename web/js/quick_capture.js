import { api } from './bridge.js';
import { runAtomicThemeSwitch } from './core/theme-transition.js';

const IS_MAC = /Mac|iPod|iPhone|iPad/i.test(navigator.platform || navigator.userAgent || '');
const MAX_IMAGE_BYTES = 15 * 1024 * 1024;
const MAX_IMAGES = 12;
const MIC_SVG =
  '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 10.5a7 7 0 0 0 14 0"/><path d="M12 17.5V21"/></svg>';

const inputEl = document.getElementById('qc-input');
const attachEl = document.getElementById('qc-attachments');
const btnClipboard = document.getElementById('btn-qc-clipboard');
const btnRecord = document.getElementById('btn-qc-record');
const recIconEl = document.getElementById('qc-rec-icon');
const recLabelEl = document.getElementById('qc-rec-label');
const btnDaily = document.getElementById('btn-qc-daily');
const btnSave = document.getElementById('btn-qc-save');
const toastEl = document.getElementById('qc-toast');

let images = [];
let audioClip = null; // { dataUrl, mime, durationMs }
let appendToDaily = false;
let submitting = false;
let toastTimer = null;
let lastImeEndTs = 0;

let mediaStream = null;
let recorder = null;
let recChunks = [];
let recBaseMime = 'audio/webm';
let recStartTs = 0;
let recTimer = null;
let stopPromise = null;

window.addEventListener(
  'compositionend',
  () => {
    lastImeEndTs = Date.now();
  },
  true
);

function formatMmSs(ms) {
  const totalSec = Math.max(0, Math.round((Number(ms) || 0) / 1000));
  const m = String(Math.floor(totalSec / 60)).padStart(2, '0');
  const s = String(totalSec % 60).padStart(2, '0');
  return `${m}:${s}`;
}

function showToast(msg) {
  if (!toastEl) return;
  toastEl.textContent = String(msg || '');
  toastEl.classList.toggle('hidden', !msg);
  if (toastTimer) clearTimeout(toastTimer);
  if (msg) {
    toastTimer = setTimeout(() => {
      toastEl.classList.add('hidden');
      toastEl.textContent = '';
    }, 2000);
  }
}

function setTheme(theme) {
  const next = theme === 'dark' ? 'dark' : 'light';
  if (document.documentElement.getAttribute('data-theme') === next) return;
  runAtomicThemeSwitch(() => {
    document.documentElement.setAttribute('data-theme', next);
  });
}

function pickRecorderMime() {
  if (typeof MediaRecorder === 'undefined' || typeof MediaRecorder.isTypeSupported !== 'function') {
    return { rec: '', base: 'audio/webm' };
  }
  const list = [
    { rec: 'audio/mp4;codecs=mp4a.40.2', base: 'audio/mp4' },
    { rec: 'audio/mp4', base: 'audio/mp4' },
    { rec: 'audio/webm;codecs=opus', base: 'audio/webm' },
    { rec: 'audio/webm', base: 'audio/webm' },
    { rec: 'audio/ogg;codecs=opus', base: 'audio/ogg' },
  ];
  for (const item of list) {
    if (MediaRecorder.isTypeSupported(item.rec)) return item;
  }
  return { rec: '', base: 'audio/webm' };
}

function blobToDataUrl(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ''));
    reader.onerror = reject;
    reader.readAsDataURL(blob);
  });
}

function renderAttachments() {
  if (!attachEl) return;
  if (!images.length && !audioClip) {
    attachEl.classList.add('hidden');
    attachEl.innerHTML = '';
    return;
  }
  attachEl.classList.remove('hidden');
  const imgHtml = images
    .map(
      (src, idx) =>
        `<div class="qc-thumb"><img src="${src}" alt="" /><button type="button" class="qc-thumb-del" data-del-img="${idx}">×</button></div>`
    )
    .join('');
  const audioHtml = audioClip
    ? `<div class="qc-audio-chip">${MIC_SVG}<span>${formatMmSs(audioClip.durationMs)}</span><button type="button" data-del-audio="1">×</button></div>`
    : '';
  attachEl.innerHTML = imgHtml + audioHtml;
}

function syncRecordUi(isRecording) {
  if (!btnRecord || !recIconEl || !recLabelEl) return;
  btnRecord.classList.toggle('recording', isRecording);
  if (isRecording) {
    recIconEl.innerHTML = '<span class="qc-rec-dot"></span>';
    recLabelEl.textContent = formatMmSs(Date.now() - recStartTs);
  } else {
    recIconEl.innerHTML = MIC_SVG;
    recLabelEl.textContent = '录音';
  }
}

async function startRecording() {
  if (recorder) return;
  if (!navigator.mediaDevices?.getUserMedia) {
    showToast('麦克风不可用');
    return;
  }
  try {
    mediaStream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
    });
  } catch {
    showToast('麦克风不可用');
    return;
  }
  const picked = pickRecorderMime();
  recChunks = [];
  recStartTs = Date.now();
  try {
    recorder = picked.rec
      ? new MediaRecorder(mediaStream, { mimeType: picked.rec, audioBitsPerSecond: 32000 })
      : new MediaRecorder(mediaStream);
  } catch {
    recorder = new MediaRecorder(mediaStream);
  }
  recBaseMime = (recorder.mimeType && recorder.mimeType.split(';')[0]) || picked.base || 'audio/webm';
  recorder.ondataavailable = (e) => {
    if (e.data && e.data.size > 0) recChunks.push(e.data);
  };
  recorder.start(500);
  syncRecordUi(true);
  if (recTimer) clearInterval(recTimer);
  recTimer = setInterval(() => {
    if (recLabelEl && recorder) recLabelEl.textContent = formatMmSs(Date.now() - recStartTs);
  }, 250);
}

async function stopRecordingToClip({ discard = false } = {}) {
  if (stopPromise) return await stopPromise;
  if (!recorder) return;
  stopPromise = (async () => {
    if (recTimer) {
      clearInterval(recTimer);
      recTimer = null;
    }
    const curRec = recorder;
    const chunks = recChunks;
    const mime = recBaseMime;
    const elapsedMs = Math.max(500, Date.now() - recStartTs);
    recorder = null;
    recChunks = [];
    syncRecordUi(false);

    const blob = await new Promise((resolve) => {
      curRec.onstop = () => resolve(new Blob(chunks, { type: mime }));
      try {
        if (curRec.state !== 'inactive') curRec.stop();
        else resolve(new Blob(chunks, { type: mime }));
      } catch {
        resolve(new Blob(chunks, { type: mime }));
      }
    });
    if (mediaStream) {
      mediaStream.getTracks().forEach((t) => t.stop());
      mediaStream = null;
    }
    if (!discard && blob.size > 0) {
      const dataUrl = await blobToDataUrl(blob);
      if (dataUrl.startsWith('data:')) {
        audioClip = { dataUrl, mime, durationMs: elapsedMs };
        renderAttachments();
      }
    }
  })();
  try {
    await stopPromise;
  } finally {
    stopPromise = null;
  }
}

function resetDraft() {
  if (inputEl) inputEl.value = '';
  images = [];
  audioClip = null;
  renderAttachments();
  showToast('');
}

function insertTextAtCursor(str) {
  if (!inputEl || !str) return;
  const start = inputEl.selectionStart ?? inputEl.value.length;
  const end = inputEl.selectionEnd ?? inputEl.value.length;
  inputEl.value = inputEl.value.slice(0, start) + str + inputEl.value.slice(end);
  const pos = start + str.length;
  inputEl.selectionStart = pos;
  inputEl.selectionEnd = pos;
  inputEl.focus();
}

function addImageDataUrl(dataUrl) {
  if (!dataUrl || !dataUrl.startsWith('data:image/')) return;
  if (images.length >= MAX_IMAGES) {
    showToast('图片已达上限');
    return;
  }
  images.push(dataUrl);
  renderAttachments();
}

async function handleClipboardButton() {
  const res = await api.quick_capture_read_clipboard();
  if (res?.ok) {
    if (res.kind === 'image' && res.dataUrl) {
      addImageDataUrl(res.dataUrl);
      inputEl?.focus();
      return;
    }
    if (res.kind === 'text' && res.text) {
      insertTextAtCursor(res.text);
      return;
    }
  } else if (!api.isDesktop() && navigator.clipboard?.readText) {
    try {
      const fallbackTxt = await navigator.clipboard.readText();
      if (fallbackTxt) {
        insertTextAtCursor(fallbackTxt);
        return;
      }
    } catch {}
  }
  showToast('剪贴板为空');
}

async function submitCapture() {
  if (submitting) return;
  submitting = true;
  if (btnSave) btnSave.disabled = true;
  try {
    if (recorder) {
      await stopRecordingToClip({ discard: false });
    }
    const text = (inputEl?.value || '').trim();
    if (!text && !images.length && !audioClip) {
      showToast('请输入内容');
      inputEl?.focus();
      return;
    }
    const res = await api.quick_capture_submit({
      text,
      images: [...images],
      audioDataUrl: audioClip?.dataUrl || '',
      audioMime: audioClip?.mime || '',
      audioDurationMs: audioClip?.durationMs || 0,
      appendToDaily,
    });
    if (!res?.ok) {
      showToast(res?.error || '保存失败');
      return;
    }
    resetDraft();
    await api.quick_capture_hide();
  } finally {
    submitting = false;
    if (btnSave) btnSave.disabled = false;
  }
}

attachEl?.addEventListener('click', (e) => {
  const delImg = e.target.closest('[data-del-img]');
  if (delImg) {
    const idx = Number(delImg.dataset.delImg);
    if (Number.isInteger(idx) && idx >= 0 && idx < images.length) {
      images.splice(idx, 1);
      renderAttachments();
    }
    return;
  }
  if (e.target.closest('[data-del-audio]')) {
    audioClip = null;
    renderAttachments();
  }
});

btnClipboard?.addEventListener('click', handleClipboardButton);

btnRecord?.addEventListener('click', async () => {
  if (recorder) await stopRecordingToClip({ discard: false });
  else await startRecording();
});

btnDaily?.addEventListener('click', () => {
  appendToDaily = !appendToDaily;
  btnDaily.classList.toggle('active', appendToDaily);
  btnDaily.setAttribute('aria-pressed', appendToDaily ? 'true' : 'false');
  inputEl?.focus();
});

btnSave?.addEventListener('click', submitCapture);

window.addEventListener('paste', async (e) => {
  const items = e.clipboardData?.items;
  if (!items) return;
  let handledImg = false;
  for (const item of items) {
    if (item.type && item.type.startsWith('image/')) {
      const file = item.getAsFile();
      if (!file) continue;
      e.preventDefault();
      handledImg = true;
      if (file.size > MAX_IMAGE_BYTES) {
        showToast('图片过大');
        continue;
      }
      try {
        const dataUrl = await blobToDataUrl(file);
        addImageDataUrl(dataUrl);
      } catch {}
    }
  }
  if (handledImg) inputEl?.focus();
});

window.addEventListener('keydown', async (e) => {
  if (e.isComposing || e.keyCode === 229 || Date.now() - lastImeEndTs < 35) return;
  if (e.key === 'Escape') {
    e.preventDefault();
    if (recorder) await stopRecordingToClip({ discard: true });
    await api.quick_capture_hide();
    return;
  }
  const mod = IS_MAC ? (e.metaKey && !e.ctrlKey) : (e.ctrlKey && !e.metaKey);
  if (mod && e.key === 'Enter') {
    e.preventDefault();
    await submitCapture();
  }
});

window.__qcSetTheme = setTheme;
window.__qcOnShow = (theme) => {
  if (theme) setTheme(theme);
  setTimeout(() => inputEl?.focus(), 20);
};
window.__qcReset = () => {
  stopRecordingToClip({ discard: true });
  resetDraft();
};

async function init() {
  await api.ready(1500);
  const cfgRes = await api.get_config();
  if (cfgRes?.ok && cfgRes.config?.theme) {
    setTheme(cfgRes.config.theme);
  }
  inputEl?.focus();
}

init();
