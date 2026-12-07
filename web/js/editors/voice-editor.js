/**
 * 润记 (RunNote) — 语音笔记编辑器、图文内嵌语音卡片、时间点回放批注与中/英/日/韩翻译模块
 * 支持长时会议自动分段加密保存（每 10 分钟无感落盘一段）、跨段无缝回放、时间点打点批注、普通话转文字与四语互译。
 */

import api from '../bridge.js';
import { createSevenTapTracker, openCnRelayPasscodePrompt } from '../core/relay-card.js';
import { formatCustomEndpointInput, splitPastedHostPort } from '../ocr_settings.js';
import { copyToClipboard } from '../sync_modal.js';
import {
  computeSegmentOffsets,
  createVoiceAnnotation,
  formatMmSs,
  renderAnnotationFormHtml,
  renderAnnotationListHtml,
  renderTimelineMarkerDotsHtml,
  renderTranscriptSegmentsHtml,
  resolveGlobalSeekTarget,
  sortVoiceAnnotations,
  updateVoiceAnnotationText,
} from './voice/markers.js';

export { formatMmSs };

let lastImeEndTs = 0;
if (typeof window !== 'undefined') {
  window.addEventListener('compositionend', () => {
    lastImeEndTs = Date.now();
  }, true);
}
const isImeEnter = (e) => e.isComposing || e.keyCode === 229 || Date.now() - lastImeEndTs < 35;

export const VOICE_ICON_SVG =
  '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 10.5a7 7 0 0 0 14 0"/><path d="M12 17.5V21"/><path d="M8.5 21h7"/></svg>';

export const TRANSLATE_ICON_SVG =
  '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><path d="M4 5h12"/><path d="M10 3v2"/><path d="M7 5c.5 4.5 3 8 6.5 10"/><path d="M13 5c-.8 4.2-3.4 7.8-7.5 10"/><path d="M13.5 19l4-9 4 9"/><path d="M14.8 16.5h5.4"/></svg>';

export const LANG_OPTIONS = [
  { code: 'zh', label: '中文' },
  { code: 'en', label: '英语' },
  { code: 'ja', label: '日语' },
  { code: 'ko', label: '韩语' },
];

export const VOICE_DEPLOY_CMD = `# 1. 启动语音与翻译服务
git clone https://github.com/yellowdking/voice-hub.git && cd voice-hub && docker compose up -d --build
docker exec voice-hub voice-hub preload

# 2. 验证服务状态
curl http://127.0.0.1:18630/health`;

const SEGMENT_MAX_MS = 10 * 60 * 1000; // 10 分钟自动分段加密落盘，保障数小时长会议零丢包
const PLAYBACK_SPEEDS = [1.0, 1.25, 1.5, 2.0];

