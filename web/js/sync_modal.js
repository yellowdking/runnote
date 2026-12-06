import api from './bridge.js';
import icons, { MODE_META } from './icons.js';
import { openQuickCaptureModal, openRelayInlineModal } from './modals.js';
import { openCnRelayPasscodePrompt } from './ocr_settings.js';
import {
  bindHistoryContext,
  openNewNotebookModal,
  renderHistoryDrawer,
  toggleHistoryDrawer,
} from './history_preview.js';

const IS_MAC = /Mac|iPhone|iPad|iPod/i.test(navigator.platform || navigator.userAgent || '');
const DEFAULT_DEVICE_LABEL = IS_MAC ? '润记 macOS' : '润记 Windows';
const SHORT_TYPE_LABELS = {
  text: '图文',
  sketch: '涂鸦',
  mindmap: '导图',
  topology: '拓扑',
  voice: '语音',
};

function formatSasDisplay(raw = '') {
  const digits = String(raw || '').replace(/\s+/g, '');
  if (digits.length === 6) return `${digits.slice(0, 3)} ${digits.slice(3)}`;
  return digits;
}

function isMobilePeer(d) {
  const plat = String(d?.platform || '').toLowerCase();
  if (plat === 'android' || plat === 'ios') return true;
  return /android|ios|iphone|ipad|phone|pixel|xiaomi|huawei|oppo|vivo|samsung/i.test(d?.label || '');
}

let $ = (id) => document.getElementById(id);
let state = null;
let els = null;
let escapeHtml = (s = '') => String(s);
let formatTime = (iso) => String(iso || '');
let notify = () => {};
let closePopovers = () => {};
let closeModals = () => {};
let flushPendingSave = async () => {};
let refreshNoteList = async () => {};
let renderNavSection = () => {};
let openNoteById = async () => {};
let renderNoteMetaBar = () => {};
let renderUnlockScreen = () => {};
let triggerLock = async () => {};

export function bindSyncAppContext(ctx) {
  if (ctx.$) $ = ctx.$;
  state = ctx.state;
  els = ctx.els;
  escapeHtml = ctx.escapeHtml;
  formatTime = ctx.formatTime;
  notify = ctx.notify;
  closePopovers = ctx.closePopovers;
  closeModals = ctx.closeModals;
  flushPendingSave = ctx.flushPendingSave;
  refreshNoteList = ctx.refreshNoteList;
  renderNavSection = ctx.renderNavSection;
  openNoteById = ctx.openNoteById;
  renderNoteMetaBar = ctx.renderNoteMetaBar;
  renderUnlockScreen = ctx.renderUnlockScreen;
  triggerLock = ctx.triggerLock;
  bindHistoryContext(ctx);
}

const RELAY_DEPLOY_CMD = `# 1. 初始化并输出中继链接（将 1.2.3.4 替换为服务器公网 IP）
docker run --rm -e SYNCTOOL_PUBLIC_HOST=1.2.3.4 -v synctool_data:/data bbplin/synctool:latest init

# 2. 后台常驻启动中继服务
docker run -d --name synctool-relay --restart unless-stopped -p 54843:54843 -e SYNCTOOL_PUBLIC_HOST=1.2.3.4 -e SYNCTOOL_SPOOL_EPHEMERAL_WRAP=true -v synctool_data:/data bbplin/synctool:latest`;

async function copyToClipboard(txt, okMsg = '已复制') {
  if (!txt) return false;
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(txt);
      notify(okMsg, 'info');
      return true;
    }
  } catch {}
  try {
    const ta = document.createElement('textarea');
    ta.value = txt;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    ta.style.pointerEvents = 'none';
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand('copy');
    ta.remove();
    if (ok) {
      notify(okMsg, 'info');
      return true;
    }
  } catch {}
  notify('复制失败', 'warn');
  return false;
}

function renderRelayDeployGuideHtml(copyBtnId) {
  return `
    <div class="relay-deploy-guide">
      <div class="relay-deploy-head">
        <span class="relay-deploy-title">自建部署命令</span>
        <button id="${escapeHtml(copyBtnId)}" class="btn btn-soft btn-sm relay-copy-btn" type="button">${icons.ui('copy', 12)}<span>复制命令</span></button>
      </div>
      <pre class="relay-deploy-code"><code>${escapeHtml(RELAY_DEPLOY_CMD)}</code></pre>
    </div>
  `;
}


function isQrSyncSession(sess) {
  if (!sess) return false;
  return sess.mode === 'qr' || Boolean(sess.uri && sess.uri.includes('#s='));
}

function getSyncCopyValue(sess) {
  if (!sess) return '';
  if (isQrSyncSession(sess)) return sess.uri || '';
  return sess.code || sess.uri || '';
}

