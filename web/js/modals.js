import api, { clearAssetCache } from './bridge.js';
import icons, { MODE_META } from './icons.js';
import { openPerspectiveCropModal } from './ocr_studio.js';
import {
  bindOcrSettingsControls,
  bindSettingsSyncRelayControls,
  renderOcrSettingGroupHtml,
} from './ocr_settings.js';
import { VOICE_ICON_SVG } from './editors/voice-editor.js';

export const TRAY_HIDE_ICON_SVG =
  '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3.5" y="4.5" width="17" height="15" rx="3.5"/><path d="M8 15.5h8"/></svg>';

let $ = (id) => document.getElementById(id);
let state = null;
let els = null;
let IS_MAC =
  /Mac|iPod|iPhone|iPad/.test((typeof navigator !== 'undefined' && navigator.platform) || '') ||
  (typeof document !== 'undefined' && document.documentElement?.dataset?.platform === 'macos');
let DEFAULT_DEVICE_LABEL = IS_MAC ? '润记 macOS' : '润记 Windows';
let lastImeEndTs = 0;
if (typeof window !== 'undefined') {
  window.addEventListener('compositionend', () => {
    lastImeEndTs = Date.now();
  }, true);
}
let escapeHtml = (s = '') => String(s);
let formatTime = (iso) => String(iso || '');
let notify = () => {};
let updateVaultStatusUI = () => {};
let syncNoteChromeVisibility = () => {};
let closePopovers = () => {};
let closeModals = () => {};
let openPopoverNear = () => {};
let flushPendingSave = async () => true;
let refreshNoteList = async () => {};
let openNoteById = async () => false;
let createNewNote = async () => {};
let createFromTemplate = async () => {};
let captureNoteSnapshotAsset = async () => null;
let enterWorkspace = async () => {};
let openSyncModal = async () => {};
let toggleHistoryDrawer = () => {};
let hideShareDock = () => {};
let updateInboxBadge = () => {};
let refreshPairedDevicesCache = async () => {};
let renderRelayDeployGuideHtml = () => '';
let copyToClipboard = async () => false;
let exportDiagnosticsReport = async () => {};
let relayDeployCmd = '';

export function bindModalsContext(ctx) {
  if (ctx.$) $ = ctx.$;
  state = ctx.state;
  els = ctx.els;
  if (typeof ctx.IS_MAC === 'boolean') IS_MAC = ctx.IS_MAC;
  if (ctx.DEFAULT_DEVICE_LABEL) DEFAULT_DEVICE_LABEL = ctx.DEFAULT_DEVICE_LABEL;
  escapeHtml = ctx.escapeHtml;
  formatTime = ctx.formatTime;
  notify = ctx.notify;
  updateVaultStatusUI = ctx.updateVaultStatusUI;
  syncNoteChromeVisibility = ctx.syncNoteChromeVisibility;
  closePopovers = ctx.closePopovers;
  closeModals = ctx.closeModals;
  openPopoverNear = ctx.openPopoverNear;
  flushPendingSave = ctx.flushPendingSave;
  refreshNoteList = ctx.refreshNoteList;
  openNoteById = ctx.openNoteById;
  createNewNote = ctx.createNewNote;
  createFromTemplate = ctx.createFromTemplate;
  captureNoteSnapshotAsset = ctx.captureNoteSnapshotAsset;
  enterWorkspace = ctx.enterWorkspace;
  openSyncModal = ctx.openSyncModal;
  toggleHistoryDrawer = ctx.toggleHistoryDrawer;
  hideShareDock = ctx.hideShareDock;
  updateInboxBadge = ctx.updateInboxBadge;
  refreshPairedDevicesCache = ctx.refreshPairedDevicesCache;
  renderRelayDeployGuideHtml = ctx.renderRelayDeployGuideHtml;
  copyToClipboard = ctx.copyToClipboard;
  if (ctx.exportDiagnosticsReport) exportDiagnosticsReport = ctx.exportDiagnosticsReport;
  relayDeployCmd = ctx.relayDeployCmd || '';
}

/* ==========================================================================
   密码解锁与异常重试界面
   ========================================================================== */
export function renderInitRetryScreen(errMsg = '初始化失败') {
  els.appShell.classList.add('hidden');
  els.authScreen.classList.remove('hidden');

  els.authCard.innerHTML = `
    <div class="auth-emblem">${icons.ui('logo', 32)}</div>
    <h1 class="auth-title" style="margin-bottom:14px;">润记</h1>
    <div class="auth-error">${escapeHtml(errMsg)}</div>
    <button id="btn-retry-init" class="btn btn-primary" type="button" style="width:100%;height:40px;margin-top:12px;">重试</button>
  `;

  $('btn-retry-init')?.addEventListener('click', async () => {
    const res = await api.init_vault('local', '');
    if (!res.ok) {
      renderInitRetryScreen(res.error || '初始化失败');
      return;
    }
    await enterWorkspace(res);
  });
}

export function renderUnlockScreen() {
  els.appShell.classList.add('hidden');
  els.authScreen.classList.remove('hidden');

  els.authCard.innerHTML = `
    <div class="auth-emblem">${icons.ui('lock', 28)}</div>
    <h1 class="auth-title" style="margin-bottom:20px;">解锁润记</h1>

    <form id="unlock-form" class="auth-form">
      ${renderPwdEyeInputHtml('ul-pwd', '输入密码', 'current-password')}
      <div id="ul-error" class="auth-error hidden"></div>
      <button type="submit" class="btn btn-primary" style="width:100%;height:40px;margin-top:4px;">解锁</button>
    </form>
  `;

  bindEyeToggles(els.authCard);
  const pwdInput = $('ul-pwd');
  const errEl = $('ul-error');

  $('unlock-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const pwd = pwdInput.value;
    if (!pwd) {
      showAuthError(errEl, '请输入密码');
      return;
    }
    const res = await api.unlock_vault(pwd);
    if (!res.ok) {
      showAuthError(errEl, res.error || '密码错误');
      pwdInput.select();
      return;
    }
    await enterWorkspace(res);
  });

  setTimeout(() => pwdInput?.focus(), 60);
}

export function showAuthError(errEl, msg) {
  errEl.textContent = msg;
  errEl.classList.remove('hidden');
  els.authCard.classList.remove('shake');
  void els.authCard.offsetWidth;
  els.authCard.classList.add('shake');
}

export function renderPwdEyeInputHtml(id, placeholder, autocomplete = 'current-password') {
  return `<div class="input-eye-wrap"><input id="${id}" class="run-input" type="password" placeholder="${placeholder}" autocomplete="${autocomplete}" /><button type="button" class="input-eye-btn" data-toggle-eye="${id}" tabindex="-1" title="显示/隐藏">${icons.ui('eye', 16)}</button></div>`;
}

