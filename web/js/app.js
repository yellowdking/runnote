/**
 * 润记 (RunNote) — 主应用控制器 (App Shell, Security Lifecycle, 4-Mode Mounting)
 */

import api, { clearAssetCache } from './bridge.js';
import icons, { MODE_META } from './icons.js';
import {
  RELAY_DEPLOY_CMD,
  bindSyncAppContext,
  checkSyncInboxQuietly,
  copyToClipboard,
  hideShareDock,
  initSidebarDragAndShare,
  openNewNotebookModal,
  openQuickCaptureModal,
  openSyncModal,
  refreshPairedDevicesCache,
  renderHistoryDrawer,
  renderRelayDeployGuideHtml,
  startInboxMonitor,
  toggleHistoryDrawer,
  updateInboxBadge,
} from './sync_modal.js';

const EDITOR_MODULES = {
  text: './editors/text-editor.js',
  sketch: './editors/sketch-editor.js',
  mindmap: './editors/mindmap-editor.js',
  topology: './editors/topology-editor.js',
};

const state = {
  status: null,
  config: {
    theme: 'light',
    idleLockMin: 15,
    sidebarCollapsed: false,
    minimizeToTray: false,
    quickCaptureHotkey: 'Ctrl+Alt+N',
    notebooks: [{ id: 'nb-default', name: '默认笔记本', color: 'jade' }],
    lastNoteId: null,
  },
  notes: [],
  templates: [],
  activeNote: null,
  activeEditor: null,
  filterType: 'all',
  filterView: 'all', // 'all' | 'favorite' | 'trash' | 'notebook'
  filterNotebookId: null,
  returnContext: null, // { fromNoteId, fromTitle }
  saveTimer: null,
  pendingSave: false,
  historyOpen: false,
  pendingQuickCapture: false,
  ocrConfig: { host: '', port: 18620, autoIndex: true, configured: false },
  inboxCount: 0,
  inboxInterval: null,
  pairedDevices: [],
  justDraggedTs: 0,
  activeModalCleanup: null,
  lastActivityTs: Date.now(),
  idleInterval: null,
  idleBound: false,
  openSeq: 0,
};

/* ---------- DOM 引用 ---------- */
const $ = (id) => document.getElementById(id);
const els = {
  authScreen: $('auth-screen'),
  authCard: $('auth-card'),
  appShell: $('app-shell'),
  btnToggleSidebar: $('btn-toggle-sidebar'),
  brandMark: $('brand-mark'),
  btnReturnSource: $('btn-return-source'),
  titleInput: $('note-title-input'),
  modeBadge: $('note-mode-badge'),
  saveStatusPill: $('save-status-pill'),
  saveStatusText: $('save-status-text'),
  btnOpenSync: $('btn-open-sync'),
  iconSyncSlot: $('icon-sync-slot'),
  syncInboxBadge: $('sync-inbox-badge'),
  btnToggleHistory: $('btn-toggle-history'),
  btnThemeToggle: $('btn-theme-toggle'),
  btnExportMenu: $('btn-export-menu'),
  btnQuickLock: $('btn-quick-lock'),
  btnOpenSettings: $('btn-open-settings'),
  btnOpenSearch: $('btn-open-search'),
  iconSearchSlot: $('icon-search-slot'),
  btnNewNote: $('btn-new-note'),
  typeFilterBar: $('type-filter-bar'),
  navSection: $('nav-section'),
  noteList: $('note-list'),
  btnVaultStatus: $('btn-vault-status'),
  vaultDot: $('vault-dot'),
  vaultStatusLabel: $('vault-status-label'),
  noteMetaBar: $('note-meta-bar'),
  notebookSelect: $('note-notebook-select'),
  tagsList: $('note-tags-list'),
  tagInput: $('note-tag-input'),
  btnNotePushSync: $('btn-note-push-sync'),
  btnNoteAutoPush: $('btn-note-autopush'),
  btnNotePin: $('btn-note-pin'),
  btnNoteFav: $('btn-note-fav'),
  btnNoteDup: $('btn-note-dup'),
  btnNoteTrash: $('btn-note-trash'),
  editorMount: $('editor-mount'),
  historyDrawer: $('history-drawer'),
  shareDock: $('share-dock'),
  popoverRoot: $('popover-root'),
  modalRoot: $('modal-root'),
  toastContainer: $('toast-container'),
};

