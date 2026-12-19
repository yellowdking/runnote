import api, { clearAssetCache, exportDiagnostics } from './bridge.js';
import { noteTypeRegistry } from './core/registry.js';
import { createSevenTapTracker, promptRelayPasscodeModal } from './core/relay-card.js';
import icons, { MODE_META } from './icons.js';

export { createSevenTapTracker, noteTypeRegistry, promptRelayPasscodeModal };
export async function exportActiveNoteAs(kind = 'pdf') {
  if (!state.activeNote || !state.activeEditor) return { ok: false };
  if (!(await flushPendingSave())) return { ok: false };
  const snap = (await state.activeEditor.exportLongPNG?.()) || (await state.activeEditor.exportPNG?.()) || '';
  return kind === 'long-img'
    ? await api.exportNoteLongImage(state.activeNote.id, snap)
    : await api.exportNotePdf(state.activeNote.id, snap);
}
import {
  TRAY_HIDE_ICON_SVG,
  TYPE_FILTER_LABELS,
  bindModalsContext,
  openEmbedPickerModal,
  openExportPopover,
  openNewNotePopover,
  openQuickCaptureModal,
  openSearchModal,
  openSettingsModal,
  openTypeFilterPopover,
  renderInitRetryScreen,
  renderUnlockScreen,
} from './modals.js';
import { normalizeOcrConfig } from './ocr_settings.js';
import { PRESENTER_ICON_SVG, openNotePresenter } from './note_presenter.js';
import {
  applyLockedNoteChrome,
  handleNoteLockButtonClick,
  refreshBiometricStatus,
  renderLockedNoteGate,
  syncNoteLockButtonUI,
} from './note_lock.js';
import { mountGraphView } from './graph_view.js';
import { mountTodoBoard } from './todo_board.js';
import { mountNodeLinksCompanion } from './editors/node-links-companion.js';
import { VOICE_ICON_SVG, normalizeVoiceConfig } from './editors/voice-editor.js';
import {
  RELAY_DEPLOY_CMD,
  bindSyncAppContext,
  checkSyncInboxQuietly,
  copyToClipboard,
  hideShareDock,
  initSidebarDragAndShare,
  openNewNotebookModal,
  openSyncModal,
  refreshPairedDevicesCache,
  renderHistoryDrawer,
  renderRelayDeployGuideHtml,
  startInboxMonitor,
  toggleHistoryDrawer,
  updateInboxBadge,
} from './sync_modal.js';

const IS_MAC =
  /Mac|iPod|iPhone|iPad/.test((typeof navigator !== 'undefined' && navigator.platform) || '') ||
  (typeof document !== 'undefined' && document.documentElement?.dataset?.platform === 'macos');
const DEFAULT_DEVICE_LABEL = IS_MAC ? '润记 macOS' : '润记 Windows';
let lastImeEndTs = 0;
if (typeof window !== 'undefined') {
  window.addEventListener('compositionend', () => {
    lastImeEndTs = Date.now();
  }, true);
}

const EDITOR_MODULES = {
  text: './editors/text-editor.js',
  sketch: './editors/sketch-editor.js',
  mindmap: './editors/mindmap-editor.js',
  topology: './editors/topology-editor.js',
  voice: './editors/voice-editor.js',
};

