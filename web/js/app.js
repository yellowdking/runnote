/**
 * 润记 (RunNote) — 主应用控制器 (App Shell, Security Lifecycle, 4-Mode Mounting)
 */

import api, { clearAssetCache } from './bridge.js';
import icons, { MODE_META } from './icons.js';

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

function openNewNotebookModal() {
  closePopovers();
  closeModals();
  const backdrop = document.createElement('div');
  backdrop.className = 'modal-backdrop';
  backdrop.innerHTML = `
    <div class="modal-card" style="max-width:380px;">
      <div class="modal-header">
        <h2 class="modal-title">新建笔记本</h2>
        <button class="icon-btn" id="nb-close">${icons.ui('close', 16)}</button>
      </div>
      <div class="modal-body">
        <form id="nb-create-form" style="display:flex;flex-direction:column;gap:12px;">
          <input id="nb-name-input" class="run-input" type="text" placeholder="输入笔记本名称（如：机房拓扑、日常灵感）" maxlength="32" autocomplete="off" />
          <div style="display:flex;justify-content:flex-end;gap:8px;">
            <button type="button" class="btn btn-soft btn-sm" id="nb-cancel">取消</button>
            <button type="submit" class="btn btn-primary btn-sm">创建</button>
          </div>
        </form>
      </div>
    </div>
  `;
  els.modalRoot.appendChild(backdrop);

  const inp = $('nb-name-input');
  $('nb-close').addEventListener('click', closeModals);
  $('nb-cancel').addEventListener('click', closeModals);
  backdrop.addEventListener('click', (e) => {
    if (e.target === backdrop) closeModals();
  });
  $('nb-create-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const name = inp.value.trim();
    if (!name) return;
    const nb = { id: 'nb-' + Date.now().toString(36), name, color: 'jade' };
    state.config.notebooks = [...(state.config.notebooks || []), nb];
    await api.save_config({ notebooks: state.config.notebooks });
    closeModals();
    renderNavSection();
    notify(`已新建笔记本「${nb.name}」`, 'info');
  });
  setTimeout(() => inp.focus(), 40);
}