function escapeHtml(s = '') {
  return String(s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function formatTime(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  const now = new Date();
  const diff = (now - d) / 1000;
  if (diff < 60) return '刚刚';
  if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`;
  if (d.toDateString() === now.toDateString()) {
    return d.toTimeString().slice(0, 5);
  }
  return `${d.getMonth() + 1}/${d.getDate()}`;
}

function passwordStrength(pwd = '') {
  if (!pwd) return { score: 0, label: '' };
  let score = 0;
  if (pwd.length >= 4) score++;
  if (pwd.length >= 8) score++;
  if (/[A-Z]/.test(pwd) && /[a-z]/.test(pwd) || /\d/.test(pwd) && /[a-zA-Z]/.test(pwd)) score++;
  if (/[^a-zA-Z0-9]/.test(pwd) || pwd.length >= 12) score++;
  const labels = ['', '偏弱', '适中', '良好', '很强'];
  return { score: Math.min(4, Math.max(1, score)), label: labels[Math.min(4, Math.max(1, score))] };
}

/* ---------- Toast 温和胶囊通知 ---------- */
export function notify(message, kind = 'info') {
  const pill = document.createElement('div');
  pill.className = `toast-pill ${kind}`;
  pill.innerHTML = `<span class="toast-dot"></span><span>${escapeHtml(message)}</span>`;
  els.toastContainer.appendChild(pill);
  setTimeout(() => {
    pill.style.opacity = '0';
    pill.style.transform = 'translateY(-6px)';
    pill.style.transition = 'all 200ms ease';
    setTimeout(() => pill.remove(), 220);
  }, 2400);
}

/* ---------- 主题与 Win11 DWM 同步 ---------- */
function applyTheme(theme, persist = false) {
  const next = theme === 'dark' ? 'dark' : 'light';
  state.config.theme = next;
  document.documentElement.setAttribute('data-theme', next);
  els.btnThemeToggle.innerHTML = icons.ui(next === 'dark' ? 'sun' : 'moon', 16);
  els.btnThemeToggle.title = next === 'dark' ? '切换为「羊脂青瓷」浅色主题' : '切换为「墨玉微光」深色主题';
  api.set_window_theme(next);
  if (state.activeEditor?.setTheme) {
    state.activeEditor.setTheme(next);
  }
  if (persist && state.status?.unlocked) {
    api.save_config({ theme: next });
  }
}

/* ---------- 弹出菜单工具 ---------- */
function closePopovers() {
  els.popoverRoot.innerHTML = '';
}

function closeModals() {
  if (typeof state.activeModalCleanup === 'function') {
    try {
      state.activeModalCleanup();
    } catch {}
    state.activeModalCleanup = null;
  }
  els.modalRoot.innerHTML = '';
}

function openPopoverNear(anchorEl, html, onBind) {
  closePopovers();
  const rect = anchorEl.getBoundingClientRect();
  const pop = document.createElement('div');
  pop.className = 'popover-menu';
  pop.innerHTML = html;
  els.popoverRoot.appendChild(pop);

  const pw = pop.offsetWidth || 240;
  const ph = pop.offsetHeight || 220;
  const left = Math.max(12, Math.min(window.innerWidth - pw - 12, rect.left));
  const top = rect.bottom + ph + 12 < window.innerHeight ? rect.bottom + 8 : Math.max(12, rect.top - ph - 8);
  pop.style.left = `${left}px`;
  pop.style.top = `${top}px`;

  if (onBind) onBind(pop);
}

/* ==========================================================================
   温润首次引导 & 密码解锁界面
   ========================================================================== */
function renderWelcomeScreen() {
  els.appShell.classList.add('hidden');
  els.authScreen.classList.remove('hidden');

  els.authCard.innerHTML = `
    <div class="auth-emblem">${icons.ui('logo', 32)}</div>
    <h1 class="auth-title" style="margin-bottom:20px;">润记</h1>

    <form id="welcome-form" class="auth-form">
      <div class="input-eye-wrap">
        <input id="wl-pwd" class="run-input" type="password" placeholder="设置密码" autocomplete="new-password" />
        <button type="button" class="input-eye-btn" data-toggle-eye="wl-pwd" title="显示/隐藏">${icons.ui('eye', 16)}</button>
      </div>
      <div class="strength-row" id="wl-strength">
        <span class="strength-seg"></span>
        <span class="strength-seg"></span>
        <span class="strength-seg"></span>
        <span class="strength-seg"></span>
        <span class="strength-label"></span>
      </div>
      <div class="input-eye-wrap">
        <input id="wl-pwd2" class="run-input" type="password" placeholder="确认密码" autocomplete="new-password" />
        <button type="button" class="input-eye-btn" data-toggle-eye="wl-pwd2" title="显示/隐藏">${icons.ui('eye', 16)}</button>
      </div>
      <div id="wl-error" class="auth-error hidden"></div>
      <button type="submit" class="btn btn-primary" style="width:100%;height:40px;margin-top:4px;">设置密码</button>
    </form>

    <button id="btn-skip-password" class="auth-secondary-action" type="button">暂不设置</button>
  `;

  bindEyeToggles(els.authCard);
  const pwdInput = $('wl-pwd');
  const pwd2Input = $('wl-pwd2');
  const errEl = $('wl-error');
  const strRow = $('wl-strength');

  pwdInput.addEventListener('input', () => {
    const { score, label } = passwordStrength(pwdInput.value);
    const segs = strRow.querySelectorAll('.strength-seg');
    segs.forEach((seg, idx) => {
      seg.className = `strength-seg${idx < score ? ` s${score}` : ''}`;
    });
    strRow.querySelector('.strength-label').textContent = label;
    errEl.classList.add('hidden');
  });

  $('welcome-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const p1 = pwdInput.value;
    const p2 = pwd2Input.value;
    if (p1.length < 4) {
      showAuthError(errEl, '密码至少 4 位');
      return;
    }
    if (p1 !== p2) {
      showAuthError(errEl, '两次密码不一致');
      return;
    }
    const res = await api.init_vault('password', p1);
    if (!res.ok) {
      showAuthError(errEl, res.error || '初始化失败');
      return;
    }
    await enterWorkspace(res);
  });

  $('btn-skip-password').addEventListener('click', async () => {
    const res = await api.init_vault('local', '');
    if (!res.ok) {
      showAuthError(errEl, res.error || '初始化失败');
      return;
    }
    await enterWorkspace(res);
  });

  setTimeout(() => pwdInput.focus(), 60);
}

function renderUnlockScreen() {
  els.appShell.classList.add('hidden');
  els.authScreen.classList.remove('hidden');

  els.authCard.innerHTML = `
    <div class="auth-emblem">${icons.ui('lock', 28)}</div>
    <h1 class="auth-title" style="margin-bottom:20px;">解锁润记</h1>

    <form id="unlock-form" class="auth-form">
      <div class="input-eye-wrap">
        <input id="ul-pwd" class="run-input" type="password" placeholder="输入密码" autocomplete="current-password" />
        <button type="button" class="input-eye-btn" data-toggle-eye="ul-pwd" title="显示/隐藏">${icons.ui('eye', 16)}</button>
      </div>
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

  setTimeout(() => pwdInput.focus(), 60);
}

function showAuthError(errEl, msg) {
  errEl.textContent = msg;
  errEl.classList.remove('hidden');
  els.authCard.classList.remove('shake');
  void els.authCard.offsetWidth;
  els.authCard.classList.add('shake');
}

function bindEyeToggles(scopeEl) {
  scopeEl.querySelectorAll('[data-toggle-eye]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const inp = scopeEl.querySelector(`#${btn.dataset.toggleEye}`);
      if (!inp) return;
      const show = inp.type === 'password';
      inp.type = show ? 'text' : 'password';
      btn.innerHTML = icons.ui(show ? 'eyeOff' : 'eye', 16);
    });
  });
}

/* ==========================================================================
   进入主工作区 & 侧栏渲染
   ========================================================================== */
async function enterWorkspace(bundle) {
  state.status = bundle.status || (await api.get_vault_status());
  if (bundle.config) {
    state.config = { ...state.config, ...bundle.config };
  } else {
    const cfgRes = await api.get_config();
    if (cfgRes.ok && cfgRes.config) state.config = { ...state.config, ...cfgRes.config };
  }

  applyTheme(state.config.theme || 'light', false);
  els.appShell.classList.toggle('focus-mode', Boolean(state.config.sidebarCollapsed));
  updateVaultStatusUI();

  els.authScreen.classList.add('hidden');
  els.appShell.classList.remove('hidden');

  const tplRes = await api.get_templates();
  if (tplRes.ok && Array.isArray(tplRes.templates)) {
    state.templates = tplRes.templates;
  }
  const ocrRes = await api.ocr_get_config();
  if (ocrRes.ok) {
    state.ocrConfig = {
      host: ocrRes.host || '',
      port: Number(ocrRes.port || 18620),
      autoIndex: ocrRes.autoIndex !== false,
      configured: Boolean(ocrRes.configured || ocrRes.host),
    };
  }

  await refreshNoteList();
  renderNavSection();
  startIdleMonitor();
  startInboxMonitor();
  refreshPairedDevicesCache();

  // 打开上次阅读笔记或第一篇笔记
  const targetId =
    (state.config.lastNoteId && state.notes.some((n) => n.id === state.config.lastNoteId)
      ? state.config.lastNoteId
      : state.notes[0]?.id) || null;
  if (targetId) {
    await openNoteById(targetId);
  } else {
    renderEmptyStage();
  }

  if (state.pendingQuickCapture) {
    state.pendingQuickCapture = false;
    openQuickCaptureModal();
  }
}

function updateVaultStatusUI() {
  const isProtected = state.status?.authMode === 'password';
  els.vaultDot.className = `vault-dot ${isProtected ? 'protected' : 'local'}`;
  els.vaultStatusLabel.textContent = isProtected ? '已加密' : '未设密码';
  els.btnQuickLock.innerHTML = icons.ui(isProtected ? 'lock' : 'unlock', 16);
  els.btnQuickLock.title = isProtected ? '锁屏 (Ctrl+L)' : '设置密码';
}

async function refreshNoteList() {
  const filters = {
    trashed: state.filterView === 'trash',
  };
  if (state.filterType !== 'all') filters.type = state.filterType;
  if (state.filterView === 'favorite') filters.favorite = true;
  if (state.filterView === 'notebook' && state.filterNotebookId) {
    filters.notebookId = state.filterNotebookId;
  }

  const res = await api.list_notes(filters);
  if (res.ok && Array.isArray(res.notes)) {
    state.notes = res.notes.sort((a, b) => {
      if (Boolean(a.pinned) !== Boolean(b.pinned)) return a.pinned ? -1 : 1;
      const sa = typeof a.sortOrder === 'number' ? a.sortOrder : null;
      const sb = typeof b.sortOrder === 'number' ? b.sortOrder : null;
      if (sa !== null && sb !== null && sa !== sb) return sa - sb;
      return String(b.updatedAt || '').localeCompare(String(a.updatedAt || ''));
    });
  }
  renderNoteList();
}

