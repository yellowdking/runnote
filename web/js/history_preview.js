import api from './bridge.js';
import icons from './icons.js';

const PREVIEW_EDITOR_MODULES = {
  text: './editors/text-editor.js',
  sketch: './editors/sketch-editor.js',
  mindmap: './editors/mindmap-editor.js',
  topology: './editors/topology-editor.js',
  voice: './editors/voice-editor.js',
};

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

let activePreviewCleanup = null;
let previewReqSeq = 0;

export function bindHistoryContext(ctx) {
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
}

export function openNewNotebookModal() {
  closePopovers();
  closeModals();
  const backdrop = document.createElement('div');
  backdrop.className = 'modal-backdrop';
  backdrop.innerHTML = `<div class="modal-card" style="max-width:380px;"><div class="modal-header"><h2 class="modal-title">新建笔记本</h2><button class="icon-btn" id="nb-close">${icons.ui('close', 16)}</button></div><div class="modal-body"><form id="nb-create-form" style="display:flex;flex-direction:column;gap:12px;"><input id="nb-name-input" class="run-input" type="text" placeholder="输入笔记本名称" maxlength="32" autocomplete="off" /><div style="display:flex;justify-content:flex-end;gap:8px;"><button type="button" class="btn btn-soft btn-sm" id="nb-cancel">取消</button><button type="submit" class="btn btn-primary btn-sm">创建</button></div></form></div></div>`;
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

export function closeHistoryPreviewModal() {
  previewReqSeq++;
  if (typeof activePreviewCleanup === 'function') {
    const fn = activePreviewCleanup;
    activePreviewCleanup = null;
    try {
      fn();
    } catch {}
  }
}

export async function openHistoryPreviewModal(noteId, versionId, summaryHint = null) {
  closeHistoryPreviewModal();
  const reqSeq = ++previewReqSeq;
  const startOpenSeq = state?.openSeq ?? 0;
  const vRes = await api.get_note_version(noteId, versionId);
  if (reqSeq !== previewReqSeq || !state?.status?.unlocked || state.openSeq !== startOpenSeq) {
    return;
  }
  if (!vRes?.ok || !vRes.version?.note) {
    notify(vRes?.error || '无法读取版本内容', 'error');
    return;
  }

  const ver = vRes.version;
  const verNote = ver.note;
  const noteType = PREVIEW_EDITOR_MODULES[verNote.type] ? verNote.type : 'text';
  const timeText = formatTime(ver.createdAt || summaryHint?.createdAt) || '';
  const tagText = ver.label || summaryHint?.label || (ver.auto === false ? '手动' : '自动');
  const metaText = [timeText, tagText].filter(Boolean).join(' · ');

  let confirmingRestore = false;
  let restoring = false;
  let editorInst = null;
  let closed = false;

  const backdrop = document.createElement('div');
  backdrop.className = 'history-preview-backdrop';
  backdrop.innerHTML = `
    <div class="history-preview-card" role="dialog" aria-label="版本预览">
      <div class="history-preview-topbar">
        <button id="hp-back-btn" class="btn btn-soft btn-sm" type="button">${icons.ui('back', 14)}<span>返回</span></button>
        <div class="history-preview-meta">${escapeHtml(metaText)}</div>
        <div id="hp-actions" style="display:inline-flex;align-items:center;gap:6px;"></div>
      </div>
      <div id="hp-stage" class="history-preview-stage"></div>
    </div>
  `;
  document.body.appendChild(backdrop);

  const actionsEl = backdrop.querySelector('#hp-actions');
  const stageEl = backdrop.querySelector('#hp-stage');

  const blockMutateEvent = (e) => {
    if (e.type === 'keydown' && e.key === 'Escape') return;
    e.preventDefault();
    e.stopPropagation();
  };

  const onSketchLeftPan = (e) => {
    if (!e.isTrusted || e.button !== 0) return;
    e.preventDefault();
    e.stopImmediatePropagation();
    const synth = new PointerEvent('pointerdown', {
      button: 1,
      buttons: 4,
      clientX: e.clientX,
      clientY: e.clientY,
      screenX: e.screenX,
      screenY: e.screenY,
      pointerId: e.pointerId,
      pointerType: e.pointerType || 'mouse',
      bubbles: true,
      cancelable: true,
    });
    e.currentTarget.dispatchEvent(synth);
  };

  const WINDOW_BLOCKED_EVENTS = ['keydown', 'keyup', 'paste', 'cut'];

  const onWindowCapture = (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.type === 'keydown' || e.type === 'keyup') {
      const k = String(e.key || '').toLowerCase();
      if (e.type === 'keydown' && e.key === 'Escape') {
        const lightboxEl = document.querySelector('.lightbox-backdrop');
        if (lightboxEl) {
          e.preventDefault();
          e.stopImmediatePropagation();
          lightboxEl.remove();
          return;
        }
        e.preventDefault();
        e.stopImmediatePropagation();
        closeHistoryPreviewModal();
        return;
      }
      if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && k === 'l') {
        return;
      }
    }
    e.preventDefault();
    e.stopImmediatePropagation();
  };

  const onForceClose = () => {
    closeHistoryPreviewModal();
  };

  activePreviewCleanup = () => {
    if (closed) return;
    closed = true;
    WINDOW_BLOCKED_EVENTS.forEach((ev) => {
      window.removeEventListener(ev, onWindowCapture, true);
    });
    window.removeEventListener('runnote:close-modals', onForceClose);
    window.removeEventListener('runnote:note-switched', onForceClose);
    const sketchCanvas = stageEl.querySelector('.rn-sketch-canvas');
    sketchCanvas?.removeEventListener('pointerdown', onSketchLeftPan, true);
    ['keydown', 'dblclick', 'paste', 'drop', 'beforeinput', 'contextmenu'].forEach((ev) => {
      stageEl.removeEventListener(ev, blockMutateEvent, true);
    });
    try {
      editorInst?.destroy?.();
    } catch {}
    editorInst = null;
    backdrop.remove();
  };

  WINDOW_BLOCKED_EVENTS.forEach((ev) => {
    window.addEventListener(ev, onWindowCapture, true);
  });
  window.addEventListener('runnote:close-modals', onForceClose);
  window.addEventListener('runnote:note-switched', onForceClose);
  backdrop.addEventListener('click', (e) => {
    if (e.target === backdrop) closeHistoryPreviewModal();
  });
  backdrop.querySelector('#hp-back-btn')?.addEventListener('click', closeHistoryPreviewModal);

  const renderActions = () => {
    if (!actionsEl) return;
    if (confirmingRestore) {
      actionsEl.innerHTML = `
        <button id="hp-cancel-confirm" class="btn btn-ghost btn-sm" type="button" ${restoring ? 'disabled' : ''}>取消</button>
        <button id="hp-confirm-restore" class="btn btn-danger btn-sm" type="button" ${restoring ? 'disabled' : ''}>确定恢复</button>
      `;
      actionsEl.querySelector('#hp-cancel-confirm')?.addEventListener('click', () => {
        confirmingRestore = false;
        renderActions();
      });
      actionsEl.querySelector('#hp-confirm-restore')?.addEventListener('click', async () => {
        if (restoring) return;
        restoring = true;
        renderActions();
        await flushPendingSave();
        const rRes = await api.restore_note_version(noteId, versionId);
        if (!rRes?.ok) {
          restoring = false;
          confirmingRestore = false;
          renderActions();
          notify(rRes?.error || '恢复失败', 'error');
          return;
        }
        if (state.saveTimer) {
          clearTimeout(state.saveTimer);
          state.saveTimer = null;
        }
        state.pendingSave = false;
        closeHistoryPreviewModal();
        await refreshNoteList();
        await openNoteById(noteId);
        renderHistoryDrawer();
        notify('已恢复版本', 'info');
      });
      return;
    }
    actionsEl.innerHTML = `<button id="hp-restore-btn" class="btn btn-primary btn-sm" type="button">恢复</button>`;
    actionsEl.querySelector('#hp-restore-btn')?.addEventListener('click', () => {
      confirmingRestore = true;
      renderActions();
    });
  };
  renderActions();

  ['keydown', 'dblclick', 'paste', 'drop', 'beforeinput', 'contextmenu'].forEach((ev) => {
    stageEl.addEventListener(ev, blockMutateEvent, true);
  });

  const previewApi = {
    ...api,
    save_note: async () => ({ ok: false }),
    create_note: async () => ({ ok: false }),
    import_markdown_note: async () => ({ ok: false }),
    save_asset: async () => ({ ok: false }),
    saveAsset: async () => ({ ok: false }),
    replace_note_asset: async () => ({ ok: false }),
    replaceNoteAsset: async () => ({ ok: false }),
    ocr_enqueue_auto_index: async () => ({ ok: false }),
    ocr_recognize_asset: async () => ({ ok: false }),
    ocr_recognize_data_url: async () => ({ ok: false }),
    updateNoteOcr: async () => ({ ok: false }),
    scan_lan_topology: async () => ({ ok: false, error: '只读预览' }),
    pdf_pick_and_open: async () => ({ ok: false, cancelled: true }),
    pdf_open_data_url: async () => ({ ok: false }),
    export_file: async () => ({ ok: false, cancelled: true }),
  };

  try {
    const mod = await import(PREVIEW_EDITOR_MODULES[noteType]);
    if (closed) return;
    editorInst = mod.createEditor(stageEl, structuredClone({ ...verNote, type: noteType }), {
      api: previewApi,
      readOnly: true,
      theme: state.config?.theme || 'light',
      icons,
      onChange() {},
      async onFlushSave() {},
      onNotify: notify,
      onOpenNote() {},
      onRequestInsertEmbed() {},
      async onRefreshEmbed() {
        return null;
      },
      async onSaveAsset() {
        return { ok: false };
      },
      async getAssetUrl(assetId) {
        return await api.getAssetUrl(assetId);
      },
      ocrAutoIndex() {
        return false;
      },
    });
    if (closed) {
      try {
        editorInst?.destroy?.();
      } catch {}
      return;
    }
    if (noteType === 'text') {
      const editable = stageEl.querySelector('.text-content');
      if (editable) editable.contentEditable = 'false';
      stageEl.querySelectorAll('.text-todo-checkbox').forEach((cb) => {
        cb.disabled = true;
      });
    } else if (noteType === 'sketch') {
      const sketchCanvas = stageEl.querySelector('.rn-sketch-canvas');
      if (sketchCanvas) {
        sketchCanvas.setPointerCapture = () => {};
        sketchCanvas.releasePointerCapture = () => {};
        sketchCanvas.addEventListener('pointerdown', onSketchLeftPan, true);
      }
    }
  } catch (err) {
    console.error('History preview mount failed:', err);
    if (!closed) {
      stageEl.innerHTML = `<div class="empty-state"><div>无法渲染该版本</div></div>`;
    }
  }
}