const RELAY_DEPLOY_CMD = `# 1. 初始化并输出中继链接（将 1.2.3.4 替换为服务器公网 IP）
docker run --rm -e SYNCTOOL_PUBLIC_HOST=1.2.3.4 -v synctool_data:/data bbplin/synctool:latest init

# 2. 后台常驻启动中转服务
docker run -d --name synctool-relay --restart unless-stopped -p 54843:54843 -e SYNCTOOL_PUBLIC_HOST=1.2.3.4 -v synctool_data:/data bbplin/synctool:latest`;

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
        <span class="relay-deploy-title">自建中转部署命令（Docker，需放行 TCP 54843 端口）</span>
        <button id="${escapeHtml(copyBtnId)}" class="btn btn-soft btn-sm relay-copy-btn" type="button">${icons.ui('copy', 12)}<span>复制命令</span></button>
      </div>
      <pre class="relay-deploy-code"><code>${escapeHtml(RELAY_DEPLOY_CMD)}</code></pre>
      <div class="relay-deploy-hint">执行第 1 步后复制终端输出的 synctool://relay?... 链接粘贴至上方保存即可。</div>
    </div>
  `;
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
   v2 多端同步弹窗 (发送 / 接收 / 设备 + 中继配置)
   ========================================================================== */
async function openSyncModal(initialTab = 'send') {
  closePopovers();
  closeModals();

  let activeTab = initialTab;
  let relayChoice = 'builtin'; // 'builtin' | 'custom'
  let customUriDraft = '';
  let deviceLabelDraft = '润记 Windows';
  let syncStatus = {
    available: true,
    configured: true,
    relayMode: 'builtin',
    hasBuiltinRelay: true,
    deviceLabel: '润记 Windows',
    statusText: '官方默认中继',
  };
  let pingText = '';
  let pingOk = null;
  let devices = [];
  let inboxItems = [];
  let activeSession = null; // { sessionId, kind: 'oneshot'|'offer'|'accept', uri, code, qrSvg, state, sas, peerLabel }
  let pollTimer = null;
  let pairSubMode = null; // null | 'qr' | 'accept'

  const isDoneState = (st) => st === 'completed' || st === 'paired' || st === 'sent' || st === 'received';
  const isSasState = (st) => st === 'sas_required' || st === 'awaiting_sas';

  const stopPoll = (cancelRemote = false) => {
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
      deviceLabelDraft = st.deviceLabel || deviceLabelDraft || '润记 Windows';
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
    pollTimer = setInterval(async () => {
      if (!activeSession || activeSession.sessionId !== sessionId) {
        stopPoll(false);
        return;
      }
      const res = await api.sync_pair_poll(sessionId);
      if (!res.ok) return;
      const prevQr = activeSession.qrSvg;
      const prevCode = activeSession.code;
      activeSession.state = res.state || activeSession.state;
      if (res.uri) activeSession.uri = res.uri;
      if (res.code) activeSession.code = res.code;
      if (res.qrSvg) activeSession.qrSvg = res.qrSvg;
      if (res.sas) activeSession.sas = res.sas;
      if (res.peerLabel) activeSession.peerLabel = res.peerLabel;

      if (isDoneState(res.state)) {
        stopPoll(false);
        const doneKind = activeSession.kind;
        activeSession = null;
        pairSubMode = null;
        if (doneKind === 'oneshot_recv') {
          await handlePulledNotes(res);
          await loadSyncData();
        } else {
          await loadSyncData();
          notify(doneKind === 'oneshot' ? '已发送' : '配对成功', 'info');
        }
        renderSyncBody();
      } else if (res.state === 'failed' || res.state === 'cancelled') {
        stopPoll(false);
        if (res.error) notify(res.error, 'error');
        activeSession = null;
        renderSyncBody();
      } else if (isSasState(res.state) || activeSession.qrSvg !== prevQr || activeSession.code !== prevCode) {
        renderSyncBody();
      }
    }, 1000);
  };

  const renderSessionPanel = () => {
    if (!activeSession) return '';
    const displayCode = activeSession.code || activeSession.uri || '';
    const needSas = isSasState(activeSession.state) || Boolean(activeSession.sas);
    const sasBlock = needSas
      ? `
          <div style="width:100%;display:flex;flex-direction:column;gap:8px;align-items:center;">
            ${activeSession.sas ? `<div class="sas-box">${escapeHtml(activeSession.sas)}</div>` : ''}
            <div style="display:flex;gap:8px;width:100%;">
              <input id="sync-sas-input" class="run-input" style="height:34px;font-family:var(--font-mono);text-align:center;" type="text" placeholder="输入 6 位核验码" value="${escapeHtml(activeSession.sas || '')}" />
              <button id="sync-sas-confirm" class="btn btn-primary btn-sm" type="button">确认</button>
            </div>
          </div>
        `
      : '';
    return `
      <div class="qr-panel">
        ${activeSession.qrSvg ? `<div class="qr-frame">${activeSession.qrSvg}</div>` : ''}
        ${
          displayCode
            ? `<div class="code-copy-box">
                 <span class="code-copy-text" title="${escapeHtml(displayCode)}">${escapeHtml(displayCode)}</span>
                 <button id="sync-copy-code" class="btn btn-soft btn-sm" type="button">${icons.ui('copy', 13)}<span>复制</span></button>
               </div>`
            : ''
        }
        ${sasBlock}
        <div style="display:flex;align-items:center;justify-content:space-between;width:100%;font-size:12px;color:var(--text-muted);">
          <span>${needSas ? '请核验 6 位码' : '等待对方确认…'}</span>
          <button id="sync-cancel-session" class="btn btn-ghost btn-sm" type="button">取消</button>
        </div>
      </div>
    `;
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
      return `
        <div class="setting-group">
          <div class="setting-row">
            <span style="color:var(--text-primary);font-weight:500;">${escapeHtml(noteTitle)}</span>
            <span class="mode-badge">${MODE_META[state.activeNote?.type]?.label || '笔记'}</span>
          </div>
          <div style="display:flex;gap:8px;align-items:center;">
            <select id="sync-target-dev" class="run-select" style="flex:1;" ${devices.length ? '' : 'disabled'}>${deviceOptions}</select>
            <button id="btn-sync-send-dev" class="btn btn-primary btn-sm" type="button" ${state.activeNote && devices.length ? '' : 'disabled'}>${icons.ui('send', 14)}<span>发送</span></button>
          </div>
          <div style="display:flex;justify-content:flex-start;">
            <button id="btn-sync-oneshot" class="btn btn-soft btn-sm" type="button" ${state.activeNote && syncStatus.available ? '' : 'disabled'}>${icons.ui('qr', 14)}<span>单次码发送</span></button>
          </div>
        </div>
        ${activeSession?.kind === 'oneshot' ? renderSessionPanel() : ''}
      `;
    }

    if (activeTab === 'recv') {
      const listHtml = inboxItems.length
        ? inboxItems
            .map(
              (item) => `
                <div class="sync-item-card">
                  <div class="sync-item-info">
                    <div class="sync-item-title">${escapeHtml(item.title || '未命名笔记')}</div>
                    <div class="sync-item-meta">${escapeHtml(item.senderLabel || '')}${item.createdAt ? ` · ${formatTime(item.createdAt)}` : ''}</div>
                  </div>
                  <button class="btn btn-primary btn-sm" data-pull-item="${escapeHtml(item.itemId)}" type="button">接收</button>
                </div>
              `
            )
            .join('')
        : `<div style="padding:20px;text-align:center;color:var(--text-muted);font-size:13px;">暂无待接收笔记</div>`;
      return `
        <div class="relay-builtin-row">
          <input id="sync-oneshot-recv-uri" class="run-input" type="text" placeholder="粘贴单次接收码或链接" autocomplete="off" ${syncStatus.available ? '' : 'disabled'} />
          <button id="btn-sync-oneshot-recv" class="btn btn-primary btn-sm" type="button" ${syncStatus.available ? '' : 'disabled'}>接收</button>
        </div>
        ${activeSession?.kind === 'oneshot_recv' ? renderSessionPanel() : ''}
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
          <button id="btn-sync-refresh-inbox" class="btn btn-soft btn-sm" type="button" ${syncStatus.available ? '' : 'disabled'}>${icons.ui('refresh', 14)}<span>刷新</span></button>
          <button id="btn-sync-pull-all" class="btn btn-primary btn-sm" type="button" ${inboxItems.length ? '' : 'disabled'}>全部接收</button>
        </div>
        <div class="sync-list">${listHtml}</div>
      `;
    }

    // 设备管理与配对
    const devHtml = devices.length
      ? devices
          .map((d) => {
            const isPhone = String(d.platform || '').toLowerCase() === 'android' || /android|phone|pixel|xiaomi|huawei|oppo|vivo|samsung/i.test(d.label || '');
            return `
              <div class="sync-item-card">
                <div style="display:flex;align-items:center;gap:10px;min-width:0;flex:1;">
                  <span class="note-type-dot type-topology">${icons.ui(isPhone ? 'phone' : 'device', 14)}</span>
                  <div class="sync-item-info">
                    <div class="sync-item-title">${escapeHtml(d.label || '已配对设备')}</div>
                  </div>
                </div>
                <button class="btn btn-danger btn-sm" data-revoke-dev="${escapeHtml(d.id)}" type="button">移除</button>
              </div>
            `;
          })
          .join('')
      : `<div style="padding:14px;text-align:center;color:var(--text-muted);font-size:13px;">暂无已配对设备</div>`;

    const acceptForm =
      pairSubMode === 'accept'
        ? `
          <div class="setting-group">
            <input id="sync-accept-uri" class="run-input" type="text" placeholder="粘贴配对链接或配对码" autocomplete="off" />
            <input id="sync-accept-label" class="run-input" type="text" placeholder="对方设备名称（可选）" autocomplete="off" />
            <div style="display:flex;justify-content:flex-end;gap:8px;">
              <button id="btn-sync-accept-cancel" class="btn btn-ghost btn-sm" type="button">取消</button>
              <button id="btn-sync-accept-go" class="btn btn-primary btn-sm" type="button">配对</button>
            </div>
          </div>
        `
        : '';

    return `
      <div class="sync-list">${devHtml}</div>
      <div style="display:flex;gap:8px;flex-wrap:wrap;">
        <button id="btn-sync-pair-qr" class="btn btn-primary btn-sm" type="button" ${syncStatus.available ? '' : 'disabled'}>${icons.ui('qr', 14)}<span>生成二维码</span></button>
        <button id="btn-sync-pair-accept" class="btn btn-soft btn-sm" type="button" ${syncStatus.available ? '' : 'disabled'}>${icons.ui('plus', 14)}<span>输入配对码</span></button>
      </div>
      ${acceptForm}
      ${activeSession && activeSession.kind !== 'oneshot' && activeSession.kind !== 'oneshot_recv' ? renderSessionPanel() : ''}
    `;
  };

  const renderSyncBody = () => {
    const dotCls = !syncStatus.available
      ? 'err'
      : pingOk === true
      ? 'ok'
      : pingOk === false
      ? 'err'
      : 'ok';
    const defaultStatusText =
      syncStatus.statusText || (syncStatus.relayMode === 'custom' ? '自定义中继' : '官方默认中继');
    const statusLabel = !syncStatus.available
      ? '未检测到同步组件'
      : pingText
      ? pingText
      : defaultStatusText;
    const isCustomSaved = syncStatus.relayMode === 'custom';
    const currentLabelVal = deviceLabelDraft || syncStatus.deviceLabel || '润记 Windows';

    bodyEl.innerHTML = `
      <div class="relay-bar">
        <div class="relay-bar-head">
          <span class="relay-status-chip">
            <span class="relay-dot ${dotCls}"></span>
            <span>${escapeHtml(statusLabel)}</span>
          </span>
          <div class="relay-bar-controls">
            <div class="pill-tabs pill-tabs-sm" role="tablist" aria-label="同步中继模式">
              <button id="btn-relay-mode-builtin" class="pill-tab${relayChoice === 'builtin' ? ' active' : ''}" data-relay-mode="builtin" type="button" ${syncStatus.available ? '' : 'disabled'}>官方默认</button>
              <button id="btn-relay-mode-custom" class="pill-tab${relayChoice === 'custom' ? ' active' : ''}" data-relay-mode="custom" type="button" ${syncStatus.available ? '' : 'disabled'}>自定义中继</button>
            </div>
            <button id="btn-sync-ping" class="btn btn-soft btn-sm" type="button" ${syncStatus.available ? '' : 'disabled'}>测试</button>
          </div>
        </div>
        ${
          relayChoice === 'custom'
            ? `
              <div class="relay-custom-panel">
                <input id="sync-device-label" class="run-input" type="text" placeholder="本机名称" value="${escapeHtml(currentLabelVal)}" autocomplete="off" />
                <input id="sync-relay-uri" class="run-input" type="text" placeholder="粘贴 synctool://relay?... 中继链接" value="${escapeHtml(customUriDraft)}" autocomplete="off" />
                <div style="display:flex;gap:8px;justify-content:flex-end;">
                  ${
                    isCustomSaved
                      ? `<button id="btn-sync-reset-default" class="btn btn-soft btn-sm" type="button">恢复默认</button>`
                      : ''
                  }
                  <button id="btn-sync-save-relay" class="btn btn-primary btn-sm" type="button">保存</button>
                </div>
                ${renderRelayDeployGuideHtml('btn-sync-copy-cmd')}
              </div>
            `
            : `
              <div class="relay-builtin-row">
                <input id="sync-device-label" class="run-input" type="text" placeholder="本机名称" value="${escapeHtml(currentLabelVal)}" autocomplete="off" />
                <button id="btn-sync-save-relay" class="btn btn-soft btn-sm" type="button" ${syncStatus.available ? '' : 'disabled'}>保存名称</button>
              </div>
            `
        }
      </div>

      <div style="display:flex;justify-content:center;">
        <div class="pill-tabs">
          <button class="pill-tab${activeTab === 'send' ? ' active' : ''}" data-stab="send">${icons.ui('send', 14)}<span>发送</span></button>
          <button class="pill-tab${activeTab === 'recv' ? ' active' : ''}" data-stab="recv">${icons.ui('inbox', 14)}<span>接收</span></button>
          <button class="pill-tab${activeTab === 'devices' ? ' active' : ''}" data-stab="devices">${icons.ui('device', 14)}<span>设备</span></button>
        </div>
      </div>

      <div style="display:flex;flex-direction:column;gap:12px;">
        ${renderTabContent()}
      </div>
    `;

    $('sync-device-label')?.addEventListener('input', (e) => {
      deviceLabelDraft = e.target.value;
    });
    $('sync-relay-uri')?.addEventListener('input', (e) => {
      customUriDraft = e.target.value;
    });

    $('btn-sync-copy-cmd')?.addEventListener('click', () => {
      copyToClipboard(RELAY_DEPLOY_CMD, '已复制命令');
    });

    $('btn-relay-mode-builtin')?.addEventListener('click', async () => {
      relayChoice = 'builtin';
      if (syncStatus.relayMode === 'custom') {
        const label = deviceLabelDraft.trim() || syncStatus.deviceLabel || '润记 Windows';
        const res = await api.sync_use_default_relay(label);
        if (!res.ok) return notify(res.error || '切换失败', 'error');
        pingText = '';
        pingOk = null;
        await loadSyncData(true);
        notify('已切换为官方默认中继', 'info');
      }
      renderSyncBody();
    });

    $('btn-relay-mode-custom')?.addEventListener('click', () => {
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
      const label = $('sync-device-label')?.value.trim() || '润记 Windows';
      deviceLabelDraft = label;
      if (relayChoice === 'builtin') {
        const res = await api.sync_configure_relay('', label);
        if (!res.ok) return notify(res.error || '保存失败', 'error');
        await loadSyncData(false);
        notify('已保存', 'info');
        renderSyncBody();
        return;
      }
      const uri = $('sync-relay-uri')?.value.trim() || '';
      if (!uri && syncStatus.relayMode !== 'custom') {
        return notify('请粘贴 synctool://relay 中继链接', 'warn');
      }
      if (uri && !/synctool:\/\/relay/i.test(uri)) {
        return notify('中继链接需包含 synctool://relay', 'warn');
      }
      const res = await api.sync_configure_relay(uri, label);
      if (!res.ok) return notify(res.error || '配置失败', 'error');
      pingText = '';
      pingOk = null;
      customUriDraft = '';
      await loadSyncData(true);
      notify(uri ? '已切换自定义中继' : '已保存', 'info');
      renderSyncBody();
    });

    $('btn-sync-reset-default')?.addEventListener('click', async () => {
      const label = $('sync-device-label')?.value.trim() || syncStatus.deviceLabel || '润记 Windows';
      deviceLabelDraft = label;
      const res = await api.sync_use_default_relay(label);
      if (!res.ok) return notify(res.error || '恢复失败', 'error');
      pingText = '';
      pingOk = null;
      relayChoice = 'builtin';
      await loadSyncData(true);
      notify('已切换为官方默认中继', 'info');
      renderSyncBody();
    });

    $('btn-sync-ping')?.addEventListener('click', async () => {
      pingText = '测试中…';
      pingOk = null;
      renderSyncBody();
      const res = await api.sync_ping();
      if (res.ok) {
        pingOk = true;
        pingText = res.statusText || `已连通 ${res.latencyMs ?? 0}ms`;
      } else {
        pingOk = false;
        pingText = res.error || '连接失败';
      }
      renderSyncBody();
    });

    $('btn-sync-send-dev')?.addEventListener('click', async () => {
      if (!state.activeNote) return;
      const devId = $('sync-target-dev')?.value;
      if (!devId) return notify('请选择目标设备', 'warn');
      await flushPendingSave();
      const targetNoteId = state.activeNote.id;
      const res = await api.sync_send_note(devId, targetNoteId);
      if (res.ok) {
        await refreshNoteList();
        if (state.activeNote?.id === targetNoteId) {
          const fresh = await api.get_note(targetNoteId);
          if (fresh.ok && fresh.note) state.activeNote.syncMeta = fresh.note.syncMeta;
          renderNoteMetaBar();
        }
        notify('已发送', 'info');
      } else {
        notify(res.error || '发送失败', 'error');
      }
    });

    $('btn-sync-oneshot-recv')?.addEventListener('click', async () => {
      const uriOrCode = $('sync-oneshot-recv-uri')?.value.trim() || '';
      if (!uriOrCode) return notify('请粘贴单次接收码或链接', 'warn');
      stopPoll(true);
      const res = await api.sync_recv_oneshot(uriOrCode);
      if (!res.ok) return notify(res.error || '接收失败', 'error');
      if (isDoneState(res.state)) {
        activeSession = null;
        await handlePulledNotes(res);
        await loadSyncData();
        renderSyncBody();
      } else {
        activeSession = {
          sessionId: res.sessionId,
          kind: 'oneshot_recv',
          state: res.state || 'waiting',
          sas: res.sas || '',
          peerLabel: res.peerLabel || '',
        };
        renderSyncBody();
        if (res.sessionId) startSessionPoll(res.sessionId);
      }
    });

    $('btn-sync-oneshot')?.addEventListener('click', async () => {
      if (!state.activeNote) return;
      await flushPendingSave();
      stopPoll(true);
      const res = await api.sync_send_oneshot(state.activeNote.id);
      if (!res.ok) return notify(res.error || '生成失败', 'error');
      activeSession = {
        sessionId: res.sessionId,
        kind: 'oneshot',
        uri: res.uri,
        code: res.code,
        qrSvg: res.qrSvg,
        state: res.state || 'pending',
      };
      renderSyncBody();
      if (res.sessionId) startSessionPoll(res.sessionId);
    });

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

    $('btn-sync-pair-qr')?.addEventListener('click', async () => {
      stopPoll(true);
      pairSubMode = 'qr';
      const res = await api.sync_pair_offer('qr');
      if (!res.ok) return notify(res.error || '生成失败', 'error');
      activeSession = {
        sessionId: res.sessionId,
        kind: 'offer',
        uri: res.uri,
        code: res.code,
        qrSvg: res.qrSvg,
        state: res.state || 'pending',
      };
      renderSyncBody();
      if (res.sessionId) startSessionPoll(res.sessionId);
    });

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
      if (!uriOrCode) return notify('请输入配对码', 'warn');
      const res = await api.sync_pair_accept(uriOrCode, label);
      if (!res.ok) return notify(res.error || '配对失败', 'error');
      if (isDoneState(res.state)) {
        pairSubMode = null;
        await loadSyncData();
        notify('配对成功', 'info');
        renderSyncBody();
      } else {
        activeSession = {
          sessionId: res.sessionId,
          kind: 'accept',
          state: res.state || 'waiting',
          sas: res.sas || '',
          peerLabel: res.peerLabel || '',
        };
        renderSyncBody();
        if (res.sessionId) startSessionPoll(res.sessionId);
      }
    });

    $('sync-copy-code')?.addEventListener('click', () => {
      copyText(activeSession?.code || activeSession?.uri || '');
    });

    $('sync-cancel-session')?.addEventListener('click', () => {
      stopPoll(true);
      activeSession = null;
      renderSyncBody();
    });

    $('sync-sas-confirm')?.addEventListener('click', async () => {
      const sas = $('sync-sas-input')?.value.trim() || '';
      if (!sas || !activeSession?.sessionId) return notify('请输入 6 位核验码', 'warn');
      const res = await api.sync_confirm_sas(activeSession.sessionId, sas);
      if (!res.ok) return notify(res.error || '核验失败', 'error');
      if (isDoneState(res.state)) {
        stopPoll(false);
        const doneKind = activeSession.kind;
        activeSession = null;
        pairSubMode = null;
        if (doneKind === 'oneshot_recv') {
          await handlePulledNotes(res);
          await loadSyncData();
        } else {
          await loadSyncData();
          notify('配对成功', 'info');
        }
        renderSyncBody();
      } else if (activeSession?.sessionId && !pollTimer) {
        startSessionPoll(activeSession.sessionId);
      }
    });
  };

  await loadSyncData(true);
  renderSyncBody();
}

/* ==========================================================================
   v2 历史版本时间线抽屉
   ========================================================================== */
function toggleHistoryDrawer(force) {
  const next = typeof force === 'boolean' ? force : !state.historyOpen;
  state.historyOpen = next;
  els.btnToggleHistory.classList.toggle('active', next);
  els.historyDrawer.classList.toggle('hidden', !next);
  if (next) {
    renderHistoryDrawer();
  }
}

async function renderHistoryDrawer() {
  if (!state.historyOpen) return;
  if (!state.activeNote) {
    els.historyDrawer.innerHTML = `
      <div class="history-head">
        <span class="history-head-title">历史版本</span>
        <button class="icon-btn" id="hist-close">${icons.ui('close', 15)}</button>
      </div>
      <div class="history-body" style="align-items:center;justify-content:center;color:var(--text-muted);font-size:13px;">未选择笔记</div>
    `;
    els.historyDrawer.querySelector('#hist-close')?.addEventListener('click', () => toggleHistoryDrawer(false));
    return;
  }

  const noteId = state.activeNote.id;
  const res = await api.list_note_history(noteId);
  const versions = res.ok && Array.isArray(res.versions) ? res.versions : [];
  let selectedId = null;
  let previewText = '';

  const paint = () => {
    const listHtml = versions.length
      ? `<div class="timeline-list">${versions
          .map(
            (v) => `
              <button class="timeline-item${selectedId === v.versionId ? ' active' : ''}" data-ver="${escapeHtml(v.versionId)}" type="button">
                <span class="timeline-dot"></span>
                <div class="timeline-time">
                  <span>${formatTime(v.createdAt)}</span>
                  <span class="timeline-label">${escapeHtml(v.label || (v.auto ? '自动' : '手动'))}</span>
                </div>
                <div class="timeline-snippet">${escapeHtml(v.excerpt || v.title || '版本快照')}</div>
              </button>
            `
          )
          .join('')}</div>`
      : `<div style="padding:28px 10px;text-align:center;color:var(--text-muted);font-size:12.5px;">暂无历史版本</div>`;

    const previewHtml = selectedId
      ? `
          <div class="history-preview-box">
            <div class="history-preview-text">${escapeHtml(previewText || '（无文本预览）')}</div>
            <button id="hist-restore-btn" class="btn btn-primary btn-sm" style="width:100%;" type="button">恢复此版本</button>
          </div>
        `
      : '';

    els.historyDrawer.innerHTML = `
      <div class="history-head">
        <span class="history-head-title">历史版本</span>
        <div style="display:flex;align-items:center;gap:4px;">
          <button id="hist-snap-btn" class="btn btn-soft btn-sm" style="height:26px;padding:0 10px;font-size:12px;" type="button">存为版本</button>
          <button class="icon-btn" id="hist-close">${icons.ui('close', 15)}</button>
        </div>
      </div>
      <div class="history-body">${listHtml}</div>
      ${previewHtml}
    `;

    els.historyDrawer.querySelector('#hist-close')?.addEventListener('click', () => toggleHistoryDrawer(false));

    els.historyDrawer.querySelector('#hist-snap-btn')?.addEventListener('click', async () => {
      await flushPendingSave();
      const snapRes = await api.create_note_snapshot(noteId, '手动');
      if (snapRes.ok) {
        notify('已存为版本', 'info');
        renderHistoryDrawer();
      } else {
        notify(snapRes.error || '保存版本失败', 'error');
      }
    });

    els.historyDrawer.querySelectorAll('[data-ver]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        selectedId = btn.dataset.ver;
        const vRes = await api.get_note_version(noteId, selectedId);
        if (vRes.ok && vRes.version?.note) {
          const vn = vRes.version.note;
          if (vn.type === 'text') {
            const tmp = document.createElement('div');
            tmp.innerHTML = vn.content?.html || '';
            previewText = (vn.content?.body || tmp.innerText || vn.title || '').slice(0, 260);
          } else if (vn.type === 'mindmap') {
            previewText = Object.values(vn.content?.nodes || {}).map((x) => x.text).filter(Boolean).join(' · ').slice(0, 240);
          } else if (vn.type === 'topology') {
            previewText = (vn.content?.nodes || []).map((x) => `${x.name || ''}${x.ip ? ' ' + x.ip : ''}`).join(' · ').slice(0, 240);
          } else {
            const sc = (vn.content?.strokes || []).length + (vn.content?.shapes || []).length;
            previewText = `${vn.title || '涂鸦'}（${sc} 笔迹/图形）`;
          }
        }
        paint();
      });
    });

    els.historyDrawer.querySelector('#hist-restore-btn')?.addEventListener('click', async () => {
      if (!selectedId) return;
      const rRes = await api.restore_note_version(noteId, selectedId);
      if (!rRes.ok) return notify(rRes.error || '恢复失败', 'error');
      notify('已恢复版本', 'info');
      await refreshNoteList();
      await openNoteById(noteId);
      renderHistoryDrawer();
    });
  };

  paint();
}

/* ==========================================================================
   v2 全局速记浮窗 (Quick Capture)
   ========================================================================== */
function openQuickCaptureModal() {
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
        </div>
        <button class="icon-btn" id="qc-close">${icons.ui('close', 16)}</button>
      </div>
      <div class="modal-body" style="gap:12px;">
        <textarea id="qc-text" class="quick-capture-textarea" placeholder="记下此刻灵感，或粘贴截图…"></textarea>
        <input id="qc-tags" class="run-input" style="height:36px;" type="text" placeholder="#标签（可选，空格分隔）" autocomplete="off" />
        <div style="display:flex;align-items:center;justify-content:flex-end;gap:8px;">
          <button id="qc-cancel" class="btn btn-soft btn-sm" type="button">取消</button>
          <button id="qc-save" class="btn btn-primary btn-sm" type="button">保存 (Ctrl+Enter)</button>
        </div>
      </div>
    </div>
  `;
  els.modalRoot.appendChild(backdrop);

  const textEl = $('qc-text');
  const tagsEl = $('qc-tags');

  const submitCapture = async () => {
    const text = textEl.value.trim();
    if (!text) return notify('请输入内容', 'warn');
    const tags = tagsEl.value
      .split(/[\s,，]+/)
      .map((t) => t.replace(/^#/, '').trim())
      .filter(Boolean);
    const res = await api.quick_capture(text, tags);
    if (!res.ok) {
      if (res.code === 'LOCKED') {
        state.pendingQuickCapture = true;
        closeModals();
        renderUnlockScreen();
      } else {
        notify(res.error || '保存失败', 'error');
      }
      return;
    }
    closeModals();
    await refreshNoteList();
    notify('已保存', 'info');
  };

  $('qc-close').addEventListener('click', closeModals);
  $('qc-cancel').addEventListener('click', closeModals);
  $('qc-save').addEventListener('click', submitCapture);
  textEl.addEventListener('keydown', (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
      e.preventDefault();
      submitCapture();
    }
  });
  textEl.addEventListener('paste', async (e) => {
    const items = e.clipboardData?.items;
    if (!items) return;
    for (const item of items) {
      if (item.type && item.type.startsWith('image/')) {
        e.preventDefault();
        const file = item.getAsFile();
        if (!file) return;
        const ocrPill = $('qc-ocr-pill');
        ocrPill?.classList.remove('hidden');
        try {
          const dataUrl = await new Promise((resolve, reject) => {
            const reader = new FileReader();
            reader.onload = () => resolve(reader.result);
            reader.onerror = reject;
            reader.readAsDataURL(file);
          });
          const res = await api.ocr_recognize_data_url(dataUrl, null, false);
          if (res.ok && res.text) {
            const start = textEl.selectionStart ?? textEl.value.length;
            const end = textEl.selectionEnd ?? textEl.value.length;
            textEl.value = textEl.value.slice(0, start) + res.text + textEl.value.slice(end);
            textEl.selectionStart = textEl.selectionEnd = start + res.text.length;
          } else {
            notify(res.error || '未识别到文字', 'warn');
          }
        } catch {
          notify('识别失败', 'error');
        } finally {
          ocrPill?.classList.add('hidden');
        }
        return;
      }
    }
  });
  backdrop.addEventListener('click', (e) => {
    if (e.target === backdrop) closeModals();
  });

  setTimeout(() => textEl.focus(), 40);
}