function renderNavSection() {
  const notebooks = state.config.notebooks || [];
  const chips = [
    `<button class="nav-chip${state.filterView === 'all' ? ' active' : ''}" data-view="all">${icons.ui('folder', 12)}<span>全部</span></button>`,
    `<button class="nav-chip${state.filterView === 'favorite' ? ' active' : ''}" data-view="favorite">${icons.ui('star', 12)}<span>星标</span></button>`,
    ...notebooks.map(
      (nb) =>
        `<button class="nav-chip${state.filterView === 'notebook' && state.filterNotebookId === nb.id ? ' active' : ''}" data-view="notebook" data-nb="${escapeHtml(nb.id)}"><span>${escapeHtml(nb.name)}</span></button>`
    ),
    `<button class="nav-chip${state.filterView === 'trash' ? ' active' : ''}" data-view="trash">${icons.ui('trash', 12)}<span>回收站</span></button>`,
    `<button class="nav-chip" data-action="add-notebook" title="新建笔记本">${icons.ui('plus', 12)}</button>`,
  ];
  els.navSection.innerHTML = chips.join('');

  // 同步顶部笔记本选择器
  els.notebookSelect.innerHTML = notebooks
    .map((nb) => `<option value="${escapeHtml(nb.id)}">${escapeHtml(nb.name)}</option>`)
    .join('');
  if (state.activeNote?.notebookId) {
    els.notebookSelect.value = state.activeNote.notebookId;
  }
}

function renderNoteList() {
  if (!state.notes.length) {
    els.noteList.innerHTML = `
      <div class="empty-state" style="padding:36px 14px;">
        <div style="font-size:12.5px;color:var(--text-muted);">${
          state.filterView === 'trash' ? '回收站空空如也' : '暂无符合条件的笔记'
        }</div>
      </div>
    `;
    return;
  }

  els.noteList.innerHTML = state.notes
    .map((n) => {
      const isActive = state.activeNote?.id === n.id;
      const tagsHtml = (n.tags || [])
        .slice(0, 2)
        .map((t) => `<span class="mini-tag">#${escapeHtml(t)}</span>`)
        .join('');
      const badges = `${n.pinned ? icons.ui('pin', 12) : ''}${n.favorite ? icons.ui('starFilled', 12) : ''}`;
      const syncDot =
        n.syncBadge === 'dirty'
          ? `<span class="note-sync-dot dirty" title="待同步">${icons.ui('sync', 11)}</span>`
          : n.syncBadge === 'synced'
          ? `<span class="note-sync-dot synced" title="已同步">${icons.ui('sync', 11)}</span>`
          : '';
      const quickActions = n.trashed
        ? `<button class="icon-btn" data-card-act="restore" title="还原">${icons.ui('restore', 13)}</button>
           <button class="icon-btn" data-card-act="purge" title="彻底删除">${icons.ui('trash', 13)}</button>`
        : `<button class="icon-btn" data-card-act="pin" title="${n.pinned ? '取消置顶' : '置顶'}">${icons.ui('pin', 13)}</button>
           <button class="icon-btn" data-card-act="fav" title="${n.favorite ? '取消星标' : '星标'}">${icons.ui(n.favorite ? 'starFilled' : 'star', 13)}</button>
           <button class="icon-btn" data-card-act="trash" title="移入回收站">${icons.ui('trash', 13)}</button>`;

      return `
        <div class="note-card${isActive ? ' active' : ''}" data-note-id="${escapeHtml(n.id)}" data-pinned="${n.pinned ? '1' : '0'}">
          <div class="note-card-header">
            <span class="note-type-dot type-${escapeHtml(n.type)}">${icons.modeIcon(n.type, 13)}</span>
            <span class="note-card-title">${escapeHtml(n.title || '无标题笔记')}</span>
            ${badges ? `<span class="note-card-badges">${badges}</span>` : ''}
          </div>
          <div class="note-card-meta">
            <span class="note-card-tags">${tagsHtml || MODE_META[n.type]?.label || ''}</span>
            <span style="display:inline-flex;align-items:center;gap:4px;">${syncDot}<span>${formatTime(n.updatedAt)}</span></span>
          </div>
          <div class="note-card-actions">${quickActions}</div>
        </div>
      `;
    })
    .join('');
}

/* ==========================================================================
   笔记加载、四模式挂载与自动加密保存
   ========================================================================== */
async function flushPendingSave() {
  if (state.saveTimer) {
    clearTimeout(state.saveTimer);
    state.saveTimer = null;
  }
  if (!state.pendingSave || !state.activeNote) return;
  state.pendingSave = false;
  if (state.activeEditor?.getContent) {
    state.activeNote.content = state.activeEditor.getContent();
  }
  setSaveStatus('saving');
  const res = await api.save_note(state.activeNote);
  if (res.ok) {
    state.activeNote.updatedAt = res.updatedAt || new Date().toISOString();
    setSaveStatus('saved');
    // 更新侧栏摘要而不打断滚动
    const idx = state.notes.findIndex((n) => n.id === state.activeNote.id);
    if (idx >= 0 && res.summary) {
      state.notes[idx] = { ...state.notes[idx], ...res.summary };
      renderNoteList();
    }
    if (state.historyOpen) {
      renderHistoryDrawer();
    }
  } else {
    setSaveStatus('error');
    notify(res.error || '保存失败', 'error');
  }
}

function scheduleSave() {
  state.pendingSave = true;
  setSaveStatus('saving');
  if (state.saveTimer) clearTimeout(state.saveTimer);
  state.saveTimer = setTimeout(() => {
    flushPendingSave();
  }, 600);
}

function setSaveStatus(status) {
  els.saveStatusPill.classList.toggle('saving', status === 'saving');
  if (status === 'saving') {
    els.saveStatusText.textContent = '保存中…';
  } else if (status === 'error') {
    els.saveStatusText.textContent = '保存失败';
  } else {
    els.saveStatusText.textContent = '已保存';
  }
}

async function openNoteById(noteId, jumpMeta = null) {
  if (!noteId) return;
  const mySeq = ++state.openSeq;
  await flushPendingSave();
  if (mySeq !== state.openSeq) return;

  const res = await api.get_note(noteId);
  if (mySeq !== state.openSeq) return;
  if (!res.ok || !res.note) {
    notify(res.error || '无法打开该笔记', 'error');
    return;
  }

  // 管理跨图示跳转返回胶囊
  if (jumpMeta && jumpMeta.fromNoteId && jumpMeta.fromNoteId !== noteId) {
    state.returnContext = jumpMeta;
  } else if (!jumpMeta) {
    state.returnContext = null;
  }
  updateReturnPill();

  if (state.activeEditor?.destroy) {
    try {
      state.activeEditor.destroy();
    } catch (e) {
      console.warn('Editor destroy warning:', e);
    }
  }
  state.activeEditor = null;
  state.activeNote = res.note;
  state.config.lastNoteId = res.note.id;
  api.save_config({ lastNoteId: res.note.id });

  // 更新顶栏 & 元数据栏
  els.titleInput.value = res.note.title || '';
  const meta = MODE_META[res.note.type] || MODE_META.text;
  els.modeBadge.innerHTML = `${icons.ui(meta.icon, 13)}<span>${meta.label}</span>`;
  els.modeBadge.classList.remove('hidden');
  els.noteMetaBar.classList.remove('hidden');
  renderNoteMetaBar();
  renderNoteList();

  // 动态挂载对应模式编辑器
  els.editorMount.innerHTML = '';
  const modulePath = EDITOR_MODULES[res.note.type] || EDITOR_MODULES.text;
  try {
    const mod = await import(modulePath);
    if (mySeq !== state.openSeq || state.activeNote?.id !== res.note.id) return;
    const ctx = buildEditorContext(res.note.id);
    const inst = mod.createEditor(els.editorMount, structuredClone(res.note), ctx);
    if (mySeq !== state.openSeq || state.activeNote?.id !== res.note.id) {
      try {
        inst?.destroy?.();
      } catch {}
      return;
    }
    state.activeEditor = inst;
    setSaveStatus('saved');
    if (state.historyOpen) {
      renderHistoryDrawer();
    }
  } catch (err) {
    if (mySeq !== state.openSeq) return;
    console.error('Failed to mount editor:', modulePath, err);
    els.editorMount.innerHTML = `
      <div class="empty-state">
        <div class="empty-state-icon">${icons.modeIcon(res.note.type, 26)}</div>
        <div>编辑器模块暂不可用</div>
      </div>
    `;
  }
}

