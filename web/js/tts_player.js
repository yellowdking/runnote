/**
 * 润记 (RunNote) — 本地自然语音朗读悬浮播放器 (`web/js/tts_player.js`)
 */

export const TTS_ICON_SVG =
  '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.5 8.5a5 5 0 0 1 0 7"/><path d="M18.8 5.5a9 9 0 0 1 0 13"/></svg>';

const TTS_SPEEDS = [1.0, 1.25, 1.5];

let _ctx = null;
let _barEl = null;
let _audioEl = null;
let _queue = [];
let _curIdx = 0;
let _speedIdx = 0;
let _playing = false;
let _loading = false;
let _sessionSeq = 0;
const _chunkAudioCache = new Map();

function splitParagraphQueue(rawText = '') {
  const lines = String(rawText || '')
    .replace(/<[^>]+>/g, ' ')
    .replace(/!\[[^\]]*\]\([^)]*\)/g, ' ')
    .replace(/\[\[([^\]|]+\|)?([^\]]+)\]\]/g, '$2')
    .split(/\r?\n+/)
    .map((s) => s.replace(/\s+/g, ' ').trim())
    .filter(Boolean);
  const chunks = [];
  for (const ln of lines) {
    if (ln.length <= 240) {
      chunks.push(ln);
    } else {
      const parts = ln.split(/(?<=[。！？!?；;.])\s*/).filter(Boolean);
      let buf = '';
      for (const p of parts) {
        if (buf && buf.length + p.length > 240) {
          chunks.push(buf);
          buf = p;
        } else {
          buf += p;
        }
      }
      if (buf) chunks.push(buf);
    }
  }
  return chunks;
}

export function extractReadableNoteText(note, activeEditor = null) {
  if (!note) return '';
  const live = activeEditor?.getContent ? activeEditor.getContent() : note.content || {};
  const parts = [];
  if (note.title) parts.push(String(note.title).trim());
  if (note.type === 'text') {
    const domEl = document.querySelector('.editor-mount .text-content');
    const bodyTxt = domEl ? domEl.innerText || domEl.textContent || '' : live.body || live.markdown || '';
    if (bodyTxt) parts.push(bodyTxt);
  } else if (note.type === 'voice') {
    if (live.transcript) parts.push(live.transcript);
    else if (live.summaryNote) parts.push(live.summaryNote);
  } else if (note.type === 'mindmap') {
    const nodes = live.nodes && typeof live.nodes === 'object' ? Object.values(live.nodes) : [];
    for (const nd of nodes) {
      if (nd?.text) parts.push(String(nd.text));
    }
  } else if (note.type === 'topology') {
    for (const nd of live.nodes || []) {
      if (nd?.name) parts.push(`${nd.name} ${nd.ip || ''}`.trim());
    }
  } else if (note.type === 'sketch') {
    for (const sh of live.shapes || []) {
      if (sh?.kind === 'text' && sh.text) parts.push(String(sh.text));
    }
  }
  return parts.join('\n').trim();
}

function ensureBarDom() {
  if (_barEl && _barEl.isConnected) return _barEl;
  _barEl = document.createElement('div');
  _barEl.className = 'rn-tts-bar hidden';
  _barEl.setAttribute('role', 'region');
  _barEl.setAttribute('aria-label', '朗读');
  _barEl.addEventListener('click', (e) => {
    const act = e.target.closest('[data-tts-act]')?.dataset.ttsAct;
    if (!act) return;
    if (act === 'toggle') {
      if (_playing) pauseTts();
      else resumeTts();
    } else if (act === 'speed') {
      cycleTtsSpeed();
    } else if (act === 'stop') {
      stopTtsPlayback();
    }
  });
  document.body.appendChild(_barEl);
  return _barEl;
}

function renderBar() {
  const bar = ensureBarDom();
  if (!_queue.length) {
    bar.classList.add('hidden');
    bar.innerHTML = '';
    return;
  }
  bar.classList.remove('hidden');
  const speedVal = TTS_SPEEDS[_speedIdx];
  const speedLabel = `${speedVal}x`;
  const toggleLabel = _loading ? '准备中…' : _playing ? '暂停' : '播放';
  bar.innerHTML = `
    <span class="rn-tts-icon">${TTS_ICON_SVG}</span>
    <span class="rn-tts-progress">${Math.min(_curIdx + 1, _queue.length)}/${_queue.length}</span>
    <button type="button" class="btn btn-soft btn-sm" data-tts-act="toggle" ${_loading ? 'disabled' : ''}>${toggleLabel}</button>
    <button type="button" class="rn-tts-speed-pill" data-tts-act="speed">${speedLabel}</button>
    <button type="button" class="btn btn-ghost btn-sm" data-tts-act="stop">停止</button>
  `;
}