function detectSyncUriPurpose(raw) {
  const text = (raw || '').trim();
  if (!text) return '';
  const m = text.match(/synctool:\/\/(?:pair|oneshot)[^\s"'`<>|;]+/i);
  if (!m) return '';
  const uri = m[0];
  if (/^synctool:\/\/oneshot/i.test(uri)) return 'oneshot';
  const pm = uri.match(/[?&]p=([^&#]+)/i);
  const p = pm ? decodeURIComponent(pm[1]).trim().toLowerCase() : '';
  if (p === 'oneshot' || p === 'direct') return 'oneshot';
  if (p === 'pair') return 'pair';
  return '';
}

async function openSyncModal(initialTab = '') {
  closePopovers();
  closeModals();

  let activeTab = initialTab || '';
  let relayChoice = 'builtin';
  let customUriDraft = '';
  let deviceLabelDraft = DEFAULT_DEVICE_LABEL;
  let syncStatus = {
    available: true,
    configured: true,
    relayMode: 'builtin',
    hasBuiltinRelay: true,
    deviceLabel: DEFAULT_DEVICE_LABEL,
    statusText: '官方中继',
  };
  let pingText = '';
  let pingOk = null;
  let builtinTapCount = 0;
  let builtinLastTapAt = 0;
  let devices = [];
  let inboxItems = [];
  let lastReceivedItems = [];
  let activeSession = null;
  let pollTimer = null;
  let pollSeq = 0;
  let pollBusy = false;
  let pairSubMode = null;

  const isDoneState = (st) => st === 'completed' || st === 'paired' || st === 'sent' || st === 'received';
  const isSasState = (st) => st === 'sas_required' || st === 'awaiting_sas';

  const stopPoll = (cancelRemote = false) => {
    pollSeq++;
    pollBusy = false;
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
    if (cancelRemote && activeSession?.sessionId && !isDoneState(activeSession.state)) {
      api.sync_pair_cancel(activeSession.sessionId).catch(() => {});
    }
  };

  state.activeModalCleanup = () => stopPoll(true);

  const backdrop = document.createElement('div');
  backdrop.className = 'modal-backdrop';
  backdrop.innerHTML = `
    <div class="modal-card sync-modal-card">
      <div class="modal-header">
        <div style="display:flex;align-items:center;gap:8px;">
          ${icons.ui('sync', 17)}
          <h2 class="modal-title">多端同步</h2>
        </div>
        <button class="icon-btn" id="sync-close">${icons.ui('close', 16)}</button>
      </div>
      <div class="modal-body" id="sync-modal-body"></div>
    </div>
  `;
  els.modalRoot.appendChild(backdrop);

  $('sync-close').addEventListener('click', closeModals);
  backdrop.addEventListener('click', (e) => {
    if (e.target === backdrop) closeModals();
  });

  const bodyEl = $('sync-modal-body');

  const copyText = (txt) => copyToClipboard(txt, '已复制');

  const loadSyncData = async (syncChoice = false) => {
    const st = await api.sync_get_status();
    if (st.ok) {
      syncStatus = st;
      deviceLabelDraft = st.deviceLabel || deviceLabelDraft || DEFAULT_DEVICE_LABEL;
      if (syncChoice) {
        relayChoice = st.relayMode === 'custom' ? 'custom' : 'builtin';
      }
    }
    if (syncStatus.available) {
      const [devRes, inbRes] = await Promise.all([api.sync_list_devices(), api.sync_list_inbox()]);
      if (devRes.ok && Array.isArray(devRes.devices)) {
        devices = devRes.devices;
        state.pairedDevices = devices;
      }
      if (inbRes.ok && Array.isArray(inbRes.items)) {
        inboxItems = inbRes.items;
        updateInboxBadge(inboxItems.length);
      }
    }
  };

  const startSessionPoll = (sessionId) => {
    stopPoll(false);
    const mySeq = ++pollSeq;
    pollTimer = setInterval(async () => {
      if (pollBusy) return;
      if (
        mySeq !== pollSeq ||
        !activeSession ||
        activeSession.sessionId !== sessionId ||
        !backdrop.isConnected ||
        !state?.status?.unlocked
      ) {
        stopPoll(false);
        return;
      }
      pollBusy = true;
      try {
        const res = await api.sync_pair_poll(sessionId);
        if (
          mySeq !== pollSeq ||
          !activeSession ||
          activeSession.sessionId !== sessionId ||
          !backdrop.isConnected ||
          !state?.status?.unlocked
        ) {
          return;
        }
        if (!res.ok) return;
        const prevState = activeSession.state;
        const prevQr = activeSession.qrSvg;
        const prevCode = activeSession.code;
        const prevUri = activeSession.uri;
        const prevSas = activeSession.sas;
        const prevAttempts = activeSession.sasAttempts || 0;
        activeSession.state = res.state || activeSession.state;
        if (res.mode) activeSession.mode = res.mode;
        if (res.uri) activeSession.uri = res.uri;
        if (res.code) activeSession.code = res.code;
        if (res.qrSvg) activeSession.qrSvg = res.qrSvg;
        if (res.sas) activeSession.sas = res.sas;
        if (res.role) activeSession.role = res.role;
        if (typeof res.sasAttempts === 'number') activeSession.sasAttempts = res.sasAttempts;
        if (res.peerLabel) activeSession.peerLabel = res.peerLabel;

        if (isDoneState(res.state)) {
          stopPoll(false);
          const doneKind = activeSession.kind;
          const originTab = activeSession.originTab;
          const isRecvResult = doneKind === 'oneshot_recv' || res.kind === 'recv' || res.state === 'received';
          activeSession = null;
          pairSubMode = null;
          if (isRecvResult) {
            lastReceivedItems = Array.isArray(res.imported) ? res.imported : [];
            await handlePulledNotes(res);
            await loadSyncData();
          } else {
            if (Array.isArray(res.imported) && res.imported.length > 0) {
              lastReceivedItems = res.imported;
              await handlePulledNotes(res);
            }
            await loadSyncData();
            notify(doneKind === 'oneshot' || res.state === 'sent' ? '已发送' : '配对成功', 'info');
            if (res.state === 'paired') {
              for (const waitMs of [1500, 3500]) {
                setTimeout(async () => {
                  if (document.body.contains(backdrop) && state?.status?.unlocked) {
                    if (originTab === 'recv') {
                      const pulled = await api.sync_pull_inbox(null);
                      if (pulled?.ok && Array.isArray(pulled.imported) && pulled.imported.length > 0) {
                        lastReceivedItems = pulled.imported;
                        await handlePulledNotes(pulled);
                      }
                    }
                    await loadSyncData();
                    renderSyncBody();
                  }
                }, waitMs);
              }
            }
          }
          if (backdrop.isConnected) renderSyncBody();
        } else if (res.state === 'failed' || res.state === 'cancelled') {
          stopPoll(false);
          if (res.error) notify(res.error, 'error');
          activeSession = null;
          if (backdrop.isConnected) renderSyncBody();
        } else if (
          activeSession.state !== prevState ||
          activeSession.sas !== prevSas ||
          (activeSession.sasAttempts || 0) !== prevAttempts ||
          activeSession.qrSvg !== prevQr ||
          activeSession.code !== prevCode ||
          activeSession.uri !== prevUri
        ) {
          renderSyncBody();
        }
      } finally {
        pollBusy = false;
      }
    }, 1000);
  };

  const renderSessionPanel = () => {
    if (!activeSession) return '';
    const qrMode = isQrSyncSession(activeSession);
    const copyVal = getSyncCopyValue(activeSession);
    const isResponder =
      activeSession.role === 'responder' || (Boolean(activeSession.sas) && activeSession.role !== 'initiator');
    const isReceiving = activeSession.state === 'receiving';
    const isSending = activeSession.state === 'sending';
    const needSas = !isReceiving && !isSending && (isSasState(activeSession.state) || (isResponder && Boolean(activeSession.sas)));

    let sasBlock = '';
    if (needSas) {
      if (isResponder) {
        sasBlock = `<div style="width:100%;display:flex;flex-direction:column;gap:8px;align-items:center;"><div class="sas-box">${escapeHtml(formatSasDisplay(activeSession.sas))}</div></div>`;
      } else {
        sasBlock = `<div style="width:100%;display:flex;flex-direction:column;gap:8px;align-items:center;"><div class="sas-input-row"><input id="sync-sas-input" class="run-input sas-code-input" type="text" inputmode="numeric" maxlength="7" placeholder="输入 6 位核验码" autocomplete="off" /><button id="sync-sas-confirm" class="btn btn-primary" type="button">确定</button></div></div>`;
      }
    }

    const statusHint = isReceiving
      ? '正在接收…'
      : isSending
      ? '正在发送…'
      : needSas
      ? isResponder
        ? '等待对方输入 6 位码'
        : (activeSession.sasAttempts || 0) > 1
        ? '核验码不匹配，请重试'
        : '请输入对方显示的 6 位码'
      : '等待对方确认…';

    return `<div class="qr-panel">${qrMode && activeSession.qrSvg && !isReceiving ? `<div class="qr-frame">${activeSession.qrSvg}</div>` : ''}${!qrMode && activeSession.code && !needSas && !isReceiving ? `<div class="code-copy-box"><span class="code-copy-text" title="${escapeHtml(activeSession.code)}">${escapeHtml(activeSession.code)}</span><button id="sync-copy-code" class="btn btn-soft btn-sm" type="button">${icons.ui('copy', 13)}<span>复制</span></button></div>` : copyVal && !needSas && !isReceiving ? `<div style="display:flex;justify-content:center;width:100%;"><button id="sync-copy-code" class="btn btn-soft btn-sm" type="button">${icons.ui('copy', 13)}<span>复制链接</span></button></div>` : ''}${sasBlock}<div style="display:flex;align-items:center;justify-content:space-between;width:100%;font-size:12px;color:var(--text-muted);"><span>${statusHint}</span><button id="sync-cancel-session" class="btn btn-ghost btn-sm" type="button">取消</button></div></div>`;
  };

  const renderTabContent = () => {
    if (!syncStatus.available) {
      return `<div style="padding:24px;text-align:center;color:var(--text-muted);font-size:13px;">未检测到同步组件</div>`;
    }

    if (activeTab === 'send') {
      const noteTitle = state.activeNote ? state.activeNote.title || '无标题' : '未选择笔记';
      const deviceOptions = devices.length
        ? devices.map((d) => `<option value="${escapeHtml(d.id)}">${escapeHtml(d.label || d.id)}</option>`).join('')
        : `<option value="">暂无已配对设备</option>`;
      return `<div class="setting-group"><div class="setting-row"><span style="color:var(--text-primary);font-weight:500;">${escapeHtml(noteTitle)}</span><span class="mode-badge">${state.activeNote?.type === 'voice' ? '语音' : MODE_META[state.activeNote?.type]?.label || '笔记'}</span></div><div style="display:flex;gap:8px;align-items:center;"><select id="sync-target-dev" class="run-select" style="flex:1;" ${devices.length ? '' : 'disabled'}>${deviceOptions}</select><button id="btn-sync-send-dev" class="btn btn-primary btn-sm" type="button" ${state.activeNote && devices.length ? '' : 'disabled'}>${icons.ui('send', 14)}<span>发送</span></button></div><div style="display:flex;gap:8px;flex-wrap:wrap;"><button id="btn-sync-oneshot" class="btn btn-soft btn-sm" type="button" ${state.activeNote && syncStatus.available ? '' : 'disabled'}>${icons.ui('qr', 14)}<span>单次二维码</span></button><button id="btn-sync-oneshot-sas" class="btn btn-soft btn-sm" type="button" ${state.activeNote && syncStatus.available ? '' : 'disabled'}><span>单次配对码</span></button></div></div>${activeSession?.originTab === 'send' || activeSession?.kind === 'oneshot' ? renderSessionPanel() : ''}`;
    }

    if (activeTab === 'recv') {
      const recentHtml = lastReceivedItems.length
        ? `<div class="sync-list">${lastReceivedItems
            .map((r) => {
              const t = SHORT_TYPE_LABELS[r.type] ? r.type : 'text';
              return `<div class="sync-item-card"><div style="display:flex;align-items:center;gap:8px;min-width:0;flex:1;"><span class="sync-type-badge type-${escapeHtml(t)}">${SHORT_TYPE_LABELS[t]}</span><div class="sync-item-info"><div class="sync-item-title">${escapeHtml(r.title || '未命名笔记')}</div></div></div><button class="btn btn-soft btn-sm" data-open-recv-note="${escapeHtml(r.id)}" type="button">打开</button></div>`;
            })
            .join('')}</div>`
        : '';

      const listHtml = inboxItems.length
        ? inboxItems
            .map((item) => {
              const t = SHORT_TYPE_LABELS[item.noteType] ? item.noteType : 'text';
              const fromText = `来自 ${item.senderLabel || '已配对设备'}`;
              return `<div class="sync-item-card"><div style="display:flex;align-items:center;gap:8px;min-width:0;flex:1;"><span class="sync-type-badge type-${escapeHtml(t)}">${SHORT_TYPE_LABELS[t]}</span><div class="sync-item-info"><div class="sync-item-title">${escapeHtml(item.title || '未命名笔记')}</div><div class="sync-item-meta">${escapeHtml(fromText)}${item.createdAt ? ` · ${formatTime(item.createdAt)}` : ''}</div></div></div><button class="btn btn-primary btn-sm" data-pull-item="${escapeHtml(item.itemId)}" type="button">接收</button></div>`;
            })
            .join('')
        : `<div style="padding:20px;text-align:center;color:var(--text-muted);font-size:13px;">暂无待接收笔记</div>`;

      return `<div class="relay-builtin-row"><input id="sync-oneshot-recv-uri" class="run-input" type="text" placeholder="粘贴接收码或配对链接" autocomplete="off" ${syncStatus.available ? '' : 'disabled'} /><button id="btn-sync-oneshot-recv" class="btn btn-primary btn-sm" type="button" ${syncStatus.available ? '' : 'disabled'}>接收</button></div>${activeSession?.originTab === 'recv' || (activeSession?.kind === 'oneshot_recv' && !activeSession?.originTab) ? renderSessionPanel() : ''}${recentHtml}<div style="display:flex;align-items:center;justify-content:space-between;gap:8px;"><div style="display:inline-flex;align-items:center;gap:8px;"><button id="btn-sync-refresh-inbox" class="btn btn-soft btn-sm" type="button" ${syncStatus.available ? '' : 'disabled'}>${icons.ui('refresh', 14)}<span>刷新</span></button>${inboxItems.length >= 2 ? `<span class="sync-pending-count">待接收 ${inboxItems.length} 篇</span>` : ''}</div>${inboxItems.length >= 2 ? `<button id="btn-sync-pull-all" class="btn btn-primary btn-sm" type="button">全部接收</button>` : ''}</div><div class="sync-list">${listHtml}</div>`;
    }

    const devHtml = devices.length
      ? devices
          .map((d) => `<div class="sync-item-card"><div style="display:flex;align-items:center;gap:10px;min-width:0;flex:1;"><span class="note-type-dot type-topology">${icons.ui(isMobilePeer(d) ? 'phone' : 'device', 14)}</span><div class="sync-item-info"><div class="sync-item-title">${escapeHtml(d.label || '已配对设备')}</div></div></div><button class="btn btn-danger btn-sm" data-revoke-dev="${escapeHtml(d.id)}" type="button">移除</button></div>`)
          .join('')
      : `<div style="padding:14px;text-align:center;color:var(--text-muted);font-size:13px;">暂无已配对设备</div>`;

    const acceptForm =
      pairSubMode === 'accept'
        ? `<div class="setting-group"><input id="sync-accept-uri" class="run-input" type="text" placeholder="粘贴配对码或链接" autocomplete="off" /><input id="sync-accept-label" class="run-input" type="text" placeholder="对方设备名称（可选）" autocomplete="off" /><div style="display:flex;justify-content:flex-end;gap:8px;"><button id="btn-sync-accept-cancel" class="btn btn-ghost btn-sm" type="button">取消</button><button id="btn-sync-accept-go" class="btn btn-primary btn-sm" type="button">连接</button></div></div>`
        : '';

    return `<div class="sync-list">${devHtml}</div><div style="display:flex;gap:8px;flex-wrap:wrap;"><button id="btn-sync-pair-qr" class="btn btn-primary btn-sm" type="button" ${syncStatus.available ? '' : 'disabled'}>${icons.ui('qr', 14)}<span>生成二维码</span></button><button id="btn-sync-pair-sas" class="btn btn-soft btn-sm" type="button" ${syncStatus.available ? '' : 'disabled'}><span>生成配对码</span></button><button id="btn-sync-pair-accept" class="btn btn-soft btn-sm" type="button" ${syncStatus.available ? '' : 'disabled'}>${icons.ui('plus', 14)}<span>输入配对码</span></button></div>${acceptForm}${activeSession && (activeSession.originTab === 'devices' || (!activeSession.originTab && activeSession.kind !== 'oneshot' && activeSession.kind !== 'oneshot_recv')) ? renderSessionPanel() : ''}`;
  };

  const renderSyncBody = () => {
    const dotCls = !syncStatus.available
      ? 'err'
      : pingOk === true
      ? 'ok'
      : pingOk === false
      ? 'err'
      : '';
    const defaultStatusText =
      syncStatus.statusText || (syncStatus.relayMode === 'custom' ? '自定义中继' : syncStatus.relayMode === 'builtin_cn' ? '真·官方中继' : '官方中继');
    const statusLabel = !syncStatus.available
      ? '未检测到同步组件'
      : pingText
      ? pingText
      : defaultStatusText;
    const isCustomSaved = syncStatus.relayMode === 'custom';
    const currentLabelVal = deviceLabelDraft || syncStatus.deviceLabel || DEFAULT_DEVICE_LABEL;
    const recvTabLabel = inboxItems.length > 0 ? `接收 (${inboxItems.length})` : '接收';

    bodyEl.innerHTML = `<div class="relay-bar"><div class="relay-bar-head"><span class="relay-status-chip"><span class="relay-dot${dotCls ? ` ${dotCls}` : ''}"></span><span>${escapeHtml(statusLabel)}</span></span><div class="relay-bar-controls"><div class="pill-tabs pill-tabs-sm" role="tablist" aria-label="同步中继模式"><button id="btn-relay-mode-builtin" class="pill-tab${relayChoice === 'builtin' ? ' active' : ''}" data-relay-mode="builtin" type="button" ${syncStatus.available ? '' : 'disabled'}>官方默认</button><button id="btn-relay-mode-custom" class="pill-tab${relayChoice === 'custom' ? ' active' : ''}" data-relay-mode="custom" type="button" ${syncStatus.available ? '' : 'disabled'}>自定义中继</button></div><button id="btn-sync-ping" class="btn btn-soft btn-sm" type="button" ${syncStatus.available ? '' : 'disabled'}>测试</button></div></div><div class="relay-builtin-row"><input id="sync-device-label" class="run-input" type="text" maxlength="64" placeholder="本机名称" value="${escapeHtml(currentLabelVal)}" autocomplete="off" /><button id="btn-sync-save-label" class="btn btn-soft btn-sm" type="button" ${syncStatus.available ? '' : 'disabled'}>保存</button></div>${relayChoice === 'custom' ? `<div class="relay-custom-panel"><input id="sync-relay-uri" class="run-input" type="text" placeholder="粘贴中继链接" value="${escapeHtml(customUriDraft)}" autocomplete="off" /><div style="display:flex;gap:8px;justify-content:flex-end;">${isCustomSaved ? `<button id="btn-sync-reset-default" class="btn btn-soft btn-sm" type="button">恢复默认</button>` : ''}<button id="btn-sync-save-relay" class="btn btn-primary btn-sm" type="button">保存</button></div>${renderRelayDeployGuideHtml('btn-sync-copy-cmd')}</div>` : ''}</div><div style="display:flex;justify-content:center;"><div class="pill-tabs"><button class="pill-tab${activeTab === 'send' ? ' active' : ''}" data-stab="send">${icons.ui('send', 14)}<span>发送</span></button><button class="pill-tab${activeTab === 'recv' ? ' active' : ''}" data-stab="recv">${icons.ui('inbox', 14)}<span>${escapeHtml(recvTabLabel)}</span></button><button class="pill-tab${activeTab === 'devices' ? ' active' : ''}" data-stab="devices">${icons.ui('device', 14)}<span>设备</span></button></div></div><div style="display:flex;flex-direction:column;gap:12px;">${renderTabContent()}</div>`;

    $('sync-device-label')?.addEventListener('input', (e) => {
      deviceLabelDraft = e.target.value;
    });
    $('sync-relay-uri')?.addEventListener('input', (e) => {
      customUriDraft = e.target.value;
    });

    $('btn-sync-copy-cmd')?.addEventListener('click', () => {
      copyToClipboard(RELAY_DEPLOY_CMD, '已复制命令');
    });

    const saveDeviceLabelOnly = async () => {
      const label = ($('sync-device-label')?.value || '').trim().slice(0, 64) || DEFAULT_DEVICE_LABEL;
      deviceLabelDraft = label;
      const res = await api.sync_set_device_label(label);
      if (!res?.ok) return notify(res?.error || '保存失败', 'error');
      await loadSyncData(false);
      notify('已保存', 'info');
      renderSyncBody();
    };

    $('btn-sync-save-label')?.addEventListener('click', saveDeviceLabelOnly);
    $('sync-device-label')?.addEventListener('keydown', (e) => {
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === 'Enter') {
        e.preventDefault();
        saveDeviceLabelOnly();
      }
    });

    $('btn-relay-mode-builtin')?.addEventListener('click', async () => {
      const now = Date.now();
      builtinTapCount = now - builtinLastTapAt <= 2500 ? builtinTapCount + 1 : 1;
      builtinLastTapAt = now;
      relayChoice = 'builtin';

      if (builtinTapCount >= 7) {
        builtinTapCount = 0;
        const label = deviceLabelDraft.trim() || syncStatus.deviceLabel || DEFAULT_DEVICE_LABEL;
        if (syncStatus.relayMode === 'builtin_cn') {
          const res = await api.sync_use_default_relay(label);
          if (!res.ok) return notify(res.error || '切换失败', 'error');
          pingText = '';
          pingOk = null;
          await loadSyncData(true);
          notify('已切换为官方中继', 'info');
          renderSyncBody();
          return;
        }
        const code = await openCnRelayPasscodePrompt();
        if (code === null) return;
        const res = await api.sync_use_cn_relay(code, label);
        if (!res.ok) return notify(res.error || '口令错误', 'error');
        pingText = '';
        pingOk = null;
        await loadSyncData(true);
        notify('已切换为真·官方中继', 'info');
        renderSyncBody();
        return;
      }

      if (syncStatus.relayMode === 'custom') {
        const label = deviceLabelDraft.trim() || syncStatus.deviceLabel || DEFAULT_DEVICE_LABEL;
        const res = await api.sync_use_default_relay(label);
        if (!res.ok) return notify(res.error || '切换失败', 'error');
        pingText = '';
        pingOk = null;
        await loadSyncData(true);
        notify('已切换为官方中继', 'info');
      }
      renderSyncBody();
    });

    $('btn-relay-mode-custom')?.addEventListener('click', () => {
      builtinTapCount = 0;
      relayChoice = 'custom';
      renderSyncBody();
    });

    bodyEl.querySelectorAll('[data-stab]').forEach((btn) => {
      btn.addEventListener('click', () => {
        activeTab = btn.dataset.stab;
        renderSyncBody();
      });
    });

    $('btn-sync-save-relay')?.addEventListener('click', async () => {
      const label = ($('sync-device-label')?.value || '').trim().slice(0, 64) || DEFAULT_DEVICE_LABEL;
      deviceLabelDraft = label;
      const uri = $('sync-relay-uri')?.value.trim() || '';
      if (!uri) {
        return notify('请粘贴中继链接', 'warn');
      }
      if (!/synctool:\/\/relay/i.test(uri)) {
        return notify('中继链接无效', 'warn');
      }
      const res = await api.sync_configure_relay(uri, label);
      if (!res.ok) return notify(res.error || '配置失败', 'error');
      pingText = '';
      pingOk = null;
      customUriDraft = '';
      await loadSyncData(true);
      notify('已切换自定义中继', 'info');
      renderSyncBody();
    });

    $('btn-sync-reset-default')?.addEventListener('click', async () => {
      const label = $('sync-device-label')?.value.trim() || syncStatus.deviceLabel || DEFAULT_DEVICE_LABEL;
      deviceLabelDraft = label;
      const res = await api.sync_use_default_relay(label);
      if (!res.ok) return notify(res.error || '恢复失败', 'error');
      pingText = '';
      pingOk = null;
      relayChoice = 'builtin';
      await loadSyncData(true);
      notify('已切换为官方中继', 'info');
      renderSyncBody();
    });

    $('btn-sync-ping')?.addEventListener('click', async () => {
      pingText = '测试中…';
      pingOk = null;
      renderSyncBody();
      const res = await api.sync_ping();
      if (!backdrop.isConnected) return;
      if (res.ok) {
        pingOk = true;
        const base = res.statusText || `已连通 ${res.latencyMs ?? 0}ms`;
        pingText = syncStatus.relayMode === 'builtin_cn' ? `真·官方中继 · ${base}` : base;
      } else {
        pingOk = false;
        pingText = res.error || '连接失败';
      }
      renderSyncBody();
    });

    $('btn-sync-send-dev')?.addEventListener('click', async () => {
      if (!state.activeNote) return;
      const targetNoteId = state.activeNote.id;
      const devId = $('sync-target-dev')?.value;
      if (!devId) return notify('请选择目标设备', 'warn');
      if (!(await flushPendingSave())) return;
      if (!state.status?.unlocked || !backdrop.isConnected) return;
      const res = await api.sync_send_note(devId, targetNoteId);
      if (res.ok) {
        await refreshNoteList();
        if (state.activeNote?.id === targetNoteId) {
          const fresh = await api.get_note(targetNoteId);
          if (fresh.ok && fresh.note && state.activeNote?.id === targetNoteId) {
            state.activeNote.syncMeta = fresh.note.syncMeta;
            renderNoteMetaBar();
          }
        }
        notify('已发送', 'info');
      } else {
        notify(res.error || '发送失败', 'error');
      }
    });

    $('btn-sync-oneshot-recv')?.addEventListener('click', async () => {
      const uriOrCode = $('sync-oneshot-recv-uri')?.value.trim() || '';
      if (!uriOrCode) return notify('请粘贴接收码或链接', 'warn');
      stopPoll(true);
      const purpose = detectSyncUriPurpose(uriOrCode);
      const res =
        purpose === 'pair'
          ? await api.sync_pair_accept(uriOrCode, '')
          : await api.sync_recv_oneshot(uriOrCode);
      if (!res.ok) return notify(res.error || '接收失败', 'error');
      const isRecvKind = res.kind === 'recv' || res.state === 'received';
      if (isDoneState(res.state)) {
        activeSession = null;
        if (isRecvKind) {
          lastReceivedItems = Array.isArray(res.imported) ? res.imported : [];
          await handlePulledNotes(res);
          await loadSyncData();
        } else {
          await loadSyncData();
          notify('配对成功', 'info');
        }
        renderSyncBody();
      } else {
        activeSession = {
          sessionId: res.sessionId,
          kind: isRecvKind ? 'oneshot_recv' : 'accept',
          originTab: 'recv',
          mode: res.mode || '',
          state: res.state || 'waiting',
          sas: res.sas || '',
          role: res.role || '',
          peerLabel: res.peerLabel || '',
        };
        renderSyncBody();
        if (res.sessionId) startSessionPoll(res.sessionId);
      }
    });

    const launchOneshotSend = async (sendMode) => {
      if (!state.activeNote) return;
      const targetNoteId = state.activeNote.id;
      if (!(await flushPendingSave())) return;
      if (!state.status?.unlocked || !backdrop.isConnected) return;
      stopPoll(true);
      const res = await api.sync_send_oneshot(targetNoteId, sendMode);
      if (!backdrop.isConnected) return;
      if (!res.ok) return notify(res.error || '生成失败', 'error');
      activeSession = {
        sessionId: res.sessionId,
        kind: 'oneshot',
        originTab: 'send',
        mode: res.mode || sendMode,
        uri: res.uri,
        code: res.code,
        qrSvg: res.qrSvg,
        state: res.state || 'pending',
      };
      renderSyncBody();
      if (res.sessionId) startSessionPoll(res.sessionId);
    };

    $('btn-sync-oneshot')?.addEventListener('click', () => launchOneshotSend('qr'));
    $('btn-sync-oneshot-sas')?.addEventListener('click', () => launchOneshotSend('sas'));

    $('btn-sync-refresh-inbox')?.addEventListener('click', async () => {
      const res = await api.sync_list_inbox();
      if (res.ok && Array.isArray(res.items)) {
        inboxItems = res.items;
        renderSyncBody();
      } else {
        notify(res.error || '刷新失败', 'error');
      }
    });

    $('btn-sync-pull-all')?.addEventListener('click', async () => {
      const res = await api.sync_pull_inbox(null);
      if (!res.ok) return notify(res.error || '接收失败', 'error');
      await handlePulledNotes(res);
      await loadSyncData();
      renderSyncBody();
    });

    bodyEl.querySelectorAll('[data-open-recv-note]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const nid = btn.dataset.openRecvNote;
        if (!nid) return;
        closeModals();
        openNoteById(nid);
      });
    });

    bodyEl.querySelectorAll('[data-pull-item]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const res = await api.sync_pull_inbox(btn.dataset.pullItem);
        if (!res.ok) return notify(res.error || '接收失败', 'error');
        await handlePulledNotes(res);
        await loadSyncData();
        renderSyncBody();
      });
    });

    bodyEl.querySelectorAll('[data-revoke-dev]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const res = await api.sync_revoke_device(btn.dataset.revokeDev);
        if (!res.ok) return notify(res.error || '移除失败', 'error');
        await loadSyncData();
        notify('已移除', 'info');
        renderSyncBody();
      });
    });

    const launchPairOffer = async (offerMode) => {
      stopPoll(true);
      pairSubMode = offerMode;
      const res = await api.sync_pair_offer(offerMode);
      if (!res.ok) return notify(res.error || '生成失败', 'error');
      activeSession = {
        sessionId: res.sessionId,
        kind: 'offer',
        originTab: 'devices',
        mode: res.mode || offerMode,
        uri: res.uri,
        code: res.code,
        qrSvg: res.qrSvg,
        state: res.state || 'pending',
      };
      renderSyncBody();
      if (res.sessionId) startSessionPoll(res.sessionId);
    };

    $('btn-sync-pair-qr')?.addEventListener('click', () => launchPairOffer('qr'));
    $('btn-sync-pair-sas')?.addEventListener('click', () => launchPairOffer('sas'));

    $('btn-sync-pair-accept')?.addEventListener('click', () => {
      stopPoll(true);
      activeSession = null;
      pairSubMode = 'accept';
      renderSyncBody();
      setTimeout(() => $('sync-accept-uri')?.focus(), 40);
    });

    $('btn-sync-accept-cancel')?.addEventListener('click', () => {
      pairSubMode = null;
      renderSyncBody();
    });

    $('btn-sync-accept-go')?.addEventListener('click', async () => {
      const uriOrCode = $('sync-accept-uri')?.value.trim() || '';
      const label = $('sync-accept-label')?.value.trim() || '';
      if (!uriOrCode) return notify('请输入配对码或链接', 'warn');
      stopPoll(true);
      const purpose = detectSyncUriPurpose(uriOrCode);
      const res =
        purpose === 'oneshot'
          ? await api.sync_recv_oneshot(uriOrCode)
          : await api.sync_pair_accept(uriOrCode, label);
      if (!res.ok) return notify(res.error || '连接失败', 'error');
      const isRecvKind = res.kind === 'recv' || res.state === 'received';
      if (isDoneState(res.state)) {
        pairSubMode = null;
        if (isRecvKind) {
          await handlePulledNotes(res);
          await loadSyncData();
        } else {
          await loadSyncData();
          notify('配对成功', 'info');
        }
        renderSyncBody();
      } else {
        activeSession = {
          sessionId: res.sessionId,
          kind: isRecvKind ? 'oneshot_recv' : 'accept',
          originTab: 'devices',
          mode: res.mode || '',
          state: res.state || 'waiting',
          sas: res.sas || '',
          role: res.role || '',
          peerLabel: res.peerLabel || '',
        };
        renderSyncBody();
        if (res.sessionId) startSessionPoll(res.sessionId);
      }
    });

    $('sync-copy-code')?.addEventListener('click', () => {
      copyText(getSyncCopyValue(activeSession));
    });

    $('sync-cancel-session')?.addEventListener('click', () => {
      stopPoll(true);
      activeSession = null;
      renderSyncBody();
    });

    const submitInitiatorSas = async () => {
      const sas = ($('sync-sas-input')?.value || '').replace(/\s+/g, '').trim();
      if (!sas || !activeSession?.sessionId) return notify('请输入 6 位核验码', 'warn');
      const res = await api.sync_confirm_sas(activeSession.sessionId, sas);
      if (!res.ok) return notify(res.error || '核验失败', 'error');
      activeSession.state = res.state || 'waiting';
      if (isDoneState(res.state)) {
        stopPoll(false);
        const doneKind = activeSession.kind;
        const isRecvResult = doneKind === 'oneshot_recv' || res.kind === 'recv' || res.state === 'received';
        activeSession = null;
        pairSubMode = null;
        if (isRecvResult) {
          lastReceivedItems = Array.isArray(res.imported) ? res.imported : [];
          await handlePulledNotes(res);
          await loadSyncData();
        } else {
          await loadSyncData();
          notify(doneKind === 'oneshot' || res.state === 'sent' ? '已发送' : '配对成功', 'info');
        }
        renderSyncBody();
      } else {
        renderSyncBody();
        if (activeSession?.sessionId && !pollTimer) {
          startSessionPoll(activeSession.sessionId);
        }
      }
    };

    $('sync-sas-confirm')?.addEventListener('click', submitInitiatorSas);
    $('sync-sas-input')?.addEventListener('keydown', (e) => {
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === 'Enter') {
        e.preventDefault();
        submitInitiatorSas();
      }
    });
  };

  await loadSyncData(true);
  if (!backdrop.isConnected || !state?.status?.unlocked) return;
  if (!activeTab) {
    activeTab = inboxItems.length > 0 || !state.activeNote ? 'recv' : 'send';
  }
  renderSyncBody();
}