function buildEditorContext(noteId) {
  return {
    api,
    theme: state.config.theme || 'light',
    icons,
    onChange(newContent) {
      if (!state.activeNote || state.activeNote.id !== noteId) return;
      state.activeNote.content = newContent;
      scheduleSave();
    },
    onNotify: notify,
    onOpenNote(targetId, jumpMeta) {
      openNoteById(targetId, jumpMeta);
    },
    onRequestInsertEmbed(callback) {
      openEmbedPickerModal(callback);
    },
    async onRefreshEmbed(embed) {
      return await captureNoteSnapshotAsset(embed.sourceNoteId);
    },
    async onSaveAsset(dataUrl, mime = 'image/png') {
      return await api.save_asset(dataUrl, mime);
    },
    async getAssetUrl(assetId) {
      return await api.getAssetUrl(assetId);
    },
    ocrAutoIndex() {
      return Boolean(state.ocrConfig?.configured && state.ocrConfig?.autoIndex);
    },
    async onCreateTextFromOcr(title, text) {
      const paras = String(text || '')
        .split(/\r?\n/)
        .map((l) => `<p>${escapeHtml(l) || '<br>'}</p>`)
        .join('');
      const res = await api.create_note({
        type: 'text',
        title: title || '识字笔记',
        notebookId: state.activeNote?.notebookId || state.config.notebooks[0]?.id || 'nb-default',
        content: { html: paras || '<p><br></p>', embeds: [] },
      });
      if (res.ok && res.note) {
        await refreshNoteList();
        await openNoteById(res.note.id);
        notify('已新建图文', 'info');
      }
    },
  };
}

/** 离屏渲染指定画板/导图/拓扑笔记并生成加密快照资产 */
async function captureNoteSnapshotAsset(sourceNoteId) {
  const res = await api.get_note(sourceNoteId);
  if (!res.ok || !res.note) return null;
  const srcNote = res.note;
  const modPath = EDITOR_MODULES[srcNote.type];
  if (!modPath) return null;

  const offscreen = document.createElement('div');
  offscreen.style.cssText = 'position:fixed;left:-9999px;top:-9999px;width:820px;height:520px;opacity:0;pointer-events:none;';
  document.body.appendChild(offscreen);
  let inst = null;
  try {
    const mod = await import(modPath);
    inst = mod.createEditor(offscreen, structuredClone(srcNote), {
      api,
      theme: state.config.theme || 'light',
      icons,
      onChange() {},
      onNotify() {},
      onOpenNote() {},
      onSaveAsset: (d, m) => api.save_asset(d, m),
      getAssetUrl: (id) => api.getAssetUrl(id),
    });
    await new Promise((r) => setTimeout(r, 90));
    const pngDataUrl = await (inst.captureSnapshot ? inst.captureSnapshot() : inst.exportPNG?.());
    let assetId = '';
    if (pngDataUrl) {
      const saved = await api.save_asset(pngDataUrl, 'image/png');
      if (saved.ok) assetId = saved.assetId;
    }
    return {
      sourceNoteId: srcNote.id,
      assetId,
      title: srcNote.title || MODE_META[srcNote.type]?.label || '未命名图示',
      type: srcNote.type,
      updatedAt: new Date().toISOString(),
    };
  } catch (err) {
    console.warn('Snapshot capture fallback:', err);
    return {
      sourceNoteId: srcNote.id,
      assetId: '',
      title: srcNote.title || '图示卡片',
      type: srcNote.type,
    };
  } finally {
    try {
      inst?.destroy?.();
    } catch {}
    offscreen.remove();
  }
}

function updateReturnPill() {
  if (state.returnContext) {
    els.btnReturnSource.innerHTML = `${icons.ui('back', 13)}<span>返回「${escapeHtml(state.returnContext.fromTitle || '原笔记')}」</span>`;
    els.btnReturnSource.classList.remove('hidden');
  } else {
    els.btnReturnSource.classList.add('hidden');
  }
}

function renderNoteMetaBar() {
  const n = state.activeNote;
  if (!n) return;
  const notebooks = state.config.notebooks || [];
  const validNb = notebooks.some((nb) => nb.id === n.notebookId)
    ? n.notebookId
    : notebooks[0]?.id || 'nb-default';
  els.notebookSelect.value = validNb;
  els.tagsList.innerHTML = (n.tags || [])
    .map(
      (t) =>
        `<span class="tag-chip-removable">#${escapeHtml(t)}<button type="button" data-del-tag="${escapeHtml(t)}" title="移除标签">×</button></span>`
    )
    .join('');

  const isTrashed = Boolean(n.trashed);
  els.btnNotePin.classList.toggle('hidden', isTrashed);
  els.btnNoteFav.classList.toggle('hidden', isTrashed);
  els.btnNoteDup.classList.toggle('hidden', isTrashed);
  els.btnNotePin.classList.toggle('active', Boolean(n.pinned));
  els.btnNoteFav.classList.toggle('active', Boolean(n.favorite));
  els.btnNoteFav.innerHTML = icons.ui(n.favorite ? 'starFilled' : 'star', 15);
  els.btnNoteTrash.innerHTML = icons.ui(isTrashed ? 'restore' : 'trash', 15);
  els.btnNoteTrash.title = isTrashed ? '还原' : '移入回收站';

  const summary = state.notes.find((x) => x.id === n.id);
  const peersMap = n.syncMeta?.peers || {};
  const peerList = Object.values(peersMap);
  const hasSyncPeers = peerList.length > 0 || (summary && summary.syncBadge && summary.syncBadge !== 'none');
  if (hasSyncPeers && !isTrashed) {
    const isDirty = summary?.syncBadge === 'dirty';
    const autoPushOn = peerList.some((p) => Boolean(p?.autoPush));
    els.btnNotePushSync.classList.remove('hidden');
    els.btnNotePushSync.classList.toggle('dirty', isDirty);
    els.btnNotePushSync.innerHTML = `${icons.ui('sync', 12)}<span>${isDirty ? '待同步' : '同步'}</span>`;
    els.btnNoteAutoPush.classList.remove('hidden');
    els.btnNoteAutoPush.classList.toggle('active', autoPushOn);
    els.btnNoteAutoPush.textContent = autoPushOn ? '自动同步中' : '自动同步';
  } else {
    els.btnNotePushSync.classList.add('hidden');
    els.btnNoteAutoPush.classList.add('hidden');
  }
}

function renderEmptyStage() {
  if (state.activeEditor?.destroy) state.activeEditor.destroy();
  state.activeEditor = null;
  state.activeNote = null;
  els.titleInput.value = '';
  els.modeBadge.classList.add('hidden');
  els.noteMetaBar.classList.add('hidden');
  els.editorMount.innerHTML = `
    <div class="empty-state">
      <div class="empty-state-icon">${icons.ui('logo', 28)}</div>
      <div style="font-size:15px;font-weight:600;color:var(--text-primary);">选择或新建笔记</div>
      <button id="empty-create-btn" class="btn btn-primary btn-sm" style="margin-top:6px;">+ 新建</button>
    </div>
  `;
  els.editorMount.querySelector('#empty-create-btn')?.addEventListener('click', () => createNewNote('text'));
}