function escapeHtml(s = '') {
  return String(s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

export function normalizeVoiceConfig(raw = {}) {
  const rawHostStr = String(raw?.host || '').trim();
  const explicitHttps = String(raw?.scheme || '').toLowerCase() === 'https' || /^https:\/\//i.test(rawHostStr);
  const parsed = rawHostStr
    ? splitPastedHostPort(rawHostStr, raw?.port || (explicitHttps ? 443 : 18630), 18630)
    : { host: '', port: Number(raw?.port) || (explicitHttps ? 443 : 18630), scheme: explicitHttps ? 'https' : 'http' };
  const scheme = explicitHttps || parsed.scheme === 'https' ? 'https' : 'http';
  const host = parsed.host;
  const port = Number(raw?.port || parsed.port || (scheme === 'https' ? 443 : 18630)) || (scheme === 'https' ? 443 : 18630);
  const mode =
    raw?.mode === 'offline'
      ? 'offline'
      : raw?.mode === 'custom'
      ? 'custom'
      : raw?.mode === 'builtin_cn'
      ? 'builtin_cn'
      : raw?.mode === 'builtin'
      ? 'builtin'
      : host
      ? 'custom'
      : 'builtin';
  const configured =
    typeof raw?.configured === 'boolean'
      ? raw.configured
      : mode === 'offline' || mode === 'builtin_cn'
      ? true
      : mode === 'builtin'
      ? false
      : Boolean(host);
  const statusText =
    raw?.statusText ||
    (mode === 'offline'
      ? '本地离线'
      : mode === 'builtin_cn'
      ? '真·官方中继'
      : mode === 'builtin'
      ? '官方中继'
      : host
      ? '自定义中继'
      : '未配置自定义中继');
  return { mode, hasBuiltinVoice: true, scheme, host, port, configured, statusText };
}

export function renderVoiceSettingGroupHtml() {
  return `
    <div class="setting-group">
      <div class="setting-group-title">${VOICE_ICON_SVG}<span>语音与翻译</span></div>
      <div id="set-voice-relay-box" class="set-relay-box"></div>
    </div>
  `;
}

export function bindVoiceSettingsControls({ $, state, notify }) {
  const boxEl = $('set-voice-relay-box');
  if (!boxEl) return;

  let savedCfg = normalizeVoiceConfig(state.voiceConfig || state.config?.voice);
  let choice = savedCfg.mode === 'custom' ? 'custom' : savedCfg.mode === 'offline' ? 'offline' : 'builtin';
  let pingText = '';
  let pingOk = null;
  let needOfflineDownload = false;
  let downloadingOffline = false;
  let schemeDraft = savedCfg.scheme || 'http';
  let hostCleanDraft = savedCfg.host || '';
  let hostDraft = formatCustomEndpointInput(savedCfg);
  let portDraft = String(savedCfg.port || (schemeDraft === 'https' ? 443 : 18630));
  const voiceTapTracker = createSevenTapTracker(null, 2500);

  const syncDraft = () => {
    const hEl = $('set-voice-host');
    const pEl = $('set-voice-port');
    if (!hEl || !pEl) return;
    const split = splitPastedHostPort(hEl.value, pEl.value || portDraft || 18630, 18630);
    schemeDraft = split.scheme || 'http';
    hostCleanDraft = split.host;
    portDraft = String(split.port || (schemeDraft === 'https' ? 443 : 18630));
    hostDraft = schemeDraft === 'https' && hostCleanDraft ? `https://${hostCleanDraft}:${portDraft}` : hostCleanDraft;
    hEl.value = hostDraft;
    pEl.value = portDraft;
  };

  const renderBox = () => {
    if (!boxEl.isConnected) return;
    const isCustomSaved = savedCfg.mode === 'custom';
    const isCnSaved = savedCfg.mode === 'builtin_cn';
    const dotCls =
      pingOk === true
        ? 'ok'
        : pingOk === false
        ? 'err'
        : choice === 'custom' && !isCustomSaved && !hostDraft
        ? 'warn'
        : '';
    const defaultLabel =
      choice === 'offline'
        ? '本地离线'
        : choice === 'builtin'
        ? isCnSaved
          ? '真·官方中继'
          : '官方中继'
        : isCustomSaved && savedCfg.host
        ? '自定义中继'
        : '未配置自定义中继';
    const statusLabel = pingText || defaultLabel;

    boxEl.innerHTML = `
      <div class="relay-bar-head">
        <span class="relay-status-chip">
          <span class="relay-dot${dotCls ? ` ${dotCls}` : ''}"></span>
          <span>${escapeHtml(statusLabel)}</span>
        </span>
        <div class="relay-bar-controls">
          <div class="pill-tabs pill-tabs-sm">
            <button id="btn-set-voice-offline" class="pill-tab${choice === 'offline' ? ' active' : ''}" type="button">本地离线</button>
            <button id="btn-set-voice-builtin" class="pill-tab${choice === 'builtin' ? ' active' : ''}" type="button">官方默认</button>
            <button id="btn-set-voice-custom" class="pill-tab${choice === 'custom' ? ' active' : ''}" type="button">自定义中继</button>
          </div>
          <button id="btn-set-voice-ping" class="btn btn-soft btn-sm" type="button">测试</button>
          ${
            choice === 'offline' && needOfflineDownload
              ? `<button id="btn-set-voice-dl" class="btn btn-primary btn-sm" type="button" ${downloadingOffline ? 'disabled' : ''}>${downloadingOffline ? '下载中…' : '下载离线包'}</button>`
              : ''
          }
        </div>
      </div>
      ${
        choice === 'custom'
          ? `
            <div class="relay-custom-panel">
              <div class="ocr-host-port-row">
                <input id="set-voice-host" class="run-input" type="text" placeholder="IP 地址或域名" value="${escapeHtml(hostDraft)}" autocomplete="off" />
                <input id="set-voice-port" class="run-input" style="font-family:var(--font-mono);" type="text" inputmode="numeric" placeholder="18630" value="${escapeHtml(portDraft || '18630')}" autocomplete="off" />
              </div>
              <div style="display:flex;gap:8px;justify-content:flex-end;">
                ${isCustomSaved ? `<button id="btn-set-voice-reset" class="btn btn-soft btn-sm" type="button">恢复默认</button>` : ''}
                <button id="btn-set-voice-save" class="btn btn-primary btn-sm" type="button">保存</button>
              </div>
              <div class="relay-deploy-guide">
                <div class="relay-deploy-head">
                  <span class="relay-deploy-title">自建部署命令</span>
                  <button id="btn-set-voice-copy-cmd" class="btn btn-soft btn-sm relay-copy-btn" type="button"><span>复制命令</span></button>
                </div>
                <pre class="relay-deploy-code"><code>${escapeHtml(VOICE_DEPLOY_CMD)}</code></pre>
              </div>
            </div>
          `
          : ''
      }
    `;

    const hostInput = $('set-voice-host');
    const portInput = $('set-voice-port');
    hostInput?.addEventListener('input', (e) => {
      hostDraft = e.target.value;
    });
    portInput?.addEventListener('input', (e) => {
      portDraft = e.target.value;
      if (hostInput && /^https:\/\//i.test(hostInput.value)) {
        const sp = splitPastedHostPort(hostInput.value, portDraft, 18630);
        if (sp.host) {
          hostDraft = portDraft ? `https://${sp.host}:${portDraft}` : `https://${sp.host}`;
          hostInput.value = hostDraft;
        }
      }
    });
    hostInput?.addEventListener('blur', syncDraft);
    hostInput?.addEventListener('paste', () => setTimeout(syncDraft, 0));
    $('btn-set-voice-copy-cmd')?.addEventListener('click', () => copyToClipboard(VOICE_DEPLOY_CMD, '已复制命令'));

    $('btn-set-voice-offline')?.addEventListener('click', async () => {
      voiceTapTracker.reset();
      choice = 'offline';
      pingText = '';
      pingOk = null;
      if (savedCfg.mode !== 'offline') {
        const res = await api.voice_save_config(hostCleanDraft, Number(portDraft) || 18630, 'offline');
        if (!res?.ok) return notify(res?.error || '切换失败', 'error');
        savedCfg = normalizeVoiceConfig(res);
        state.voiceConfig = savedCfg;
        notify('已切换为本地离线', 'info');
      }
      const probe = await api.voice_ping('', 18630, 'offline');
      if (!boxEl.isConnected) return;
      if (probe?.code === 'OFFLINE_MODELS_MISSING') {
        needOfflineDownload = true;
        pingOk = false;
        pingText = probe?.error || '未安装离线包';
      } else if (probe?.ok) {
        needOfflineDownload = false;
      }
      renderBox();
    });

    $('btn-set-voice-dl')?.addEventListener('click', async () => {
      if (downloadingOffline) return;
      downloadingOffline = true;
      pingText = '下载中…';
      pingOk = null;
      renderBox();
      const res = await api.voice_prepare_offline_models();
      downloadingOffline = false;
      if (!boxEl.isConnected) return;
      if (res?.ok) {
        needOfflineDownload = false;
        pingOk = true;
        pingText = res.statusText || '已就绪';
        notify('已就绪', 'info');
      } else {
        pingOk = false;
        pingText = res?.error || '下载失败';
        notify(pingText, 'error');
      }
      renderBox();
    });

    $('btn-set-voice-builtin')?.addEventListener('click', async () => {
      choice = 'builtin';
      needOfflineDownload = false;

      if (voiceTapTracker.tap()) {
        if (savedCfg.mode === 'builtin_cn') {
          const res = await api.voice_save_config(hostCleanDraft, Number(portDraft) || 18630, 'builtin');
          if (!res?.ok) return notify(res?.error || '切换失败', 'error');
          savedCfg = normalizeVoiceConfig(res);
          state.voiceConfig = savedCfg;
          pingText = '';
          pingOk = null;
          notify('已切换为官方中继', 'info');
          renderBox();
          return;
        }
        const code = await openCnRelayPasscodePrompt();
        if (code === null) return;
        const res = await api.voice_use_cn_relay(code);
        if (!res?.ok) return notify(res?.error || '口令错误', 'error');
        savedCfg = normalizeVoiceConfig(res);
        state.voiceConfig = savedCfg;
        pingText = '';
        pingOk = null;
        notify('已切换为真·官方中继', 'info');
        renderBox();
        return;
      }

      pingText = '';
      pingOk = null;
      if (savedCfg.mode === 'custom' || savedCfg.mode === 'offline') {
        const res = await api.voice_save_config(hostCleanDraft, Number(portDraft) || 18630, 'builtin');
        if (!res?.ok) return notify(res?.error || '切换失败', 'error');
        savedCfg = normalizeVoiceConfig(res);
        state.voiceConfig = savedCfg;
        notify('已切换为官方中继', 'info');
      }
      renderBox();
    });

    $('btn-set-voice-custom')?.addEventListener('click', () => {
      voiceTapTracker.reset();
      choice = 'custom';
      needOfflineDownload = false;
      pingText = '';
      pingOk = null;
      renderBox();
    });

    $('btn-set-voice-reset')?.addEventListener('click', async () => {
      syncDraft();
      const res = await api.voice_save_config(hostCleanDraft, Number(portDraft) || 18630, 'builtin');
      if (!res?.ok) return notify(res?.error || '恢复失败', 'error');
      savedCfg = normalizeVoiceConfig(res);
      state.voiceConfig = savedCfg;
      choice = 'builtin';
      pingText = '';
      pingOk = null;
      notify('已切换为官方中继', 'info');
      renderBox();
    });

    $('btn-set-voice-ping')?.addEventListener('click', async () => {
      if (choice === 'custom') {
        syncDraft();
        if (!hostCleanDraft) {
          pingOk = false;
          pingText = '请输入服务地址';
          renderBox();
          return;
        }
      }
      pingText = '测试中…';
      pingOk = null;
      renderBox();
      const cleanPort = Number(portDraft) || (schemeDraft === 'https' ? 443 : 18630);
      const builtinMode = savedCfg.mode === 'builtin_cn' ? 'builtin_cn' : 'builtin';
      const res =
        choice === 'offline'
          ? await api.voice_ping('', 18630, 'offline')
          : choice === 'builtin'
          ? await api.voice_ping('', 18630, builtinMode)
          : schemeDraft === 'https'
          ? await api.voice_ping(`https://${hostCleanDraft}`, cleanPort, 'custom', 'https')
          : await api.voice_ping(hostCleanDraft, cleanPort, 'custom');
      if (!boxEl.isConnected) return;
      if (res?.ok) {
        needOfflineDownload = false;
        pingOk = true;
        const base = res.statusText || `已连通 ${res.latencyMs ?? 0}ms`;
        pingText = choice === 'builtin' && builtinMode === 'builtin_cn' ? `真·官方中继 · ${base}` : base;
      } else {
        needOfflineDownload = choice === 'offline' && res?.code === 'OFFLINE_MODELS_MISSING';
        pingOk = false;
        pingText = res?.error || '连接失败';
      }
      renderBox();
    });

    $('btn-set-voice-save')?.addEventListener('click', async () => {
      syncDraft();
      if (!hostCleanDraft) return notify('请输入服务地址', 'warn');
      const cleanPort = Number(portDraft) || (schemeDraft === 'https' ? 443 : 18630);
      const res =
        schemeDraft === 'https'
          ? await api.voice_save_config(`https://${hostCleanDraft}`, cleanPort, 'custom', 'https')
          : await api.voice_save_config(hostCleanDraft, cleanPort, 'custom');
      if (!res?.ok) return notify(res?.error || '保存失败', 'error');
      savedCfg = normalizeVoiceConfig({ ...res, scheme: res?.scheme || schemeDraft });
      state.voiceConfig = savedCfg;
      schemeDraft = savedCfg.scheme || 'http';
      hostCleanDraft = savedCfg.host || hostCleanDraft;
      portDraft = String(savedCfg.port || cleanPort);
      hostDraft = formatCustomEndpointInput(savedCfg);
      choice = 'custom';
      pingText = '';
      pingOk = null;
      notify('已保存', 'info');
      renderBox();
    });
  };

  renderBox();
  api.voice_get_config().then((res) => {
    if (!res?.ok || !boxEl.isConnected) return;
    savedCfg = normalizeVoiceConfig(res);
    state.voiceConfig = savedCfg;
    choice = savedCfg.mode === 'custom' ? 'custom' : savedCfg.mode === 'offline' ? 'offline' : 'builtin';
    schemeDraft = savedCfg.scheme || 'http';
    if (!hostCleanDraft && savedCfg.host) {
      hostCleanDraft = savedCfg.host;
      hostDraft = formatCustomEndpointInput(savedCfg);
    }
    portDraft = String(savedCfg.port || (schemeDraft === 'https' ? 443 : 18630));
    if (choice === 'offline') {
      api.voice_ping('', 18630, 'offline').then((pr) => {
        if (!boxEl.isConnected || choice !== 'offline') return;
        if (pr?.code === 'OFFLINE_MODELS_MISSING') {
          needOfflineDownload = true;
          pingOk = false;
          pingText = pr.error || '未安装离线包';
          renderBox();
        }
      });
    }
    renderBox();
  });
}

function pickSupportedRecorderMime() {
  if (typeof MediaRecorder === 'undefined' || typeof MediaRecorder.isTypeSupported !== 'function') {
    return { recorderMime: '', baseMime: 'audio/webm' };
  }
  const candidates = [
    { rec: 'audio/mp4;codecs=mp4a.40.2', base: 'audio/mp4' },
    { rec: 'audio/mp4', base: 'audio/mp4' },
    { rec: 'audio/webm;codecs=opus', base: 'audio/webm' },
    { rec: 'audio/webm', base: 'audio/webm' },
    { rec: 'audio/ogg;codecs=opus', base: 'audio/ogg' },
  ];
  for (const c of candidates) {
    if (MediaRecorder.isTypeSupported(c.rec)) {
      return { recorderMime: c.rec, baseMime: c.base };
    }
  }
  return { recorderMime: '', baseMime: 'audio/webm' };
}

function blobToDataUrl(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ''));
    reader.onerror = reject;
    reader.readAsDataURL(blob);
  });
}