export function bindEyeToggles(scopeEl) {
  scopeEl.querySelectorAll('[data-toggle-eye]').forEach((btn) => {
    btn.addEventListener('mousedown', (e) => e.preventDefault());
    btn.addEventListener('click', () => {
      const inp = scopeEl.querySelector(`#${btn.dataset.toggleEye}`);
      if (!inp) return;
      const show = inp.type === 'password';
      inp.type = show ? 'text' : 'password';
      btn.classList.toggle('is-visible', show);
      btn.innerHTML = icons.ui(show ? 'eyeOff' : 'eye', 16);
    });
  });
}

/* ==========================================================================
   弹窗：+新建、导出、Ctrl+K 搜索、图示嵌入选择器、设置与备份、速记、中继配置
   ========================================================================== */
export const TYPE_FILTER_LABELS = {
  all: '类型',
  text: '图文',
  sketch: '涂鸦',
  mindmap: '导图',
  topology: '拓扑',
  voice: '语音',
};

export function openTypeFilterPopover(anchorEl, onPicked) {
  const opts = [
    { type: 'all', label: '全部', icon: icons.ui('folder', 15) },
    { type: 'text', label: '图文', icon: icons.ui('text', 15) },
    { type: 'sketch', label: '涂鸦', icon: icons.ui('sketch', 15) },
    { type: 'mindmap', label: '导图', icon: icons.ui('mindmap', 15) },
    { type: 'topology', label: '拓扑', icon: icons.ui('topology', 15) },
    { type: 'voice', label: '语音', icon: VOICE_ICON_SVG },
  ];
  openPopoverNear(
    anchorEl,
    opts
      .map(
        (o) =>
          `<button class="menu-item${state.filterType === o.type ? ' active' : ''}" data-pick-type="${o.type}" type="button">${o.icon}<span>${o.label}</span></button>`
      )
      .join(''),
    (pop) => {
      pop.querySelectorAll('[data-pick-type]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const nextType = btn.dataset.pickType || 'all';
          closePopovers();
          onPicked?.(nextType);
        });
      });
    }
  );
}

export function openNewNotePopover() {
  const tplItems = state.templates.length
    ? `<div class="popover-section-label">模板</div>` +
      state.templates
        .map(
          (t) =>
            `<button class="menu-item" data-tpl="${escapeHtml(t.id)}">${icons.modeIcon(t.type, 15)}<span>${escapeHtml(t.name)}</span></button>`
        )
        .join('')
    : '';

  openPopoverNear(
    els.btnNewNote,
    `
      <div class="popover-section-label">新建</div>
      <div class="create-mode-grid">
        <button class="create-mode-card" data-create="text">${icons.ui('text', 18)}<strong>图文笔记</strong></button>
        <button class="create-mode-card" data-create="sketch">${icons.ui('sketch', 18)}<strong>涂鸦画板</strong></button>
        <button class="create-mode-card" data-create="mindmap">${icons.ui('mindmap', 18)}<strong>思维导图</strong></button>
        <button class="create-mode-card" data-create="topology">${icons.ui('topology', 18)}<strong>网络拓扑</strong></button>
        <button class="create-mode-card" data-create="voice">${VOICE_ICON_SVG}<strong>语音笔记</strong></button>
      </div>
      ${tplItems}
    `,
    (pop) => {
      pop.querySelectorAll('[data-create]').forEach((btn) =>
        btn.addEventListener('click', () => createNewNote(btn.dataset.create))
      );
      pop.querySelectorAll('[data-tpl]').forEach((btn) =>
        btn.addEventListener('click', () => createFromTemplate(btn.dataset.tpl))
      );
    }
  );
}