async function createNewNote(type) {
  closePopovers();
  const titles = {
    text: '新建图文笔记',
    sketch: '新建涂鸦画板',
    mindmap: '新建思维导图',
    topology: '新建网络拓扑图',
  };
  const notebookId =
    state.filterView === 'notebook' && state.filterNotebookId
      ? state.filterNotebookId
      : state.config.notebooks[0]?.id || 'nb-default';

  const res = await api.create_note({
    type,
    title: titles[type] || '新建笔记',
    notebookId,
  });
  if (!res.ok || !res.note) {
    notify(res.error || '创建失败', 'error');
    return;
  }
  if (state.filterView === 'trash') state.filterView = 'all';
  if (state.filterType !== 'all' && state.filterType !== type) state.filterType = 'all';
  syncFilterPills();
  await refreshNoteList();
  await openNoteById(res.note.id);
  els.titleInput.focus();
  els.titleInput.select();
}

async function createFromTemplate(templateId) {
  closePopovers();
  const notebookId =
    state.filterView === 'notebook' && state.filterNotebookId
      ? state.filterNotebookId
      : state.config.notebooks[0]?.id || 'nb-default';
  const res = await api.create_from_template(templateId, notebookId);
  if (!res.ok || !res.note) {
    notify(res.error || '模板创建失败', 'error');
    return;
  }
  state.filterView = 'all';
  state.filterType = 'all';
  syncFilterPills();
  await refreshNoteList();
  await openNoteById(res.note.id);
  notify(`已从模板创建「${res.note.title}」`, 'info');
}

function syncFilterPills() {
  els.typeFilterBar.querySelectorAll('.filter-pill').forEach((btn) => {
    btn.classList.toggle('active', btn.dataset.type === state.filterType);
  });
  renderNavSection();
}

/* ==========================================================================
   弹窗：+新建、导出、Ctrl+K 搜索、图示嵌入选择器、设置与备份
   ========================================================================== */
