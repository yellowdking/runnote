/**
 * 润记 (RunNote) — 设置弹窗「图片识别」与「多端同步」控制模块
 */

import api from './bridge.js';
import { createSevenTapTracker, openCnRelayPasscodePrompt } from './core/relay-card.js';
import icons from './icons.js';
import { copyToClipboard } from './sync_modal.js';

export { openCnRelayPasscodePrompt };

let lastImeEndTs = 0;
if (typeof window !== 'undefined') {
  window.addEventListener('compositionend', () => {
    lastImeEndTs = Date.now();
  }, true);
}
const isImeEnter = (e) => e.isComposing || e.keyCode === 229 || Date.now() - lastImeEndTs < 35;

export function normalizeOcrConfig(raw = {}) {
  return {
    mode: 'offline',
    autoIndex: raw?.autoIndex !== false,
    configured: true,
    statusText: '已就绪',
  };
}

export function renderOcrSettingGroupHtml(ocrConfig) {
  const autoChecked = ocrConfig?.autoIndex !== false ? 'checked' : '';
  return `
    <div class="setting-group">
      <div class="setting-group-title">${icons.ui('scan', 15)}<span>图片识别</span></div>
      <div class="setting-row">
        <span>自动索引图片文字</span>
        <label class="run-switch">
          <input id="set-ocr-auto" type="checkbox" ${autoChecked} />
          <span class="run-switch-track"></span>
        </label>
      </div>
    </div>
  `;
}

export function bindOcrSettingsControls({ $, state, notify }) {
  const autoEl = $('set-ocr-auto');
  if (!autoEl) return;

  autoEl.addEventListener('change', async () => {
    const autoIdx = Boolean(autoEl.checked);
    const res = await api.ocr_save_config('', 0, autoIdx, 'offline');
    if (res?.ok) {
      state.ocrConfig = normalizeOcrConfig(res);
      notify('已保存', 'info');
    } else {
      autoEl.checked = !autoIdx;
      notify(res?.error || '保存失败', 'error');
    }
  });

  api.ocr_get_config().then((res) => {
    if (!res?.ok || !autoEl.isConnected) return;
    const cfg = normalizeOcrConfig(res);
    state.ocrConfig = cfg;
    autoEl.checked = cfg.autoIndex;
  });
}