export function openExportPopover() {
  if (!state.activeNote || !state.activeEditor) {
    notify('请先选择笔记', 'warn');
    return;
  }
  const isVoice = state.activeNote.type === 'voice';
  const canMd =
    state.activeNote.type === 'text' ||
    state.activeNote.type === 'mindmap' ||
    state.activeNote.type === 'topology' ||
    isVoice;
  openPopoverNear(
    els.btnExportMenu,
    `
      <div class="popover-section-label">导出</div>
      <button class="menu-item" data-exp="pdf">${icons.ui('text', 15)}<span>导出 PDF</span></button>
      <button class="menu-item" data-exp="long-img">${icons.ui('image', 15)}<span>导出长图</span></button>
      ${!isVoice ? `<button class="menu-item" data-exp="png">${icons.ui('image', 15)}<span>PNG 图片</span></button>` : ''}
      ${!isVoice ? `<button class="menu-item" data-exp="svg">${icons.ui('sparkle', 15)}<span>SVG 矢量</span></button>` : ''}
      ${canMd ? `<button class="menu-item" data-exp="md">${icons.ui('text', 15)}<span>Markdown</span></button>` : ''}
    `,
    (pop) => {
      pop.querySelectorAll('[data-exp]').forEach((btn) => {
        btn.addEventListener('click', async () => {
          const targetNoteId = state.activeNote?.id;
          const targetEditor = state.activeEditor;
          if (!targetNoteId || !targetEditor) return;
          closePopovers();
          if (!(await flushPendingSave())) return;
          if (
            !state.status?.unlocked ||
            !state.activeNote ||
            state.activeNote.id !== targetNoteId ||
            state.activeEditor !== targetEditor
          ) {
            return;
          }
          const safeTitle = (state.activeNote.title || '润记导出').replace(/[\\/:*?"<>|]/g, '_');
          const fmt = btn.dataset.exp;
          try {
            if (fmt === 'pdf') {
              const snap = (await targetEditor.exportLongPNG?.()) || (await targetEditor.exportPNG?.()) || '';
              const res = await api.exportNotePdf(targetNoteId, snap);
              if (res?.ok) notify('已导出 PDF', 'info');
              else if (!res?.cancelled) notify(res?.error || '导出失败', 'error');
            } else if (fmt === 'long-img') {
              const snap = (await targetEditor.exportLongPNG?.()) || (await targetEditor.exportPNG?.()) || '';
              const res = await api.exportNoteLongImage(targetNoteId, snap);
              if (res?.ok) notify('已导出长图', 'info');
              else if (!res?.cancelled) notify(res?.error || '导出失败', 'error');
            } else if (fmt === 'png') {
              const dataUrl = await targetEditor.exportPNG?.();
              if (!dataUrl) return notify('暂不支持导出 PNG', 'warn');
              const res = await api.export_file(`${safeTitle}.png`, dataUrl, true);
              if (res.ok) notify('已导出 PNG', 'info');
              else if (!res.cancelled) notify(res.error || '导出失败', 'error');
            } else if (fmt === 'svg') {
              const svg = await targetEditor.exportSVG?.();
              if (!svg) return notify('暂不支持导出 SVG', 'warn');
              const res = await api.export_file(`${safeTitle}.svg`, svg, false);
              if (res.ok) notify('已导出 SVG', 'info');
              else if (!res.cancelled) notify(res.error || '导出失败', 'error');
            } else if (fmt === 'md') {
              const md = await targetEditor.exportMarkdown?.();
              if (!md) return notify('暂不支持导出 Markdown', 'warn');
              const res = await api.export_file(`${safeTitle}.md`, md, false);
              if (res.ok) notify('已导出 Markdown', 'info');
              else if (!res.cancelled) notify(res.error || '导出失败', 'error');
            }
          } catch (err) {
            console.error(err);
            notify('导出失败', 'error');
          }
        });
      });
    }
  );
}

export function openSearchModal() {
  closePopovers();
  closeModals();
  const backdrop = document.createElement('div');
  backdrop.className = 'modal-backdrop';
  backdrop.innerHTML = `
    <div class="modal-card search-modal-card">
      <div class="search-modal-input-wrap">
        ${icons.ui('search', 18)}
        <input id="sm-input" class="search-modal-input" type="text" placeholder="搜索笔记、节点、IP…" autocomplete="off" />
        <span class="kbd-chip">ESC</span>
      </div>
      <div id="sm-scope-bar" class="search-scope-bar">
        <button type="button" class="search-scope-pill active" data-scope="all">全部</button>
        <button type="button" class="search-scope-pill" data-scope="text">图文</button>
        <button type="button" class="search-scope-pill" data-scope="voice">语音</button>
        <button type="button" class="search-scope-pill" data-scope="attachment">附件</button>
        <button type="button" class="search-scope-pill" data-scope="ocr">图片</button>
        <button type="button" class="search-scope-pill" data-scope="image_semantic">搜图</button>
      </div>
      <div id="sm-results" class="search-results"></div>
    </div>
  `;
  els.modalRoot.appendChild(backdrop);

  const input = $('sm-input');
  const scopeBar = $('sm-scope-bar');
  const resultsEl = $('sm-results');
  let items = [];
  let selectedIdx = 0;
  let searchSeq = 0;
  let searchDebounce = null;
  let activeScope = 'all';

  state.activeModalCleanup = () => {
    searchSeq++;
    if (searchDebounce) {
      clearTimeout(searchDebounce);
      searchDebounce = null;
    }
  };

  const sourceBadgeLabel = (src) =>
    src === 'image_semantic' ? '画面' : src === 'attachment' ? '附件' : src === 'ocr' ? '图片' : src === 'voice' ? '语音' : '';

  const renderResults = () => {
    if (!backdrop.isConnected) return;
    if (!items.length) {
      resultsEl.innerHTML = `<div style="padding:24px;text-align:center;color:var(--text-muted);font-size:13px;">未找到匹配的笔记</div>`;
      return;
    }
    resultsEl.innerHTML = items
      .map((r, i) => {
        const srcBadge = sourceBadgeLabel(r.matchSource);
        return `
          <button class="search-result-item${i === selectedIdx ? ' selected' : ''}" data-idx="${i}">
            <span class="note-type-dot type-${escapeHtml(r.type)}">${r.type === 'voice' ? VOICE_ICON_SVG : icons.modeIcon(r.type, 13)}</span>
            <div style="flex:1;min-width:0;">
              <div style="display:flex;align-items:center;gap:6px;">
                <span style="font-size:13.5px;font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(r.title || '无标题')}</span>
                ${srcBadge ? `<span class="ocr-badge">${srcBadge}</span>` : ''}
              </div>
              <div class="search-result-snippet">${escapeHtml(r.snippet || r.excerpt || MODE_META[r.type]?.label || '')}</div>
            </div>
            <span style="font-size:11px;color:var(--text-muted);">${formatTime(r.updatedAt)}</span>
          </button>
        `;
      })
      .join('');
    resultsEl.querySelectorAll('.search-result-item').forEach((btn) => {
      btn.addEventListener('click', () => {
        const picked = items[Number(btn.dataset.idx)];
        closeModals();
        if (picked) openNoteById(picked.id);
      });
    });
  };

  const runSearch = async (q) => {
    const seq = ++searchSeq;
    const res = await api.searchNotes(q, activeScope);
    if (seq !== searchSeq || !backdrop.isConnected || !state.status?.unlocked) return;
    items = res.ok && Array.isArray(res.results) ? res.results : [];
    selectedIdx = 0;
    renderResults();
  };

  scopeBar?.querySelectorAll('[data-scope]').forEach((pill) => {
    pill.addEventListener('click', () => {
      const nextScope = pill.dataset.scope || 'all';
      if (nextScope === activeScope) {
        input?.focus();
        return;
      }
      activeScope = nextScope;
      scopeBar.querySelectorAll('[data-scope]').forEach((p) => {
        p.classList.toggle('active', p.dataset.scope === activeScope);
      });
      if (searchDebounce) {
        clearTimeout(searchDebounce);
        searchDebounce = null;
      }
      runSearch(input.value);
      input?.focus();
    });
  });

  input.addEventListener('input', (e) => {
    if (e.isComposing) return;
    if (searchDebounce) clearTimeout(searchDebounce);
    searchDebounce = setTimeout(() => {
      searchDebounce = null;
      runSearch(input.value);
    }, 60);
  });
  input.addEventListener('compositionend', () => {
    lastImeEndTs = Date.now();
    if (searchDebounce) {
      clearTimeout(searchDebounce);
      searchDebounce = null;
    }
    runSearch(input.value);
  });
  input.addEventListener('keydown', (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      if (!items.length) return;
      selectedIdx = Math.min(items.length - 1, selectedIdx + 1);
      renderResults();
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      if (!items.length) return;
      selectedIdx = Math.max(0, selectedIdx - 1);
      renderResults();
    } else if (e.key === 'Enter' && items[selectedIdx]) {
      if (Date.now() - lastImeEndTs < 35) return;
      e.preventDefault();
      const picked = items[selectedIdx];
      closeModals();
      openNoteById(picked.id);
    }
  });
  backdrop.addEventListener('click', (e) => {
    if (e.target === backdrop) closeModals();
  });

  runSearch('');
  setTimeout(() => input?.focus(), 40);
}

export async function openEmbedPickerModal(onPick) {
  closeModals();
  const hostNoteId = state.activeNote?.id || '';
  const res = await api.list_notes({ trashed: false });
  if (!state.status?.unlocked || (hostNoteId && state.activeNote?.id !== hostNoteId)) return;
  const candidates = (res.ok ? res.notes : []).filter(
    (n) => !n.noteLocked && (n.type === 'sketch' || n.type === 'mindmap' || n.type === 'topology')
  );

  const backdrop = document.createElement('div');
  backdrop.className = 'modal-backdrop';
  backdrop.innerHTML = `
    <div class="modal-card">
      <div class="modal-header">
        <h2 class="modal-title">插入图示</h2>
        <button class="icon-btn" id="emb-close">${icons.ui('close', 16)}</button>
      </div>
      <div class="modal-body">
        ${
          candidates.length
            ? candidates
                .map(
                  (c) => `
              <button class="search-result-item" data-pick="${escapeHtml(c.id)}">
                <span class="note-type-dot type-${escapeHtml(c.type)}">${icons.modeIcon(c.type, 14)}</span>
                <div style="flex:1;min-width:0;">
                  <div style="font-size:13.5px;font-weight:500;">${escapeHtml(c.title)}</div>
                  <div class="search-result-snippet">${MODE_META[c.type]?.label || ''} · 更新于 ${formatTime(c.updatedAt)}</div>
                </div>
              </button>
            `
                )
                .join('')
            : `<div style="padding:24px;text-align:center;color:var(--text-muted);font-size:13px;">暂无可插入的图示</div>`
        }
      </div>
    </div>
  `;
  els.modalRoot.appendChild(backdrop);

  backdrop.querySelector('#emb-close').addEventListener('click', closeModals);
  backdrop.addEventListener('click', (e) => {
    if (e.target === backdrop) closeModals();
  });
  backdrop.querySelectorAll('[data-pick]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const id = btn.dataset.pick;
      closeModals();
      notify('正在生成快照…', 'info');
      const embedMeta = await captureNoteSnapshotAsset(id);
      if (!state.status?.unlocked || (hostNoteId && state.activeNote?.id !== hostNoteId)) return;
      if (embedMeta) onPick(embedMeta);
    });
  });
}