function openNewNotePopover() {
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

function openExportPopover() {
  if (!state.activeNote || !state.activeEditor) {
    notify('请先选择笔记', 'warn');
    return;
  }
  const canMd = state.activeNote.type === 'text' || state.activeNote.type === 'mindmap' || state.activeNote.type === 'topology';
  openPopoverNear(
    els.btnExportMenu,
    `
      <div class="popover-section-label">导出</div>
      <button class="menu-item" data-exp="png">${icons.ui('image', 15)}<span>PNG 图片</span></button>
      <button class="menu-item" data-exp="svg">${icons.ui('sparkle', 15)}<span>SVG 矢量</span></button>
      ${canMd ? `<button class="menu-item" data-exp="md">${icons.ui('text', 15)}<span>Markdown</span></button>` : ''}
    `,
    (pop) => {
      pop.querySelectorAll('[data-exp]').forEach((btn) => {
        btn.addEventListener('click', async () => {
          closePopovers();
          await flushPendingSave();
          const safeTitle = (state.activeNote.title || '润记导出').replace(/[\\/:*?"<>|]/g, '_');
          const fmt = btn.dataset.exp;
          try {
            if (fmt === 'png') {
              const dataUrl = await state.activeEditor.exportPNG?.();
              if (!dataUrl) return notify('暂不支持导出 PNG', 'warn');
              const res = await api.export_file(`${safeTitle}.png`, dataUrl, true);
              if (res.ok) notify('已导出 PNG', 'info');
              else if (!res.cancelled) notify(res.error || '导出失败', 'error');
            } else if (fmt === 'svg') {
              const svg = await state.activeEditor.exportSVG?.();
              if (!svg) return notify('暂不支持导出 SVG', 'warn');
              const res = await api.export_file(`${safeTitle}.svg`, svg, false);
              if (res.ok) notify('已导出 SVG', 'info');
              else if (!res.cancelled) notify(res.error || '导出失败', 'error');
            } else if (fmt === 'md') {
              const md = await state.activeEditor.exportMarkdown?.();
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

function openSearchModal() {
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
      <div id="sm-results" class="search-results"></div>
    </div>
  `;
  els.modalRoot.appendChild(backdrop);

  const input = $('sm-input');
  const resultsEl = $('sm-results');
  let items = [];
  let selectedIdx = 0;

  const renderResults = () => {
    if (!items.length) {
      resultsEl.innerHTML = `<div style="padding:24px;text-align:center;color:var(--text-muted);font-size:13px;">未找到匹配的笔记</div>`;
      return;
    }
    resultsEl.innerHTML = items
      .map(
        (r, i) => `
          <button class="search-result-item${i === selectedIdx ? ' selected' : ''}" data-idx="${i}">
            <span class="note-type-dot type-${escapeHtml(r.type)}">${icons.modeIcon(r.type, 13)}</span>
            <div style="flex:1;min-width:0;">
              <div style="display:flex;align-items:center;gap:6px;">
                <span style="font-size:13.5px;font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(r.title || '无标题')}</span>
                ${r.matchSource === 'ocr' ? '<span class="ocr-badge">图/手写</span>' : ''}
              </div>
              <div class="search-result-snippet">${escapeHtml(r.snippet || r.excerpt || MODE_META[r.type]?.label || '')}</div>
            </div>
            <span style="font-size:11px;color:var(--text-muted);">${formatTime(r.updatedAt)}</span>
          </button>
        `
      )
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
    const res = await api.search_notes(q);
    items = res.ok && Array.isArray(res.results) ? res.results : [];
    selectedIdx = 0;
    renderResults();
  };

  input.addEventListener('input', () => runSearch(input.value));
  input.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      selectedIdx = Math.min(items.length - 1, selectedIdx + 1);
      renderResults();
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      selectedIdx = Math.max(0, selectedIdx - 1);
      renderResults();
    } else if (e.key === 'Enter' && items[selectedIdx]) {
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
  setTimeout(() => input.focus(), 40);
}

async function openEmbedPickerModal(onPick) {
  closeModals();
  const res = await api.list_notes({ trashed: false });
  const candidates = (res.ok ? res.notes : []).filter(
    (n) => n.type === 'sketch' || n.type === 'mindmap' || n.type === 'topology'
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
      if (embedMeta) onPick(embedMeta);
    });
  });
}

function openSettingsModal(focusPassword = false) {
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
                ? `<input id="set-cur-pwd" class="run-input" type="password" placeholder="当前密码" autocomplete="current-password" />`
                : ''
            }
            <input id="set-new-pwd" class="run-input" type="password" placeholder="新密码" autocomplete="new-password" />
            <input id="set-new-pwd2" class="run-input" type="password" placeholder="确认新密码" autocomplete="new-password" />
            <div id="set-pwd-err" class="auth-error hidden"></div>
            <button type="submit" class="btn btn-primary btn-sm" style="align-self:flex-start;">保存密码</button>
          </form>
        </div>

        <div class="setting-group">
          <div class="setting-group-title">${icons.ui('lock', 15)}<span>常规</span></div>
          <div class="setting-row">
            <span>自动锁屏</span>
            <select id="set-idle-lock" class="run-select">
              <option value="0">关闭</option>
              <option value="5">5 分钟</option>
              <option value="15">15 分钟</option>
              <option value="30">30 分钟</option>
            </select>
          </div>
          <div class="setting-row">
            <span>主题</span>
            <select id="set-theme" class="run-select">
              <option value="light">羊脂浅色</option>
              <option value="dark">墨玉深色</option>
            </select>
          </div>
          <div class="setting-row">
            <span>关闭时最小化到托盘</span>
            <label class="run-switch">
              <input id="set-tray-min" type="checkbox" />
              <span class="run-switch-track"></span>
            </label>
          </div>
          <div class="setting-row">
            <span>速记快捷键</span>
            <select id="set-tray-hotkey" class="run-select">
              <option value="Ctrl+Alt+N">Ctrl+Alt+N</option>
              <option value="Alt+Shift+N">Alt+Shift+N</option>
              <option value="Ctrl+Shift+Space">Ctrl+Shift+Space</option>
            </select>
          </div>
        </div>

        <div class="setting-group">
          <div class="setting-group-title">${icons.ui('scan', 15)}<span>文字识别</span></div>
          <div style="display:flex;flex-direction:column;gap:9px;">
            <div class="ocr-host-port-row">
              <input id="set-ocr-host" class="run-input" type="text" placeholder="IP 地址 (127.0.0.1)" value="${escapeHtml(state.ocrConfig?.host || '')}" autocomplete="off" />
              <input id="set-ocr-port" class="run-input" style="font-family:var(--font-mono);" type="text" inputmode="numeric" placeholder="18620" value="${escapeHtml(String(state.ocrConfig?.port || 18620))}" autocomplete="off" />
            </div>
            <div class="setting-row">
              <span>自动索引图片</span>
              <label class="run-switch">
                <input id="set-ocr-auto" type="checkbox" ${state.ocrConfig?.autoIndex !== false ? 'checked' : ''} />
                <span class="run-switch-track"></span>
              </label>
            </div>
            <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
              <span id="set-ocr-status" class="ocr-status-inline"></span>
              <div style="display:flex;gap:8px;">
                <button id="btn-ocr-ping" class="btn btn-soft btn-sm" type="button">测试</button>
                <button id="btn-ocr-save" class="btn btn-primary btn-sm" type="button">保存</button>
              </div>
            </div>
          </div>
        </div>

        <div class="setting-group">
          <div class="setting-group-title">${icons.ui('backup', 15)}<span>同步与备份</span></div>
          <div id="set-sync-relay-box" class="set-relay-box"></div>
          <div style="display:flex;flex-wrap:wrap;gap:8px;">
            <button id="btn-set-sync" class="btn btn-soft btn-sm" type="button">多端同步</button>
            <button id="btn-export-bak" class="btn btn-soft btn-sm" type="button">导出备份</button>
            <button id="btn-restore-bak" class="btn btn-soft btn-sm" type="button">恢复备份</button>
            <button id="btn-open-datadir" class="btn btn-soft btn-sm" type="button">打开数据目录</button>
          </div>
        </div>
      </div>
    </div>
  `;
  els.modalRoot.appendChild(backdrop);

  const idleSelect = $('set-idle-lock');
  const themeSelect = $('set-theme');
  const trayMinToggle = $('set-tray-min');
  const trayHotkeySelect = $('set-tray-hotkey');
  idleSelect.value = String(state.config.idleLockMin ?? 15);
  themeSelect.value = state.config.theme || 'light';
  trayMinToggle.checked = Boolean(state.config.minimizeToTray);
  trayHotkeySelect.value = state.config.quickCaptureHotkey || 'Ctrl+Alt+N';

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
  $('btn-set-sync').addEventListener('click', () => openSyncModal());
  bindEyeToggles(backdrop);

  // 设置页「同步中继」模式选择（官方默认 / 自定义中继）+ 自建中转命令说明
  const setRelayBox = $('set-sync-relay-box');
  let setRelayStatus = {
    available: true,
    configured: true,
    relayMode: 'builtin',
    hasBuiltinRelay: true,
    deviceLabel: '润记 Windows',
    statusText: '官方默认中继',
  };
  let setRelayChoice = 'builtin';
  let setRelayPingText = '';
  let setRelayPingOk = null;
  let setRelayUriDraft = '';
  let setRelayLabelDraft = '润记 Windows';

  const renderSetRelayBox = () => {
    if (!setRelayBox) return;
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
      ${
        setRelayChoice === 'custom'
          ? `
            <div class="relay-custom-panel">
              <input id="set-relay-label" class="run-input" type="text" placeholder="本机名称" value="${escapeHtml(setRelayLabelDraft || setRelayStatus.deviceLabel || '润记 Windows')}" autocomplete="off" />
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
      copyToClipboard(RELAY_DEPLOY_CMD, '已复制命令');
    });

    $('btn-set-relay-builtin')?.addEventListener('click', async () => {
      setRelayChoice = 'builtin';
      if (setRelayStatus.relayMode === 'custom') {
        const lbl = setRelayLabelDraft.trim() || setRelayStatus.deviceLabel || '润记 Windows';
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
      const lbl = $('set-relay-label')?.value.trim() || setRelayStatus.deviceLabel || '润记 Windows';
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
      const lbl = $('set-relay-label')?.value.trim() || '润记 Windows';
      if (!uri && setRelayStatus.relayMode !== 'custom') {
        return notify('请粘贴 synctool://relay 中继链接', 'warn');
      }
      if (uri && !/synctool:\/\/relay/i.test(uri)) {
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
      notify(uri ? '已切换自定义中继' : '已保存', 'info');
      renderSetRelayBox();
    });
  };

  renderSetRelayBox();
  api.sync_get_status().then((st) => {
    if (!st?.ok) return;
    setRelayStatus = st;
    setRelayChoice = st.relayMode === 'custom' ? 'custom' : 'builtin';
    setRelayLabelDraft = st.deviceLabel || '润记 Windows';
    renderSetRelayBox();
  });

  // 解析粘贴的 host:port 或 http://host:port/v1/ocr 并自动拆分到 IP + 端口双框
  const trySplitHostPort = () => {
    const hostEl = $('set-ocr-host');
    const portEl = $('set-ocr-port');
    if (!hostEl || !portEl) return;
    let raw = hostEl.value.trim();
    if (!raw) return;
    if (/^https?:\/\//i.test(raw) || raw.includes('/') || (raw.includes(':') && !raw.startsWith('['))) {
      try {
        const u = new URL(/^https?:\/\//i.test(raw) ? raw : `http://${raw}`);
        if (u.hostname) {
          hostEl.value = u.hostname.replace(/^\[|\]$/g, '');
          if (u.port) portEl.value = u.port;
        }
      } catch {
        const m = raw.match(/^([^:/\s]+):(\d{1,5})/);
        if (m) {
          hostEl.value = m[1];
          portEl.value = m[2];
        }
      }
    }
  };
  $('set-ocr-host')?.addEventListener('blur', trySplitHostPort);
  $('set-ocr-host')?.addEventListener('paste', () => setTimeout(trySplitHostPort, 0));

  // 拉取最新 OCR 配置状态并绑定测试/保存
  api.ocr_get_config().then((res) => {
    if (!res?.ok) return;
    state.ocrConfig = {
      host: res.host || '',
      port: Number(res.port || 18620),
      autoIndex: res.autoIndex !== false,
      configured: Boolean(res.configured || res.host),
    };
    const hostEl = $('set-ocr-host');
    const portEl = $('set-ocr-port');
    const autoEl = $('set-ocr-auto');
    if (hostEl && !hostEl.value) hostEl.value = state.ocrConfig.host;
    if (portEl) portEl.value = String(state.ocrConfig.port || 18620);
    if (autoEl) autoEl.checked = state.ocrConfig.autoIndex;
  });

  $('btn-ocr-ping')?.addEventListener('click', async () => {
    trySplitHostPort();
    const host = $('set-ocr-host')?.value.trim() || '';
    const port = Number($('set-ocr-port')?.value.trim()) || 18620;
    const stEl = $('set-ocr-status');
    stEl.className = 'ocr-status-inline';
    stEl.textContent = '测试中…';
    const res = await api.ocr_ping(host, port);
    if (res.ok) {
      stEl.className = 'ocr-status-inline ok';
      stEl.textContent = res.statusText || `已连通 ${res.latencyMs ?? 0}ms`;
    } else {
      stEl.className = 'ocr-status-inline err';
      stEl.textContent = res.error || '连接失败';
    }
  });

  $('btn-ocr-save')?.addEventListener('click', async () => {
    trySplitHostPort();
    const host = $('set-ocr-host')?.value.trim() || '';
    const port = Number($('set-ocr-port')?.value.trim()) || 18620;
    const autoIdx = Boolean($('set-ocr-auto')?.checked);
    const res = await api.ocr_save_config(host, port, autoIdx);
    if (!res.ok) return notify(res.error || '保存失败', 'error');
    state.ocrConfig = {
      host: res.host || '',
      port: Number(res.port || 18620),
      autoIndex: res.autoIndex !== false,
      configured: Boolean(res.configured || res.host),
    };
    const hostEl = $('set-ocr-host');
    const portEl = $('set-ocr-port');
    if (hostEl) hostEl.value = state.ocrConfig.host;
    if (portEl) portEl.value = String(state.ocrConfig.port || 18620);
    notify('已保存', 'info');
  });

  idleSelect.addEventListener('change', async () => {
    state.config.idleLockMin = Number(idleSelect.value);
    await api.save_config({ idleLockMin: state.config.idleLockMin });
    notify('已保存', 'info');
  });

  themeSelect.addEventListener('change', () => {
    applyTheme(themeSelect.value, true);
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
    notify('密码已更新', 'info');
  });

  $('btn-export-bak').addEventListener('click', async () => {
    await flushPendingSave();
    const res = await api.export_backup();
    if (res.ok) notify('已导出备份', 'info');
    else if (!res.cancelled) notify(res.error || '导出失败', 'error');
  });

  $('btn-restore-bak').addEventListener('click', async () => {
    const res = await api.restore_backup();
    if (!res.ok) {
      if (!res.cancelled) notify(res.error || '恢复失败', 'error');
      return;
    }
    if (state.saveTimer) {
      clearTimeout(state.saveTimer);
      state.saveTimer = null;
    }
    state.pendingSave = false;
    state.openSeq++;
    toggleHistoryDrawer(false);
    hideShareDock();
    if (state.inboxInterval) {
      clearInterval(state.inboxInterval);
      state.inboxInterval = null;
    }
    updateInboxBadge(0);
    state.pairedDevices = [];
    if (state.activeEditor?.destroy) {
      try {
        state.activeEditor.destroy();
      } catch {}
    }
    state.activeEditor = null;
    state.activeNote = null;
    state.notes = [];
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
      notify('已恢复备份', 'info');
    }
  });

  $('btn-open-datadir').addEventListener('click', async () => {
    const res = await api.open_data_dir();
    if (!res.ok) notify(res.error || '无法打开目录', 'error');
  });

  $('set-close').addEventListener('click', closeModals);
  backdrop.addEventListener('click', (e) => {
    if (e.target === backdrop) closeModals();
  });

  if (focusPassword) {
    setTimeout(() => ($('set-cur-pwd') || $('set-new-pwd'))?.focus(), 50);
  }
}

/* ==========================================================================
   锁屏与闲置自动锁屏
   ========================================================================== */
async function triggerLock() {
  await flushPendingSave();
  const res = await api.lock_vault();
  if (!res.ok) {
    if (res.code === 'NO_PASSWORD_SET') {
      notify('请先设置密码', 'warn');
      openSettingsModal(true);
      return;
    }
    notify(res.error || '锁屏失败', 'error');
    return;
  }
  toggleHistoryDrawer(false);
  hideShareDock();
  if (state.inboxInterval) {
    clearInterval(state.inboxInterval);
    state.inboxInterval = null;
  }
  updateInboxBadge(0);
  state.pairedDevices = [];
  state.status = res.status || { ...state.status, unlocked: false };
  if (state.activeEditor?.destroy) state.activeEditor.destroy();
  state.activeEditor = null;
  state.activeNote = null;
  state.notes = [];
  els.noteList.innerHTML = '';
  els.editorMount.innerHTML = '';
  closePopovers();
  closeModals();
  clearAssetCache();
  renderUnlockScreen();
}

function startIdleMonitor() {
  if (state.idleInterval) clearInterval(state.idleInterval);
  if (!state.idleBound) {
    state.idleBound = true;
    const bump = () => {
      state.lastActivityTs = Date.now();
    };
    ['mousemove', 'keydown', 'pointerdown', 'wheel'].forEach((evt) =>
      window.addEventListener(evt, bump, { passive: true })
    );
  }
  state.idleInterval = setInterval(() => {
    const mins = Number(state.config.idleLockMin || 0);
    if (mins <= 0 || !state.status?.unlocked || state.status?.authMode !== 'password') return;
    if (Date.now() - state.lastActivityTs >= mins * 60 * 1000) {
      triggerLock();
    }
  }, 15000);
}

/* ==========================================================================
   静态图标注入与全局事件绑定
   ========================================================================== */
function initStaticUI() {
  els.brandMark.innerHTML = icons.ui('logo', 16);
  els.btnToggleSidebar.innerHTML = icons.ui('sidebar', 16);
  els.iconSyncSlot.innerHTML = icons.ui('sync', 16);
  els.btnToggleHistory.innerHTML = icons.ui('history', 16);
  els.btnThemeToggle.innerHTML = icons.ui('moon', 16);
  els.btnExportMenu.innerHTML = icons.ui('export', 16);
  els.btnQuickLock.innerHTML = icons.ui('lock', 16);
  els.btnOpenSettings.innerHTML = icons.ui('settings', 16);
  els.iconSearchSlot.innerHTML = icons.ui('search', 14);
  els.btnNewNote.innerHTML = `${icons.ui('plus', 14)}<span>新建</span>`;
  els.btnNotePin.innerHTML = icons.ui('pin', 15);
  els.btnNoteFav.innerHTML = icons.ui('star', 15);
  els.btnNoteDup.innerHTML = icons.ui('duplicate', 15);
  els.btnNoteTrash.innerHTML = icons.ui('trash', 15);

  els.btnOpenSync.addEventListener('click', () => openSyncModal(state.inboxCount > 0 ? 'recv' : 'send'));
  els.btnToggleHistory.addEventListener('click', () => toggleHistoryDrawer());

  els.btnNotePushSync.addEventListener('click', async () => {
    if (!state.activeNote) return;
    await flushPendingSave();
    const res = await api.sync_push_note(state.activeNote.id);
    if (!res.ok) return notify(res.error || '同步失败', 'error');
    await refreshNoteList();
    const fresh = await api.get_note(state.activeNote.id);
    if (fresh.ok && fresh.note) state.activeNote.syncMeta = fresh.note.syncMeta;
    renderNoteMetaBar();
    notify('已同步', 'info');
  });

  els.btnNoteAutoPush.addEventListener('click', async () => {
    if (!state.activeNote) return;
    const peers = Object.values(state.activeNote.syncMeta?.peers || {});
    const next = !peers.some((p) => Boolean(p?.autoPush));
    const res = await api.sync_set_note_autopush(state.activeNote.id, next);
    if (!res.ok) return notify(res.error || '设置失败', 'error');
    const fresh = await api.get_note(state.activeNote.id);
    if (fresh.ok && fresh.note) state.activeNote.syncMeta = fresh.note.syncMeta;
    renderNoteMetaBar();
    notify(next ? '已开启自动同步' : '已关闭自动同步', 'info');
  });

  initSidebarDragAndShare();
  window.addEventListener('focus', () => checkSyncInboxQuietly());

  els.btnToggleSidebar.addEventListener('click', () => {
    const collapsed = els.appShell.classList.toggle('focus-mode');
    state.config.sidebarCollapsed = collapsed;
    api.save_config({ sidebarCollapsed: collapsed });
  });

  els.btnThemeToggle.addEventListener('click', () => {
    applyTheme(state.config.theme === 'dark' ? 'light' : 'dark', true);
  });

  els.btnNewNote.addEventListener('click', (e) => {
    e.stopPropagation();
    openNewNotePopover();
  });

  els.btnExportMenu.addEventListener('click', (e) => {
    e.stopPropagation();
    openExportPopover();
  });

  els.btnQuickLock.addEventListener('click', triggerLock);
  els.btnOpenSettings.addEventListener('click', () => openSettingsModal(false));
  els.btnOpenSearch.addEventListener('click', openSearchModal);

  els.btnVaultStatus.addEventListener('click', () => {
    if (state.status?.authMode === 'password') triggerLock();
    else openSettingsModal(true);
  });

  els.btnReturnSource.addEventListener('click', () => {
    if (state.returnContext?.fromNoteId) {
      const target = state.returnContext.fromNoteId;
      state.returnContext = null;
      openNoteById(target);
    }
  });

  // 标题内联编辑
  els.titleInput.addEventListener('input', () => {
    if (!state.activeNote) return;
    state.activeNote.title = els.titleInput.value;
    scheduleSave();
  });

  // 类型过滤
  els.typeFilterBar.addEventListener('click', (e) => {
    const btn = e.target.closest('.filter-pill');
    if (!btn) return;
    state.filterType = btn.dataset.type;
    syncFilterPills();
    refreshNoteList();
  });

  // 笔记本/视图导航
  els.navSection.addEventListener('click', (e) => {
    const chip = e.target.closest('.nav-chip');
    if (!chip) return;
    if (chip.dataset.action === 'add-notebook') {
      openNewNotebookModal();
      return;
    }
    state.filterView = chip.dataset.view;
    state.filterNotebookId = chip.dataset.nb || null;
    renderNavSection();
    refreshNoteList();
  });

  // 笔记列表点击与快捷操作
  els.noteList.addEventListener('click', async (e) => {
    if (Date.now() - state.justDraggedTs < 240) return;
    const card = e.target.closest('.note-card');
    if (!card) return;
    const noteId = card.dataset.noteId;
    const actBtn = e.target.closest('[data-card-act]');
    if (actBtn) {
      e.stopPropagation();
      const act = actBtn.dataset.cardAct;
      if (act === 'trash') {
        await api.delete_note(noteId, false);
        if (state.activeNote?.id === noteId) state.activeNote = null;
        await refreshNoteList();
        if (!state.activeNote) {
          if (state.notes[0]) openNoteById(state.notes[0].id);
          else renderEmptyStage();
        }
        notify('已移入回收站', 'info');
      } else if (act === 'purge') {
        await api.delete_note(noteId, true);
        if (state.activeNote?.id === noteId) renderEmptyStage();
        await refreshNoteList();
        notify('已彻底删除笔记', 'info');
      } else if (act === 'restore') {
        await api.restore_note(noteId);
        await refreshNoteList();
        notify('已从回收站还原', 'info');
      } else if (act === 'pin' || act === 'fav') {
        const res = await api.get_note(noteId);
        if (res.ok && res.note) {
          if (act === 'pin') res.note.pinned = !res.note.pinned;
          if (act === 'fav') res.note.favorite = !res.note.favorite;
          await api.save_note(res.note);
          if (state.activeNote?.id === noteId) {
            state.activeNote.pinned = res.note.pinned;
            state.activeNote.favorite = res.note.favorite;
            renderNoteMetaBar();
          }
          await refreshNoteList();
        }
      }
      return;
    }
    openNoteById(noteId);
  });

  // 笔记元信息条交互
  els.notebookSelect.addEventListener('change', () => {
    if (!state.activeNote) return;
    state.activeNote.notebookId = els.notebookSelect.value;
    scheduleSave();
  });

  els.tagsList.addEventListener('click', (e) => {
    const del = e.target.closest('[data-del-tag]');
    if (!del || !state.activeNote) return;
    state.activeNote.tags = (state.activeNote.tags || []).filter((t) => t !== del.dataset.delTag);
    renderNoteMetaBar();
    scheduleSave();
  });

  els.tagInput.addEventListener('keydown', (e) => {
    if (e.key !== 'Enter') return;
    e.preventDefault();
    const val = els.tagInput.value.trim().replace(/^#/, '');
    if (!val || !state.activeNote) return;
    const set = new Set(state.activeNote.tags || []);
    set.add(val);
    state.activeNote.tags = [...set];
    els.tagInput.value = '';
    renderNoteMetaBar();
    scheduleSave();
  });

  els.btnNotePin.addEventListener('click', async () => {
    if (!state.activeNote) return;
    state.activeNote.pinned = !state.activeNote.pinned;
    renderNoteMetaBar();
    state.pendingSave = true;
    await flushPendingSave();
    await refreshNoteList();
  });

  els.btnNoteFav.addEventListener('click', async () => {
    if (!state.activeNote) return;
    state.activeNote.favorite = !state.activeNote.favorite;
    renderNoteMetaBar();
    state.pendingSave = true;
    await flushPendingSave();
    await refreshNoteList();
  });

  els.btnNoteDup.addEventListener('click', async () => {
    if (!state.activeNote) return;
    await flushPendingSave();
    const res = await api.duplicate_note(state.activeNote.id);
    if (res.ok && res.note) {
      await refreshNoteList();
      await openNoteById(res.note.id);
      notify('已创建笔记副本', 'info');
    }
  });

  els.btnNoteTrash.addEventListener('click', async () => {
    if (!state.activeNote) return;
    const id = state.activeNote.id;
    if (state.activeNote.trashed) {
      await api.restore_note(id);
      state.activeNote.trashed = false;
      await refreshNoteList();
      if (state.notes[0]) await openNoteById(state.notes[0].id);
      else renderEmptyStage();
      notify('已还原', 'info');
      return;
    }
    await api.delete_note(id, false);
    state.activeNote = null;
    await refreshNoteList();
    if (state.notes[0]) await openNoteById(state.notes[0].id);
    else renderEmptyStage();
    notify('已移入回收站', 'info');
  });

  // 全局点击关闭弹出层 & 全局快捷键
  document.addEventListener('click', (e) => {
    if (!e.target.closest('.popover-menu')) closePopovers();
  });

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      closePopovers();
      closeModals();
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
      e.preventDefault();
      if (state.status?.unlocked) openSearchModal();
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'l') {
      e.preventDefault();
      if (state.status?.unlocked) triggerLock();
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.shiftKey && e.key.toLowerCase() === 'n') {
      e.preventDefault();
      openQuickCaptureModal();
      return;
    }
    if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && e.key.toLowerCase() === 'n') {
      e.preventDefault();
      if (state.status?.unlocked) {
        const mode = state.activeNote?.type && state.filterView !== 'trash' ? state.activeNote.type : 'text';
        createNewNote(mode);
      }
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.key === ',') {
      e.preventDefault();
      if (state.status?.unlocked) openSettingsModal(false);
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
      e.preventDefault();
      if (state.status?.unlocked) {
        state.pendingSave = true;
        flushPendingSave().then(() => notify('已保存', 'info'));
      }
    }
  });

  window.addEventListener('beforeunload', () => {
    if (state.pendingSave && state.activeNote && state.activeEditor?.getContent) {
      state.activeNote.content = state.activeEditor.getContent();
      api.save_note(state.activeNote);
    }
  });
}

/* ==========================================================================
   应用启动入口
   ========================================================================== */
async function bootstrap() {
  bindSyncAppContext({
    $,
    state,
    els,
    escapeHtml,
    formatTime,
    notify,
    closePopovers,
    closeModals,
    flushPendingSave,
    refreshNoteList,
    renderNavSection,
    openNoteById,
    renderNoteMetaBar,
    renderUnlockScreen,
    triggerLock,
  });
  initStaticUI();
  await api.ready();
  const status = await api.get_vault_status();
  state.status = status;

  if (!status.exists) {
    renderWelcomeScreen();
    return;
  }

  if (status.unlocked) {
    await enterWorkspace({ status });
    return;
  }

  if (status.authMode === 'local') {
    const res = await api.unlock_vault('');
    if (res.ok) {
      await enterWorkspace(res);
      return;
    }
  }

  renderUnlockScreen();
}

bootstrap();