window.__runnoteOpenQuickCapture = () => {
  openQuickCaptureModal();
};

window.__runnoteLock = () => {
  triggerLock();
};

window.__runnoteFlushSave = () => {
  if (state.saveTimer) {
    clearTimeout(state.saveTimer);
    state.saveTimer = null;
  }
  if (!state.pendingSave || !state.activeNote) return Promise.resolve(true);
  return flushPendingSave().then(() => true).catch(() => false);
};

/* ==========================================================================
   v1.2 右侧「分享给其他设备」感应舱、先匹配后发送、来信角标与拖拽排位
   ========================================================================== */
function updateInboxBadge(count) {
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
      const isPhone = String(d.platform || '').toLowerCase() === 'android' || /android|phone|pixel|xiaomi|huawei|oppo|vivo|samsung/i.test(d.label || '');
      return `
        <div class="share-target-card" data-share-device="${escapeHtml(d.id)}" data-share-label="${escapeHtml(d.label || d.id)}">
          <span class="share-target-icon">${icons.ui(isPhone ? 'phone' : 'device', 16)}</span>
          <div class="share-target-text">
            <div class="share-target-name">${escapeHtml(d.label || d.id)}</div>
            <div class="share-target-sub" data-sub-default="${isPhone ? 'Android' : '已配对设备'}">${isPhone ? 'Android' : '已配对设备'}</div>
          </div>
        </div>
      `;
    })
    .join('');

  els.shareDock.innerHTML = `
    <div class="share-dock-head">
      ${icons.ui('send', 15)}
      <span>分享给其他设备</span>
    </div>
    <div class="share-dock-list">
      ${devCards}
      <div class="share-target-card is-match-new" data-share-device="" data-share-label="匹配新设备">
        <span class="share-target-icon">${icons.ui('qr', 16)}</span>
        <div class="share-target-text">
          <div class="share-target-name">匹配新设备</div>
          <div class="share-target-sub" data-sub-default="先匹配再发送">先匹配再发送</div>
        </div>
      </div>
    </div>
  `;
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