export function openSettingsModal(focusPassword = false) {
  closePopovers();
  closeModals();
  const isProtected = state.status?.authMode === 'password';

  const backdrop = document.createElement('div');
  backdrop.className = 'modal-backdrop';
  backdrop.innerHTML = `
    <div class="modal-card">
      <div class="modal-header">
        <h2 class="modal-title">${focusPassword && !isProtected ? '设置密码' : '设置'}</h2>
        <button class="icon-btn" id="set-close">${icons.ui('close', 16)}</button>
      </div>
      <div class="modal-body">
        <div class="setting-group">
          <div class="setting-group-title">${icons.ui('shield', 15)}<span>${isProtected ? '修改密码' : '设置密码'}</span></div>
          <form id="pwd-change-form" style="display:flex;flex-direction:column;gap:9px;">
            ${
              isProtected
                ? renderPwdEyeInputHtml('set-cur-pwd', '当前密码', 'current-password')
                : ''
            }
            ${renderPwdEyeInputHtml('set-new-pwd', isProtected ? '新密码' : '设置密码', 'new-password')}
            ${renderPwdEyeInputHtml('set-new-pwd2', isProtected ? '确认新密码' : '确认密码', 'new-password')}
            <div id="set-pwd-err" class="auth-error hidden"></div>
            <div style="display:flex;gap:8px;align-items:center;">
              <button type="submit" class="btn btn-primary btn-sm">${isProtected ? '保存密码' : '开启密码'}</button>
              ${isProtected ? `<button id="btn-remove-pwd" type="button" class="btn btn-soft btn-sm">关闭密码</button>` : ''}
            </div>
          </form>
        </div>

        <div class="setting-group">
          <div class="setting-group-title">${icons.ui('lock', 15)}<span>常规</span></div>
          <div class="setting-row">
            <span>自动锁屏</span>
            <select id="set-idle-lock" class="run-select" ${isProtected ? '' : 'disabled title="需先开启密码"'}>
              <option value="0">关闭</option>
              <option value="1">1 分钟</option>
              <option value="5">5 分钟</option>
              <option value="15">15 分钟</option>
              <option value="30">30 分钟</option>
            </select>
          </div>
          <div class="setting-row">
            <span>最小化时锁屏</span>
            <label class="run-switch">
              <input id="set-min-lock" type="checkbox" ${isProtected ? '' : 'disabled title="需先开启密码"'} />
              <span class="run-switch-track"></span>
            </label>
          </div>
          <div class="setting-row">
            <span>${IS_MAC ? '关闭时最小化到菜单栏' : '关闭时最小化到托盘'}</span>
            <label class="run-switch">
              <input id="set-tray-min" type="checkbox" />
              <span class="run-switch-track"></span>
            </label>
          </div>
          <div class="setting-row">
            <span>速记快捷键</span>
            <div style="display:inline-flex;align-items:center;gap:6px;">
              <button id="btn-set-hotkey-altspace" class="btn btn-soft btn-sm" type="button">Alt+Space</button>
              <select id="set-tray-hotkey" class="run-select">
                <option value="Alt+Space">${IS_MAC ? '⌥Space' : 'Alt+Space'}</option>
                <option value="Ctrl+Alt+N">${IS_MAC ? '⌃⌥N' : 'Ctrl+Alt+N'}</option>
                <option value="Alt+Shift+N">${IS_MAC ? '⌥⇧N' : 'Alt+Shift+N'}</option>
                <option value="Ctrl+Shift+Space">${IS_MAC ? '⌃⇧Space' : 'Ctrl+Shift+Space'}</option>
                ${IS_MAC ? '<option value="Cmd+Shift+Space">⌘⇧Space</option>' : ''}
              </select>
            </div>
          </div>
        </div>

        ${renderOcrSettingGroupHtml(state.ocrConfig, escapeHtml)}

        <div class="setting-group">
          <div class="setting-group-title">${icons.ui('backup', 15)}<span>同步与备份</span></div>
          <div id="set-sync-relay-box" class="set-relay-box"></div>
          <div style="display:flex;flex-wrap:wrap;gap:8px;">
            <button id="btn-set-sync" class="btn btn-soft btn-sm" type="button">多端同步</button>
            <button id="btn-export-bak" class="btn btn-soft btn-sm" type="button">导出备份</button>
            <button id="btn-restore-bak" class="btn btn-soft btn-sm" type="button">恢复备份</button>
            <button id="btn-open-datadir" class="btn btn-soft btn-sm" type="button">打开数据目录</button>
            <button id="btn-export-diag" class="btn btn-soft btn-sm" type="button">导出诊断</button>
          </div>
        </div>

        <div class="setting-group">
          <div class="setting-group-title" style="justify-content:space-between;">
            <span style="display:inline-flex;align-items:center;gap:7px;">${icons.ui('backup', 15)}<span>本地快照</span></span>
            <button id="btn-create-snap" class="btn btn-soft btn-sm" type="button">创建快照</button>
          </div>
          <div id="set-local-snapshots" class="local-snap-list">
            <div class="local-snap-empty">暂无快照</div>
          </div>
        </div>
      </div>
    </div>
  `;
  els.modalRoot.appendChild(backdrop);

  const idleSelect = $('set-idle-lock');
  const minLockToggle = $('set-min-lock');
  const trayMinToggle = $('set-tray-min');
  const trayHotkeySelect = $('set-tray-hotkey');
  idleSelect.value = isProtected ? String(state.config.idleLockMin ?? 0) : '0';
  minLockToggle.checked = isProtected && Boolean(state.config.lockOnMinimize);
  trayMinToggle.checked = state.config.minimizeToTray !== false;
  const curHotkey = state.config.quickCaptureHotkey || 'Ctrl+Alt+N';
  if (![...trayHotkeySelect.options].some((o) => o.value === curHotkey)) {
    const customOpt = document.createElement('option');
    customOpt.value = curHotkey;
    customOpt.textContent = curHotkey;
    trayHotkeySelect.appendChild(customOpt);
  }
  trayHotkeySelect.value = curHotkey;

  const saveTrayCfg = async () => {
    const minTray = trayMinToggle.checked;
    const hotkey = trayHotkeySelect.value;
    const res = await api.update_tray_settings(minTray, hotkey);
    if (res.ok) {
      state.config.minimizeToTray = Boolean(res.minimizeToTray);
      state.config.quickCaptureHotkey = res.quickCaptureHotkey || hotkey;
      notify('已保存', 'info');
    } else {
      notify(res.error || '保存失败', 'error');
    }
  };
  trayMinToggle.addEventListener('change', saveTrayCfg);
  trayHotkeySelect.addEventListener('change', saveTrayCfg);
  $('btn-set-hotkey-altspace')?.addEventListener('click', () => {
    trayHotkeySelect.value = 'Alt+Space';
    saveTrayCfg();
  });
  $('btn-set-sync').addEventListener('click', () => openSyncModal());
  bindEyeToggles(backdrop);

  bindSettingsSyncRelayControls({
    $,
    escapeHtml,
    notify,
    defaultDeviceLabel: DEFAULT_DEVICE_LABEL,
    renderRelayDeployGuideHtml,
    relayDeployCmd,
  });
  bindOcrSettingsControls({ $, state, escapeHtml, notify });

  idleSelect.addEventListener('change', async () => {
    if (state.status?.authMode !== 'password') {
      idleSelect.value = '0';
      return;
    }
    state.config.idleLockMin = Number(idleSelect.value);
    await api.save_config({ idleLockMin: state.config.idleLockMin });
    notify('已保存', 'info');
  });

  minLockToggle.addEventListener('change', async () => {
    if (state.status?.authMode !== 'password') {
      minLockToggle.checked = false;
      return;
    }
    state.config.lockOnMinimize = minLockToggle.checked;
    await api.save_config({ lockOnMinimize: state.config.lockOnMinimize });
    notify('已保存', 'info');
  });

  $('pwd-change-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const cur = $('set-cur-pwd')?.value || '';
    const p1 = $('set-new-pwd').value;
    const p2 = $('set-new-pwd2').value;
    const errEl = $('set-pwd-err');
    errEl.classList.add('hidden');
    if (p1.length < 4) {
      errEl.textContent = '密码至少 4 位';
      errEl.classList.remove('hidden');
      return;
    }
    if (p1 !== p2) {
      errEl.textContent = '两次密码不一致';
      errEl.classList.remove('hidden');
      return;
    }
    const res = await api.set_or_change_password(cur, p1);
    if (!res.ok) {
      errEl.textContent = res.error || '保存失败';
      errEl.classList.remove('hidden');
      return;
    }
    state.status = res.status || state.status;
    updateVaultStatusUI();
    closeModals();
    notify(isProtected ? '密码已更新' : '已开启密码', 'info');
  });

  $('btn-remove-pwd')?.addEventListener('click', async () => {
    const cur = $('set-cur-pwd')?.value || '';
    const errEl = $('set-pwd-err');
    errEl.classList.add('hidden');
    if (!cur) {
      errEl.textContent = '请输入当前密码';
      errEl.classList.remove('hidden');
      $('set-cur-pwd')?.focus();
      return;
    }
    const res = await api.remove_password(cur);
    if (!res.ok) {
      errEl.textContent = res.error || '当前密码不正确';
      errEl.classList.remove('hidden');
      return;
    }
    state.status = res.status || { ...state.status, authMode: 'local' };
    state.config.idleLockMin = 0;
    state.config.lockOnMinimize = false;
    updateVaultStatusUI();
    closeModals();
    notify('已关闭密码', 'info');
  });

  const applyRestoredVaultState = async (res, okLabel = '已恢复备份') => {
    if (state.saveTimer) {
      clearTimeout(state.saveTimer);
      state.saveTimer = null;
    }
    state.pendingSave = false;
    state.openSeq++;
    window.dispatchEvent(new CustomEvent('runnote:note-switched'));
    toggleHistoryDrawer(false);
    hideShareDock();
    if (state.inboxInterval) {
      clearInterval(state.inboxInterval);
      state.inboxInterval = null;
    }
    updateInboxBadge(0);
    state.pairedDevices = [];
    const prevEditor = state.activeEditor;
    state.activeEditor = null;
    state.activeNote = null;
    if (prevEditor?.destroy) {
      try {
        prevEditor.destroy();
      } catch {}
    }
    state.returnContext = null;
    state.notes = [];
    syncNoteChromeVisibility(false);
    els.noteList.innerHTML = '';
    els.editorMount.innerHTML = '';
    closePopovers();
    closeModals();
    clearAssetCache();
    state.status = res.status || (await api.get_vault_status());
    if (res.needsUnlock || !state.status.unlocked) {
      renderUnlockScreen();
      notify('已恢复，请解锁', 'info');
    } else {
      await enterWorkspace(res);
      notify(okLabel, 'info');
    }
  };

  const formatSnapRowLabel = (s) => {
    const dt = new Date(s.createdAt || '');
    const pad = (n) => String(n).padStart(2, '0');
    const timeStr = Number.isNaN(dt.getTime())
      ? String(s.createdAt || '').slice(0, 16).replace('T', ' ')
      : `${dt.getFullYear()}-${pad(dt.getMonth() + 1)}-${pad(dt.getDate())} ${pad(dt.getHours())}:${pad(dt.getMinutes())}`;
    const bytes = Math.max(0, Number(s.sizeBytes) || 0);
    const sizeStr =
      bytes >= 1024 * 1024
        ? `${(bytes / (1024 * 1024)).toFixed(1)} MB`
        : `${Math.max(1, Math.round(bytes / 1024))} KB`;
    return `${timeStr} · ${sizeStr}`;
  };

  const snapListEl = $('set-local-snapshots');
  const renderSnapshotsList = (snaps = []) => {
    if (!snapListEl || !backdrop.isConnected) return;
    if (!Array.isArray(snaps) || !snaps.length) {
      snapListEl.innerHTML = `<div class="local-snap-empty">暂无快照</div>`;
      return;
    }
    snapListEl.innerHTML = snaps
      .slice(0, 5)
      .map(
        (s) => `
        <div class="local-snap-row">
          <span class="local-snap-meta">${escapeHtml(formatSnapRowLabel(s))}</span>
          <div class="local-snap-actions">
            <button type="button" class="btn btn-soft btn-sm" data-restore-snap="${escapeHtml(s.id)}">恢复</button>
            <button type="button" class="btn btn-ghost btn-sm" data-del-snap="${escapeHtml(s.id)}">删除</button>
          </div>
        </div>
      `
      )
      .join('');
  };

  api.listLocalSnapshots().then((res) => {
    if (res?.ok) renderSnapshotsList(res.snapshots || []);
  });

  $('btn-create-snap')?.addEventListener('click', async (ev) => {
    const btn = ev.currentTarget;
    if (btn) btn.disabled = true;
    try {
      if (!(await flushPendingSave())) return;
      const res = await api.createLocalSnapshot();
      if (res?.ok) {
        renderSnapshotsList(res.snapshots || []);
        notify('已创建快照', 'info');
      } else {
        notify(res?.error || '创建失败', 'error');
      }
    } finally {
      if (btn) btn.disabled = false;
    }
  });

  snapListEl?.addEventListener('click', async (ev) => {
    const restoreBtn = ev.target.closest('[data-restore-snap]');
    if (restoreBtn) {
      if (state.restoringBackup) return;
      const sid = restoreBtn.dataset.restoreSnap || '';
      if (!sid || !(await flushPendingSave())) return;
      state.restoringBackup = true;
      let res;
      try {
        res = await api.restoreLocalSnapshot(sid);
      } finally {
        state.restoringBackup = false;
      }
      if (!res?.ok) {
        notify(res?.error || '恢复失败', 'error');
        return;
      }
      await applyRestoredVaultState(res, '已恢复快照');
      return;
    }
    const delBtn = ev.target.closest('[data-del-snap]');
    if (delBtn) {
      const sid = delBtn.dataset.delSnap || '';
      if (!sid) return;
      const res = await api.deleteLocalSnapshot(sid);
      if (res?.ok) {
        renderSnapshotsList(res.snapshots || []);
        notify('已删除', 'info');
      } else {
        notify(res?.error || '删除失败', 'error');
      }
    }
  });

  $('btn-export-bak').addEventListener('click', async () => {
    if (!(await flushPendingSave())) return;
    const res = await api.export_backup();
    if (res.ok) notify('已导出备份', 'info');
    else if (!res.cancelled) notify(res.error || '导出失败', 'error');
  });

  $('btn-restore-bak').addEventListener('click', async () => {
    if (state.restoringBackup) return;
    if (!(await flushPendingSave())) return;
    if (state.saveTimer) {
      clearTimeout(state.saveTimer);
      state.saveTimer = null;
    }
    state.restoringBackup = true;
    let res;
    try {
      res = await api.restore_backup();
    } finally {
      state.restoringBackup = false;
    }
    if (!res?.ok) {
      if (!res?.cancelled) notify(res?.error || '恢复失败', 'error');
      return;
    }
    await applyRestoredVaultState(res, '已恢复备份');
  });

  $('btn-open-datadir').addEventListener('click', async () => {
    const res = await api.open_data_dir();
    if (!res.ok) notify(res.error || '无法打开目录', 'error');
  });

  $('btn-export-diag')?.addEventListener('click', () => {
    exportDiagnosticsReport();
  });

  $('set-close').addEventListener('click', closeModals);
  backdrop.addEventListener('click', (e) => {
    if (e.target === backdrop) closeModals();
  });

  if (focusPassword) {
    setTimeout(() => ($('set-cur-pwd') || $('set-new-pwd'))?.focus(), 50);
  }
}