window.__runnoteOpenQuickCapture = () => {
  if (!state) return;
  openQuickCaptureModal();
};

window.__runnoteLock = () => {
  if (!state) return;
  triggerLock();
};

window.__runnoteFlushSave = async () => {
  if (!state) return true;
  if (state.saveTimer) {
    clearTimeout(state.saveTimer);
    state.saveTimer = null;
  }
  await state.activeEditor?.flushBeforeSave?.();
  if (!state.pendingSave && !state.saveInFlight) return true;
  try {
    const ok = await flushPendingSave();
    return ok !== false;
  } catch {
    return false;
  }
};

function updateInboxBadge(count) {
  if (!state || !els) return;
  const n = Math.max(0, Number(count || 0));
  state.inboxCount = n;
  if (!els.syncInboxBadge) return;
  if (n > 0) {
    els.syncInboxBadge.textContent = n > 99 ? '99+' : String(n);
    els.syncInboxBadge.classList.remove('hidden');
  } else {
    els.syncInboxBadge.classList.add('hidden');
    els.syncInboxBadge.textContent = '';
  }
}

window.__runnoteOnSyncInbox = (count) => {
  updateInboxBadge(count);
};

async function checkSyncInboxQuietly() {
  if (!state.status?.unlocked) return;
  try {
    const res = await api.sync_check_inbox();
    if (res?.ok) {
      updateInboxBadge(res.count ?? res.items?.length ?? 0);
    }
  } catch {}
}

