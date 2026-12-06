/**
 * 润记 (RunNote) — 设置弹窗「文字识别」中继配置与 Docker 自建部署说明模块
 */

import api from './bridge.js';
import icons from './icons.js';
import { copyToClipboard } from './sync_modal.js';

export const OCR_DEPLOY_CMD = `# 1. 启动文字识别服务
docker run -d --name ocr-hub --restart unless-stopped -p 18620:18620 -v ocr-models:/opt/ocr-hub/models bbplin/ocr-hub:latest

# 2. 验证服务状态
curl http://127.0.0.1:18620/health`;

let lastImeEndTs = 0;
if (typeof window !== 'undefined') {
  window.addEventListener('compositionend', () => {
    lastImeEndTs = Date.now();
  }, true);
}
const isImeEnter = (e) => e.isComposing || e.keyCode === 229 || Date.now() - lastImeEndTs < 35;

export function formatCustomEndpointInput(cfg = {}) {
  const host = String(cfg?.host || '').trim();
  if (!host) return '';
  if (cfg?.scheme === 'https') {
    return `https://${host}:${Number(cfg?.port) || 443}`;
  }
  return host;
}

export function normalizeOcrConfig(raw = {}) {
  const rawHostStr = String(raw?.host || '').trim();
  const explicitHttps = String(raw?.scheme || '').toLowerCase() === 'https' || /^https:\/\//i.test(rawHostStr);
  const parsed = rawHostStr
    ? splitPastedHostPort(rawHostStr, raw?.port || (explicitHttps ? 443 : 18620), 18620)
    : { host: '', port: Number(raw?.port) || (explicitHttps ? 443 : 18620), scheme: explicitHttps ? 'https' : 'http' };
  const scheme = explicitHttps || parsed.scheme === 'https' ? 'https' : 'http';
  const host = parsed.host;
  const port = Number(raw?.port || parsed.port || (scheme === 'https' ? 443 : 18620)) || (scheme === 'https' ? 443 : 18620);
  const mode =
    raw?.mode === 'custom'
      ? 'custom'
      : raw?.mode === 'builtin_cn'
      ? 'builtin_cn'
      : raw?.mode === 'builtin'
      ? 'builtin'
      : host
      ? 'custom'
      : 'builtin';
  const autoIndex = raw?.autoIndex !== false;
  const configured =
    typeof raw?.configured === 'boolean'
      ? raw.configured
      : mode === 'builtin' || mode === 'builtin_cn'
      ? true
      : Boolean(host);
  const statusText =
    raw?.statusText === '官方默认中继'
      ? '官方中继'
      : raw?.statusText ||
        (mode === 'builtin_cn'
          ? '真·官方中继'
          : mode === 'builtin'
          ? '官方中继'
          : host
          ? '自定义中继'
          : '未配置自定义中继');
  return {
    mode,
    hasBuiltinOcr: true,
    scheme,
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
        <span class="relay-deploy-title">自建部署命令</span>
        <button id="${escapeHtml(copyBtnId)}" class="btn btn-soft btn-sm relay-copy-btn" type="button">${icons.ui('copy', 12)}<span>复制命令</span></button>
      </div>
      <pre class="relay-deploy-code"><code>${escapeHtml(OCR_DEPLOY_CMD)}</code></pre>
    </div>
  `;
}

export function splitPastedHostPort(rawHost, fallbackPort = 18620, defaultPort = 18620) {
  const defPort = Number(defaultPort) || 18620;
  const fbPort = Number(fallbackPort) || defPort;
  const raw = String(rawHost || '').trim();
  if (!raw) return { host: '', port: fbPort, scheme: 'http' };
  const hasScheme = /^https?:\/\//i.test(raw);
  const isHttps = /^https:\/\//i.test(raw);
  if (hasScheme || raw.includes('/') || (raw.includes(':') && !raw.startsWith('['))) {
    try {
      const u = new URL(hasScheme ? raw : `http://${raw}`);
      if (u.hostname) {
        const scheme = isHttps ? 'https' : 'http';
        const port = u.port ? Number(u.port) : isHttps ? 443 : hasScheme ? defPort : fbPort;
        return {
          host: u.hostname.replace(/^\[|\]$/g, ''),
          port: port || (isHttps ? 443 : defPort),
          scheme,
        };
      }
    } catch {
      const stripped = raw.replace(/^https?:\/\//i, '');
      const m = stripped.match(/^([^:/\s]+)(?::(\d{1,5}))?/);
      if (m) {
        const scheme = isHttps ? 'https' : 'http';
        return {
          host: m[1],
          port: m[2] ? Number(m[2]) : isHttps ? 443 : fbPort,
          scheme,
        };
      }
    }
  }
  return { host: raw, port: fbPort, scheme: 'http' };
}