async function decodeAudioDurationFallbackMs(dataUrl) {
  const AC = window.AudioContext || window.webkitAudioContext;
  if (!AC || !dataUrl) return 0;
  let ctx = null;
  try {
    const comma = dataUrl.indexOf(',');
    if (comma < 0) return 0;
    const bin = atob(dataUrl.slice(comma + 1));
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    ctx = new AC();
    const buf = await ctx.decodeAudioData(bytes.buffer.slice(0));
    const d = buf?.duration;
    return Number.isFinite(d) && d > 0 ? Math.round(d * 1000) : 0;
  } catch {
    return 0;
  } finally {
    if (ctx) ctx.close().catch(() => {});
  }
}

export async function probeAudioDurationMs(dataUrl) {
  const metaMs = await new Promise((resolve) => {
    const a = new Audio();
    let settled = false;
    let timer = null;
    const done = (ms) => {
      if (settled) return;
      settled = true;
      if (timer) clearTimeout(timer);
      a.src = '';
      resolve(Math.max(0, Math.round(ms || 0)));
    };
    a.preload = 'metadata';
    a.onloadedmetadata = () => {
      const d = a.duration;
      done(Number.isFinite(d) && d > 0 ? d * 1000 : 0);
    };
    a.onerror = () => done(0);
    timer = setTimeout(() => done(0), 1800);
    a.src = dataUrl;
  });
  if (metaMs > 0) return metaMs;
  return await decodeAudioDurationFallbackMs(dataUrl);
}

/**
 * 通用翻译弹窗：用于图文笔记（选中文本或全文）与识图结果一键中/英/日/韩翻译
 */
export function openTranslateModal({
  sourceText = '',
  hasSelection = false,
  onReplaceSelection = null,
  onInsertBelow = null,
  onNotify = null,
} = {}) {
  const cleanSrc = String(sourceText || '').trim();
  if (!cleanSrc) {
    onNotify?.('暂无可翻译内容', 'warn');
    return;
  }
  const backdrop = document.createElement('div');
  backdrop.className = 'modal-backdrop';
  backdrop.style.zIndex = '2250';
  let targetLang = /[\u4e00-\u9fff]/.test(cleanSrc) ? 'en' : 'zh';
  let busy = false;
  let translatedText = '';

  backdrop.innerHTML = `
    <div class="modal-card" style="width:min(520px,94vw);">
      <div class="modal-header">
        <span class="modal-title">翻译</span>
        <button type="button" class="icon-btn" data-tr-close="1">×</button>
      </div>
      <div class="modal-body" style="display:flex;flex-direction:column;gap:12px;">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
          <div class="voice-lang-pills">
            ${LANG_OPTIONS.map(
              (l) =>
                `<button type="button" class="voice-lang-pill${l.code === targetLang ? ' active' : ''}" data-tr-lang="${l.code}">${l.label}</button>`
            ).join('')}
          </div>
          <button type="button" class="btn btn-soft btn-sm" data-tr-run="1">重新翻译</button>
        </div>
        <textarea class="voice-textarea" data-tr-out placeholder="翻译中…" style="min-height:150px;"></textarea>
        <div style="display:flex;justify-content:flex-end;gap:8px;flex-wrap:wrap;">
          <button type="button" class="btn btn-soft btn-sm" data-tr-copy="1">复制</button>
          ${hasSelection && onReplaceSelection ? '<button type="button" class="btn btn-soft btn-sm" data-tr-replace="1">替换选中</button>' : ''}
          ${onInsertBelow ? '<button type="button" class="btn btn-primary btn-sm" data-tr-insert="1">插入正文</button>' : ''}
        </div>
      </div>
    </div>
  `;
  document.body.appendChild(backdrop);

  const outEl = backdrop.querySelector('[data-tr-out]');
  const runBtn = backdrop.querySelector('[data-tr-run]');
  let closed = false;
  const onKey = (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopImmediatePropagation();
      close();
    }
  };
  const close = () => {
    if (closed) return;
    closed = true;
    window.removeEventListener('runnote:close-modals', close);
    window.removeEventListener('keydown', onKey, true);
    backdrop.remove();
  };
  window.addEventListener('runnote:close-modals', close);
  window.addEventListener('keydown', onKey, true);

  const runTranslate = async () => {
    if (busy) return;
    busy = true;
    runBtn.disabled = true;
    outEl.value = '';
    outEl.placeholder = '翻译中…';
    const res = await api.voice_translate(cleanSrc, targetLang, 'auto');
    busy = false;
    if (!backdrop.isConnected) return;
    runBtn.disabled = false;
    if (!res?.ok) {
      outEl.placeholder = res?.error || '翻译失败';
      onNotify?.(res?.error || '翻译失败', 'error');
      return;
    }
    translatedText = res.text || '';
    outEl.value = translatedText;
  };

  backdrop.addEventListener('click', async (e) => {
    if (e.target === backdrop || e.target.closest('[data-tr-close]')) {
      close();
      return;
    }
    const langBtn = e.target.closest('[data-tr-lang]');
    if (langBtn) {
      targetLang = langBtn.dataset.trLang;
      backdrop.querySelectorAll('[data-tr-lang]').forEach((b) => b.classList.toggle('active', b === langBtn));
      await runTranslate();
      return;
    }
    if (e.target.closest('[data-tr-run]')) {
      await runTranslate();
      return;
    }
    const val = (outEl.value || '').trim();
    if (e.target.closest('[data-tr-copy]')) {
      if (!val) return;
      copyToClipboard(val, '已复制');
    } else if (e.target.closest('[data-tr-replace]') && onReplaceSelection) {
      if (!val) return;
      onReplaceSelection(val);
      close();
    } else if (e.target.closest('[data-tr-insert]') && onInsertBelow) {
      if (!val) return;
      onInsertBelow(val);
      close();
    }
  });

  runTranslate();
}

