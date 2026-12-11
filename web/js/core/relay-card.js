/**
 * 润记 (RunNote) — 统一中继状态卡片、7 连击计时器与口令验证弹窗
 */

import icons from '../icons.js';

let lastImeEndTs = 0;
if (typeof window !== 'undefined') {
  window.addEventListener(
    'compositionend',
    () => {
      lastImeEndTs = Date.now();
    },
    true
  );
}

const isImeEnter = (e) => e.isComposing || e.keyCode === 229 || Date.now() - lastImeEndTs < 35;

export function createSevenTapTracker(onThreshold = null, windowMs = 2500, requiredTaps = 7) {
  let tapCount = 0;
  let lastTapAt = 0;
  const maxGap = Math.max(200, Number(windowMs) || 2500);
  const target = Math.max(2, Number(requiredTaps) || 7);

  return {
    tap(now = Date.now()) {
      tapCount = now - lastTapAt <= maxGap ? tapCount + 1 : 1;
      lastTapAt = now;
      if (tapCount >= target) {
        tapCount = 0;
        onThreshold?.();
        return true;
      }
      return false;
    },
    reset() {
      tapCount = 0;
      lastTapAt = 0;
    },
    count() {
      return tapCount;
    },
  };
}

export function resolveRelayStatusLabel(mode = 'builtin', { customConfigured = false, customTarget = '' } = {}) {
  const norm = String(mode || 'builtin').trim().toLowerCase();
  if (norm === 'offline') return '本地离线';
  if (norm === 'builtin_cn') return '官方默认中继';
  if (norm === 'custom') {
    const cleanTarget = String(customTarget || '').trim();
    if (cleanTarget) return `自定义中继: ${cleanTarget}`;
    return customConfigured ? '自定义中继' : '未配置中继';
  }
  return '未配置中继';
}

export function renderRelayConfigCardHtml({
  prefix,
  status,
  pingText = '',
  pingOk = null,
  deviceLabel = '',
  editingLabel = false,
  configOpen = false,
  customUriDraft = '',
  guideOpen = false,
  deployGuideHtml = '',
  escapeHtml,
}) {
  const available = Boolean(status?.available);
  const isCustomSaved = status?.relayMode === 'custom';
  const isCnSaved = status?.relayMode === 'builtin_cn';
  const badgeLabel = !available
    ? '未检测到同步组件'
    : isCustomSaved
    ? '自定义中继'
    : isCnSaved
    ? '官方默认中继'
    : '未配置中继';
  const badgeCls = isCnSaved ? ' is-official' : isCustomSaved ? ' is-custom' : '';
  const dotCls = !available ? ' err' : pingOk === true ? ' ok' : pingOk === false ? ' err' : '';
  const disAttr = available ? '' : ' disabled';

  return `
    <div class="relay-bar-head">
      <div class="relay-status-group">
        ${icons.ui('server', 15)}
        <span id="${prefix}-status-badge" class="relay-status-badge${badgeCls}">${escapeHtml(badgeLabel)}</span>
        ${
          pingText
            ? `<span class="relay-ping-status"><span class="relay-dot${dotCls}"></span><span>${escapeHtml(pingText)}</span></span>`
            : ''
        }
      </div>
    </div>
    <div class="relay-bar-controls">
      <button id="${prefix}-ping" class="btn btn-soft btn-sm" type="button"${disAttr}>${icons.ui('radar', 13)}<span>连接测试</span></button>
      <button id="${prefix}-config" class="btn btn-soft btn-sm${configOpen ? ' active' : ''}" type="button"${disAttr}><span>配置中继</span></button>
    </div>
    ${
      configOpen
        ? `
      <div class="relay-custom-panel">
        <input id="${prefix}-uri" class="run-input" type="text" placeholder="${isCustomSaved ? '已保存自定义中继，粘贴新链接可替换' : '粘贴中继链接'}" value="${escapeHtml(customUriDraft)}" autocomplete="off" />
        <div style="display:flex;gap:8px;justify-content:flex-end;">
          <button id="${prefix}-config-cancel" class="btn btn-soft btn-sm" type="button">取消</button>
          ${isCustomSaved ? `<button id="${prefix}-clear" class="btn btn-soft btn-sm" type="button">清除配置</button>` : ''}
          <button id="${prefix}-save-uri" class="btn btn-primary btn-sm" type="button">保存</button>
        </div>
      </div>
    `
        : ''
    }
    <div class="relay-divider"></div>
    <div class="relay-device-row">
      ${
        editingLabel
          ? `
        <input id="${prefix}-label" class="run-input" type="text" maxlength="64" placeholder="本机名称" value="${escapeHtml(deviceLabel)}" autocomplete="off" />
        <button id="${prefix}-save-label" class="btn btn-primary btn-sm" type="button"${disAttr}>保存</button>
        <button id="${prefix}-cancel-label" class="btn btn-soft btn-sm" type="button">取消</button>
      `
          : `
        <span class="relay-device-label">本机名称：<strong>${escapeHtml(deviceLabel)}</strong></span>
        <button id="${prefix}-edit-label" class="relay-link-btn" type="button"${disAttr}>${icons.ui('pen', 13)}<span>修改名称</span></button>
      `
      }
    </div>
    <details id="${prefix}-guide-fold" class="relay-guide-fold"${guideOpen ? ' open' : ''}>
      <summary class="relay-guide-summary"><span>自建中继</span></summary>
      ${deployGuideHtml}
    </details>
  `;
}