function startInboxMonitor() {
  if (state.inboxInterval) clearInterval(state.inboxInterval);
  checkSyncInboxQuietly();
  state.inboxInterval = setInterval(checkSyncInboxQuietly, 45000);
}

async function refreshPairedDevicesCache() {
  if (!state.status?.unlocked) return;
  try {
    const res = await api.sync_list_devices();
    if (res?.ok && Array.isArray(res.devices)) {
      state.pairedDevices = res.devices;
    }
  } catch {}
}

async function handlePulledNotes(res) {
  const imported = Array.isArray(res.imported) ? res.imported : [];
  const hasConflict = imported.some(
    (item) => item.status === 'conflict' || item.conflict || String(item.title || '').includes('冲突副本')
  );
  await refreshNoteList();
  if (state.activeNote && imported.some((item) => item.id === state.activeNote.id)) {
    await openNoteById(state.activeNote.id);
  }
  await checkSyncInboxQuietly();
  if (hasConflict) {
    notify('已保留冲突副本', 'warn');
  } else {
    notify(imported.length > 1 ? `已接收 ${imported.length} 篇` : '已接收', 'info');
  }
}

function renderShareDock() {
  const devs = state.pairedDevices || [];
  const devCards = devs
    .map((d) => {
      const mobile = isMobilePeer(d);
      const subTxt = mobile ? '移动设备' : '已配对设备';
      return `<div class="share-target-card" data-share-device="${escapeHtml(d.id)}" data-share-label="${escapeHtml(d.label || d.id)}"><span class="share-target-icon">${icons.ui(mobile ? 'phone' : 'device', 16)}</span><div class="share-target-text"><div class="share-target-name">${escapeHtml(d.label || d.id)}</div><div class="share-target-sub" data-sub-default="${subTxt}">${subTxt}</div></div></div>`;
    })
    .join('');

  els.shareDock.innerHTML = `<div class="share-dock-head">${icons.ui('send', 15)}<span>分享给其他设备</span></div><div class="share-dock-list">${devCards}<div class="share-target-card is-match-new" data-share-device="" data-share-label="匹配新设备"><span class="share-target-icon">${icons.ui('qr', 16)}</span><div class="share-target-text"><div class="share-target-name">匹配新设备</div><div class="share-target-sub" data-sub-default="先匹配再发送">先匹配再发送</div></div></div></div>`;
}