export function toggleHistoryDrawer(force) {
  if (!state?.activeNote) {
    if (state) state.historyOpen = false;
    els?.btnToggleHistory?.classList.remove('active');
    els?.historyDrawer?.classList.add('hidden');
    return;
  }
  const next = typeof force === 'boolean' ? force : !state.historyOpen;
  state.historyOpen = next;
  els.btnToggleHistory.classList.toggle('active', next);
  els.historyDrawer.classList.toggle('hidden', !next);
  if (next) {
    renderHistoryDrawer();
  }
}

export async function renderHistoryDrawer() {
  if (!state.historyOpen) return;
  if (!state.activeNote) {
    els.historyDrawer.innerHTML = `<div class="history-head"><span class="history-head-title">历史版本</span><button class="icon-btn" id="hist-close">${icons.ui('close', 15)}</button></div><div class="history-body" style="align-items:center;justify-content:center;color:var(--text-muted);font-size:13px;">未选择笔记</div>`;
    els.historyDrawer.querySelector('#hist-close')?.addEventListener('click', () => toggleHistoryDrawer(false));
    return;
  }

  const noteId = state.activeNote.id;
  const res = await api.list_note_history(noteId);
  if (!state.historyOpen || state.activeNote?.id !== noteId) return;
  const versions = res.ok && Array.isArray(res.versions) ? res.versions : [];

  const listHtml = versions.length
    ? `<div class="timeline-list">${versions
        .map(
          (v) =>
            `<button class="timeline-item" data-ver="${escapeHtml(v.versionId)}" type="button"><span class="timeline-dot"></span><div class="timeline-time"><span>${formatTime(v.createdAt)}</span><span class="timeline-label">${escapeHtml(v.label || (v.auto ? '自动' : '手动'))}</span></div><div class="timeline-snippet">${escapeHtml(v.excerpt || v.title || '版本快照')}</div></button>`
        )
        .join('')}</div>`
    : `<div style="padding:28px 10px;text-align:center;color:var(--text-muted);font-size:12.5px;">暂无历史版本</div>`;

  els.historyDrawer.innerHTML = `<div class="history-head"><span class="history-head-title">历史版本</span><div style="display:flex;align-items:center;gap:4px;"><button id="hist-snap-btn" class="btn btn-soft btn-sm" style="height:26px;padding:0 10px;font-size:12px;" type="button">存为版本</button><button class="icon-btn" id="hist-close">${icons.ui('close', 15)}</button></div></div><div class="history-body">${listHtml}</div>`;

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
    btn.addEventListener('click', () => {
      const vid = btn.dataset.ver;
      const hint = versions.find((x) => x.versionId === vid) || null;
      openHistoryPreviewModal(noteId, vid, hint);
    });
  });
}