export function bindSettingsSyncRelayControls({
  $,
  escapeHtml,
  notify,
  defaultDeviceLabel,
  renderRelayDeployGuideHtml,
  relayDeployCmd,
}) {
  const setRelayBox = $('set-sync-relay-box');
  if (!setRelayBox) return;

  let setRelayStatus = {
    available: true,
    configured: true,
    relayMode: 'builtin',
    hasBuiltinRelay: true,
    deviceLabel: defaultDeviceLabel,
    statusText: '官方中继',
  };
  let setRelayChoice = 'builtin';
  let setRelayPingText = '';
  let setRelayPingOk = null;
  let setRelayUriDraft = '';
  let setRelayLabelDraft = defaultDeviceLabel;
  const syncTapTracker = createSevenTapTracker(null, 2500);

  const renderSetRelayBox = () => {
    if (!setRelayBox.isConnected) return;
    const isCustomSaved = setRelayStatus.relayMode === 'custom';
    const isCnSaved = setRelayStatus.relayMode === 'builtin_cn';
    const dotCls = !setRelayStatus.available
      ? 'err'
      : setRelayPingOk === true
      ? 'ok'
      : setRelayPingOk === false
      ? 'err'
      : '';
    const statusLabel = !setRelayStatus.available
      ? '未检测到同步组件'
      : setRelayPingText
      ? setRelayPingText
      : setRelayStatus.statusText || (isCustomSaved ? '自定义中继' : isCnSaved ? '真·官方中继' : '官方中继');
    const curLabel = setRelayLabelDraft || setRelayStatus.deviceLabel || defaultDeviceLabel;

    setRelayBox.innerHTML = `
      <div class="relay-bar-head">
        <span class="relay-status-chip">
          <span class="relay-dot${dotCls ? ` ${dotCls}` : ''}"></span>
          <span>${escapeHtml(statusLabel)}</span>
        </span>
        <div class="relay-bar-controls">
          <div class="pill-tabs pill-tabs-sm">
            <button id="btn-set-relay-builtin" class="pill-tab${setRelayChoice === 'builtin' ? ' active' : ''}" type="button" ${setRelayStatus.available ? '' : 'disabled'}>官方默认</button>
            <button id="btn-set-relay-custom" class="pill-tab${setRelayChoice === 'custom' ? ' active' : ''}" type="button" ${setRelayStatus.available ? '' : 'disabled'}>自定义中继</button>
          </div>
          <button id="btn-set-relay-ping" class="btn btn-soft btn-sm" type="button" ${setRelayStatus.available ? '' : 'disabled'}>测试</button>
        </div>
      </div>
      <div class="relay-builtin-row">
        <input id="set-relay-label" class="run-input" type="text" maxlength="64" placeholder="本机名称" value="${escapeHtml(curLabel)}" autocomplete="off" />
        <button id="btn-set-save-label" class="btn btn-soft btn-sm" type="button" ${setRelayStatus.available ? '' : 'disabled'}>保存</button>
      </div>
      ${
        setRelayChoice === 'custom'
          ? `
            <div class="relay-custom-panel">
              <input id="set-relay-uri" class="run-input" type="text" placeholder="粘贴中继链接" value="${escapeHtml(setRelayUriDraft)}" autocomplete="off" />
              <div style="display:flex;gap:8px;justify-content:flex-end;">
                ${isCustomSaved ? `<button id="btn-set-relay-reset" class="btn btn-soft btn-sm" type="button">恢复默认</button>` : ''}
                <button id="btn-set-relay-save" class="btn btn-primary btn-sm" type="button">保存</button>
              </div>
              ${renderRelayDeployGuideHtml('btn-set-copy-cmd')}
            </div>
          `
          : ''
      }
    `;

    $('set-relay-label')?.addEventListener('input', (e) => {
      setRelayLabelDraft = e.target.value;
    });
    $('set-relay-uri')?.addEventListener('input', (e) => {
      setRelayUriDraft = e.target.value;
    });
    $('btn-set-copy-cmd')?.addEventListener('click', () => {
      copyToClipboard(relayDeployCmd, '已复制命令');
    });

    const saveLocalLabel = async () => {
      const lbl = ($('set-relay-label')?.value || '').trim().slice(0, 64) || defaultDeviceLabel;
      setRelayLabelDraft = lbl;
      const res = await api.sync_set_device_label(lbl);
      if (!res?.ok) return notify(res?.error || '保存失败', 'error');
      const st = res.status || (await api.sync_get_status());
      if (st?.ok) {
        setRelayStatus = st;
        setRelayLabelDraft = st.deviceLabel || lbl;
      }
      notify('已保存', 'info');
      renderSetRelayBox();
    };

    $('btn-set-save-label')?.addEventListener('click', saveLocalLabel);
    $('set-relay-label')?.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        if (isImeEnter(e)) return;
        e.preventDefault();
        saveLocalLabel();
      }
    });

    $('btn-set-relay-builtin')?.addEventListener('click', async () => {
      setRelayChoice = 'builtin';

      if (syncTapTracker.tap()) {
        const lbl = setRelayLabelDraft.trim() || setRelayStatus.deviceLabel || defaultDeviceLabel;
        if (setRelayStatus.relayMode === 'builtin_cn') {
          const res = await api.sync_use_default_relay(lbl);
          if (!res.ok) return notify(res.error || '切换失败', 'error');
          setRelayPingText = '';
          setRelayPingOk = null;
          const st = res.status || (await api.sync_get_status());
          if (st?.ok) {
            setRelayStatus = st;
            setRelayLabelDraft = st.deviceLabel || setRelayLabelDraft;
          }
          notify('已切换为官方中继', 'info');
          renderSetRelayBox();
          return;
        }
        const code = await openCnRelayPasscodePrompt();
        if (code === null) return;
        const res = await api.sync_use_cn_relay(code, lbl);
        if (!res.ok) return notify(res.error || '口令错误', 'error');
        setRelayPingText = '';
        setRelayPingOk = null;
        const st = res.status || (await api.sync_get_status());
        if (st?.ok) {
          setRelayStatus = st;
          setRelayLabelDraft = st.deviceLabel || setRelayLabelDraft;
        }
        notify('已切换为真·官方中继', 'info');
        renderSetRelayBox();
        return;
      }

      if (setRelayStatus.relayMode === 'custom') {
        const lbl = setRelayLabelDraft.trim() || setRelayStatus.deviceLabel || defaultDeviceLabel;
        const res = await api.sync_use_default_relay(lbl);
        if (!res.ok) return notify(res.error || '切换失败', 'error');
        setRelayPingText = '';
        setRelayPingOk = null;
        const st = await api.sync_get_status();
        if (st.ok) {
          setRelayStatus = st;
          setRelayLabelDraft = st.deviceLabel || setRelayLabelDraft;
        }
        notify('已切换为官方中继', 'info');
      }
      renderSetRelayBox();
    });

    $('btn-set-relay-custom')?.addEventListener('click', () => {
      syncTapTracker.reset();
      setRelayChoice = 'custom';
      renderSetRelayBox();
    });

    $('btn-set-relay-ping')?.addEventListener('click', async () => {
      setRelayPingText = '测试中…';
      setRelayPingOk = null;
      renderSetRelayBox();
      const res = await api.sync_ping();
      if (!setRelayBox.isConnected) return;
      if (res.ok) {
        setRelayPingOk = true;
        const base = res.statusText || `已连通 ${res.latencyMs ?? 0}ms`;
        setRelayPingText = setRelayStatus.relayMode === 'builtin_cn' ? `真·官方中继 · ${base}` : base;
      } else {
        setRelayPingOk = false;
        setRelayPingText = res.error || '连接失败';
      }
      renderSetRelayBox();
    });

    $('btn-set-relay-reset')?.addEventListener('click', async () => {
      const lbl = $('set-relay-label')?.value.trim() || setRelayStatus.deviceLabel || defaultDeviceLabel;
      const res = await api.sync_use_default_relay(lbl);
      if (!res.ok) return notify(res.error || '恢复失败', 'error');
      setRelayPingText = '';
      setRelayPingOk = null;
      setRelayChoice = 'builtin';
      const st = await api.sync_get_status();
      if (st.ok) {
        setRelayStatus = st;
        setRelayLabelDraft = st.deviceLabel || setRelayLabelDraft;
      }
      notify('已切换为官方中继', 'info');
      renderSetRelayBox();
    });

    $('btn-set-relay-save')?.addEventListener('click', async () => {
      const uri = $('set-relay-uri')?.value.trim() || '';
      const lbl = ($('set-relay-label')?.value || '').trim().slice(0, 64) || defaultDeviceLabel;
      if (!uri) {
        return notify('请粘贴中继链接', 'warn');
      }
      if (!/synctool:\/\/relay/i.test(uri)) {
        return notify('中继链接无效', 'warn');
      }
      const res = await api.sync_configure_relay(uri, lbl);
      if (!res.ok) return notify(res.error || '保存失败', 'error');
      setRelayPingText = '';
      setRelayPingOk = null;
      setRelayUriDraft = '';
      const st = await api.sync_get_status();
      if (st.ok) {
        setRelayStatus = st;
        setRelayLabelDraft = st.deviceLabel || lbl;
        setRelayChoice = st.relayMode === 'custom' ? 'custom' : 'builtin';
      }
      notify('已切换自定义中继', 'info');
      renderSetRelayBox();
    });
  };

  renderSetRelayBox();
  api.sync_get_status().then((st) => {
    if (!st?.ok || !setRelayBox.isConnected) return;
    setRelayStatus = st;
    setRelayChoice = st.relayMode === 'custom' ? 'custom' : 'builtin';
    setRelayLabelDraft = st.deviceLabel || defaultDeviceLabel;
    renderSetRelayBox();
  });
}