const state = {
  status: null,
  config: {
    theme: 'light',
    idleLockMin: 0,
    lockOnMinimize: false,
    sidebarCollapsed: false,
    minimizeToTray: true,
    quickCaptureHotkey: 'Ctrl+Alt+N',
    notebooks: [{ id: 'nb-default', name: '默认笔记本', color: 'jade' }],
    lastNoteId: null,
  },
  notes: [],
  templates: [],
  activeNote: null,
  activeNoteLocked: false,
  activeEditor: null,
  filterType: 'all',
  filterView: 'all', // 'all' | 'favorite' | 'trash' | 'notebook'
  filterNotebookId: null,
  returnContext: null, // { fromNoteId, fromTitle }
  returnStack: [],
  saveTimer: null,
  pendingSave: false,
  saveInFlight: null,
  historyOpen: false,
  pendingQuickCapture: false,
  ocrConfig: normalizeOcrConfig({}),
  voiceConfig: normalizeVoiceConfig({}),
  inboxCount: 0,
  inboxInterval: null,
  pairedDevices: [],
  justDraggedTs: 0,
  activeModalCleanup: null,
  lastActivityTs: Date.now(),
  idleInterval: null,
  idleBound: false,
  openSeq: 0,
  noteSwitchBusy: false,
  lockingInProgress: false,
  restoringBackup: false,
  confirmEmptyTrash: false,
  confirmEmptyTimer: null,
  todoBoardOpen: false,
  todoBoardCtrl: null,
  todoPendingCount: 0,
  todoAlertInterval: null,
  graphViewOpen: false,
  graphViewCtrl: null,
  linksCompanionCtrl: null,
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
  btnExportMenu: $('btn-export-menu'),
  btnQuickLock: $('btn-quick-lock'),
  btnHideTray: $('btn-hide-tray'),
  btnOpenSettings: $('btn-open-settings'),
  btnOpenSearch: $('btn-open-search'),
  iconSearchSlot: $('icon-search-slot'),
  btnQuickCapture: $('btn-quick-capture'),
  btnNewNote: $('btn-new-note'),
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
  btnNotePreview: $('btn-note-preview'),
  btnNoteLock: $('btn-note-lock'),
  btnNotePin: $('btn-note-pin'),
  btnNoteFav: $('btn-note-fav'),
  btnNoteDup: $('btn-note-dup'),
  btnNoteTrash: $('btn-note-trash'),
  editorStage: document.querySelector('.editor-stage'),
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

function mergePreservedNodeLinks(nextContent, prevContent) {
  if (!nextContent || typeof nextContent !== 'object') return nextContent;
  if (nextContent.nodeLinks !== undefined) return nextContent;
  const prevLinks = prevContent?.nodeLinks;
  if (!prevLinks || typeof prevLinks !== 'object' || !Object.keys(prevLinks).length) {
    return nextContent;
  }
  return { ...nextContent, nodeLinks: structuredClone(prevLinks) };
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
  window.dispatchEvent(new CustomEvent('runnote:close-modals'));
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

  if (state.config.sidebarCollapsed) {
    state.config.sidebarCollapsed = false;
    api.save_config({ sidebarCollapsed: false });
  }
  els.appShell.classList.remove('focus-mode');
  updateVaultStatusUI();

  els.authScreen.classList.add('hidden');
  els.appShell.classList.remove('hidden');

  const tplRes = await api.get_templates();
  if (tplRes.ok && Array.isArray(tplRes.templates)) {
    state.templates = tplRes.templates;
  }
  const ocrRes = await api.ocr_get_config();
  if (ocrRes.ok) {
    state.ocrConfig = normalizeOcrConfig(ocrRes);
  }
  const voiceRes = await api.voice_get_config();
  if (voiceRes?.ok) {
    state.voiceConfig = normalizeVoiceConfig(voiceRes);
  }

  await refreshNoteList();
  refreshBiometricStatus(api);
  renderNavSection();
  refreshTodoPendingCount();
  startTodoReminderMonitor();
  startIdleMonitor();
  startInboxMonitor();
  refreshPairedDevicesCache();

  // 默认进入空闲工作台，不自动打开任何笔记
  renderEmptyStage();

  if (state.pendingQuickCapture) {
    state.pendingQuickCapture = false;
    openQuickCaptureModal();
  }
}

function updateVaultStatusUI() {
  const isProtected = state.status?.authMode === 'password';
  els.vaultDot.className = `vault-dot ${isProtected ? 'protected' : 'local'}`;
  els.vaultStatusLabel.textContent = isProtected ? '已设密码' : '密码关闭';
  els.btnQuickLock.innerHTML = icons.ui(isProtected ? 'lock' : 'unlock', 16);
  els.btnQuickLock.title = isProtected ? (IS_MAC ? '锁屏 (⌘L)' : '锁屏 (Ctrl+L)') : '密码设置';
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
  const todoBadge =
    state.todoPendingCount > 0
      ? `<span class="nav-chip-badge">${state.todoPendingCount > 99 ? '99+' : state.todoPendingCount}</span>`
      : '';
  const isTypeFiltered = state.filterType !== 'all';
  const typeChipIcon = !isTypeFiltered
    ? ''
    : state.filterType === 'voice'
      ? VOICE_ICON_SVG
      : icons.modeIcon(state.filterType, 12);
  const typeChipLabel = TYPE_FILTER_LABELS[state.filterType] || '类型';
  const chips = [
    `<button class="nav-chip${!state.todoBoardOpen && !state.graphViewOpen && state.filterView === 'all' ? ' active' : ''}" data-view="all">${icons.ui('folder', 12)}<span>全部</span></button>`,
    `<button class="nav-chip${!state.todoBoardOpen && !state.graphViewOpen && state.filterView === 'favorite' ? ' active' : ''}" data-view="favorite">${icons.ui('star', 12)}<span>星标</span></button>`,
    `<button class="nav-chip${state.todoBoardOpen ? ' active' : ''}" data-action="open-todos">${icons.ui('checklist', 12)}<span>待办</span>${todoBadge}</button>`,
    `<button class="nav-chip${state.graphViewOpen ? ' active' : ''}" data-action="open-graph">${icons.ui('topology', 12)}<span>图谱</span></button>`,
    `<button class="nav-chip${isTypeFiltered ? ' active' : ''}" data-action="pick-type" title="按类型筛选">${typeChipIcon}<span>${escapeHtml(typeChipLabel)}</span><span class="nav-chip-caret">▾</span></button>`,
    ...notebooks.map(
      (nb) =>
        `<button class="nav-chip${!state.todoBoardOpen && !state.graphViewOpen && state.filterView === 'notebook' && state.filterNotebookId === nb.id ? ' active' : ''}" data-view="notebook" data-nb="${escapeHtml(nb.id)}"><span>${escapeHtml(nb.name)}</span></button>`
    ),
    `<button class="nav-chip${!state.todoBoardOpen && !state.graphViewOpen && state.filterView === 'trash' ? ' active' : ''}" data-view="trash">${icons.ui('trash', 12)}<span>回收站</span></button>`,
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
  const isTrashView = state.filterView === 'trash';
  const trashBannerHtml = isTrashView
    ? `<div class="trash-banner"><span>30 天后自动清除</span>${
        state.notes.length
          ? `<button id="btn-empty-trash" class="btn ${state.confirmEmptyTrash ? 'btn-danger' : 'btn-soft'} btn-sm" type="button">${
              state.confirmEmptyTrash ? '确定清空' : '清空回收站'
            }</button>`
          : ''
      }</div>`
    : '';

  if (!state.notes.length) {
    els.noteList.innerHTML = `${trashBannerHtml}
      <div class="empty-state" style="padding:36px 14px;">
        <div style="font-size:12.5px;color:var(--text-muted);">${
          isTrashView ? '回收站空空如也' : '暂无符合条件的笔记'
        }</div>
      </div>
    `;
    return;
  }

  els.noteList.innerHTML =
    trashBannerHtml +
    state.notes
      .map((n) => {
      const isActive = state.activeNote?.id === n.id;
      const tagsHtml = (n.tags || [])
        .slice(0, 2)
        .map((t) => `<span class="mini-tag">#${escapeHtml(t)}</span>`)
        .join('');
      const lockMark = n.noteLocked ? `<span class="note-lock-mini" title="已加锁">${icons.ui('lock', 11)}</span>` : '';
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
      const metaLeft = n.noteLocked
        ? `<span class="note-locked-excerpt">${escapeHtml(n.excerpt || '已加锁')}</span>`
        : tagsHtml || (n.type === 'voice' ? '语音' : MODE_META[n.type]?.label || '');

      return `
        <div class="note-card${isActive ? ' active' : ''}" data-note-id="${escapeHtml(n.id)}" data-pinned="${n.pinned ? '1' : '0'}">
          <div class="note-card-header">
            <span class="note-type-dot type-${escapeHtml(n.type)}">${n.type === 'voice' ? VOICE_ICON_SVG : icons.modeIcon(n.type, 13)}</span>
            <span class="note-card-title">${escapeHtml(n.title || '无标题笔记')}</span>
            ${lockMark}
            ${badges ? `<span class="note-card-badges">${badges}</span>` : ''}
          </div>
          <div class="note-card-meta">
            <span class="note-card-tags">${metaLeft}</span>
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
  if (state.activeNote && state.activeEditor?.flushBeforeSave) {
    try {
      await state.activeEditor.flushBeforeSave();
    } catch {}
  }
  if (state.saveInFlight) {
    const prevOk = await state.saveInFlight;
    if (!prevOk || !state.pendingSave || !state.activeNote) return prevOk;
  }
  if (!state.pendingSave || !state.activeNote) return true;
  const targetNote = state.activeNote;
  const targetId = targetNote.id;
  state.pendingSave = false;
  if (state.activeEditor?.getContent) {
    targetNote.content = mergePreservedNodeLinks(state.activeEditor.getContent(), targetNote.content);
  }
  setSaveStatus('saving');
  const task = (async () => {
    const res = await api.save_note(targetNote);
    if (res.ok) {
      targetNote.updatedAt = res.updatedAt || new Date().toISOString();
      const nextSyncMeta = res.syncMeta || res.summary?.syncMeta || res.note?.syncMeta;
      if (nextSyncMeta) {
        targetNote.syncMeta = nextSyncMeta;
      } else if (typeof res.summary?.rev === 'number') {
        targetNote.syncMeta = { ...(targetNote.syncMeta || {}), rev: res.summary.rev };
      }
      if (state.activeNote?.id === targetId && !state.pendingSave) {
        setSaveStatus('saved');
      }
      const idx = state.notes.findIndex((n) => n.id === targetId);
      if (idx >= 0 && res.summary) {
        state.notes[idx] = { ...state.notes[idx], ...res.summary };
        renderNoteList();
      }
      if (state.activeNote?.id === targetId) {
        renderNoteMetaBar();
        state.linksCompanionCtrl?.syncCanvasNodes?.();
      }
      if (state.historyOpen && state.activeNote?.id === targetId) {
        renderHistoryDrawer();
      }
      refreshTodoPendingCount();
      return true;
    }
    if (state.activeNote?.id === targetId) {
      state.pendingSave = true;
      setSaveStatus('error');
    }
    if (!state.lockingInProgress) {
      notify(res.error || '保存失败', 'error');
    }
    return false;
  })();
  state.saveInFlight = task;
  try {
    return await task;
  } finally {
    if (state.saveInFlight === task) {
      state.saveInFlight = null;
    }
  }
}

function scheduleSave() {
  if (state.restoringBackup || !state.status?.unlocked) return;
  state.pendingSave = true;
  setSaveStatus('saving');
  if (state.saveTimer) {
    clearTimeout(state.saveTimer);
    state.saveTimer = null;
  }
  if (state.lockingInProgress) return;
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

function syncNoteChromeVisibility(hasNote) {
  const show = Boolean(hasNote);
  if (!show) {
    if (document.activeElement === els.titleInput) {
      els.titleInput.blur();
    }
    els.titleInput.value = '';
    els.btnReturnSource.classList.add('hidden');
  }
  els.titleInput.readOnly = false;
  els.titleInput.classList.toggle('hidden', !show);
  els.modeBadge.classList.toggle('hidden', !show);
  els.noteMetaBar.classList.toggle('hidden', !show);
  els.saveStatusPill.classList.toggle('hidden', !show);
  els.btnToggleHistory.classList.toggle('hidden', !show);
  els.btnExportMenu.classList.toggle('hidden', !show);
}

async function closeActiveNote({ skipFlush = false } = {}) {
  const mySeq = ++state.openSeq;
  if (skipFlush) {
    if (state.saveTimer) {
      clearTimeout(state.saveTimer);
      state.saveTimer = null;
    }
    state.pendingSave = false;
  } else if (state.activeNote) {
    const ok = await flushPendingSave();
    if (!ok || mySeq !== state.openSeq) return false;
  }
  if (state.historyOpen) {
    state.historyOpen = false;
    els.btnToggleHistory.classList.remove('active');
    els.historyDrawer.classList.add('hidden');
  }
  closePopovers();
  window.dispatchEvent(new CustomEvent('runnote:note-switched'));
  state.returnStack = [];
  state.returnContext = null;
  updateReturnPill();
  if (state.config.lastNoteId !== null) {
    state.config.lastNoteId = null;
    api.save_config({ lastNoteId: null });
  }
  if (els.appShell.classList.contains('focus-mode') || state.config.sidebarCollapsed) {
    els.appShell.classList.remove('focus-mode');
    state.config.sidebarCollapsed = false;
    api.save_config({ sidebarCollapsed: false });
  }
  renderEmptyStage();
  return true;
}

async function openNoteById(noteId, jumpMeta = null) {
  if (!noteId) return false;
  const mySeq = ++state.openSeq;
  const savedOk = await flushPendingSave();
  if (!savedOk || mySeq !== state.openSeq) return false;

  const res = await api.get_note(noteId);
  if (mySeq !== state.openSeq) return false;
  if (!res.ok || !res.note) {
    notify(res.error || '无法打开该笔记', 'error');
    return false;
  }

  // 管理跨笔记与跨图示跳转返回栈
  if (jumpMeta && jumpMeta.fromNoteId && jumpMeta.fromNoteId !== noteId) {
    if (
      state.returnContext?.fromNoteId &&
      state.returnContext.fromNoteId !== jumpMeta.fromNoteId &&
      state.returnContext.fromNoteId !== noteId
    ) {
      state.returnStack.push(state.returnContext);
      if (state.returnStack.length > 24) state.returnStack.shift();
    }
    state.returnContext = jumpMeta;
  } else if (!jumpMeta) {
    if (state.returnContext?.fromNoteId === noteId) {
      state.returnContext = state.returnStack.pop() || null;
    } else {
      state.returnStack = [];
      state.returnContext = null;
    }
  }

  window.dispatchEvent(new CustomEvent('runnote:note-switched'));
  unmountLinksCompanion();
  unmountTodoBoard();
  unmountGraphView();
  const prevEditor = state.activeEditor;
  state.activeEditor = null;
  state.activeNote = null;
  state.activeNoteLocked = false;
  if (prevEditor?.destroy) {
    try {
      prevEditor.destroy();
    } catch (e) {
      console.warn('Editor destroy warning:', e);
    }
  }
  state.activeNote = res.note;
  state.config.lastNoteId = res.note.id;
  api.save_config({ lastNoteId: res.note.id });

  // 更新顶栏 & 元数据栏
  syncNoteChromeVisibility(true);
  updateReturnPill();
  els.titleInput.value = res.note.title || '';
  if (res.note.type === 'voice') {
    els.modeBadge.innerHTML = `${VOICE_ICON_SVG}<span>语音</span>`;
  } else {
    const meta = MODE_META[res.note.type] || MODE_META.text;
    els.modeBadge.innerHTML = `${icons.ui(meta.icon, 13)}<span>${meta.label}</span>`;
  }

  if (res.locked) {
    if (state.historyOpen) {
      state.historyOpen = false;
      els.btnToggleHistory.classList.remove('active');
      els.historyDrawer.classList.add('hidden');
    }
    state.activeNoteLocked = true;
    applyLockedNoteChrome(els, true);
    renderNoteList();
    await renderLockedNoteGate(els.editorMount, res.note, {
      api,
      state,
      icons,
      escapeHtml,
      onNoteUnlocked: async (unlockedNote, summary) => {
        if (state.activeNote?.id !== res.note.id) return;
        const idx = state.notes.findIndex((x) => x.id === res.note.id);
        if (idx >= 0 && summary) state.notes[idx] = { ...state.notes[idx], ...summary };
        refreshTodoPendingCount();
        await mountNoteEditorInstance(unlockedNote, ++state.openSeq);
      },
    });
    return true;
  }

  return await mountNoteEditorInstance(res.note, mySeq);
}

async function lockActiveNoteInStage(noteId, summary = null) {
  const mySeq = ++state.openSeq;
  if (state.historyOpen) {
    state.historyOpen = false;
    els.btnToggleHistory.classList.remove('active');
    els.historyDrawer.classList.add('hidden');
  }
  unmountLinksCompanion();
  const prevEditor = state.activeEditor;
  state.activeEditor = null;
  if (prevEditor?.destroy) {
    try {
      prevEditor.destroy();
    } catch {}
  }
  const lockedRes = await api.get_note(noteId);
  if (mySeq !== state.openSeq || !lockedRes?.ok || !lockedRes.note) return;
  state.activeNote = lockedRes.note;
  state.activeNoteLocked = true;
  syncNoteChromeVisibility(true);
  applyLockedNoteChrome(els, true);
  renderNoteList();
  await renderLockedNoteGate(els.editorMount, lockedRes.note, {
    api,
    state,
    icons,
    escapeHtml,
    onNoteUnlocked: async (unlockedNote, nextSummary) => {
      if (state.activeNote?.id !== noteId) return;
      const idx = state.notes.findIndex((x) => x.id === noteId);
      if (idx >= 0 && (nextSummary || summary)) state.notes[idx] = { ...state.notes[idx], ...(nextSummary || summary) };
      refreshTodoPendingCount();
      await mountNoteEditorInstance(unlockedNote, ++state.openSeq);
    },
  });
}

async function mountNoteEditorInstance(noteObj, mySeq) {
  state.activeNote = noteObj;
  state.activeNoteLocked = false;
  syncNoteChromeVisibility(true);
  els.titleInput.value = noteObj.title || '';
  renderNoteMetaBar();
  renderNoteList();

  // 动态挂载对应模式编辑器
  unmountLinksCompanion();
  if (state.activeEditor?.destroy) {
    try { state.activeEditor.destroy(); } catch {}
    state.activeEditor = null;
  }
  els.editorMount.innerHTML = '';
  const modulePath = noteTypeRegistry.resolveModulePath(noteObj.type) || EDITOR_MODULES[noteObj.type] || EDITOR_MODULES.text;
  try {
    const mod = await import(modulePath);
    if (mySeq !== state.openSeq || state.activeNote?.id !== noteObj.id) return false;
    const ctx = buildEditorContext(noteObj.id);
    const inst = mod.createEditor(els.editorMount, structuredClone(noteObj), ctx);
    if (mySeq !== state.openSeq || state.activeNote?.id !== noteObj.id) {
      try {
        inst?.destroy?.();
      } catch {}
      return false;
    }
    state.activeEditor = inst;
    if (els.editorStage) {
      state.linksCompanionCtrl = mountNodeLinksCompanion(els.editorStage, {
        api,
        icons,
        escapeHtml,
        notify,
        getNote: () => state.activeNote,
        getLiveContent: () =>
          state.activeEditor?.getContent
            ? mergePreservedNodeLinks(state.activeEditor.getContent(), state.activeNote?.content)
            : state.activeNote?.content,
        onFlushSave: () => flushPendingSave(),
        onNodeLinksUpdated: (nextNodeLinks, updatedAt, syncMeta, summary) => {
          if (!state.activeNote || state.activeNote.id !== noteObj.id) return;
          state.activeNote.content = { ...(state.activeNote.content || {}), nodeLinks: structuredClone(nextNodeLinks) };
          if (updatedAt) state.activeNote.updatedAt = updatedAt;
          if (syncMeta) state.activeNote.syncMeta = syncMeta;
          const sIdx = state.notes.findIndex((x) => x.id === noteObj.id);
          if (sIdx >= 0 && summary) {
            state.notes[sIdx] = { ...state.notes[sIdx], ...summary };
            renderNoteList();
          }
          renderNoteMetaBar();
        },
        onNotesChanged: () => refreshNoteList(),
        onOpenNote: (tid, jMeta) => openNoteById(tid, jMeta),
        onReloadSketch: async (nid, nextContent) => {
          if (!state.activeNote || state.activeNote.id !== nid) return;
          state.activeNote.content = mergePreservedNodeLinks(nextContent, state.activeNote.content);
          const sv = await api.save_note(state.activeNote);
          if (sv?.ok) {
            if (sv.updatedAt) state.activeNote.updatedAt = sv.updatedAt;
            if (sv.syncMeta) state.activeNote.syncMeta = sv.syncMeta;
            const sIdx = state.notes.findIndex((x) => x.id === nid);
            if (sIdx >= 0 && sv.summary) state.notes[sIdx] = { ...state.notes[sIdx], ...sv.summary };
            await mountNoteEditorInstance(state.activeNote, ++state.openSeq);
          }
        },
      });
    }
    setSaveStatus('saved');
    if (state.historyOpen) {
      renderHistoryDrawer();
    }
    return true;
  } catch (err) {
    if (mySeq !== state.openSeq) return false;
    console.error('Failed to mount editor:', modulePath, err);
    els.editorMount.innerHTML = `
      <div class="empty-state">
        <div class="empty-state-icon">${icons.modeIcon(noteObj.type, 26)}</div>
        <div>编辑器模块暂不可用</div>
      </div>
    `;
    return false;
  }
}

function buildEditorContext(noteId) {
  return {
    api,
    theme: 'light',
    icons,
    onChange(newContent) {
      if (!state.activeNote || state.activeNote.id !== noteId) return;
      state.activeNote.content = mergePreservedNodeLinks(newContent, state.activeNote.content);
      scheduleSave();
    },
    async onFlushSave() {
      await flushPendingSave();
    },
    async onNotesChanged() {
      await refreshNoteList();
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
    async onSaveAsset(dataUrl, mime = 'image/png', targetNoteId = noteId) {
      return await api.save_asset(dataUrl, mime, targetNoteId);
    },
    async getAssetUrl(assetId) {
      return await api.getAssetUrl(assetId);
    },
    ocrAutoIndex() {
      return Boolean(state.ocrConfig?.configured && state.ocrConfig?.autoIndex);
    },
    async onCreateTextFromOcr(title, text, fmt = 'text') {
      const nbId = state.activeNote?.notebookId || state.config.notebooks[0]?.id || 'nb-default';
      let res;
      if (fmt === 'markdown') {
        res = await api.import_markdown_note(title || '识字笔记', String(text || ''), nbId);
      } else {
        const paras = String(text || '')
          .split(/\r?\n/)
          .map((l) => `<p>${escapeHtml(l) || '<br>'}</p>`)
          .join('');
        res = await api.create_note({
          type: 'text',
          title: title || '识字笔记',
          notebookId: nbId,
          content: { html: paras || '<p><br></p>', embeds: [] },
        });
      }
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
  if (!res.ok || !res.note || res.locked) return null;
  const srcNote = res.note;
  const modPath = noteTypeRegistry.has(srcNote.type) ? noteTypeRegistry.resolveModulePath(srcNote.type) : EDITOR_MODULES[srcNote.type];
  if (!modPath) return null;

  const offscreen = document.createElement('div');
  offscreen.style.cssText = 'position:fixed;left:-9999px;top:-9999px;width:820px;height:520px;opacity:0;pointer-events:none;';
  document.body.appendChild(offscreen);
  let inst = null;
  let snapDestroyed = false;
  try {
    const mod = await import(modPath);
    inst = mod.createEditor(offscreen, structuredClone(srcNote), {
      api,
      theme: 'light',
      icons,
      onChange() {},
      onNotify() {},
      onOpenNote() {},
      onSaveAsset: (d, m) => (snapDestroyed ? Promise.resolve({ ok: false }) : api.save_asset(d, m)),
      getAssetUrl: (id) => (snapDestroyed ? Promise.resolve('') : api.getAssetUrl(id)),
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
    snapDestroyed = true;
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
  syncNoteLockButtonUI(els.btnNoteLock, n, summary, icons);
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

function unmountLinksCompanion() {
  if (state.linksCompanionCtrl) {
    try {
      state.linksCompanionCtrl.destroy();
    } catch {}
    state.linksCompanionCtrl = null;
  }
}

function unmountGraphView() {
  if (state.graphViewCtrl) {
    try {
      state.graphViewCtrl.destroy();
    } catch {}
    state.graphViewCtrl = null;
  }
  if (state.graphViewOpen) {
    state.graphViewOpen = false;
    renderNavSection();
  }
}

async function openGraphView() {
  const mySeq = ++state.openSeq;
  if (!(await flushPendingSave()) || mySeq !== state.openSeq) return false;
  if (state.historyOpen) {
    state.historyOpen = false;
    els.btnToggleHistory.classList.remove('active');
    els.historyDrawer.classList.add('hidden');
  }
  closePopovers();
  window.dispatchEvent(new CustomEvent('runnote:note-switched'));
  unmountLinksCompanion();
  const prevEditor = state.activeEditor;
  state.activeEditor = null;
  state.activeNote = null;
  if (prevEditor?.destroy) {
    try {
      prevEditor.destroy();
    } catch {}
  }
  unmountTodoBoard();
  unmountGraphView();
  state.graphViewOpen = true;
  state.activeNoteLocked = false;
  syncNoteChromeVisibility(false);
  renderNavSection();
  renderNoteList();
  state.graphViewCtrl = mountGraphView(els.editorMount, {
    api,
    icons,
    escapeHtml,
    notify,
    theme: 'light',
    onOpenNote: (nid) => openNoteById(nid),
  });
  return true;
}

function unmountTodoBoard() {
  if (state.todoBoardCtrl) {
    try {
      state.todoBoardCtrl.destroy();
    } catch {}
    state.todoBoardCtrl = null;
  }
  if (state.todoBoardOpen) {
    state.todoBoardOpen = false;
    renderNavSection();
  }
}

async function refreshTodoPendingCount() {
  if (!state.status?.unlocked) return;
  const res = await api.listGlobalTodos('all');
  if (res?.ok && res.counts && state.status?.unlocked) {
    state.todoPendingCount = Number(res.counts.pending || 0);
    renderNavSection();
  }
}

async function openTodoBoardView() {
  const mySeq = ++state.openSeq;
  if (!(await flushPendingSave()) || mySeq !== state.openSeq) return false;
  if (state.historyOpen) {
    state.historyOpen = false;
    els.btnToggleHistory.classList.remove('active');
    els.historyDrawer.classList.add('hidden');
  }
  closePopovers();
  window.dispatchEvent(new CustomEvent('runnote:note-switched'));
  unmountLinksCompanion();
  const prevEditor = state.activeEditor;
  state.activeEditor = null;
  state.activeNote = null;
  if (prevEditor?.destroy) {
    try {
      prevEditor.destroy();
    } catch {}
  }
  unmountTodoBoard();
  unmountGraphView();
  state.todoBoardOpen = true;
  state.activeNoteLocked = false;
  syncNoteChromeVisibility(false);
  renderNavSection();
  renderNoteList();
  state.todoBoardCtrl = mountTodoBoard(els.editorMount, {
    api,
    icons,
    escapeHtml,
    notify,
    onOpenNote: (nid) => openNoteById(nid),
    onTodoMutated: async ({ counts, refreshNotes }) => {
      if (counts) {
        state.todoPendingCount = Number(counts.pending || 0);
        renderNavSection();
      }
      if (refreshNotes) {
        await refreshNoteList();
      }
    },
  });
  return true;
}

const _seenTodoAlerts = new Set();

function handleDueTodoAlert(alert) {
  if (!alert || !state.status?.unlocked) return;
  const key = `${alert.id || ''}|${alert.dueAt || ''}`;
  if (_seenTodoAlerts.has(key)) return;
  _seenTodoAlerts.add(key);
  notify(`待办：${alert.text || ''}`, 'warn');
  refreshTodoPendingCount();
  state.todoBoardCtrl?.refresh?.();
}

function startTodoReminderMonitor() {
  if (state.todoAlertInterval) clearInterval(state.todoAlertInterval);
  state.todoAlertInterval = setInterval(async () => {
    if (!state.status?.unlocked || state.lockingInProgress) return;
    const res = await api.todoPollDueAlerts();
    if (res?.ok && Array.isArray(res.alerts)) {
      for (const al of res.alerts) handleDueTodoAlert(al);
    }
  }, 15000);
}

function renderEmptyStage() {
  if (state.historyOpen) {
    state.historyOpen = false;
    els.btnToggleHistory.classList.remove('active');
    els.historyDrawer.classList.add('hidden');
  }
  window.dispatchEvent(new CustomEvent('runnote:note-switched'));
  unmountLinksCompanion();
  unmountTodoBoard();
  unmountGraphView();
  const prevEditor = state.activeEditor;
  state.activeEditor = null;
  state.activeNote = null;
  state.activeNoteLocked = false;
  if (prevEditor?.destroy) {
    try {
      prevEditor.destroy();
    } catch {}
  }
  syncNoteChromeVisibility(false);
  renderNoteList();
  els.editorMount.innerHTML = `
    <div class="empty-state">
      <div class="empty-state-icon">${icons.ui('logo', 28)}</div>
      <div class="empty-state-title">选择或新建笔记</div>
      <div class="empty-create-pills">
        <button class="btn btn-soft btn-sm empty-create-pill" data-empty-create="text" type="button">${icons.ui('text', 14)}<span>图文</span></button>
        <button class="btn btn-soft btn-sm empty-create-pill" data-empty-create="sketch" type="button">${icons.ui('sketch', 14)}<span>涂鸦</span></button>
        <button class="btn btn-soft btn-sm empty-create-pill" data-empty-create="mindmap" type="button">${icons.ui('mindmap', 14)}<span>导图</span></button>
        <button class="btn btn-soft btn-sm empty-create-pill" data-empty-create="topology" type="button">${icons.ui('topology', 14)}<span>拓扑</span></button>
        <button class="btn btn-soft btn-sm empty-create-pill" data-empty-create="voice" type="button">${VOICE_ICON_SVG}<span>语音</span></button>
      </div>
    </div>
  `;
  els.editorMount.querySelectorAll('[data-empty-create]').forEach((btn) => {
    btn.addEventListener('click', () => createNewNote(btn.dataset.emptyCreate));
  });
}

async function createNewNote(type) {
  closePopovers();
  if (!(await flushPendingSave())) return;
  const titles = {
    text: '新建图文笔记',
    sketch: '新建涂鸦画板',
    mindmap: '新建思维导图',
    topology: '新建网络拓扑图',
    voice: '新建语音笔记',
  };
  const notebookId =
    state.filterView === 'notebook' && state.filterNotebookId
      ? state.filterNotebookId
      : state.config.notebooks[0]?.id || 'nb-default';

  const res = await api.create_note({
    type,
    title: titles[type] || noteTypeRegistry.resolveNewTitle(type) || '新建笔记',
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
  if (await openNoteById(res.note.id)) {
    els.titleInput.focus();
    els.titleInput.select();
  }
}

async function createFromTemplate(templateId) {
  closePopovers();
  if (!(await flushPendingSave())) return;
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
  renderNavSection();
}

/* ==========================================================================
   锁屏与闲置自动锁屏
   ========================================================================== */
async function triggerLock() {
  if (state.lockingInProgress) return;
  state.lockingInProgress = true;
  let res;
  try {
    try {
      await flushPendingSave();
    } catch {}
    res = await api.lock_vault();
  } catch (err) {
    state.lockingInProgress = false;
    notify(err?.message || '锁屏失败', 'error');
    return;
  }
  if (!res.ok) {
    state.lockingInProgress = false;
    if (res.code === 'NO_PASSWORD_SET') {
      notify('请先设置密码', 'warn');
      openSettingsModal(true);
      return;
    }
    notify(res.error || '锁屏失败', 'error');
    return;
  }
  if (state.saveTimer) {
    clearTimeout(state.saveTimer);
    state.saveTimer = null;
  }
  state.pendingSave = false;
  state.openSeq++;
  window.dispatchEvent(new CustomEvent('runnote:note-switched'));
  state.returnStack = [];
  state.returnContext = null;
  toggleHistoryDrawer(false);
  hideShareDock();
  if (state.inboxInterval) {
    clearInterval(state.inboxInterval);
    state.inboxInterval = null;
  }
  if (state.todoAlertInterval) {
    clearInterval(state.todoAlertInterval);
    state.todoAlertInterval = null;
  }
  state.todoPendingCount = 0;
  unmountLinksCompanion();
  unmountTodoBoard();
  unmountGraphView();
  updateInboxBadge(0);
  state.pairedDevices = [];
  state.status = res.status || { ...state.status, unlocked: false };
  const prevEditor = state.activeEditor;
  state.activeEditor = null;
  state.activeNote = null;
  state.activeNoteLocked = false;
  if (prevEditor?.destroy) {
    try {
      prevEditor.destroy();
    } catch {}
  }
  state.notes = [];
  syncNoteChromeVisibility(false);
  els.noteList.innerHTML = '';
  els.editorMount.innerHTML = '';
  closePopovers();
  closeModals();
  clearAssetCache();
  try {
    renderUnlockScreen();
  } finally {
    state.lockingInProgress = false;
  }
}

let lastIdleTouchTs = 0;
function isIdleLockExpired(now = Date.now()) {
  const mins = Number(state.config.idleLockMin || 0);
  if (mins <= 0 || !state.status?.unlocked || state.status?.authMode !== 'password') return false;
  return now - state.lastActivityTs >= mins * 60 * 1000;
}

function startIdleMonitor() {
  if (state.idleInterval) clearInterval(state.idleInterval);
  state.lastActivityTs = Date.now();
  if (!state.idleBound) {
    state.idleBound = true;
    const bump = () => {
      const now = Date.now();
      if (isIdleLockExpired(now)) return void triggerLock();
      if (document.hidden) return;
      state.lastActivityTs = now;
      if (state.status?.unlocked && now - lastIdleTouchTs >= 8000) {
        lastIdleTouchTs = now;
        api.touch_activity?.();
      }
    };
    ['mousemove', 'keydown', 'pointerdown', 'wheel'].forEach((evt) =>
      window.addEventListener(evt, bump, { passive: true })
    );
    const onWake = async () => {
      if (document.hidden || !state.status?.unlocked) return;
      if (isIdleLockExpired()) return void triggerLock();
      const st = await api.get_vault_status();
      if (st?.ok && !st.unlocked && state.status?.unlocked) triggerLock();
    };
    document.addEventListener('visibilitychange', onWake);
    window.addEventListener('focus', onWake);
  }
  state.idleInterval = setInterval(() => {
    if (isIdleLockExpired()) triggerLock();
  }, 10000);
}

/* ==========================================================================
   静态图标注入与全局事件绑定
   ========================================================================== */
function initStaticUI() {
  if (IS_MAC) {
    document.documentElement.setAttribute('data-platform', 'macos');
    const searchKbd = $('search-kbd-chip');
    if (searchKbd) searchKbd.textContent = '⌘K';
    if (els.btnOpenSearch) els.btnOpenSearch.title = '搜索 (⌘K)';
    if (els.btnQuickLock) els.btnQuickLock.title = '锁屏 (⌘L)';
  }
  els.brandMark.innerHTML = icons.ui('logo', 16);
  els.btnToggleSidebar.innerHTML = icons.ui('sidebar', 16);
  els.iconSyncSlot.innerHTML = icons.ui('sync', 16);
  els.btnToggleHistory.innerHTML = icons.ui('history', 16);
  els.btnExportMenu.innerHTML = icons.ui('export', 16);
  els.btnQuickLock.innerHTML = icons.ui('lock', 16);
  if (els.btnHideTray) {
    els.btnHideTray.innerHTML = TRAY_HIDE_ICON_SVG;
    els.btnHideTray.title = IS_MAC ? '最小化到菜单栏' : '最小化到托盘';
  }
  els.btnOpenSettings.innerHTML = icons.ui('settings', 16);
  els.iconSearchSlot.innerHTML = icons.ui('search', 14);
  if (els.btnQuickCapture) els.btnQuickCapture.innerHTML = `${icons.ui('zap', 13)}<span>速记</span>`;
  els.btnNewNote.innerHTML = `${icons.ui('plus', 14)}<span>新建</span>`;
  if (els.btnNotePreview) els.btnNotePreview.innerHTML = PRESENTER_ICON_SVG;
  if (els.btnNoteLock) els.btnNoteLock.innerHTML = icons.ui('unlock', 15);
  els.btnNotePin.innerHTML = icons.ui('pin', 15);
  els.btnNoteFav.innerHTML = icons.ui('star', 15);
  els.btnNoteDup.innerHTML = icons.ui('duplicate', 15);
  els.btnNoteTrash.innerHTML = icons.ui('trash', 15);

  els.btnOpenSync.addEventListener('click', () => openSyncModal(state.inboxCount > 0 ? 'recv' : ''));
  els.btnToggleHistory.addEventListener('click', () => toggleHistoryDrawer());

  els.btnNotePushSync.addEventListener('click', async () => {
    if (!state.activeNote) return;
    const targetId = state.activeNote.id;
    if (!(await flushPendingSave())) return;
    if (!state.status?.unlocked || !state.activeNote || state.activeNote.id !== targetId) return;
    const res = await api.sync_push_note(targetId);
    if (!res.ok) return notify(res.error || '同步失败', 'error');
    await refreshNoteList();
    if (!state.status?.unlocked || !state.activeNote || state.activeNote.id !== targetId) return;
    const fresh = await api.get_note(targetId);
    if (fresh.ok && fresh.note && state.activeNote?.id === targetId) {
      state.activeNote.syncMeta = fresh.note.syncMeta;
      renderNoteMetaBar();
    }
    notify('已同步', 'info');
  });

  els.btnNoteAutoPush.addEventListener('click', async () => {
    if (!state.activeNote) return;
    const targetId = state.activeNote.id;
    const peers = Object.values(state.activeNote.syncMeta?.peers || {});
    const next = !peers.some((p) => Boolean(p?.autoPush));
    const res = await api.sync_set_note_autopush(targetId, next);
    if (!res.ok) return notify(res.error || '设置失败', 'error');
    if (!state.status?.unlocked || !state.activeNote || state.activeNote.id !== targetId) return;
    const fresh = await api.get_note(targetId);
    if (fresh.ok && fresh.note && state.activeNote?.id === targetId) {
      state.activeNote.syncMeta = fresh.note.syncMeta;
      renderNoteMetaBar();
    }
    notify(next ? '已开启自动同步' : '已关闭自动同步', 'info');
  });

  initSidebarDragAndShare();
  window.addEventListener('focus', () => checkSyncInboxQuietly());

  els.btnToggleSidebar.addEventListener('click', () => {
    const collapsed = els.appShell.classList.toggle('focus-mode');
    state.config.sidebarCollapsed = collapsed;
    api.save_config({ sidebarCollapsed: collapsed });
  });

  els.btnQuickCapture?.addEventListener('click', () => {
    openQuickCaptureModal();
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
  els.btnHideTray?.addEventListener('click', async () => {
    await flushPendingSave();
    await api.minimize_to_tray();
  });
  els.btnOpenSettings.addEventListener('click', () => openSettingsModal(false));
  els.btnOpenSearch.addEventListener('click', openSearchModal);

  els.btnVaultStatus.addEventListener('click', () => {
    if (state.status?.authMode === 'password') triggerLock();
    else openSettingsModal(true);
  });

  els.btnReturnSource.addEventListener('click', () => {
    if (state.returnContext?.fromNoteId) {
      openNoteById(state.returnContext.fromNoteId);
    }
  });

  // 标题内联编辑
  els.titleInput.addEventListener('input', () => {
    if (!state.activeNote || state.activeNoteLocked) return;
    state.activeNote.title = els.titleInput.value;
    scheduleSave();
  });

  // 笔记本/视图/类型导航
  els.navSection.addEventListener('click', (e) => {
    const chip = e.target.closest('.nav-chip');
    if (!chip) return;
    if (chip.dataset.action === 'pick-type') {
      e.stopPropagation();
      openTypeFilterPopover(chip, (nextType) => {
        if (state.todoBoardOpen || state.graphViewOpen) {
          unmountTodoBoard();
          unmountGraphView();
          renderEmptyStage();
        }
        state.filterType = nextType;
        renderNavSection();
        refreshNoteList();
      });
      return;
    }
    if (chip.dataset.action === 'add-notebook') {
      openNewNotebookModal();
      return;
    }
    if (chip.dataset.action === 'open-todos') {
      openTodoBoardView();
      return;
    }
    if (chip.dataset.action === 'open-graph') {
      openGraphView();
      return;
    }
    if (state.todoBoardOpen || state.graphViewOpen) {
      unmountTodoBoard();
      unmountGraphView();
      renderEmptyStage();
    }
    if (chip.dataset.view === 'all' && state.filterView === 'all' && state.filterType !== 'all') {
      state.filterType = 'all';
    }
    state.filterView = chip.dataset.view;
    state.filterNotebookId = chip.dataset.nb || null;
    state.confirmEmptyTrash = false;
    if (state.confirmEmptyTimer) {
      clearTimeout(state.confirmEmptyTimer);
      state.confirmEmptyTimer = null;
    }
    renderNavSection();
    refreshNoteList();
  });

  // 笔记列表点击与快捷操作
  els.noteList.addEventListener('click', async (e) => {
    if (Date.now() - state.justDraggedTs < 240) return;
    const emptyBtn = e.target.closest('#btn-empty-trash');
    const card = emptyBtn ? null : e.target.closest('.note-card');
    if (!emptyBtn && !card) return;
    if (state.noteSwitchBusy) return;
    state.noteSwitchBusy = true;
    try {
      if (emptyBtn) {
        e.stopPropagation();
        if (!state.confirmEmptyTrash) {
          state.confirmEmptyTrash = true;
          if (state.confirmEmptyTimer) clearTimeout(state.confirmEmptyTimer);
          state.confirmEmptyTimer = setTimeout(() => {
            state.confirmEmptyTrash = false;
            state.confirmEmptyTimer = null;
            if (state.filterView === 'trash') renderNoteList();
          }, 3500);
          renderNoteList();
          return;
        }
        state.confirmEmptyTrash = false;
        if (state.confirmEmptyTimer) {
          clearTimeout(state.confirmEmptyTimer);
          state.confirmEmptyTimer = null;
        }
        if (state.saveInFlight) await state.saveInFlight;
        if (state.activeNote?.trashed) {
          await closeActiveNote({ skipFlush: true });
        }
        const res = await api.empty_trash();
        if (!res?.ok) return notify(res?.error || '清空失败', 'error');
        await refreshNoteList();
        refreshTodoPendingCount();
        notify('已清空回收站', 'info');
        return;
      }
      const noteId = card.dataset.noteId;
      const actBtn = e.target.closest('[data-card-act]');
      if (actBtn) {
        e.stopPropagation();
        const act = actBtn.dataset.cardAct;
        if (act === 'trash') {
          const isCurrent = state.activeNote?.id === noteId;
          if (isCurrent) {
            if (state.saveTimer) {
              clearTimeout(state.saveTimer);
              state.saveTimer = null;
            }
            state.pendingSave = false;
            if (state.saveInFlight) await state.saveInFlight;
          }
          const delRes = await api.delete_note(noteId, false);
          if (!delRes?.ok) return notify(delRes?.error || '删除失败', 'error');
          if (isCurrent) {
            await closeActiveNote({ skipFlush: true });
          }
          await refreshNoteList();
          refreshTodoPendingCount();
          state.todoBoardCtrl?.refresh?.();
          notify('已移入回收站', 'info');
        } else if (act === 'purge') {
          const isCurrent = state.activeNote?.id === noteId;
          if (isCurrent && state.saveInFlight) await state.saveInFlight;
          const delRes = await api.delete_note(noteId, true);
          if (!delRes?.ok) return notify(delRes?.error || '删除失败', 'error');
          if (isCurrent) {
            await closeActiveNote({ skipFlush: true });
          }
          await refreshNoteList();
          notify('已彻底删除笔记', 'info');
        } else if (act === 'restore') {
          const isCurrent = state.activeNote?.id === noteId;
          if (isCurrent && state.saveInFlight) await state.saveInFlight;
          const rRes = await api.restore_note(noteId);
          if (!rRes?.ok) return notify(rRes?.error || '还原失败', 'error');
          if (isCurrent) {
            await closeActiveNote({ skipFlush: true });
          }
          await refreshNoteList();
          refreshTodoPendingCount();
          state.todoBoardCtrl?.refresh?.();
          notify('已从回收站还原', 'info');
        } else if (act === 'pin' || act === 'fav') {
          if (state.activeNote?.id === noteId && !state.activeNoteLocked) {
            if (!(await flushPendingSave())) return;
          }
          const curCard = state.notes.find((x) => x.id === noteId);
          if (!curCard) return;
          const nextPin = act === 'pin' ? !curCard.pinned : null;
          const nextFav = act === 'fav' ? !curCard.favorite : null;
          const saveRes = await api.set_note_flags(noteId, nextPin, nextFav);
          if (!state.status?.unlocked) return;
          if (saveRes?.ok) {
            if (state.activeNote?.id === noteId) {
              if (nextPin !== null) state.activeNote.pinned = nextPin;
              if (nextFav !== null) state.activeNote.favorite = nextFav;
              const sm = saveRes.syncMeta || saveRes.summary?.syncMeta;
              if (sm) state.activeNote.syncMeta = sm;
              if (!state.activeNoteLocked) renderNoteMetaBar();
            }
            await refreshNoteList();
          }
        }
        return;
      }
      if (state.activeNote?.id === noteId) {
        await closeActiveNote();
      } else {
        await openNoteById(noteId);
      }
    } finally {
      state.noteSwitchBusy = false;
    }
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
    if (e.isComposing || e.keyCode === 229 || Date.now() - lastImeEndTs < 35) return;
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

  els.btnNotePreview?.addEventListener('click', () => {
    openNotePresenter({
      state,
      flushPendingSave,
      closePopovers,
      closeModals,
      escapeHtml,
      notify,
    });
  });

  els.btnNoteLock?.addEventListener('click', (e) => {
    e.stopPropagation();
    handleNoteLockButtonClick(els.btnNoteLock, {
      api,
      state,
      els,
      icons,
      escapeHtml,
      notify,
      closePopovers,
      closeModals,
      openPopoverNear,
      flushPendingSave,
      refreshNoteList,
      renderNoteMetaBar,
      refreshTodoPendingCount,
      lockActiveNoteInStage,
    });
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
    if (!(await flushPendingSave())) return;
    const res = await api.duplicate_note(state.activeNote.id);
    if (res.ok && res.note) {
      await refreshNoteList();
      await openNoteById(res.note.id);
      notify('已创建笔记副本', 'info');
    }
  });

  els.btnNoteTrash.addEventListener('click', async () => {
    if (!state.activeNote) return;
    if (state.noteSwitchBusy) return;
    state.noteSwitchBusy = true;
    try {
      const id = state.activeNote.id;
      if (state.saveTimer) {
        clearTimeout(state.saveTimer);
        state.saveTimer = null;
      }
      state.pendingSave = false;
      if (state.saveInFlight) await state.saveInFlight;
      if (state.activeNote.trashed) {
        const rRes = await api.restore_note(id);
        if (!rRes?.ok) return notify(rRes?.error || '还原失败', 'error');
        await closeActiveNote({ skipFlush: true });
        await refreshNoteList();
        notify('已还原', 'info');
        return;
      }
      const delRes = await api.delete_note(id, false);
      if (!delRes?.ok) return notify(delRes?.error || '删除失败', 'error');
      await closeActiveNote({ skipFlush: true });
      await refreshNoteList();
      notify('已移入回收站', 'info');
    } finally {
      state.noteSwitchBusy = false;
    }
  });

  // 全局点击关闭弹出层 & 全局快捷键
  document.addEventListener('click', (e) => {
    if (!e.target.closest('.popover-menu')) closePopovers();
  });

  document.addEventListener('keydown', (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === 'Escape') {
      closePopovers();
      closeModals();
      return;
    }
    const mod = IS_MAC ? (e.metaKey && !e.ctrlKey) : (e.ctrlKey && !e.metaKey);
    if (mod && e.key.toLowerCase() === 'k') {
      e.preventDefault();
      if (state.status?.unlocked) openSearchModal();
      return;
    }
    if (mod && e.key.toLowerCase() === 'l') {
      e.preventDefault();
      if (state.status?.unlocked) triggerLock();
      return;
    }
    if (mod && e.shiftKey && e.key.toLowerCase() === 'n') {
      e.preventDefault();
      openQuickCaptureModal();
      return;
    }
    if (mod && !e.shiftKey && !e.altKey && e.key.toLowerCase() === 'n') {
      e.preventDefault();
      if (state.status?.unlocked) {
        const mode = state.activeNote?.type && state.filterView !== 'trash' ? state.activeNote.type : 'text';
        createNewNote(mode);
      }
      return;
    }
    if (mod && e.key === ',') {
      e.preventDefault();
      if (state.status?.unlocked) openSettingsModal(false);
      return;
    }
    if (mod && e.key.toLowerCase() === 's') {
      e.preventDefault();
      if (state.status?.unlocked && state.activeNote) {
        if (state.activeNoteLocked) return;
        state.pendingSave = true;
        flushPendingSave().then((ok) => {
          if (ok) notify('已保存', 'info');
        });
      }
    }
  });

  window.addEventListener('beforeunload', () => {
    if (state.pendingSave && state.activeNote && state.activeEditor?.getContent) {
      state.activeNote.content = mergePreservedNodeLinks(
        state.activeEditor.getContent(),
        state.activeNote.content
      );
      api.save_note(state.activeNote);
    }
  });
}

async function exportDiagnosticsReport() {
  const res = await exportDiagnostics();
  if (!res?.ok) {
    if (!res?.cancelled) notify(res?.error || '导出失败', 'error');
    return;
  }
  if (res.path) {
    notify('已导出诊断', 'info');
  } else if (res.json) {
    await copyToClipboard(res.json, '已复制诊断信息');
  } else {
    notify('已导出诊断', 'info');
  }
}

/* ==========================================================================
   应用启动入口
   ========================================================================== */
async function bootstrap() {
  bindModalsContext({
    $,
    state,
    els,
    IS_MAC,
    DEFAULT_DEVICE_LABEL,
    escapeHtml,
    formatTime,
    notify,
    updateVaultStatusUI,
    syncNoteChromeVisibility,
    closePopovers,
    closeModals,
    openPopoverNear,
    flushPendingSave,
    refreshNoteList,
    openNoteById,
    createNewNote,
    createFromTemplate,
    captureNoteSnapshotAsset,
    enterWorkspace,
    openSyncModal,
    toggleHistoryDrawer,
    hideShareDock,
    updateInboxBadge,
    refreshPairedDevicesCache,
    renderRelayDeployGuideHtml,
    copyToClipboard,
    exportDiagnosticsReport,
    relayDeployCmd: RELAY_DEPLOY_CMD,
  });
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
    const res = await api.init_vault('local', '');
    if (res.ok) {
      await enterWorkspace(res);
      return;
    }
    renderInitRetryScreen(res.error || '初始化失败');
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

window.__runnoteOnTodoReminder = (alert) => {
  handleDueTodoAlert(alert);
};

window.__runnoteOnExternalVaultChange = async (changedNoteId = '') => {
  if (!state.status?.unlocked || state.restoringBackup || state.lockingInProgress) return;
  await refreshNoteList();
  refreshTodoPendingCount();
  state.todoBoardCtrl?.refresh?.();
  if (changedNoteId && state.activeNote?.id === changedNoteId && !state.pendingSave) {
    await openNoteById(changedNoteId);
  }
};

bootstrap();