export function wireRelayConfigCard({
  $,
  prefix,
  copyBtnId,
  deployCmd,
  api,
  notify,
  copyToClipboard,
  defaultDeviceLabel,
  tapTracker,
  state,
  onStatusUpdated,
  render,
}) {
  const getLabel = () => (state.deviceLabelDraft || state.status.deviceLabel || defaultDeviceLabel).trim().slice(0, 64) || defaultDeviceLabel;

  $(`${prefix}-uri`)?.addEventListener('input', (e) => {
    state.customUriDraft = e.target.value;
  });
  $(`${prefix}-label`)?.addEventListener('input', (e) => {
    state.deviceLabelDraft = e.target.value;
  });
  $(`${prefix}-guide-fold`)?.addEventListener('toggle', (e) => {
    state.guideOpen = Boolean(e.currentTarget.open);
  });
  $(copyBtnId)?.addEventListener('click', () => {
    copyToClipboard(deployCmd, '已复制命令');
  });

  // 静默 7 连击状态徽章：前 6 次点击没有任何视觉/提示反馈，第 7 次触发口令验证切换官方默认中继
  $(`${prefix}-status-badge`)?.addEventListener('click', async () => {
    if (!state.status?.available || !tapTracker.tap()) return;
    const lbl = getLabel();
    if (state.status.relayMode === 'builtin_cn') {
      const res = await api.sync_use_default_relay(lbl);
      if (!res?.ok) return notify(res?.error || '切换失败', 'error');
      state.pingText = '';
      state.pingOk = null;
      await onStatusUpdated(res);
      notify('已取消官方默认中继', 'info');
      render();
      return;
    }
    const code = await promptRelayPasscodeModal();
    if (code === null) return;
    const res = await api.sync_use_cn_relay(code, lbl);
    if (!res?.ok) return notify(res?.error || '口令错误', 'error');
    state.pingText = '';
    state.pingOk = null;
    state.configOpen = false;
    await onStatusUpdated(res);
    notify('已切换为官方默认中继', 'info');
    render();
  });

  $(`${prefix}-ping`)?.addEventListener('click', async () => {
    tapTracker.reset();
    state.pingText = '测试中…';
    state.pingOk = null;
    render();
    const res = await api.sync_ping();
    if (!state.isMounted()) return;
    if (res?.ok) {
      state.pingOk = true;
      state.pingText = res.statusText || `已连通 ${res.latencyMs ?? 0}ms`;
    } else {
      state.pingOk = false;
      state.pingText = res?.error || '连接失败';
    }
    render();
  });

  $(`${prefix}-config`)?.addEventListener('click', () => {
    tapTracker.reset();
    state.configOpen = !state.configOpen;
    render();
    if (state.configOpen) {
      setTimeout(() => $(`${prefix}-uri`)?.focus(), 20);
    }
  });

  $(`${prefix}-config-cancel`)?.addEventListener('click', () => {
    state.configOpen = false;
    render();
  });

  $(`${prefix}-save-uri`)?.addEventListener('click', async () => {
    const uri = ($(`${prefix}-uri`)?.value || '').trim();
    if (!uri) return notify('请粘贴中继链接', 'warn');
    if (!/synctool:\/\/relay/i.test(uri)) return notify('中继链接无效', 'warn');
    const res = await api.sync_configure_relay(uri, getLabel());
    if (!res?.ok) return notify(res?.error || '配置失败', 'error');
    state.pingText = '';
    state.pingOk = null;
    state.customUriDraft = '';
    state.configOpen = false;
    await onStatusUpdated(res);
    notify('已切换自定义中继', 'info');
    render();
  });

  $(`${prefix}-clear`)?.addEventListener('click', async () => {
    const res = await api.sync_use_default_relay(getLabel());
    if (!res?.ok) return notify(res?.error || '操作失败', 'error');
    state.pingText = '';
    state.pingOk = null;
    state.customUriDraft = '';
    state.configOpen = false;
    await onStatusUpdated(res);
    notify('已清除中继配置', 'info');
    render();
  });

  $(`${prefix}-edit-label`)?.addEventListener('click', () => {
    state.editingLabel = true;
    render();
    setTimeout(() => $(`${prefix}-label`)?.focus(), 20);
  });

  $(`${prefix}-cancel-label`)?.addEventListener('click', () => {
    state.deviceLabelDraft = state.status.deviceLabel || defaultDeviceLabel;
    state.editingLabel = false;
    render();
  });

  const saveLabel = async () => {
    const lbl = ($(`${prefix}-label`)?.value || '').trim().slice(0, 64) || defaultDeviceLabel;
    state.deviceLabelDraft = lbl;
    const res = await api.sync_set_device_label(lbl);
    if (!res?.ok) return notify(res?.error || '保存失败', 'error');
    state.editingLabel = false;
    await onStatusUpdated(res);
    notify('已保存', 'info');
    render();
  };

  $(`${prefix}-save-label`)?.addEventListener('click', saveLabel);
  $(`${prefix}-label`)?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      if (isImeEnter(e)) return;
      e.preventDefault();
      saveLabel();
    } else if (e.key === 'Escape') {
      state.deviceLabelDraft = state.status.deviceLabel || defaultDeviceLabel;
      state.editingLabel = false;
      render();
    }
  });
}