async function fetchChunkAudio(idx, speed, seq) {
  if (idx < 0 || idx >= _queue.length) return '';
  const key = `${speed}|${_queue[idx]}`;
  if (_chunkAudioCache.has(key)) return _chunkAudioCache.get(key);
  const api = _ctx?.api;
  if (!api?.tts_speak_text) return '';
  const res = await api.tts_speak_text(_queue[idx], speed, 18);
  if (seq !== _sessionSeq) return '';
  if (!res?.ok || !res.audioDataUrl) {
    throw new Error(res?.error || '朗读不可用');
  }
  if (_chunkAudioCache.size > 24) {
    const firstKey = _chunkAudioCache.keys().next().value;
    if (firstKey !== undefined) _chunkAudioCache.delete(firstKey);
  }
  _chunkAudioCache.set(key, res.audioDataUrl);
  return res.audioDataUrl;
}

async function playCurrentChunk(seq) {
  if (seq !== _sessionSeq || _curIdx >= _queue.length) {
    stopTtsPlayback();
    return;
  }
  const speed = TTS_SPEEDS[_speedIdx];
  _loading = true;
  renderBar();
  let dataUrl = '';
  try {
    dataUrl = await fetchChunkAudio(_curIdx, speed, seq);
  } catch (err) {
    if (seq === _sessionSeq) {
      _ctx?.notify?.(err?.message || '朗读失败', 'error');
      stopTtsPlayback();
    }
    return;
  }
  if (seq !== _sessionSeq || !dataUrl) return;
  _loading = false;
  if (!_audioEl) _audioEl = new Audio();
  _audioEl.onended = () => {
    if (seq !== _sessionSeq) return;
    _curIdx += 1;
    if (_curIdx < _queue.length) {
      playCurrentChunk(seq);
    } else {
      stopTtsPlayback();
    }
  };
  _audioEl.onerror = () => {
    if (seq === _sessionSeq) stopTtsPlayback();
  };
  _audioEl.src = dataUrl;
  try {
    await _audioEl.play();
    _playing = true;
  } catch {
    _playing = false;
  }
  renderBar();
  // Pre-warm next paragraph silently
  if (_curIdx + 1 < _queue.length) {
    fetchChunkAudio(_curIdx + 1, speed, seq).catch(() => {});
  }
}

function pauseTts() {
  if (_audioEl) _audioEl.pause();
  _playing = false;
  renderBar();
}

function resumeTts() {
  if (_audioEl && _audioEl.src) {
    _audioEl
      .play()
      .then(() => {
        _playing = true;
        renderBar();
      })
      .catch(() => {});
  } else if (_queue.length) {
    playCurrentChunk(_sessionSeq);
  }
}

function cycleTtsSpeed() {
  _speedIdx = (_speedIdx + 1) % TTS_SPEEDS.length;
  if (_playing) {
    const seq = ++_sessionSeq;
    if (_audioEl) _audioEl.pause();
    playCurrentChunk(seq);
  } else {
    renderBar();
  }
}

export function stopTtsPlayback() {
  _sessionSeq += 1;
  _queue = [];
  _curIdx = 0;
  _playing = false;
  _loading = false;
  if (_audioEl) {
    try {
      _audioEl.pause();
      _audioEl.src = '';
    } catch {}
  }
  renderBar();
}

export async function startTtsForText(rawText) {
  const chunks = splitParagraphQueue(rawText);
  if (!chunks.length) {
    _ctx?.notify?.('暂无可朗读文字', 'warn');
    return;
  }
  const seq = ++_sessionSeq;
  if (_audioEl) {
    try {
      _audioEl.pause();
    } catch {}
  }
  _queue = chunks;
  _curIdx = 0;
  _playing = false;
  await playCurrentChunk(seq);
}

export function initTtsPlayer(ctx) {
  _ctx = ctx;
  const btn = document.getElementById('btn-note-tts');
  if (btn) {
    btn.innerHTML = TTS_ICON_SVG;
    btn.addEventListener('click', () => {
      const note = _ctx?.getActiveNote?.();
      if (!note || _ctx?.isNoteLocked?.()) return;
      if (_queue.length) {
        stopTtsPlayback();
        return;
      }
      const txt = extractReadableNoteText(note, _ctx?.getActiveEditor?.());
      startTtsForText(txt);
    });
  }
  window.addEventListener('runnote:note-switched', stopTtsPlayback);
}