export function openQuickCaptureModal() {
  if (!state) return;
  if (!state.status?.unlocked) {
    state.pendingQuickCapture = true;
    setTimeout(() => ($('ul-pwd') || $('wl-pwd'))?.focus(), 40);
    return;
  }
  closePopovers();
  closeModals();

  const backdrop = document.createElement('div');
  backdrop.className = 'modal-backdrop';
  backdrop.innerHTML = `
    <div class="modal-card quick-capture-card">
      <div class="modal-header">
        <div style="display:flex;align-items:center;gap:7px;">
          ${icons.ui('zap', 16)}
          <h2 class="modal-title">速记</h2>
          <span id="qc-ocr-pill" class="qc-status-pill hidden">识别中…</span>
          <button id="qc-crop-btn" class="ocr-rectify-pill hidden" type="button">区域矫正</button>
        </div>
        <button class="icon-btn" id="qc-close">${icons.ui('close', 16)}</button>
      </div>
      <div class="modal-body" style="gap:10px;">
        <textarea id="qc-text" class="quick-capture-textarea" placeholder="随手记…" spellcheck="false"></textarea>
        <div id="qc-thumbs" class="qc-modal-thumbs hidden"></div>
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
          <div style="display:inline-flex;align-items:center;gap:6px;flex-wrap:wrap;">
            <button id="qc-clipboard" class="btn btn-soft btn-sm qc-modal-pill" type="button">剪贴板</button>
            <button id="qc-record" class="btn btn-soft btn-sm qc-modal-pill" type="button"><span id="qc-rec-label">录音</span></button>
            <button id="qc-daily" class="btn btn-soft btn-sm qc-modal-pill" type="button" aria-pressed="false">今日汇总</button>
          </div>
          <button id="qc-save" class="btn btn-primary btn-sm" type="button">保存</button>
        </div>
      </div>
    </div>
  `;
  els.modalRoot.appendChild(backdrop);

  const textEl = $('qc-text');
  const thumbsEl = $('qc-thumbs');
  const dailyBtn = $('qc-daily');
  const recBtn = $('qc-record');
  const recLabelEl = $('qc-rec-label');
  const cropBtn = $('qc-crop-btn');
  const saveBtn = $('qc-save');

  let qcImages = [];
  let qcAudio = null;
  let appendToDaily = false;
  let submitting = false;
  let mediaStream = null;
  let recorder = null;
  let recChunks = [];
  let recMime = 'audio/webm';
  let recStartTs = 0;
  let recTimer = null;

  const formatSec = (ms) => {
    const s = Math.max(0, Math.round((Number(ms) || 0) / 1000));
    return `${String(Math.floor(s / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`;
  };

  const blobToDataUrl = (blob) =>
    new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result || ''));
      reader.onerror = reject;
      reader.readAsDataURL(blob);
    });

  const stopRec = async (discard = false) => {
    if (recTimer) {
      clearInterval(recTimer);
      recTimer = null;
    }
    const cur = recorder;
    const chunks = recChunks;
    const mime = recMime;
    const durMs = Math.max(500, Date.now() - recStartTs);
    recorder = null;
    recChunks = [];
    recBtn?.classList.remove('recording');
    if (recLabelEl) recLabelEl.textContent = '录音';
    if (cur) {
      const blob = await new Promise((resolve) => {
        cur.onstop = () => resolve(new Blob(chunks, { type: mime }));
        try {
          if (cur.state !== 'inactive') cur.stop();
          else resolve(new Blob(chunks, { type: mime }));
        } catch {
          resolve(new Blob(chunks, { type: mime }));
        }
      });
      if (mediaStream) {
        mediaStream.getTracks().forEach((t) => t.stop());
        mediaStream = null;
      }
      if (!discard && blob.size > 0 && backdrop.isConnected) {
        const durl = await blobToDataUrl(blob);
        if (durl.startsWith('data:')) {
          qcAudio = { dataUrl: durl, mime, durationMs: durMs };
          renderThumbs();
        }
      }
    } else if (mediaStream) {
      mediaStream.getTracks().forEach((t) => t.stop());
      mediaStream = null;
    }
  };

  state.activeModalCleanup = () => {
    stopRec(true);
  };

  const renderThumbs = () => {
    if (!thumbsEl) return;
    cropBtn?.classList.toggle('hidden', qcImages.length !== 1);
    if (!qcImages.length && !qcAudio) {
      thumbsEl.classList.add('hidden');
      thumbsEl.innerHTML = '';
      return;
    }
    thumbsEl.classList.remove('hidden');
    const imgsHtml = qcImages
      .map(
        (u, idx) =>
          `<div class="qc-modal-thumb"><img src="${u}" alt="" /><button type="button" data-del-qc-img="${idx}">×</button></div>`
      )
      .join('');
    const audioHtml = qcAudio
      ? `<div class="qc-modal-audio-chip">${VOICE_ICON_SVG}<span>${formatSec(qcAudio.durationMs)}</span><button type="button" data-del-qc-audio="1">×</button></div>`
      : '';
    thumbsEl.innerHTML = imgsHtml + audioHtml;
  };

  const addImage = (dataUrl) => {
    if (!dataUrl || !dataUrl.startsWith('data:image/')) return;
    if (qcImages.length >= 12) return notify('图片已达上限', 'warn');
    qcImages.push(dataUrl);
    renderThumbs();
  };

  const insertAtCursor = (str) => {
    if (!textEl || !str) return;
    const s = textEl.selectionStart ?? textEl.value.length;
    const e = textEl.selectionEnd ?? textEl.value.length;
    textEl.value = textEl.value.slice(0, s) + str + textEl.value.slice(e);
    textEl.selectionStart = textEl.selectionEnd = s + str.length;
    textEl.focus();
  };

  thumbsEl?.addEventListener('click', (e) => {
    const delImg = e.target.closest('[data-del-qc-img]');
    if (delImg) {
      const idx = Number(delImg.dataset.delQcImg);
      if (Number.isInteger(idx) && idx >= 0 && idx < qcImages.length) {
        qcImages.splice(idx, 1);
        renderThumbs();
      }
      return;
    }
    if (e.target.closest('[data-del-qc-audio]')) {
      qcAudio = null;
      renderThumbs();
    }
  });

  cropBtn?.addEventListener('click', () => {
    if (qcImages.length !== 1) return;
    openPerspectiveCropModal({
      dataUrl: qcImages[0],
      canReplaceAsset: false,
      onNotify: notify,
      onConfirm: async ({ dataUrl: warpedUrl }) => {
        if (!backdrop.isConnected || !state.status?.unlocked || !warpedUrl) return;
        qcImages[0] = warpedUrl;
        renderThumbs();
      },
    });
  });

  $('qc-clipboard')?.addEventListener('click', async () => {
    const res = await api.quick_capture_read_clipboard();
    if (!backdrop.isConnected) return;
    if (res?.ok) {
      if (res.kind === 'image' && res.dataUrl) {
        addImage(res.dataUrl);
        textEl?.focus();
        return;
      }
      if (res.kind === 'text' && res.text) {
        insertAtCursor(res.text);
        return;
      }
    } else if (!api.isDesktop() && navigator.clipboard?.readText) {
      try {
        const txt = await navigator.clipboard.readText();
        if (txt) {
          insertAtCursor(txt);
          return;
        }
      } catch {}
    }
    notify('剪贴板为空', 'info');
  });

  recBtn?.addEventListener('click', async () => {
    if (recorder) {
      await stopRec(false);
      return;
    }
    if (!navigator.mediaDevices?.getUserMedia) return notify('麦克风不可用', 'error');
    try {
      mediaStream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
      });
    } catch {
      return notify('麦克风不可用', 'error');
    }
    if (!backdrop.isConnected) {
      mediaStream.getTracks().forEach((t) => t.stop());
      mediaStream = null;
      return;
    }
    recChunks = [];
    recStartTs = Date.now();
    const candidates = ['audio/mp4', 'audio/webm;codecs=opus', 'audio/webm'];
    const sup = typeof MediaRecorder?.isTypeSupported === 'function' ? candidates.find((m) => MediaRecorder.isTypeSupported(m)) : '';
    recorder = sup ? new MediaRecorder(mediaStream, { mimeType: sup, audioBitsPerSecond: 32000 }) : new MediaRecorder(mediaStream);
    recMime = (recorder.mimeType && recorder.mimeType.split(';')[0]) || 'audio/webm';
    recorder.ondataavailable = (ev) => {
      if (ev.data && ev.data.size > 0) recChunks.push(ev.data);
    };
    recorder.start(500);
    recBtn.classList.add('recording');
    if (recLabelEl) recLabelEl.textContent = '00:00';
    recTimer = setInterval(() => {
      if (recLabelEl && recorder) recLabelEl.textContent = formatSec(Date.now() - recStartTs);
    }, 250);
  });

  dailyBtn?.addEventListener('click', () => {
    appendToDaily = !appendToDaily;
    dailyBtn.classList.toggle('active', appendToDaily);
    dailyBtn.setAttribute('aria-pressed', appendToDaily ? 'true' : 'false');
    textEl?.focus();
  });

  const submitCapture = async () => {
    if (submitting) return;
    submitting = true;
    if (saveBtn) saveBtn.disabled = true;
    try {
      if (recorder) await stopRec(false);
      const text = (textEl?.value || '').trim();
      if (!text && !qcImages.length && !qcAudio) {
        notify('请输入内容', 'warn');
        textEl?.focus();
        return;
      }
      const res = await api.quick_capture_submit({
        text,
        images: [...qcImages],
        audioDataUrl: qcAudio?.dataUrl || '',
        audioMime: qcAudio?.mime || '',
        audioDurationMs: qcAudio?.durationMs || 0,
        appendToDaily,
      });
      if (!res?.ok) {
        if (res?.code === 'LOCKED' || res?.code === 'VAULT_LOCKED') {
          state.pendingQuickCapture = true;
          closeModals();
          renderUnlockScreen();
        } else {
          notify(res?.error || '保存失败', 'error');
        }
        return;
      }
      const changedId = res.note?.id || '';
      closeModals();
      await refreshNoteList();
      if (res.appended && changedId && state.activeNote?.id === changedId && !state.pendingSave) {
        await openNoteById(changedId);
      }
      notify('已保存', 'info');
    } finally {
      submitting = false;
      if (saveBtn) saveBtn.disabled = false;
    }
  };

  $('qc-close').addEventListener('click', closeModals);
  saveBtn?.addEventListener('click', submitCapture);
  textEl.addEventListener('keydown', (e) => {
    if (e.isComposing || e.keyCode === 229 || Date.now() - lastImeEndTs < 35) return;
    const mod = IS_MAC ? (e.metaKey && !e.ctrlKey) : (e.ctrlKey && !e.metaKey);
    if (mod && e.key === 'Enter') {
      e.preventDefault();
      submitCapture();
    }
  });

  textEl.addEventListener('paste', async (e) => {
    const items = e.clipboardData?.items;
    if (!items) return;
    for (const item of items) {
      const f = item.kind === 'file' ? item.getAsFile() : null;
      const isPdf = Boolean(f && (f.type === 'application/pdf' || /\.pdf$/i.test(f.name || '')));
      if (item.type && item.type.startsWith('image/')) {
        e.preventDefault();
        const file = f || item.getAsFile();
        if (!file) continue;
        if (file.size > 15 * 1024 * 1024) {
          notify('文件体积过大', 'error');
          continue;
        }
        try {
          const dataUrl = await blobToDataUrl(file);
          if (backdrop.isConnected) addImage(dataUrl);
        } catch {}
      } else if (isPdf && f) {
        e.preventDefault();
        if (f.size > 15 * 1024 * 1024) {
          notify('文件体积过大', 'error');
          return;
        }
        const ocrPill = $('qc-ocr-pill');
        ocrPill?.classList.remove('hidden');
        try {
          const dataUrl = await blobToDataUrl(f);
          const res = await api.ocr_recognize_data_url(dataUrl, null, false, 'markdown');
          if (backdrop.isConnected && res.ok && res.text) {
            insertAtCursor(res.text);
          } else if (backdrop.isConnected) {
            notify(res.error || '未识别到文字', 'warn');
          }
        } finally {
          ocrPill?.classList.add('hidden');
        }
      }
    }
  });
  backdrop.addEventListener('click', (e) => {
    if (e.target === backdrop) closeModals();
  });

  setTimeout(() => textEl?.focus(), 40);
}