/**
 * 挂载可复用的「分段录音 + 跨段无缝回放 + 时间点批注 + 转文字 + 翻译」组件
 */
export function mountVoiceClipController({
  hostEl,
  clipData,
  noteId,
  ctx,
  compact = false,
  readOnly = false,
  autoStartRecord = false,
  onMutate,
  onDeleteClip = null,
  onInsertTextToDoc = null,
}) {
  const state = {
    segments: Array.isArray(clipData.segments) ? structuredClone(clipData.segments) : [],
    durationMs: Number(clipData.durationMs || 0),
    annotations: Array.isArray(clipData.annotations) ? structuredClone(clipData.annotations) : [],
    transcript: String(clipData.transcript || ''),
    transcriptSegments: Array.isArray(clipData.transcriptSegments) ? structuredClone(clipData.transcriptSegments) : [],
    translation: clipData.translation && typeof clipData.translation === 'object' ? structuredClone(clipData.translation) : null,
  };

  const recalcDuration = () => {
    const sum = state.segments.reduce((acc, s) => acc + Math.max(0, Number(s?.durationMs || 0)), 0);
    if (sum > 0) state.durationMs = sum;
  };
  recalcDuration();

  const emit = () => {
    recalcDuration();
    onMutate?.({
      segments: structuredClone(state.segments),
      durationMs: state.durationMs,
      annotations: structuredClone(state.annotations),
      transcript: state.transcript,
      transcriptSegments: structuredClone(state.transcriptSegments),
      translation: state.translation ? structuredClone(state.translation) : null,
    });
  };

  let destroyed = false;
  // Recording state
  let mediaStream = null;
  let activeSession = null; // { rec, chunks, baseMime }
  let audioCtx = null;
  let analyser = null;
  let levelRaf = null;
  let recState = 'idle'; // 'idle' | 'recording' | 'paused'
  let segStartWall = 0;
  let segAccumMs = 0;
  let recTimer = null;
  let rotateTimer = null;
  let stopInFlight = null;
  const pendingSegTasks = new Set();

  // Playback state
  const audioEl = new Audio();
  let pendingSeekFn = null;
  let playing = false;
  let curSegIdx = 0;
  let curGlobalMs = 0;
  let speedIdx = 0;
  const segUrlCache = new Map();

  let transcribing = false;
  let transcribeProgress = '';
  let denoising = false;
  let speakerFilter = 'all';
  let translating = false;
  let selectedLang = state.translation?.targetLang || 'en';
  let addingAnn = false;
  let pendingAnnTsMs = 0;
  let editingAnnId = '';

  const currentRecordingTotalMs = () => {
    const base = state.segments.reduce((a, s) => a + Math.max(0, Number(s?.durationMs || 0)), 0);
    const curSeg = recState === 'recording' ? segAccumMs + (Date.now() - segStartWall) : segAccumMs;
    return base + Math.max(0, curSeg);
  };

  const segOffsets = () => computeSegmentOffsets(state.segments);

  async function ensureSegUrl(seg) {
    if (!seg?.assetId) return '';
    if (segUrlCache.has(seg.assetId)) return segUrlCache.get(seg.assetId);
    const url = await ctx.getAssetUrl(seg.assetId);
    if (url) segUrlCache.set(seg.assetId, url);
    return url || '';
  }

  async function playFromGlobalMs(targetMs) {
    if (!state.segments.length) return;
    const { clampedMs: clamped, segIndex: idx, localSec } = resolveGlobalSeekTarget(
      state.segments,
      state.durationMs || 0,
      targetMs
    );
    curSegIdx = idx;
    const url = await ensureSegUrl(state.segments[idx]);
    if (!url || destroyed) return;
    if (pendingSeekFn) {
      audioEl.removeEventListener('loadedmetadata', pendingSeekFn);
      pendingSeekFn = null;
    }
    if (audioEl.src !== url) {
      audioEl.src = url;
    }
    audioEl.playbackRate = PLAYBACK_SPEEDS[speedIdx];
    if (audioEl.readyState >= 1) {
      try {
        audioEl.currentTime = localSec;
      } catch {}
    } else {
      pendingSeekFn = () => {
        pendingSeekFn = null;
        if (destroyed) return;
        try {
          audioEl.currentTime = localSec;
        } catch {}
      };
      audioEl.addEventListener('loadedmetadata', pendingSeekFn, { once: true });
    }
    curGlobalMs = clamped;
    try {
      await audioEl.play();
      playing = true;
    } catch {
      playing = false;
    }
    syncPlayerDom();
  }

  function pausePlayback() {
    audioEl.pause();
    playing = false;
    syncPlayerDom();
  }

  audioEl.addEventListener('timeupdate', () => {
    if (destroyed) return;
    const offs = segOffsets();
    const base = offs[curSegIdx] || 0;
    const localMs = Math.max(0, Math.round((audioEl.currentTime || 0) * 1000));
    // Dynamically calibrate segment duration if metadata was 0
    if (Number.isFinite(audioEl.duration) && audioEl.duration > 0) {
      const actualMs = Math.round(audioEl.duration * 1000);
      if (state.segments[curSegIdx] && Math.abs((state.segments[curSegIdx].durationMs || 0) - actualMs) > 1200) {
        state.segments[curSegIdx].durationMs = actualMs;
        recalcDuration();
      }
    }
    curGlobalMs = Math.min(state.durationMs || base + localMs, base + localMs);
    syncPlayerDom();
  });

  audioEl.addEventListener('ended', async () => {
    if (destroyed) return;
    if (curSegIdx + 1 < state.segments.length) {
      const offs = segOffsets();
      await playFromGlobalMs(offs[curSegIdx + 1]);
    } else {
      playing = false;
      curGlobalMs = 0;
      curSegIdx = 0;
      syncPlayerDom();
    }
  });

  function stopLevelMeter() {
    if (levelRaf) {
      cancelAnimationFrame(levelRaf);
      levelRaf = null;
    }
    if (audioCtx) {
      audioCtx.close().catch(() => {});
      audioCtx = null;
      analyser = null;
    }
  }

  function startLevelMeter(stream) {
    stopLevelMeter();
    try {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return;
      audioCtx = new AC();
      audioCtx.resume?.().catch(() => {});
      const src = audioCtx.createMediaStreamSource(stream);
      analyser = audioCtx.createAnalyser();
      analyser.fftSize = 256;
      src.connect(analyser);
      const buf = new Uint8Array(analyser.frequencyBinCount);
      const loop = () => {
        if (destroyed || !analyser) return;
        analyser.getByteFrequencyData(buf);
        let sum = 0;
        for (let i = 0; i < buf.length; i++) sum += buf[i];
        const avg = sum / buf.length;
        const fill = hostEl.querySelector('[data-v-level]');
        if (fill) {
          fill.style.width = `${recState === 'recording' ? Math.min(100, Math.round((avg / 110) * 100)) : 0}%`;
        }
        levelRaf = requestAnimationFrame(loop);
      };
      levelRaf = requestAnimationFrame(loop);
    } catch {}
  }

  async function finalizeCurrentSegmentBlob(blob, baseMime, approxMs, { fastFlush = false } = {}) {
    if (!blob || (fastFlush ? blob.size < 1 : blob.size < 64) || (!fastFlush && destroyed)) return;
    const task = (async () => {
      const dataUrl = await blobToDataUrl(blob);
      if (!fastFlush && destroyed) return;
      let durMs;
      if (fastFlush) {
        durMs = Math.max(1000, Math.round(approxMs || 0));
      } else {
        const probedMs = await probeAudioDurationMs(dataUrl);
        durMs = probedMs > 0 ? probedMs : Math.max(500, Math.round(approxMs || 0));
      }
      const saved = await ctx.onSaveAsset(dataUrl, baseMime, noteId);
      if ((!fastFlush && destroyed) || !saved?.ok || !saved.assetId) {
        if (!fastFlush) ctx.onNotify?.(saved?.error || '保存录音失败', 'error');
        return;
      }
      segUrlCache.set(saved.assetId, dataUrl);
      state.segments.push({
        assetId: saved.assetId,
        mime: saved.mime || baseMime,
        durationMs: durMs,
        createdAt: new Date().toISOString(),
      });
      emit();
      if (!destroyed) render();
    })();
    pendingSegTasks.add(task);
    try {
      await task;
    } finally {
      pendingSegTasks.delete(task);
    }
  }

  function spawnRecorderOnStream(stream) {
    const { recorderMime, baseMime } = pickSupportedRecorderMime();
    const opts = recorderMime ? { mimeType: recorderMime, audioBitsPerSecond: 32000 } : { audioBitsPerSecond: 32000 };
    const localChunks = [];
    segAccumMs = 0;
    segStartWall = Date.now();
    let rec;
    try {
      rec = new MediaRecorder(stream, opts);
    } catch {
      rec = new MediaRecorder(stream);
    }
    const effMime = (rec.mimeType && rec.mimeType.split(';')[0]) || baseMime || 'audio/webm';
    rec.ondataavailable = (ev) => {
      if (ev.data && ev.data.size > 0) localChunks.push(ev.data);
    };
    activeSession = { rec, chunks: localChunks, baseMime: effMime };
    rec.start(1000);

    if (rotateTimer) clearTimeout(rotateTimer);
    rotateTimer = setTimeout(() => {
      if (recState === 'recording' && mediaStream) {
        rotateSegmentSeamlessly();
      }
    }, SEGMENT_MAX_MS);
    return effMime;
  }

  function rotateSegmentSeamlessly() {
    if (!activeSession || !mediaStream || recState !== 'recording') return;
    const { rec: prevRec, chunks: prevChunks, baseMime: prevMime } = activeSession;
    const approxMs = segAccumMs + (Date.now() - segStartWall);

    prevRec.onstop = () => {
      const blob = new Blob(prevChunks, { type: prevMime });
      finalizeCurrentSegmentBlob(blob, prevMime, approxMs);
    };
    try {
      prevRec.stop();
    } catch {}
    spawnRecorderOnStream(mediaStream);
  }

  async function startRecording() {
    if (readOnly || recState !== 'idle') return;
    pausePlayback();
    try {
      mediaStream = await navigator.mediaDevices.getUserMedia({
        audio: {
          channelCount: 1,
          echoCancellation: true,
          noiseSuppression: true,
        },
      });
    } catch {
      ctx.onNotify?.('无法访问麦克风，请检查系统麦克风权限', 'error');
      return;
    }
    if (destroyed) {
      mediaStream.getTracks().forEach((t) => t.stop());
      mediaStream = null;
      return;
    }
    recState = 'recording';
    spawnRecorderOnStream(mediaStream);
    startLevelMeter(mediaStream);
    if (recTimer) clearInterval(recTimer);
    recTimer = setInterval(() => {
      const el = hostEl.querySelector('[data-v-rec-time]');
      if (el) el.textContent = formatMmSs(currentRecordingTotalMs());
    }, 250);
    render();
  }

  function togglePauseRecording() {
    const rec = activeSession?.rec;
    if (!rec) return;
    if (recState === 'recording' && rec.state === 'recording') {
      rec.pause();
      segAccumMs += Date.now() - segStartWall;
      recState = 'paused';
      if (rotateTimer) {
        clearTimeout(rotateTimer);
        rotateTimer = null;
      }
      render();
    } else if (recState === 'paused' && rec.state === 'paused') {
      segStartWall = Date.now();
      rec.resume();
      audioCtx?.resume?.().catch(() => {});
      recState = 'recording';
      const remain = Math.max(5000, SEGMENT_MAX_MS - segAccumMs);
      rotateTimer = setTimeout(() => {
        if (recState === 'recording' && mediaStream) rotateSegmentSeamlessly();
      }, remain);
      render();
    }
  }

  async function stopRecording({ fastFlush = false } = {}) {
    if (stopInFlight) return await stopInFlight;
    if (!activeSession || recState === 'idle') {
      if (pendingSegTasks.size) await Promise.all([...pendingSegTasks]);
      return;
    }
    stopInFlight = (async () => {
      if (recTimer) {
        clearInterval(recTimer);
        recTimer = null;
      }
      if (rotateTimer) {
        clearTimeout(rotateTimer);
        rotateTimer = null;
      }
      const approxMs = recState === 'recording' ? segAccumMs + (Date.now() - segStartWall) : segAccumMs;
      const { rec, chunks: prevChunks, baseMime: prevMime } = activeSession;
      activeSession = null;
      recState = 'idle';
      stopLevelMeter();

      const stoppedBlob = await new Promise((resolve) => {
        rec.onstop = () => resolve(new Blob(prevChunks, { type: prevMime }));
        try {
          if (rec.state !== 'inactive') rec.stop();
          else resolve(new Blob(prevChunks, { type: prevMime }));
        } catch {
          resolve(new Blob(prevChunks, { type: prevMime }));
        }
      });
      if (mediaStream) {
        mediaStream.getTracks().forEach((t) => t.stop());
        mediaStream = null;
      }
      await finalizeCurrentSegmentBlob(stoppedBlob, prevMime, approxMs, { fastFlush });
      if (pendingSegTasks.size) await Promise.all([...pendingSegTasks]);
      if (!destroyed) render();
    })();
    try {
      await stopInFlight;
    } finally {
      stopInFlight = null;
    }
  }

  async function importAudioFile(file) {
    if (!file || destroyed) return;
    const mime = file.type || 'audio/mp4';
    const dataUrl = await blobToDataUrl(file);
    if (destroyed) return;
    const durMs = (await probeAudioDurationMs(dataUrl)) || 1000;
    const saved = await ctx.onSaveAsset(dataUrl, mime, noteId);
    if (!saved?.ok || !saved.assetId) {
      ctx.onNotify?.(saved?.error || '音频导入失败', 'error');
      return;
    }
    segUrlCache.set(saved.assetId, dataUrl);
    state.segments.push({
      assetId: saved.assetId,
      mime: saved.mime || mime,
      durationMs: durMs,
      createdAt: new Date().toISOString(),
    });
    emit();
    render();
    ctx.onNotify?.('已添加音频', 'info');
  }

  async function runTranscribeAll() {
    if (transcribing || !state.segments.length) return;
    transcribing = true;
    render();
    const offs = segOffsets();
    const allTexts = [];
    const allSegs = [];
    for (let i = 0; i < state.segments.length; i++) {
      if (destroyed) return;
      transcribeProgress = state.segments.length > 1 ? `转写中 ${i + 1}/${state.segments.length}…` : '转写中…';
      render();
      const seg = state.segments[i];
      const res = await api.voice_transcribe_asset(seg.assetId, noteId, offs[i] || 0, 'zh');
      if (!res?.ok) {
        transcribing = false;
        transcribeProgress = '';
        ctx.onNotify?.(res?.error || '语音转文字失败', 'error');
        render();
        return;
      }
      if (res.text) allTexts.push(res.text);
      if (Array.isArray(res.segments)) allSegs.push(...res.segments);
    }
    transcribing = false;
    transcribeProgress = '';
    state.transcript = allTexts.join('\n').trim();
    state.transcriptSegments = allSegs;
    speakerFilter = 'all';
    emit();
    render();
    ctx.onNotify?.(state.transcript ? '转写完成' : '未识别到语音内容', state.transcript ? 'info' : 'warn');
  }

  async function runDenoiseAll() {
    if (denoising || !state.segments.length) return;
    const fn = api?.denoiseVoiceAsset || api?.denoise_voice_asset;
    if (!fn) {
      ctx.onNotify?.('当前环境不支持降噪', 'error');
      return;
    }
    pausePlayback();
    denoising = true;
    render();
    let okCount = 0;
    for (let i = 0; i < state.segments.length; i++) {
      if (destroyed) return;
      const seg = state.segments[i];
      if (!seg?.assetId) continue;
      const res = await fn(seg.assetId);
      if (res?.ok && res.assetId) {
        segUrlCache.delete(seg.assetId);
        state.segments[i] = {
          ...seg,
          assetId: res.assetId,
          mime: res.mime || 'audio/wav',
          durationMs: Number(res.durationMs) || seg.durationMs,
        };
        okCount += 1;
      } else {
        denoising = false;
        render();
        ctx.onNotify?.(res?.error || '降噪失败', 'error');
        return;
      }
    }
    denoising = false;
    if (destroyed) return;
    if (okCount > 0) {
      emit();
      ctx.onNotify?.('已降噪', 'info');
    }
    render();
  }

  async function runTranslateTranscript(lang) {
    const srcText = String(state.transcript || '').trim();
    if (!srcText || translating) {
      if (!srcText) ctx.onNotify?.('请先生成或输入转写文本', 'warn');
      return;
    }
    selectedLang = lang || selectedLang;
    translating = true;
    render();
    const res = await api.voice_translate(srcText, selectedLang, 'auto');
    translating = false;
    if (destroyed) return;
    if (!res?.ok) {
      ctx.onNotify?.(res?.error || '翻译失败', 'error');
      render();
      return;
    }
    state.translation = {
      targetLang: selectedLang,
      text: res.text || '',
    };
    emit();
    render();
  }

  function syncPlayerDom() {
    const curEl = hostEl.querySelector('[data-v-cur]');
    const totEl = hostEl.querySelector('[data-v-tot]');
    const fillEl = hostEl.querySelector('[data-v-fill]');
    const playBtn = hostEl.querySelector('[data-v-act="toggle-play"]');
    if (curEl) curEl.textContent = formatMmSs(curGlobalMs);
    if (totEl) totEl.textContent = formatMmSs(state.durationMs);
    if (fillEl) {
      const pct = state.durationMs > 0 ? Math.min(100, (curGlobalMs / state.durationMs) * 100) : 0;
      fillEl.style.width = `${pct.toFixed(2)}%`;
    }
    if (playBtn) {
      playBtn.innerHTML = playing
        ? '<svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="5" width="4" height="14" rx="1"/><rect x="14" y="5" width="4" height="14" rx="1"/></svg>'
        : '<svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor"><path d="M8 5.5v13l10.5-6.5L8 5.5z"/></svg>';
    }
  }

  function render() {
    if (destroyed) return;
    const hasAudio = state.segments.length > 0;
    const sortedAnns = sortVoiceAnnotations(state.annotations);
    const dotsHtml = renderTimelineMarkerDotsHtml(sortedAnns, state.durationMs, escapeHtml);

    const recControlsHtml = readOnly
      ? ''
      : recState === 'idle'
      ? `
        <div class="voice-recorder-bar">
          <div style="display:inline-flex;align-items:center;gap:6px;flex-wrap:wrap;">
            <button type="button" class="btn btn-primary btn-sm" data-v-act="rec-start">${VOICE_ICON_SVG}<span>${hasAudio ? '继续录音' : '开始录音'}</span></button>
            <button type="button" class="btn btn-soft btn-sm" data-v-act="import-audio">导入音频</button>
            ${hasAudio ? `<button type="button" class="btn btn-soft btn-sm" data-v-act="add-ann">+ 批注</button>` : ''}
            ${
              hasAudio
                ? `<button type="button" class="btn btn-soft btn-sm" data-v-act="denoise" ${denoising ? 'disabled' : ''}>${denoising ? '降噪中…' : '降噪'}</button>`
                : ''
            }
            ${
              hasAudio
                ? `<button type="button" class="btn btn-soft btn-sm" data-v-act="transcribe" ${transcribing ? 'disabled' : ''}>${escapeHtml(transcribeProgress || '转文字')}</button>`
                : ''
            }
          </div>
          ${onDeleteClip ? `<button type="button" class="btn btn-ghost btn-sm danger-text" data-v-act="del-clip">移除</button>` : ''}
        </div>
      `
      : `
        <div class="voice-recorder-bar">
          <div class="voice-rec-status">
            <span class="voice-rec-dot ${recState}"></span>
            <span data-v-rec-time>${formatMmSs(currentRecordingTotalMs())}</span>
            <div class="voice-level-meter"><div class="voice-level-fill" data-v-level></div></div>
          </div>
          <div style="display:inline-flex;align-items:center;gap:6px;">
            <button type="button" class="btn btn-soft btn-sm" data-v-act="add-ann">+ 批注</button>
            <button type="button" class="btn btn-soft btn-sm" data-v-act="rec-pause">${recState === 'paused' ? '继续' : '暂停'}</button>
            <button type="button" class="btn btn-primary btn-sm" data-v-act="rec-stop">完成</button>
          </div>
        </div>
      `;

    const playerHtml = hasAudio
      ? `
        <div class="voice-player-row">
          <button type="button" class="voice-play-btn" data-v-act="toggle-play" title="播放/暂停"></button>
          <div class="voice-timeline-wrap">
            <div class="voice-Scrub-track" data-v-track>
              <div class="voice-scrub-fill" data-v-fill></div>
              ${dotsHtml}
            </div>
            <div class="voice-time-meta">
              <span data-v-cur>${formatMmSs(curGlobalMs)}</span>
              <span data-v-tot>${formatMmSs(state.durationMs)}</span>
            </div>
          </div>
          <button type="button" class="voice-speed-btn" data-v-act="speed">${PLAYBACK_SPEEDS[speedIdx]}x</button>
        </div>
      `
      : '';

    const annFormHtml = addingAnn && !readOnly ? renderAnnotationFormHtml(pendingAnnTsMs) : '';
    const annListHtml = renderAnnotationListHtml(sortedAnns, editingAnnId, readOnly, escapeHtml);

    const transcriptHtml =
      state.transcript || state.transcriptSegments.length || !compact
        ? `
          <div style="display:flex;flex-direction:column;gap:8px;">
            <div class="voice-section-head">
              <span class="voice-section-title">转文字</span>
              <div style="display:inline-flex;align-items:center;gap:6px;flex-wrap:wrap;">
                ${
                  state.transcript
                    ? `<button type="button" class="btn btn-ghost btn-sm" data-v-act="copy-transcript">复制</button>`
                    : ''
                }
                ${
                  state.transcript && onInsertTextToDoc && !readOnly
                    ? `<button type="button" class="btn btn-soft btn-sm" data-v-act="insert-transcript">插入正文</button>`
                    : ''
                }
              </div>
            </div>
            ${renderTranscriptSegmentsHtml(state.transcriptSegments, escapeHtml, speakerFilter)}
            ${
              !compact || state.transcript
                ? `<textarea class="voice-textarea" data-v-transcript ${readOnly ? 'readonly' : ''} placeholder="点击「转文字」识别普通话语音，也可直接编辑…">${escapeHtml(state.transcript)}</textarea>`
                : ''
            }
          </div>
        `
        : '';

    const showTranslateSection = Boolean(state.transcript || state.translation?.text);
    const translateHtml = showTranslateSection
      ? `
        <div style="display:flex;flex-direction:column;gap:8px;">
          <div class="voice-section-head">
            <span class="voice-section-title">翻译</span>
            <div style="display:inline-flex;align-items:center;gap:6px;flex-wrap:wrap;">
              <div class="voice-lang-pills">
                ${LANG_OPTIONS.map(
                  (l) =>
                    `<button type="button" class="voice-lang-pill${selectedLang === l.code ? ' active' : ''}" data-v-lang="${l.code}" ${readOnly ? 'disabled' : ''}>${l.label}</button>`
                ).join('')}
              </div>
              ${
                !readOnly
                  ? `<button type="button" class="btn btn-soft btn-sm" data-v-act="translate" ${translating ? 'disabled' : ''}>${translating ? '翻译中…' : '翻译'}</button>`
                  : ''
              }
              ${
                state.translation?.text
                  ? `<button type="button" class="btn btn-ghost btn-sm" data-v-act="copy-trans">复制</button>`
                  : ''
              }
              ${
                state.translation?.text && onInsertTextToDoc && !readOnly
                  ? `<button type="button" class="btn btn-soft btn-sm" data-v-act="insert-trans">插入正文</button>`
                  : ''
              }
            </div>
          </div>
          ${
            state.translation?.text
              ? `<textarea class="voice-textarea" data-v-trans-out ${readOnly ? 'readonly' : ''}>${escapeHtml(state.translation.text)}</textarea>`
              : ''
          }
        </div>
      `
      : '';

    hostEl.innerHTML = `
      <div class="rn-voice-card-inner">
        <input type="file" accept="audio/*,.m4a,.mp3,.wav,.ogg,.webm,.aac" style="display:none;" data-v-file />
        ${recControlsHtml}
        ${playerHtml}
        ${annFormHtml}
        ${annListHtml}
        ${transcriptHtml}
        ${translateHtml}
      </div>
    `;

    syncPlayerDom();

    const fileInput = hostEl.querySelector('[data-v-file]');
    fileInput?.addEventListener('change', async () => {
      const f = fileInput.files?.[0];
      fileInput.value = '';
      if (f) await importAudioFile(f);
    });

    const annInp = hostEl.querySelector('[data-v-ann-input]');
    if (annInp) {
      setTimeout(() => annInp.focus(), 20);
      annInp.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') {
          if (isImeEnter(e)) return;
          e.preventDefault();
          savePendingAnnotation(annInp.value);
        } else if (e.key === 'Escape') {
          if (e.isComposing || e.keyCode === 229) return;
          e.stopPropagation();
          addingAnn = false;
          render();
        }
      });
    }

    const editAnnInp = hostEl.querySelector('[data-v-edit-ann-input]');
    if (editAnnInp) {
      setTimeout(() => {
        editAnnInp.focus();
        editAnnInp.select();
      }, 20);
      editAnnInp.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') {
          if (isImeEnter(e)) return;
          e.preventDefault();
          saveEditedAnnotation(editAnnInp.value);
        } else if (e.key === 'Escape') {
          if (e.isComposing || e.keyCode === 229) return;
          e.stopPropagation();
          editingAnnId = '';
          render();
        }
      });
    }

    const trTa = hostEl.querySelector('[data-v-transcript]');
    trTa?.addEventListener('input', () => {
      state.transcript = trTa.value;
      emit();
    });

    const trOut = hostEl.querySelector('[data-v-trans-out]');
    trOut?.addEventListener('input', () => {
      if (state.translation) {
        state.translation.text = trOut.value;
        emit();
      }
    });

    const track = hostEl.querySelector('[data-v-track]');
    track?.addEventListener('click', (e) => {
      if (e.target.closest('[data-v-seek]')) return;
      const rect = track.getBoundingClientRect();
      if (!rect.width || state.durationMs <= 0) return;
      const ratio = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
      playFromGlobalMs(Math.round(ratio * state.durationMs));
    });
  }

  function savePendingAnnotation(rawText) {
    const created = createVoiceAnnotation(pendingAnnTsMs, rawText);
    if (!created) {
      addingAnn = false;
      render();
      return;
    }
    state.annotations.push(created);
    state.annotations = sortVoiceAnnotations(state.annotations);
    addingAnn = false;
    emit();
    render();
  }

  function saveEditedAnnotation(rawText) {
    const updated = updateVoiceAnnotationText(state.annotations, editingAnnId, rawText);
    editingAnnId = '';
    if (updated) emit();
    render();
  }

  hostEl.addEventListener('click', async (e) => {
    const seekEl = e.target.closest('[data-v-seek]');
    if (seekEl) {
      e.stopPropagation();
      const ms = Number(seekEl.dataset.vSeek || 0);
      await playFromGlobalMs(ms);
      return;
    }

    const langBtn = e.target.closest('[data-v-lang]');
    if (langBtn && !readOnly) {
      selectedLang = langBtn.dataset.vLang;
      await runTranslateTranscript(selectedLang);
      return;
    }

    const spkBtn = e.target.closest('[data-v-spk]');
    if (spkBtn) {
      speakerFilter = spkBtn.dataset.vSpk || 'all';
      render();
      return;
    }

    const delAnnBtn = e.target.closest('[data-v-del-ann]');
    if (delAnnBtn && !readOnly) {
      const id = delAnnBtn.dataset.vDelAnn;
      if (editingAnnId === id) editingAnnId = '';
      state.annotations = state.annotations.filter((a) => a.id !== id);
      emit();
      render();
      return;
    }

    const editAnnBtn = e.target.closest('[data-v-edit-ann]');
    if (editAnnBtn && !readOnly) {
      editingAnnId = editAnnBtn.dataset.vEditAnn || '';
      addingAnn = false;
      render();
      return;
    }

    const act = e.target.closest('[data-v-act]')?.dataset.vAct;
    if (!act) return;
    if (act === 'rec-start') {
      await startRecording();
    } else if (act === 'rec-pause') {
      togglePauseRecording();
    } else if (act === 'rec-stop') {
      await stopRecording();
    } else if (act === 'import-audio') {
      hostEl.querySelector('[data-v-file]')?.click();
    } else if (act === 'toggle-play') {
      if (playing) pausePlayback();
      else await playFromGlobalMs(state.durationMs > 200 && curGlobalMs >= state.durationMs - 200 ? 0 : curGlobalMs);
    } else if (act === 'speed') {
      speedIdx = (speedIdx + 1) % PLAYBACK_SPEEDS.length;
      audioEl.playbackRate = PLAYBACK_SPEEDS[speedIdx];
      render();
    } else if (act === 'add-ann') {
      pendingAnnTsMs = recState !== 'idle' ? currentRecordingTotalMs() : curGlobalMs;
      editingAnnId = '';
      addingAnn = true;
      render();
    } else if (act === 'save-ann') {
      savePendingAnnotation(hostEl.querySelector('[data-v-ann-input]')?.value);
    } else if (act === 'cancel-ann') {
      addingAnn = false;
      render();
    } else if (act === 'save-edit-ann') {
      saveEditedAnnotation(hostEl.querySelector('[data-v-edit-ann-input]')?.value);
    } else if (act === 'cancel-edit-ann') {
      editingAnnId = '';
      render();
    } else if (act === 'transcribe') {
      await runTranscribeAll();
    } else if (act === 'denoise') {
      await runDenoiseAll();
    } else if (act === 'translate') {
      await runTranslateTranscript(selectedLang);
    } else if (act === 'copy-transcript') {
      copyToClipboard(state.transcript, '已复制');
    } else if (act === 'copy-trans') {
      copyToClipboard(state.translation?.text || '', '已复制');
    } else if (act === 'insert-transcript') {
      onInsertTextToDoc?.(state.transcript);
    } else if (act === 'insert-trans') {
      onInsertTextToDoc?.(state.translation?.text || '');
    } else if (act === 'del-clip') {
      onDeleteClip?.();
    }
  });

  render();
  if (autoStartRecord && !readOnly) {
    setTimeout(() => startRecording(), 60);
  }

  return {
    getState: () => ({
      segments: structuredClone(state.segments),
      durationMs: state.durationMs,
      annotations: structuredClone(state.annotations),
      transcript: state.transcript,
      transcriptSegments: structuredClone(state.transcriptSegments),
      translation: state.translation ? structuredClone(state.translation) : null,
    }),
    async flushBeforeSave() {
      await stopRecording({ fastFlush: true });
    },
    destroy() {
      destroyed = true;
      if (recTimer) clearInterval(recTimer);
      if (rotateTimer) clearTimeout(rotateTimer);
      stopLevelMeter();
      if (pendingSeekFn) {
        audioEl.removeEventListener('loadedmetadata', pendingSeekFn);
        pendingSeekFn = null;
      }
      try {
        if (activeSession?.rec && activeSession.rec.state !== 'inactive') activeSession.rec.stop();
      } catch {}
      activeSession = null;
      if (mediaStream) {
        mediaStream.getTracks().forEach((t) => t.stop());
        mediaStream = null;
      }
      audioEl.pause();
      audioEl.src = '';
    },
  };
}

