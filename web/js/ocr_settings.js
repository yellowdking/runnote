/**
 * 润记 (RunNote) — 设置弹窗「图片识别」与「多端同步」控制模块
 */

import api from './bridge.js';
import {
  createSevenTapTracker,
  openCnRelayPasscodePrompt,
  renderRelayConfigCardHtml,
  wireRelayConfigCard,
} from './core/relay-card.js';
import icons from './icons.js';
import { copyToClipboard } from './sync_modal.js';

export { openCnRelayPasscodePrompt };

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

  const relayState = {
    status: {
      available: true,
      configured: true,
      relayMode: 'builtin',
      hasBuiltinRelay: true,
      deviceLabel: defaultDeviceLabel,
      statusText: '未配置中继',
    },
    pingText: '',
    pingOk: null,
    customUriDraft: '',
    deviceLabelDraft: defaultDeviceLabel,
    editingLabel: false,
    configOpen: false,
    guideOpen: false,
    isMounted: () => setRelayBox.isConnected,
  };
  const syncTapTracker = createSevenTapTracker(null, 2500);

  const renderSetRelayBox = () => {
    if (!setRelayBox.isConnected) return;
    const curLabel = relayState.deviceLabelDraft || relayState.status.deviceLabel || defaultDeviceLabel;
    setRelayBox.innerHTML = renderRelayConfigCardHtml({
      prefix: 'set-relay',
      status: relayState.status,
      pingText: relayState.pingText,
      pingOk: relayState.pingOk,
      deviceLabel: curLabel,
      editingLabel: relayState.editingLabel,
      configOpen: relayState.configOpen,
      customUriDraft: relayState.customUriDraft,
      guideOpen: relayState.guideOpen,
      deployGuideHtml: renderRelayDeployGuideHtml('btn-set-copy-cmd'),
      escapeHtml,
    });

    wireRelayConfigCard({
      $,
      prefix: 'set-relay',
      copyBtnId: 'btn-set-copy-cmd',
      deployCmd: relayDeployCmd,
      api,
      notify,
      copyToClipboard,
      defaultDeviceLabel,
      tapTracker: syncTapTracker,
      state: relayState,
      onStatusUpdated: async (res) => {
        const st = res?.status || (await api.sync_get_status());
        if (st?.ok) {
          relayState.status = st;
          relayState.deviceLabelDraft = st.deviceLabel || relayState.deviceLabelDraft || defaultDeviceLabel;
        }
      },
      render: renderSetRelayBox,
    });
  };

  renderSetRelayBox();
  api.sync_get_status().then((st) => {
    if (!st?.ok || !setRelayBox.isConnected) return;
    relayState.status = st;
    relayState.deviceLabelDraft = st.deviceLabel || defaultDeviceLabel;
    renderSetRelayBox();
  });
}