function showShareDock() {
  renderShareDock();
  els.shareDock.classList.remove('hidden');
  refreshPairedDevicesCache().then(() => {
    if (!els.shareDock.classList.contains('hidden')) renderShareDock();
  });
}

function hideShareDock() {
  els.shareDock.classList.add('hidden');
}

async function openMatchAndShareModal(noteId, noteTitle) {
  closePopovers();
  closeModals();

  let mode = 'qr';
  let session = null;
  let pollTimer = null;
  let pollSeq = 0;
  let pollBusy = false;

  const isDone = (st) => st === 'completed' || st === 'sent';
  const isSending = (st) => st === 'sending' || st === 'paired_sending';
  const isSas = (st) => st === 'sas_required' || st === 'awaiting_sas';

  const stopPoll = (cancelRemote = false) => {
    pollSeq++;
    pollBusy = false;
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
    if (cancelRemote && session?.sessionId && !isDone(session.state)) {
      api.sync_pair_cancel(session.sessionId).catch(() => {});
    }
  };
  state.activeModalCleanup = () => stopPoll(true);

  const backdrop = document.createElement('div');
  backdrop.className = 'modal-backdrop';
  backdrop.innerHTML = `
    <div class="modal-card" style="max-width:440px;">
      <div class="modal-header">
        <div style="display:flex;align-items:center;gap:8px;">
          ${icons.ui('qr', 17)}
          <h2 class="modal-title">匹配设备</h2>
        </div>
        <button class="icon-btn" id="ms-close">${icons.ui('close', 16)}</button>
      </div>
      <div class="modal-body" id="ms-body" style="gap:12px;"></div>
    </div>
  `;
  els.modalRoot.appendChild(backdrop);

  $('ms-close').addEventListener('click', closeModals);
  backdrop.addEventListener('click', (e) => {
    if (e.target === backdrop) closeModals();
  });

  const bodyEl = $('ms-body');

  const renderBody = () => {
    const qrMode = mode === 'qr';
    const copyVal = !session ? '' : qrMode ? session.uri || '' : session.code || session.uri || '';
    const needSas = Boolean(session && isSas(session.state));
    const statusText = !session
      ? '正在准备…'
      : isSending(session.state)
      ? '正在发送…'
      : needSas
      ? (session.sasAttempts || 0) > 1
        ? '核验码不匹配，请重试'
        : '请输入对方显示的 6 位码'
      : '等待匹配…';

    bodyEl.innerHTML = `
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
        <span class="pending-note-pill">${icons.ui('send', 13)}<span>待发送：${escapeHtml(noteTitle || '无标题')}</span></span>
        <div class="pill-tabs">
          <button class="pill-tab${mode === 'qr' ? ' active' : ''}" data-ms-mode="qr" type="button">二维码</button>
          <button class="pill-tab${mode === 'sas' ? ' active' : ''}" data-ms-mode="sas" type="button">配对码</button>
        </div>
      </div>
      <div class="qr-panel">
        ${session?.qrSvg && qrMode ? `<div class="qr-frame">${session.qrSvg}</div>` : ''}
        ${
          !qrMode && session?.code && !needSas
            ? `<div class="code-copy-box">
                 <span class="code-copy-text" title="${escapeHtml(session.code)}">${escapeHtml(session.code)}</span>
                 <button id="ms-copy" class="btn btn-soft btn-sm" type="button">${icons.ui('copy', 13)}<span>复制</span></button>
               </div>`
            : copyVal && !needSas
            ? `<div style="display:flex;justify-content:center;width:100%;">
                 <button id="ms-copy" class="btn btn-soft btn-sm" type="button">${icons.ui('copy', 13)}<span>复制链接</span></button>
               </div>`
            : ''
        }
        ${
          needSas
            ? `<div style="width:100%;display:flex;flex-direction:column;gap:8px;align-items:center;">
                 <div class="sas-input-row">
                   <input id="ms-sas-input" class="run-input sas-code-input" type="text" inputmode="numeric" maxlength="7" placeholder="输入 6 位核验码" autocomplete="off" />
                   <button id="ms-sas-ok" class="btn btn-primary" type="button">确定</button>
                 </div>
               </div>`
            : ''
        }
        <div style="display:flex;align-items:center;justify-content:space-between;width:100%;font-size:12px;color:var(--text-muted);">
          <span>${statusText}</span>
          <button id="ms-cancel" class="btn btn-ghost btn-sm" type="button">取消</button>
        </div>
      </div>
    `;

    bodyEl.querySelectorAll('[data-ms-mode]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const nextMode = btn.dataset.msMode;
        if (nextMode === mode) return;
        mode = nextMode;
        startMatch();
      });
    });

    $('ms-copy')?.addEventListener('click', () => {
      if (!copyVal) return;
      copyToClipboard(copyVal, '已复制');
    });

    $('ms-cancel')?.addEventListener('click', closeModals);

    const submitMsSas = async () => {
      const sas = ($('ms-sas-input')?.value || '').replace(/\s+/g, '').trim();
      if (!sas || !session?.sessionId) return notify('请输入 6 位核验码', 'warn');
      const res = await api.sync_confirm_sas(session.sessionId, sas);
      if (!res.ok) return notify(res.error || '核验失败', 'error');
      session.state = res.state || 'sending';
      renderBody();
    };

    $('ms-sas-ok')?.addEventListener('click', submitMsSas);
    $('ms-sas-input')?.addEventListener('keydown', (e) => {
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === 'Enter') {
        e.preventDefault();
        submitMsSas();
      }
    });
  };

  const startPoll = (sid) => {
    stopPoll(false);
    const mySeq = ++pollSeq;
    pollTimer = setInterval(async () => {
      if (pollBusy) return;
      if (
        mySeq !== pollSeq ||
        !session ||
        session.sessionId !== sid ||
        !backdrop.isConnected ||
        !state?.status?.unlocked
      ) {
        stopPoll(false);
        return;
      }
      pollBusy = true;
      try {
        const res = await api.sync_pair_poll(sid);
        if (
          mySeq !== pollSeq ||
          !session ||
          session.sessionId !== sid ||
          !backdrop.isConnected ||
          !state?.status?.unlocked
        ) {
          return;
        }
        if (!res?.ok) return;
        const changed =
          res.state !== session.state ||
          (typeof res.sasAttempts === 'number' && res.sasAttempts !== (session.sasAttempts || 0)) ||
          (res.uri && res.uri !== session.uri) ||
          (res.qrSvg && res.qrSvg !== session.qrSvg) ||
          (res.code && res.code !== session.code) ||
          (res.sas && res.sas !== session.sas);
        session.state = res.state || session.state;
        if (typeof res.sasAttempts === 'number') session.sasAttempts = res.sasAttempts;
        if (res.uri) session.uri = res.uri;
        if (res.code) session.code = res.code;
        if (res.qrSvg) session.qrSvg = res.qrSvg;
        if (res.sas) session.sas = res.sas;

        if (isDone(res.state)) {
          stopPoll(false);
          closeModals();
          await refreshPairedDevicesCache();
          await refreshNoteList();
          if (state.activeNote?.id === noteId) {
            const fresh = await api.get_note(noteId);
            if (fresh.ok && fresh.note && state.activeNote?.id === noteId) {
              state.activeNote.syncMeta = fresh.note.syncMeta;
              renderNoteMetaBar();
            }
          }
          notify('已匹配并发送', 'info');
        } else if (res.state === 'failed' || res.state === 'cancelled') {
          stopPoll(false);
          if (res.error) notify(res.error, 'error');
          closeModals();
        } else if (changed && backdrop.isConnected) {
          renderBody();
        }
      } finally {
        pollBusy = false;
      }
    }, 1000);
  };

  const startMatch = async () => {
    stopPoll(true);
    session = null;
    renderBody();
    const res = await api.sync_share_note(noteId, '', mode);
    if (!res.ok) {
      if (res.code === 'RELAY_NOT_CONFIGURED') {
        openRelayInlineModal(noteTitle, () => openMatchAndShareModal(noteId, noteTitle));
        return;
      }
      notify(res.error || '匹配失败', 'error');
      closeModals();
      return;
    }
    session = {
      sessionId: res.sessionId,
      uri: res.uri,
      code: res.code,
      qrSvg: res.qrSvg,
      state: res.state || 'pending',
      sas: res.sas || '',
    };
    renderBody();
    if (res.sessionId) startPoll(res.sessionId);
  };

  await startMatch();
}