/**
 * 选取已有语音笔记插入到图文笔记
 */
export async function openVoiceNotePickerModal(onPick) {
  let aborted = false;
  const onEarlyClose = () => {
    aborted = true;
  };
  window.addEventListener('runnote:close-modals', onEarlyClose, { once: true });
  const res = await api.list_notes({ type: 'voice', trashed: false });
  window.removeEventListener('runnote:close-modals', onEarlyClose);
  if (aborted) return;
  const list = res?.ok && Array.isArray(res.notes) ? res.notes : [];
  const backdrop = document.createElement('div');
  backdrop.className = 'modal-backdrop';
  backdrop.style.zIndex = '2250';
  backdrop.innerHTML = `
    <div class="modal-card" style="width:min(440px,92vw);">
      <div class="modal-header">
        <span class="modal-title">插入语音笔记</span>
        <button type="button" class="icon-btn" data-vp-close="1">×</button>
      </div>
      <div class="modal-body">
        ${
          list.length
            ? list
                .map(
                  (n) => `
                <button type="button" class="search-result-item" data-vp-id="${escapeHtml(n.id)}">
                  <span class="note-type-dot type-voice">${VOICE_ICON_SVG}</span>
                  <div style="flex:1;min-width:0;">
                    <div style="font-size:13.5px;font-weight:500;">${escapeHtml(n.title || '语音笔记')}</div>
                    <div class="search-result-snippet">${escapeHtml(n.excerpt || '')}</div>
                  </div>
                </button>
              `
                )
                .join('')
            : `<div style="padding:22px;text-align:center;color:var(--text-muted);font-size:13px;">暂无可插入的语音笔记</div>`
        }
      </div>
    </div>
  `;
  document.body.appendChild(backdrop);
  let closed = false;
  const onKey = (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopImmediatePropagation();
      close();
    }
  };
  const close = () => {
    if (closed) return;
    closed = true;
    window.removeEventListener('runnote:close-modals', close);
    window.removeEventListener('keydown', onKey, true);
    backdrop.remove();
  };
  window.addEventListener('runnote:close-modals', close);
  window.addEventListener('keydown', onKey, true);
  backdrop.addEventListener('click', async (e) => {
    if (e.target === backdrop || e.target.closest('[data-vp-close]')) {
      close();
      return;
    }
    const btn = e.target.closest('[data-vp-id]');
    if (!btn) return;
    const id = btn.dataset.vpId;
    close();
    const detail = await api.get_note(id);
    if (detail?.ok && detail.note) {
      onPick?.(detail.note);
    }
  });
}

