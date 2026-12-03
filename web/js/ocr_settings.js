/**
 * 润记 (RunNote) — 设置弹窗「文字识别」中继配置与 Docker 自建部署说明模块
 */

import api from './bridge.js';
import icons from './icons.js';
import { copyToClipboard } from './sync_modal.js';

export const OCR_DEPLOY_CMD = `# 1. 启动文字识别服务（放行 TCP 18620）
docker run -d --name ocr-hub --restart unless-stopped -p 18620:18620 -v ocr-models:/opt/ocr-hub/models bbplin/ocr-hub:latest

# 2. 验证服务状态
curl http://127.0.0.1:18620/health`;

export function normalizeOcrConfig(raw = {}) {
  const host = String(raw?.host || '').trim();
  const port = Number(raw?.port || 18620) || 18620;
  const mode = raw?.mode === 'custom' ? 'custom' : raw?.mode === 'builtin' ? 'builtin' : (host ? 'custom' : 'builtin');
  const autoIndex = raw?.autoIndex !== false;
  const configured =
    typeof raw?.configured === 'boolean'
      ? raw.configured
      : mode === 'builtin'
      ? true
      : Boolean(host);
  const statusText =
    raw?.statusText === '官方默认中继'
      ? '官方中继'
      : raw?.statusText ||
        (mode === 'builtin' ? '官方中继' : host ? '自定义中继' : '未配置自定义中继');
  return {
    mode,
    hasBuiltinOcr: true,
    host,
    port,
    autoIndex,
    configured,
    statusText,
  };
}

export function renderOcrSettingGroupHtml(ocrConfig, escapeHtml) {
  const autoChecked = ocrConfig?.autoIndex !== false ? 'checked' : '';
  return `
    <div class="setting-group">
      <div class="setting-group-title">${icons.ui('scan', 15)}<span>文字识别</span></div>
      <div id="set-ocr-relay-box" class="set-relay-box"></div>
      <div class="setting-row">
        <span>自动索引图片</span>
        <label class="run-switch">
          <input id="set-ocr-auto" type="checkbox" ${autoChecked} />
          <span class="run-switch-track"></span>
        </label>
      </div>
    </div>
  `;
}

function renderOcrDeployGuideHtml(escapeHtml, copyBtnId) {
  return `
    <div class="relay-deploy-guide">
      <div class="relay-deploy-head">
        <span class="relay-deploy-title">自建中继部署命令（Docker，放行 TCP 18620）</span>
        <button id="${escapeHtml(copyBtnId)}" class="btn btn-soft btn-sm relay-copy-btn" type="button">${icons.ui('copy', 12)}<span>复制命令</span></button>
      </div>
      <pre class="relay-deploy-code"><code>${escapeHtml(OCR_DEPLOY_CMD)}</code></pre>
      <div class="relay-deploy-hint">部署完成后在上方填入服务器 IP 与端口保存即可。</div>
    </div>
  `;
}