export function promptRelayPasscodeModal() {
  return new Promise((resolve) => {
    const overlay = document.createElement('div');
    overlay.className = 'modal-backdrop';
    overlay.style.zIndex = '2200';
    overlay.innerHTML = `
      <div class="modal-card" style="width:min(340px,92vw);" role="dialog" aria-modal="true" aria-label="口令验证">
        <div class="modal-header">
          <span class="modal-title">口令验证</span>
          <button class="icon-btn" type="button" data-cn-close="1">${icons.ui('close', 16)}</button>
        </div>
        <div class="modal-body" style="gap:12px;">
          <input id="cn-relay-pass-input" class="run-input" type="password" placeholder="输入验证口令" autocomplete="off" />
          <div style="display:flex;justify-content:flex-end;gap:8px;">
            <button class="btn btn-ghost btn-sm" type="button" data-cn-close="1">取消</button>
            <button id="btn-cn-relay-confirm" class="btn btn-primary btn-sm" type="button">确认</button>
          </div>
        </div>
      </div>
    `;
    let done = false;
    const onForceClose = () => finish(null);
    const onKey = (e) => {
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopImmediatePropagation();
        finish(null);
      }
    };
    const finish = (val) => {
      if (done) return;
      done = true;
      window.removeEventListener('runnote:close-modals', onForceClose);
      window.removeEventListener('keydown', onKey, true);
      overlay.remove();
      resolve(val);
    };
    window.addEventListener('runnote:close-modals', onForceClose);
    window.addEventListener('keydown', onKey, true);
    overlay.addEventListener('click', (e) => {
      if (e.target === overlay || e.target.closest('[data-cn-close]')) finish(null);
    });
    const inp = overlay.querySelector('#cn-relay-pass-input');
    overlay.querySelector('#btn-cn-relay-confirm')?.addEventListener('click', () => {
      finish((inp?.value || '').trim());
    });
    inp?.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        if (isImeEnter(e)) return;
        e.preventDefault();
        finish((inp.value || '').trim());
      }
    });
    document.body.appendChild(overlay);
    setTimeout(() => inp?.focus(), 20);
  });
}

export const openCnRelayPasscodePrompt = promptRelayPasscodeModal;