/**
 * 独立「语音笔记」主编辑器 (`type === 'voice'`)
 */
export function createEditor(container, note, ctx) {
  const content = note.content && typeof note.content === 'object' ? structuredClone(note.content) : {};
  let summaryNote = String(content.summaryNote || '');
  const readOnly = Boolean(ctx?.readOnly);

  container.innerHTML = `
    <div class="voice-editor-shell">
      <div data-voice-main-host></div>
      <div class="voice-card">
        <div class="voice-section-head">
          <span class="voice-section-title">纪要备注</span>
        </div>
        <textarea class="voice-textarea" data-voice-summary ${readOnly ? 'readonly' : ''} placeholder="记录会议要点与待办…">${escapeHtml(summaryNote)}</textarea>
      </div>
    </div>
  `;

  const mainHost = container.querySelector('[data-voice-main-host]');
  const summaryTa = container.querySelector('[data-voice-summary]');

  let latestClip = {
    segments: Array.isArray(content.segments) ? content.segments : [],
    durationMs: Number(content.durationMs || 0),
    annotations: Array.isArray(content.annotations) ? content.annotations : [],
    transcript: String(content.transcript || ''),
    transcriptSegments: Array.isArray(content.transcriptSegments) ? content.transcriptSegments : [],
    translation: content.translation || null,
  };

  const emitAll = () => {
    ctx.onChange?.({
      ...latestClip,
      summaryNote,
    });
  };

  const ctrl = mountVoiceClipController({
    hostEl: mainHost,
    clipData: latestClip,
    noteId: note.id,
    ctx,
    compact: false,
    readOnly,
    onMutate(nextClip) {
      latestClip = nextClip;
      emitAll();
    },
  });

  summaryTa?.addEventListener('input', () => {
    summaryNote = summaryTa.value;
    emitAll();
  });

  return {
    getContent: () => ({
      ...ctrl.getState(),
      summaryNote,
    }),
    async flushBeforeSave() {
      await ctrl.flushBeforeSave();
    },
    setTheme() {},
    async exportMarkdown() {
      const st = ctrl.getState();
      const lines = [`# ${note.title || '语音笔记'}`, '', `- 时长：${formatMmSs(st.durationMs)}`];
      if (st.annotations.length) {
        lines.push('', '## 时间点批注', '');
        for (const a of st.annotations) {
          lines.push(`- **[${formatMmSs(a.timestampMs)}]** ${a.text}`);
        }
      }
      if (st.transcript) {
        lines.push('', '## 语音转文字', '', st.transcript);
      }
      if (st.translation?.text) {
        lines.push('', '## 翻译', '', st.translation.text);
      }
      if (summaryNote.trim()) {
        lines.push('', '## 纪要备注', '', summaryNote.trim());
      }
      return lines.join('\n') + '\n';
    },
    destroy() {
      ctrl.destroy();
    },
  };
}