export function openRelayInlineModal(noteTitle, onSaved) {
  closeModals();
  const backdrop = document.createElement('div');
  backdrop.className = 'modal-backdrop';
  backdrop.innerHTML = `
    <div class="modal-card" style="max-width:540px;">
      <div class="modal-header">
        <h2 class="modal-title">配置中继</h2>
        <button class="icon-btn" id="rly-close">${icons.ui('close', 16)}</button>
      </div>
      <div class="modal-body" style="gap:12px;">
        <span class="pending-note-pill">${icons.ui('send', 13)}<span>待发送：${escapeHtml(noteTitle || '无标题')}</span></span>
        <input id="rly-label" class="run-input" type="text" placeholder="本机名称" value="${escapeHtml(DEFAULT_DEVICE_LABEL)}" autocomplete="off" />
        <input id="rly-uri" class="run-input" type="text" placeholder="粘贴中继链接" autocomplete="off" />
        <div style="display:flex;justify-content:flex-end;gap:8px;">
          <button id="rly-cancel" class="btn btn-soft btn-sm" type="button">取消</button>
          <button id="rly-save" class="btn btn-primary btn-sm" type="button">保存并继续</button>
        </div>
        ${renderRelayDeployGuideHtml('btn-rly-copy-cmd')}
      </div>
    </div>
  `;
  els.modalRoot.appendChild(backdrop);

  $('rly-close').addEventListener('click', closeModals);
  $('rly-cancel').addEventListener('click', closeModals);
  $('btn-rly-copy-cmd')?.addEventListener('click', () => {
    copyToClipboard(relayDeployCmd, '已复制命令');
  });
  backdrop.addEventListener('click', (e) => {
    if (e.target === backdrop) closeModals();
  });
  $('rly-save').addEventListener('click', async () => {
    const uri = $('rly-uri')?.value.trim() || '';
    const label = $('rly-label')?.value.trim() || DEFAULT_DEVICE_LABEL;
    if (!uri) return notify('请粘贴中继链接', 'warn');
    if (!/synctool:\/\/relay/i.test(uri)) return notify('中继链接无效', 'warn');
    const res = await api.sync_configure_relay(uri, label);
    if (!res.ok) return notify(res.error || '配置失败', 'error');
    closeModals();
    await refreshPairedDevicesCache();
    if (onSaved) onSaved();
  });
  setTimeout(() => $('rly-uri')?.focus(), 40);
}