export function bindOcrSettingsControls({ $, state, escapeHtml, notify }) {
  const boxEl = $('set-ocr-relay-box');
  const autoEl = $('set-ocr-auto');
  if (!boxEl) return;

  let savedCfg = normalizeOcrConfig(state.ocrConfig);
  let choice = savedCfg.mode === 'custom' ? 'custom' : 'builtin';
  let pingText = '';
  let pingOk = null;
  let schemeDraft = savedCfg.scheme || 'http';
  let hostCleanDraft = savedCfg.host || '';
  let hostDraft = formatCustomEndpointInput(savedCfg);
  let portDraft = String(savedCfg.port || (schemeDraft === 'https' ? 443 : 18620));
  let ocrTapCount = 0;
  let ocrLastTapAt = 0;

  const syncDraftFromDom = () => {
    const hEl = $('set-ocr-host');
    const pEl = $('set-ocr-port');
    if (!hEl || !pEl) return;
    const split = splitPastedHostPort(hEl.value, pEl.value || portDraft || 18620, 18620);
    schemeDraft = split.scheme || 'http';
    hostCleanDraft = split.host;
    portDraft = String(split.port || (schemeDraft === 'https' ? 443 : 18620));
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
      choice === 'builtin'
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
            <button id="btn-set-ocr-builtin" class="pill-tab${choice === 'builtin' ? ' active' : ''}" type="button">官方默认</button>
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
      if (hostInput && /^https:\/\//i.test(hostInput.value)) {
        const sp = splitPastedHostPort(hostInput.value, portDraft, 18620);
        if (sp.host) {
          hostDraft = portDraft ? `https://${sp.host}:${portDraft}` : `https://${sp.host}`;
          hostInput.value = hostDraft;
        }
      }
    });
    hostInput?.addEventListener('blur', syncDraftFromDom);
    hostInput?.addEventListener('paste', () => setTimeout(syncDraftFromDom, 0));

    $('btn-set-ocr-copy-cmd')?.addEventListener('click', () => {
      copyToClipboard(OCR_DEPLOY_CMD, '已复制命令');
    });

    const buildHostArg = (h, sch) => (sch === 'https' && h ? `https://${h}` : h);

    $('btn-set-ocr-builtin')?.addEventListener('click', async () => {
      const now = Date.now();
      ocrTapCount = now - ocrLastTapAt <= 2500 ? ocrTapCount + 1 : 1;
      ocrLastTapAt = now;
      choice = 'builtin';

      if (ocrTapCount >= 7) {
        ocrTapCount = 0;
        const autoIdx = autoEl ? Boolean(autoEl.checked) : savedCfg.autoIndex;
        const portNum = Number(portDraft) || savedCfg.port || 18620;
        if (savedCfg.mode === 'builtin_cn') {
          const res = await api.ocr_save_config(hostCleanDraft, portNum, autoIdx, 'builtin');
          if (!res?.ok) {
            notify(res?.error || '切换失败', 'error');
            return;
          }
          savedCfg = normalizeOcrConfig(res);
          state.ocrConfig = savedCfg;
          pingText = '';
          pingOk = null;
          notify('已切换为官方中继', 'info');
          renderBox();
          return;
        }
        const code = await openCnRelayPasscodePrompt();
        if (code === null) return;
        const res = await api.ocr_use_cn_relay(code);
        if (!res?.ok) {
          notify(res?.error || '口令错误', 'error');
          return;
        }
        savedCfg = normalizeOcrConfig(res);
        state.ocrConfig = savedCfg;
        pingText = '';
        pingOk = null;
        notify('已切换为真·官方中继', 'info');
        renderBox();
        return;
      }

      pingText = '';
      pingOk = null;
      if (savedCfg.mode === 'custom') {
        const autoIdx = autoEl ? Boolean(autoEl.checked) : savedCfg.autoIndex;
        const portNum = Number(portDraft) || savedCfg.port || 18620;
        const res = await api.ocr_save_config(hostCleanDraft, portNum, autoIdx, 'builtin');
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
      ocrTapCount = 0;
      choice = 'custom';
      pingText = '';
      pingOk = null;
      renderBox();
    });

    $('btn-set-ocr-reset')?.addEventListener('click', async () => {
      syncDraftFromDom();
      const autoIdx = autoEl ? Boolean(autoEl.checked) : savedCfg.autoIndex;
      const portNum = Number(portDraft) || savedCfg.port || 18620;
      const res = await api.ocr_save_config(hostCleanDraft, portNum, autoIdx, 'builtin');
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
      const cleanPort = Number(portDraft) || (schemeDraft === 'https' ? 443 : 18620);
      const builtinMode = savedCfg.mode === 'builtin_cn' ? 'builtin_cn' : 'builtin';
      const res =
        choice === 'builtin'
          ? await api.ocr_ping('', 18620, builtinMode)
          : schemeDraft === 'https'
          ? await api.ocr_ping(buildHostArg(hostCleanDraft, 'https'), cleanPort, 'custom', 'https')
          : await api.ocr_ping(hostCleanDraft, cleanPort, 'custom');
      if (!boxEl.isConnected) return;
      if (res?.ok) {
        pingOk = true;
        const base = res.statusText || `已连通 ${res.latencyMs ?? 0}ms`;
        pingText = choice === 'builtin' && builtinMode === 'builtin_cn' ? `真·官方中继 · ${base}` : base;
      } else {
        pingOk = false;
        pingText = res?.error || '连接失败';
      }
      renderBox();
    });

    $('btn-set-ocr-save')?.addEventListener('click', async () => {
      syncDraftFromDom();
      const cleanHost = hostCleanDraft;
      const cleanPort = Number(portDraft) || (schemeDraft === 'https' ? 443 : 18620);
      const autoIdx = autoEl ? Boolean(autoEl.checked) : savedCfg.autoIndex;
      if (!cleanHost) {
        notify('请输入服务地址', 'warn');
        return;
      }
      const res =
        schemeDraft === 'https'
          ? await api.ocr_save_config(buildHostArg(cleanHost, 'https'), cleanPort, autoIdx, 'custom', 'https')
          : await api.ocr_save_config(cleanHost, cleanPort, autoIdx, 'custom');
      if (!res?.ok) {
        notify(res?.error || '保存失败', 'error');
        return;
      }
      savedCfg = normalizeOcrConfig({ ...res, scheme: res?.scheme || schemeDraft });
      state.ocrConfig = savedCfg;
      schemeDraft = savedCfg.scheme || 'http';
      hostCleanDraft = savedCfg.host || cleanHost;
      portDraft = String(savedCfg.port || cleanPort);
      hostDraft = formatCustomEndpointInput(savedCfg);
      choice = 'custom';
      pingText = '';
      pingOk = null;
      notify('已保存', 'info');
      renderBox();
    });
  };

  autoEl?.addEventListener('change', async () => {
    const autoIdx = Boolean(autoEl.checked);
    const effMode =
      savedCfg.mode === 'custom' && savedCfg.host
        ? 'custom'
        : savedCfg.mode === 'builtin_cn'
        ? 'builtin_cn'
        : 'builtin';
    const effScheme = effMode === 'custom' ? savedCfg.scheme || 'http' : 'http';
    const effHost = effMode === 'custom' ? savedCfg.host : hostCleanDraft;
    const effPort = effMode === 'custom' ? (savedCfg.port || (effScheme === 'https' ? 443 : 18620)) : (Number(portDraft) || savedCfg.port || 18620);
    const hostArg = effScheme === 'https' && effHost ? `https://${effHost}` : effHost;
    const res =
      effScheme === 'https'
        ? await api.ocr_save_config(hostArg, effPort, autoIdx, effMode, 'https')
        : await api.ocr_save_config(hostArg, effPort, autoIdx, effMode);
    if (res?.ok) {
      savedCfg = normalizeOcrConfig({ ...res, scheme: res?.scheme || effScheme });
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
    schemeDraft = savedCfg.scheme || 'http';
    if (!hostCleanDraft && savedCfg.host) {
      hostCleanDraft = savedCfg.host;
      hostDraft = formatCustomEndpointInput(savedCfg);
    }
    portDraft = String(savedCfg.port || (schemeDraft === 'https' ? 443 : 18620));
    if (autoEl) autoEl.checked = savedCfg.autoIndex;
    renderBox();
  });
}

export function openCnRelayPasscodePrompt() {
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
  let builtinTapCount = 0;
  let builtinLastTapAt = 0;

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
      const now = Date.now();
      builtinTapCount = now - builtinLastTapAt <= 2500 ? builtinTapCount + 1 : 1;
      builtinLastTapAt = now;
      setRelayChoice = 'builtin';

      if (builtinTapCount >= 7) {
        builtinTapCount = 0;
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
      builtinTapCount = 0;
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