export function splitPastedHostPort(rawHost, fallbackPort = 18620) {
  const raw = String(rawHost || '').trim();
  if (!raw) return { host: '', port: Number(fallbackPort) || 18620 };
  if (/^https?:\/\//i.test(raw) || raw.includes('/') || (raw.includes(':') && !raw.startsWith('['))) {
    try {
      const u = new URL(/^https?:\/\//i.test(raw) ? raw : `http://${raw}`);
      if (u.hostname) {
        return {
          host: u.hostname.replace(/^\[|\]$/g, ''),
          port: Number(u.port || fallbackPort) || 18620,
        };
      }
    } catch {
      const m = raw.match(/^([^:/\s]+):(\d{1,5})/);
      if (m) {
        return {
          host: m[1],
          port: Number(m[2]) || 18620,
        };
      }
    }
  }
  return { host: raw, port: Number(fallbackPort) || 18620 };
}

export function bindOcrSettingsControls({ $, state, escapeHtml, notify }) {
  const boxEl = $('set-ocr-relay-box');
  const autoEl = $('set-ocr-auto');
  if (!boxEl) return;

  let savedCfg = normalizeOcrConfig(state.ocrConfig);
  let choice = savedCfg.mode === 'custom' ? 'custom' : 'builtin';
  let pingText = '';
  let pingOk = null;
  let hostDraft = savedCfg.host || '';
  let portDraft = String(savedCfg.port || 18620);

  const syncDraftFromDom = () => {
    const hEl = $('set-ocr-host');
    const pEl = $('set-ocr-port');
    if (!hEl || !pEl) return;
    const split = splitPastedHostPort(hEl.value, pEl.value || portDraft || 18620);
    hostDraft = split.host;
    portDraft = String(split.port || 18620);
    hEl.value = hostDraft;
    pEl.value = portDraft;
  };

  const renderBox = () => {
    if (!boxEl.isConnected) return;
    const isCustomSaved = savedCfg.mode === 'custom';
    const dotCls =
      pingOk === true
        ? 'ok'
        : pingOk === false
        ? 'err'
        : choice === 'custom' && !isCustomSaved && !hostDraft
        ? 'warn'
        : 'ok';

    const defaultLabel =
      choice === 'builtin'
        ? '官方中继'
        : isCustomSaved && savedCfg.host
        ? '自定义中继'
        : '未配置自定义中继';
    const statusLabel = pingText || defaultLabel;

    boxEl.innerHTML = `
      <div class="relay-bar-head">
        <span class="relay-status-chip">
          <span class="relay-dot ${dotCls}"></span>
          <span>${escapeHtml(statusLabel)}</span>
        </span>
        <div class="relay-bar-controls">
          <div class="pill-tabs pill-tabs-sm">
            <button id="btn-set-ocr-builtin" class="pill-tab${choice === 'builtin' ? ' active' : ''}" type="button">官方中继</button>
            <button id="btn-set-ocr-custom" class="pill-tab${choice === 'custom' ? ' active' : ''}" type="button">自定义中继</button>
          </div>
          <button id="btn-set-ocr-ping" class="btn btn-soft btn-sm" type="button">测试</button>
        </div>
      </div>
      ${
        choice === 'custom'
          ? `
            <div class="relay-custom-panel">
              <div class="ocr-host-port-row">
                <input id="set-ocr-host" class="run-input" type="text" placeholder="IP 地址或域名" value="${escapeHtml(hostDraft)}" autocomplete="off" />
                <input id="set-ocr-port" class="run-input" style="font-family:var(--font-mono);" type="text" inputmode="numeric" placeholder="18620" value="${escapeHtml(portDraft || '18620')}" autocomplete="off" />
              </div>
              <div style="display:flex;gap:8px;justify-content:flex-end;">
                ${isCustomSaved ? `<button id="btn-set-ocr-reset" class="btn btn-soft btn-sm" type="button">恢复默认</button>` : ''}
                <button id="btn-set-ocr-save" class="btn btn-primary btn-sm" type="button">保存</button>
              </div>
              ${renderOcrDeployGuideHtml(escapeHtml, 'btn-set-ocr-copy-cmd')}
            </div>
          `
          : ''
      }
    `;

    const hostInput = $('set-ocr-host');
    const portInput = $('set-ocr-port');
    hostInput?.addEventListener('input', (e) => {
      hostDraft = e.target.value;
    });
    portInput?.addEventListener('input', (e) => {
      portDraft = e.target.value;
    });
    hostInput?.addEventListener('blur', syncDraftFromDom);
    hostInput?.addEventListener('paste', () => setTimeout(syncDraftFromDom, 0));

    $('btn-set-ocr-copy-cmd')?.addEventListener('click', () => {
      copyToClipboard(OCR_DEPLOY_CMD, '已复制命令');
    });

    $('btn-set-ocr-builtin')?.addEventListener('click', async () => {
      choice = 'builtin';
      pingText = '';
      pingOk = null;
      if (savedCfg.mode === 'custom') {
        const autoIdx = autoEl ? Boolean(autoEl.checked) : savedCfg.autoIndex;
        const portNum = Number(portDraft) || savedCfg.port || 18620;
        const res = await api.ocr_save_config(hostDraft.trim(), portNum, autoIdx, 'builtin');
        if (!res?.ok) {
          notify(res?.error || '切换失败', 'error');
          return;
        }
        savedCfg = normalizeOcrConfig(res);
        state.ocrConfig = savedCfg;
        notify('已切换为官方中继', 'info');
      }
      renderBox();
    });

    $('btn-set-ocr-custom')?.addEventListener('click', () => {
      choice = 'custom';
      pingText = '';
      pingOk = null;
      renderBox();
    });

    $('btn-set-ocr-reset')?.addEventListener('click', async () => {
      syncDraftFromDom();
      const autoIdx = autoEl ? Boolean(autoEl.checked) : savedCfg.autoIndex;
      const portNum = Number(portDraft) || savedCfg.port || 18620;
      const res = await api.ocr_save_config(hostDraft.trim(), portNum, autoIdx, 'builtin');
      if (!res?.ok) {
        notify(res?.error || '恢复失败', 'error');
        return;
      }
      savedCfg = normalizeOcrConfig(res);
      state.ocrConfig = savedCfg;
      choice = 'builtin';
      pingText = '';
      pingOk = null;
      notify('已切换为官方中继', 'info');
      renderBox();
    });

    $('btn-set-ocr-ping')?.addEventListener('click', async () => {
      if (choice === 'custom') {
        syncDraftFromDom();
        if (!hostDraft.trim()) {
          pingOk = false;
          pingText = '请输入服务地址';
          renderBox();
          return;
        }
      }
      pingText = '测试中…';
      pingOk = null;
      renderBox();
      const res =
        choice === 'builtin'
          ? await api.ocr_ping('', 18620, 'builtin')
          : await api.ocr_ping(hostDraft.trim(), Number(portDraft) || 18620, 'custom');
      if (res?.ok) {
        pingOk = true;
        pingText = res.statusText || `已连通 ${res.latencyMs ?? 0}ms`;
      } else {
        pingOk = false;
        pingText = res?.error || '连接失败';
      }
      renderBox();
    });

    $('btn-set-ocr-save')?.addEventListener('click', async () => {
      syncDraftFromDom();
      const cleanHost = hostDraft.trim();
      const cleanPort = Number(portDraft) || 18620;
      const autoIdx = autoEl ? Boolean(autoEl.checked) : savedCfg.autoIndex;
      if (!cleanHost) {
        notify('请输入服务地址', 'warn');
        return;
      }
      const res = await api.ocr_save_config(cleanHost, cleanPort, autoIdx, 'custom');
      if (!res?.ok) {
        notify(res?.error || '保存失败', 'error');
        return;
      }
      savedCfg = normalizeOcrConfig(res);
      state.ocrConfig = savedCfg;
      hostDraft = savedCfg.host || cleanHost;
      portDraft = String(savedCfg.port || cleanPort);
      choice = 'custom';
      pingText = '';
      pingOk = null;
      notify('已保存', 'info');
      renderBox();
    });
  };

  autoEl?.addEventListener('change', async () => {
    const autoIdx = Boolean(autoEl.checked);
    const effMode = savedCfg.mode === 'custom' && savedCfg.host ? 'custom' : 'builtin';
    const effHost = effMode === 'custom' ? savedCfg.host : hostDraft.trim();
    const effPort = effMode === 'custom' ? (savedCfg.port || 18620) : (Number(portDraft) || savedCfg.port || 18620);
    const res = await api.ocr_save_config(effHost, effPort, autoIdx, effMode);
    if (res?.ok) {
      savedCfg = normalizeOcrConfig(res);
      state.ocrConfig = savedCfg;
      notify('已保存', 'info');
    } else {
      autoEl.checked = !autoIdx;
      notify(res?.error || '保存失败', 'error');
    }
  });

  renderBox();

  api.ocr_get_config().then((res) => {
    if (!res?.ok || !boxEl.isConnected) return;
    savedCfg = normalizeOcrConfig(res);
    state.ocrConfig = savedCfg;
    choice = savedCfg.mode === 'custom' ? 'custom' : 'builtin';
    if (!hostDraft && savedCfg.host) hostDraft = savedCfg.host;
    portDraft = String(savedCfg.port || 18620);
    if (autoEl) autoEl.checked = savedCfg.autoIndex;
    renderBox();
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
    statusText: '官方默认中继',
  };
  let setRelayChoice = 'builtin';
  let setRelayPingText = '';
  let setRelayPingOk = null;
  let setRelayUriDraft = '';
  let setRelayLabelDraft = defaultDeviceLabel;

  const renderSetRelayBox = () => {
    if (!setRelayBox.isConnected) return;
    const isCustomSaved = setRelayStatus.relayMode === 'custom';
    const dotCls = !setRelayStatus.available
      ? 'err'
      : setRelayPingOk === true
      ? 'ok'
      : setRelayPingOk === false
      ? 'err'
      : 'ok';
    const statusLabel = !setRelayStatus.available
      ? '未检测到同步组件'
      : setRelayPingText
      ? setRelayPingText
      : setRelayStatus.statusText || (isCustomSaved ? '自定义中继' : '官方默认中继');
    const curLabel = setRelayLabelDraft || setRelayStatus.deviceLabel || defaultDeviceLabel;

    setRelayBox.innerHTML = `
      <div class="relay-bar-head">
        <span class="relay-status-chip">
          <span class="relay-dot ${dotCls}"></span>
          <span>同步中继：${escapeHtml(statusLabel)}</span>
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
              <input id="set-relay-uri" class="run-input" type="text" placeholder="粘贴 synctool://relay?... 中继链接" value="${escapeHtml(setRelayUriDraft)}" autocomplete="off" />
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
        e.preventDefault();
        saveLocalLabel();
      }
    });

    $('btn-set-relay-builtin')?.addEventListener('click', async () => {
      setRelayChoice = 'builtin';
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
        notify('已切换为官方默认中继', 'info');
      }
      renderSetRelayBox();
    });

    $('btn-set-relay-custom')?.addEventListener('click', () => {
      setRelayChoice = 'custom';
      renderSetRelayBox();
    });

    $('btn-set-relay-ping')?.addEventListener('click', async () => {
      setRelayPingText = '测试中…';
      setRelayPingOk = null;
      renderSetRelayBox();
      const res = await api.sync_ping();
      if (res.ok) {
        setRelayPingOk = true;
        setRelayPingText = res.statusText || `已连通 ${res.latencyMs ?? 0}ms`;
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
      notify('已切换为官方默认中继', 'info');
      renderSetRelayBox();
    });

    $('btn-set-relay-save')?.addEventListener('click', async () => {
      const uri = $('set-relay-uri')?.value.trim() || '';
      const lbl = ($('set-relay-label')?.value || '').trim().slice(0, 64) || defaultDeviceLabel;
      if (!uri) {
        return notify('请粘贴 synctool://relay 中继链接', 'warn');
      }
      if (!/synctool:\/\/relay/i.test(uri)) {
        return notify('中继链接需包含 synctool://relay', 'warn');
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