function openRelayInlineModal(noteTitle, onSaved) {
  closeModals();
  const backdrop = document.createElement('div');
  backdrop.className = 'modal-backdrop';
  backdrop.innerHTML = `
    <div class="modal-card" style="max-width:540px;">
      <div class="modal-header">
        <h2 class="modal-title">配置自定义中继</h2>
        <button class="icon-btn" id="rly-close">${icons.ui('close', 16)}</button>
      </div>
      <div class="modal-body" style="gap:12px;">
        <span class="pending-note-pill">${icons.ui('send', 13)}<span>待发送：${escapeHtml(noteTitle || '无标题')}</span></span>
        <input id="rly-label" class="run-input" type="text" placeholder="本机名称" value="润记 Windows" autocomplete="off" />
        <input id="rly-uri" class="run-input" type="text" placeholder="粘贴 synctool://relay?... 中继链接" autocomplete="off" />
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
    copyToClipboard(RELAY_DEPLOY_CMD, '已复制命令');
  });
  backdrop.addEventListener('click', (e) => {
    if (e.target === backdrop) closeModals();
  });
  $('rly-save').addEventListener('click', async () => {
    const uri = $('rly-uri')?.value.trim() || '';
    const label = $('rly-label')?.value.trim() || '润记 Windows';
    if (!uri) return notify('请粘贴 synctool://relay 中继链接', 'warn');
    if (!/synctool:\/\/relay/i.test(uri)) return notify('中继链接需包含 synctool://relay', 'warn');
    const res = await api.sync_configure_relay(uri, label);
    if (!res.ok) return notify(res.error || '配置失败', 'error');
    closeModals();
    await refreshPairedDevicesCache();
    if (onSaved) onSaved();
  });
  setTimeout(() => $('rly-uri')?.focus(), 40);
}

async function openMatchAndShareModal(noteId, noteTitle) {
  closePopovers();
  closeModals();

  let mode = 'qr';
  let session = null;
  let pollTimer = null;

  const isDone = (st) => st === 'completed' || st === 'sent';
  const isSending = (st) => st === 'sending' || st === 'paired_sending';
  const isSas = (st) => st === 'sas_required' || st === 'awaiting_sas';

  const stopPoll = (cancelRemote = false) => {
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
    const codeText = session?.code || session?.uri || '';
    const needSas = session && (isSas(session.state) || Boolean(session.sas));
    const statusText = !session
      ? '正在准备…'
      : isSending(session.state)
      ? '正在发送…'
      : needSas
      ? '请核验 6 位码'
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
        ${session?.qrSvg && mode === 'qr' ? `<div class="qr-frame">${session.qrSvg}</div>` : ''}
        ${
          codeText
            ? `<div class="code-copy-box">
                 <span class="code-copy-text" title="${escapeHtml(codeText)}">${escapeHtml(codeText)}</span>
                 <button id="ms-copy" class="btn btn-soft btn-sm" type="button">${icons.ui('copy', 13)}<span>复制</span></button>
               </div>`
            : ''
        }
        ${
          needSas
            ? `<div style="width:100%;display:flex;flex-direction:column;gap:8px;align-items:center;">
                 ${session.sas ? `<div class="sas-box">${escapeHtml(session.sas)}</div>` : ''}
                 <div style="display:flex;gap:8px;width:100%;">
                   <input id="ms-sas-input" class="run-input" style="height:34px;font-family:var(--font-mono);text-align:center;" type="text" placeholder="输入 6 位核验码" value="${escapeHtml(session.sas || '')}" />
                   <button id="ms-sas-ok" class="btn btn-primary btn-sm" type="button">确认</button>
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

    $('ms-copy')?.addEventListener('click', async () => {
      if (!codeText) return;
      try {
        await navigator.clipboard.writeText(codeText);
        notify('已复制', 'info');
      } catch {
        notify('复制失败', 'warn');
      }
    });

    $('ms-cancel')?.addEventListener('click', closeModals);

    $('ms-sas-ok')?.addEventListener('click', async () => {
      const sas = $('ms-sas-input')?.value.trim() || '';
      if (!sas || !session?.sessionId) return notify('请输入 6 位核验码', 'warn');
      const res = await api.sync_confirm_sas(session.sessionId, sas);
      if (!res.ok) return notify(res.error || '核验失败', 'error');
      session.state = res.state || 'sending';
      renderBody();
    });
  };

  const startPoll = (sid) => {
    stopPoll(false);
    pollTimer = setInterval(async () => {
      if (!session || session.sessionId !== sid) {
        stopPoll(false);
        return;
      }
      const res = await api.sync_pair_poll(sid);
      if (!res?.ok) return;
      const changed =
        res.state !== session.state ||
        (res.qrSvg && res.qrSvg !== session.qrSvg) ||
        (res.code && res.code !== session.code) ||
        (res.sas && res.sas !== session.sas);
      session.state = res.state || session.state;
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
          if (fresh.ok && fresh.note) state.activeNote.syncMeta = fresh.note.syncMeta;
          renderNoteMetaBar();
        }
        notify('已匹配并发送', 'info');
      } else if (res.state === 'failed' || res.state === 'cancelled') {
        stopPoll(false);
        if (res.error) notify(res.error, 'error');
        closeModals();
      } else if (changed) {
        renderBody();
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

  // 拖拽准备态及拖拽进行中全局拦截原生选区与原生拖拽（捕获阶段，绝不遗漏）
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

    // 关键：在按下瞬间阻止浏览器原生 mousedown / SelectionController 划词选区启动，并清空残留选区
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
      // 清除此前停留在编辑器/标题框的焦点与残留文本选区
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

    // 1. 先检测右侧分享感应舱落点，再据此避让定位拖拽浮卡（绝不遮挡分享感应舱）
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

    // 2. 检测左侧栏同分区排位落点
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
    if (e.key === 'Escape' && drag) cleanupDrag();
  });

  // 支持拖入本地 .md 文件至左侧栏直接导入加密笔记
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