async function handleDropShareNote(noteId, noteTitle, deviceId, deviceLabel) {
  if (state.activeNote?.id === noteId) {
    await flushPendingSave();
  }
  if (!deviceId) {
    await openMatchAndShareModal(noteId, noteTitle);
    return;
  }
  notify('匹配中…', 'info');
  const res = await api.sync_share_note(noteId, deviceId, 'qr');
  if (!res.ok) {
    if (res.code === 'RELAY_NOT_CONFIGURED') {
      openRelayInlineModal(noteTitle, () => handleDropShareNote(noteId, noteTitle, deviceId, deviceLabel));
      return;
    }
    notify(res.error || '发送失败', 'error');
    return;
  }
  await refreshNoteList();
  if (state.activeNote?.id === noteId) {
    const fresh = await api.get_note(noteId);
    if (fresh.ok && fresh.note) state.activeNote.syncMeta = fresh.note.syncMeta;
    renderNoteMetaBar();
  }
  notify(`已发送至 ${res.peerLabel || deviceLabel || '设备'}`, 'info');
}

function initSidebarDragAndShare() {
  let drag = null; // { noteId, noteTitle, noteType, pinned, startX, startY, active, cardEl, ghostEl, dropLineEl, hoverTarget, insertInfo }

  const clearWindowSelection = () => {
    try {
      const sel = window.getSelection?.();
      if (sel && sel.rangeCount > 0) sel.removeAllRanges();
    } catch {}
  };

  const cleanupDrag = () => {
    document.body.classList.remove('is-note-pointerdown', 'is-dragging-note');
    if (!drag) return;
    drag.cardEl?.classList.remove('is-drag-source');
    drag.ghostEl?.remove();
    drag.dropLineEl?.remove();
    els.shareDock.querySelectorAll('.share-target-card.is-hover').forEach((el) => {
      el.classList.remove('is-hover');
      const sub = el.querySelector('.share-target-sub');
      if (sub) sub.textContent = sub.dataset.subDefault || '';
    });
    hideShareDock();
    drag = null;
  };

  document.addEventListener(
    'selectstart',
    (e) => {
      if (drag) e.preventDefault();
    },
    true
  );
  document.addEventListener(
    'dragstart',
    (e) => {
      if (drag || e.target?.closest?.('.note-card')) e.preventDefault();
    },
    true
  );

  els.noteList.addEventListener('pointerdown', (e) => {
    if (drag) cleanupDrag();
    if (e.button !== 0) return;
    if (state.filterView === 'trash') return;
    if (e.target.closest('.note-card-actions')) return;
    const card = e.target.closest('.note-card');
    if (!card) return;
    const noteId = card.dataset.noteId;
    const item = state.notes.find((n) => n.id === noteId);
    if (!item) return;

    e.preventDefault();
    clearWindowSelection();
    document.body.classList.add('is-note-pointerdown');

    drag = {
      noteId,
      noteTitle: item.title || '无标题',
      noteType: item.type || 'text',
      pinned: Boolean(item.pinned),
      startX: e.clientX,
      startY: e.clientY,
      active: false,
      cardEl: card,
      ghostEl: null,
      dropLineEl: null,
      hoverTarget: null,
      insertInfo: null,
    };
  });

  window.addEventListener('pointermove', (e) => {
    if (!drag) return;
    const dist = Math.hypot(e.clientX - drag.startX, e.clientY - drag.startY);
    if (!drag.active) {
      if (dist <= 6) return;
      drag.active = true;
      document.body.classList.add('is-dragging-note');
      const activeEl = document.activeElement;
      if (activeEl && activeEl !== document.body && typeof activeEl.blur === 'function') {
        activeEl.blur();
      }
      clearWindowSelection();
      drag.cardEl.classList.add('is-drag-source');

      const ghost = document.createElement('div');
      ghost.className = 'note-card-ghost';
      ghost.innerHTML = `<span class="note-type-dot type-${escapeHtml(drag.noteType)}">${icons.modeIcon(drag.noteType, 13)}</span><span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(drag.noteTitle)}</span>`;
      document.body.appendChild(ghost);
      drag.ghostEl = ghost;

      const line = document.createElement('div');
      line.className = 'note-drop-line hidden';
      document.body.appendChild(line);
      drag.dropLineEl = line;

      showShareDock();
    }

    clearWindowSelection();

    let matchedTarget = null;
    const targetCards = els.shareDock.querySelectorAll('.share-target-card');
    targetCards.forEach((tc) => {
      const r = tc.getBoundingClientRect();
      const inside = e.clientX >= r.left - 8 && e.clientX <= r.right + 8 && e.clientY >= r.top - 4 && e.clientY <= r.bottom + 4;
      tc.classList.toggle('is-hover', inside);
      const sub = tc.querySelector('.share-target-sub');
      if (sub) sub.textContent = inside ? '松开发送' : sub.dataset.subDefault || '';
      if (inside) matchedTarget = tc;
    });
    drag.hoverTarget = matchedTarget;

    const dockVisible = !els.shareDock.classList.contains('hidden');
    const dockRect = dockVisible ? els.shareDock.getBoundingClientRect() : null;
    const nearDock = Boolean(
      dockRect &&
        dockRect.width > 0 &&
        (matchedTarget || e.clientX >= dockRect.left - 24 || e.clientX + 260 > dockRect.left)
    );
    drag.ghostEl.classList.toggle('is-near-dock', nearDock);

    const gw = drag.ghostEl.offsetWidth || (nearDock ? 196 : 236);
    const gh = drag.ghostEl.offsetHeight || 40;
    let clampedLeft;
    if (nearDock && dockRect) {
      const maxLeftBeforeDock = Math.max(12, dockRect.left - gw - 12);
      clampedLeft = Math.max(12, Math.min(maxLeftBeforeDock, e.clientX - gw - 14));
    } else {
      const rawLeft = e.clientX + 12 + gw > window.innerWidth - 12 ? e.clientX - gw - 14 : e.clientX + 12;
      clampedLeft = Math.max(12, Math.min(window.innerWidth - gw - 12, rawLeft));
    }
    const clampedTop = Math.max(12, Math.min(window.innerHeight - gh - 12, e.clientY - gh / 2));
    drag.ghostEl.style.left = `${clampedLeft}px`;
    drag.ghostEl.style.top = `${clampedTop}px`;

    if (matchedTarget) {
      drag.dropLineEl.classList.add('hidden');
      drag.insertInfo = null;
      return;
    }

    const listRect = els.noteList.getBoundingClientRect();
    const inSidebar =
      e.clientX >= listRect.left - 12 &&
      e.clientX <= listRect.right + 12 &&
      e.clientY >= listRect.top &&
      e.clientY <= listRect.bottom;
    if (!inSidebar) {
      drag.dropLineEl.classList.add('hidden');
      drag.insertInfo = null;
      return;
    }

    const groupCards = [...els.noteList.querySelectorAll(`.note-card[data-pinned="${drag.pinned ? '1' : '0'}"]`)].filter(
      (c) => c.dataset.noteId !== drag.noteId
    );
    if (!groupCards.length) {
      drag.dropLineEl.classList.add('hidden');
      drag.insertInfo = null;
      return;
    }

    let insertIdx = groupCards.length;
    let lineY = groupCards[groupCards.length - 1].getBoundingClientRect().bottom + 3;
    for (let i = 0; i < groupCards.length; i++) {
      const r = groupCards[i].getBoundingClientRect();
      if (e.clientY < r.top + r.height / 2) {
        insertIdx = i;
        lineY = r.top - 3;
        break;
      }
    }

    const beforeId = insertIdx > 0 ? groupCards[insertIdx - 1].dataset.noteId : null;
    const afterId = insertIdx < groupCards.length ? groupCards[insertIdx].dataset.noteId : null;
    drag.insertInfo = { beforeId, afterId };
    drag.dropLineEl.style.left = `${listRect.left + 10}px`;
    drag.dropLineEl.style.width = `${Math.max(80, listRect.width - 20)}px`;
    drag.dropLineEl.style.top = `${lineY}px`;
    drag.dropLineEl.classList.remove('hidden');
  });

  window.addEventListener('pointerup', async () => {
    if (!drag) return;
    const cur = drag;
    cleanupDrag();
    if (!cur.active) return;
    state.justDraggedTs = Date.now();

    if (cur.hoverTarget) {
      const devId = cur.hoverTarget.dataset.shareDevice || '';
      const devLabel = cur.hoverTarget.dataset.shareLabel || '';
      await handleDropShareNote(cur.noteId, cur.noteTitle, devId, devLabel);
      return;
    }

    if (cur.insertInfo) {
      const { beforeId, afterId } = cur.insertInfo;
      const res = await api.reorder_note(cur.noteId, beforeId, afterId);
      if (res.ok) {
        await refreshNoteList();
      } else {
        notify(res.error || '排序失败', 'error');
      }
    }
  });

  window.addEventListener('pointercancel', cleanupDrag);
  window.addEventListener('blur', cleanupDrag);
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) cleanupDrag();
  });
  window.addEventListener('keydown', (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === 'Escape' && drag) cleanupDrag();
  });

  const sidebarEl = document.querySelector('.sidebar');
  if (sidebarEl) {
    let mdDragDepth = 0;
    const hasFiles = (e) => [...(e.dataTransfer?.types || [])].includes('Files');
    sidebarEl.addEventListener('dragenter', (e) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      mdDragDepth++;
      sidebarEl.classList.add('is-md-dragover');
    });
    sidebarEl.addEventListener('dragover', (e) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
    });
    sidebarEl.addEventListener('dragleave', (e) => {
      if (!hasFiles(e)) return;
      mdDragDepth = Math.max(0, mdDragDepth - 1);
      if (mdDragDepth === 0) sidebarEl.classList.remove('is-md-dragover');
    });
    sidebarEl.addEventListener('drop', async (e) => {
      mdDragDepth = 0;
      sidebarEl.classList.remove('is-md-dragover');
      const mdFiles = [...(e.dataTransfer?.files || [])].filter((f) => /\.(md|markdown|txt)$/i.test(f.name));
      if (!mdFiles.length) return;
      e.preventDefault();
      const nbId =
        state.filterView === 'notebook' && state.filterNotebookId
          ? state.filterNotebookId
          : state.config.notebooks[0]?.id || 'nb-default';
      let lastImportedId = null;
      for (const file of mdFiles) {
        const text = await file.text();
        const title = file.name.replace(/\.(md|markdown|txt)$/i, '').trim() || '导入笔记';
        const res = await api.import_markdown_note(title, text, nbId);
        if (res.ok && res.note) lastImportedId = res.note.id;
      }
      if (lastImportedId) {
        await refreshNoteList();
        await openNoteById(lastImportedId);
        notify('已导入', 'info');
      }
    });
  }
}


export {
  RELAY_DEPLOY_CMD,
  checkSyncInboxQuietly,
  copyToClipboard,
  detectSyncUriPurpose,
  getSyncCopyValue,
  handleDropShareNote,
  handlePulledNotes,
  hideShareDock,
  initSidebarDragAndShare,
  isQrSyncSession,
  openMatchAndShareModal,
  openNewNotebookModal,
  openQuickCaptureModal,
  openRelayInlineModal,
  openSyncModal,
  refreshPairedDevicesCache,
  renderHistoryDrawer,
  renderRelayDeployGuideHtml,
  renderShareDock,
  showShareDock,
  startInboxMonitor,
  toggleHistoryDrawer,
  updateInboxBadge,
};
