import api from './bridge.js';
import icons from './icons.js';
import { openRelayInlineModal } from './modals.js';
import { getSpaces, isSpaceId, moveNoteToNotebook, spaceIconSvg } from './sync_spaces.js';

let $ = (id) => document.getElementById(id);
let state = null;
let els = null;
let escapeHtml = (s = '') => String(s);
let notify = () => {};
let closePopovers = () => {};
let closeModals = () => {};
let flushPendingSave = async () => {};
let refreshNoteList = async () => {};
let openNoteById = async () => {};
let renderNoteMetaBar = () => {};
let copyToClipboardFn = async () => false;
let refreshPairedDevicesCacheFn = async () => {};

function isMobilePeer(d) {
  const plat = String(d?.platform || '').toLowerCase();
  if (plat === 'android' || plat === 'ios') return true;
  return /android|ios|iphone|ipad|phone|pixel|xiaomi|huawei|oppo|vivo|samsung/i.test(d?.label || '');
}

export function bindShareDockContext(ctx) {
  if (ctx.$) $ = ctx.$;
  state = ctx.state;
  els = ctx.els;
  escapeHtml = ctx.escapeHtml;
  notify = ctx.notify;
  closePopovers = ctx.closePopovers;
  closeModals = ctx.closeModals;
  flushPendingSave = ctx.flushPendingSave;
  refreshNoteList = ctx.refreshNoteList;
  openNoteById = ctx.openNoteById;
  renderNoteMetaBar = ctx.renderNoteMetaBar;
  if (ctx.copyToClipboard) copyToClipboardFn = ctx.copyToClipboard;
  if (ctx.refreshPairedDevicesCache) refreshPairedDevicesCacheFn = ctx.refreshPairedDevicesCache;
}

export function renderShareDock(dragInfo = null) {
  const spaces = getSpaces(state);
  const devs = state?.pairedDevices || [];
  const isLocked = Boolean(dragInfo?.noteLocked);
  const curNb = dragInfo?.notebookId || '';

  const spaceSection = spaces.length
    ? `<div class="share-dock-subhead">${spaceIconSvg(12)}<span>共享空间</span></div>${spaces
        .map((sp) => {
          const already = curNb === sp.id;
          const disabled = isLocked || already;
          const subTxt = isLocked ? '已加锁' : already ? '已在空间' : '松开加入';
          return `<div class="share-target-card is-space${disabled ? ' is-disabled' : ''}" data-share-space="${escapeHtml(sp.id)}" data-share-label="${escapeHtml(sp.name || '共享空间')}"><span class="share-target-icon">${spaceIconSvg(16)}</span><div class="share-target-text"><div class="share-target-name">${escapeHtml(sp.name || '共享空间')}</div><div class="share-target-sub" data-sub-default="${subTxt}">${subTxt}</div></div></div>`;
        })
        .join('')}<div class="share-dock-subhead">${icons.ui('send', 12)}<span>发送给设备</span></div>`
    : '';

  const devCards = devs
    .map((d) => {
      const mobile = isMobilePeer(d);
      const subTxt = mobile ? '移动设备' : '已配对设备';
      return `<div class="share-target-card" data-share-device="${escapeHtml(d.id)}" data-share-label="${escapeHtml(d.label || d.id)}"><span class="share-target-icon">${icons.ui(mobile ? 'phone' : 'device', 16)}</span><div class="share-target-text"><div class="share-target-name">${escapeHtml(d.label || d.id)}</div><div class="share-target-sub" data-sub-default="${subTxt}">${subTxt}</div></div></div>`;
    })
    .join('');

  els.shareDock.innerHTML = `<div class="share-dock-head">${icons.ui('send', 15)}<span>${spaces.length ? '加入空间或发送' : '发送给设备'}</span></div><div class="share-dock-list">${spaceSection}${devCards}<div class="share-target-card is-match-new" data-share-device="" data-share-label="临时分享"><span class="share-target-icon">${icons.ui('qr', 16)}</span><div class="share-target-text"><div class="share-target-name">临时分享</div><div class="share-target-sub" data-sub-default="单次发送，不配对">单次发送，不配对</div></div></div></div>`;
}

export function showShareDock(dragInfo = null) {
  renderShareDock(dragInfo);
  els.shareDock.classList.remove('hidden');
  refreshPairedDevicesCacheFn().then(() => {
    if (!els.shareDock.classList.contains('hidden')) renderShareDock(dragInfo);
  });
}

export function hideShareDock() {
  els.shareDock.classList.add('hidden');
}

export async function openMatchAndShareModal(noteId, noteTitle) {
  closePopovers();
  closeModals();

  let mode = 'qr';
  let session = null;
  let pollTimer = null;
  let pollSeq = 0;
  let pollBusy = false;

  const isDone = (st) => st === 'completed' || st === 'sent';
  const isSending = (st) => st === 'sending';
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
          <h2 class="modal-title">临时分享</h2>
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
      : '等待对方接收…';

    bodyEl.innerHTML = `
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
        <span class="pending-note-pill">${icons.ui('send', 13)}<span>待发送：${escapeHtml(noteTitle || '无标题')}</span></span>
        <div class="pill-tabs">
          <button class="pill-tab${mode === 'qr' ? ' active' : ''}" data-ms-mode="qr" type="button">二维码</button>
          <button class="pill-tab${mode === 'sas' ? ' active' : ''}" data-ms-mode="sas" type="button">接收码</button>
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
        startOneshot();
      });
    });

    $('ms-copy')?.addEventListener('click', () => {
      if (copyVal) copyToClipboardFn(copyVal, '已复制');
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
      if (mySeq !== pollSeq || !session || session.sessionId !== sid || !backdrop.isConnected || !state?.status?.unlocked) {
        stopPoll(false);
        return;
      }
      pollBusy = true;
      try {
        const res = await api.sync_pair_poll(sid);
        if (mySeq !== pollSeq || !session || session.sessionId !== sid || !backdrop.isConnected || !state?.status?.unlocked) {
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
          notify('已发送', 'info');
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

  const startOneshot = async () => {
    stopPoll(true);
    session = null;
    renderBody();
    const res = await api.sync_send_oneshot(noteId, mode);
    if (!res.ok) {
      if (res.code === 'RELAY_NOT_CONFIGURED') {
        openRelayInlineModal(noteTitle, () => openMatchAndShareModal(noteId, noteTitle));
        return;
      }
      notify(res.error || '生成失败', 'error');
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

  await startOneshot();
}

export async function handleDropShareNote(noteId, noteTitle, deviceId, deviceLabel) {
  if (state.activeNote?.id === noteId) {
    await flushPendingSave();
  }
  if (!deviceId) {
    await openMatchAndShareModal(noteId, noteTitle);
    return;
  }
  notify('发送中…', 'info');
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

export function initSidebarDragAndShare() {
  let drag = null;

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
    els.navSection?.querySelectorAll('.nav-chip.is-drop-hover').forEach((el) => el.classList.remove('is-drop-hover'));
    hideShareDock();
    drag = null;
  };

  document.addEventListener('selectstart', (e) => { if (drag) e.preventDefault(); }, true);
  document.addEventListener('dragstart', (e) => { if (drag || e.target?.closest?.('.note-card')) e.preventDefault(); }, true);

  els.noteList.addEventListener('pointerdown', (e) => {
    if (drag) cleanupDrag();
    if (e.button !== 0 || state.filterView === 'trash' || e.target.closest('.note-card-actions')) return;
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
      notebookId: item.notebookId || '',
      noteLocked: Boolean(item.noteLocked),
      pinned: Boolean(item.pinned),
      startX: e.clientX,
      startY: e.clientY,
      active: false,
      cardEl: card,
      ghostEl: null,
      dropLineEl: null,
      hoverTarget: null,
      hoverNavChip: null,
      insertInfo: null,
    };
  });

  window.addEventListener('pointermove', (e) => {
    if (!drag) return;
    if (!drag.active) {
      if (Math.hypot(e.clientX - drag.startX, e.clientY - drag.startY) <= 6) return;
      drag.active = true;
      document.body.classList.add('is-dragging-note');
      const activeEl = document.activeElement;
      if (activeEl && activeEl !== document.body && typeof activeEl.blur === 'function') activeEl.blur();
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
      showShareDock(drag);
    }

    clearWindowSelection();
    let matchedTarget = null;
    els.shareDock.querySelectorAll('.share-target-card:not(.is-disabled)').forEach((tc) => {
      const r = tc.getBoundingClientRect();
      const inside = e.clientX >= r.left - 8 && e.clientX <= r.right + 8 && e.clientY >= r.top - 4 && e.clientY <= r.bottom + 4;
      tc.classList.toggle('is-hover', inside);
      const sub = tc.querySelector('.share-target-sub');
      if (sub) sub.textContent = inside ? (tc.dataset.shareSpace ? '松开加入' : '松开发送') : sub.dataset.subDefault || '';
      if (inside) matchedTarget = tc;
    });
    drag.hoverTarget = matchedTarget;

    let matchedChip = null;
    els.navSection?.querySelectorAll('.nav-chip[data-nb]').forEach((nc) => {
      const r = nc.getBoundingClientRect();
      const inside = !matchedTarget && e.clientX >= r.left - 4 && e.clientX <= r.right + 4 && e.clientY >= r.top - 4 && e.clientY <= r.bottom + 4;
      nc.classList.toggle('is-drop-hover', inside);
      if (inside) matchedChip = nc;
    });
    drag.hoverNavChip = matchedChip;

    const dockVisible = !els.shareDock.classList.contains('hidden');
    const dockRect = dockVisible ? els.shareDock.getBoundingClientRect() : null;
    const nearDock = Boolean(dockRect && dockRect.width > 0 && (matchedTarget || e.clientX >= dockRect.left - 24 || e.clientX + 260 > dockRect.left));
    drag.ghostEl.classList.toggle('is-near-dock', nearDock);

    const gw = drag.ghostEl.offsetWidth || (nearDock ? 196 : 236);
    const gh = drag.ghostEl.offsetHeight || 40;
    const clampedLeft = nearDock && dockRect
      ? Math.max(12, Math.min(Math.max(12, dockRect.left - gw - 12), e.clientX - gw - 14))
      : Math.max(12, Math.min(window.innerWidth - gw - 12, e.clientX + 12 + gw > window.innerWidth - 12 ? e.clientX - gw - 14 : e.clientX + 12));
    drag.ghostEl.style.left = `${clampedLeft}px`;
    drag.ghostEl.style.top = `${Math.max(12, Math.min(window.innerHeight - gh - 12, e.clientY - gh / 2))}px`;

    if (matchedTarget || matchedChip) {
      drag.dropLineEl.classList.add('hidden');
      drag.insertInfo = null;
      return;
    }

    const listRect = els.noteList.getBoundingClientRect();
    if (e.clientX < listRect.left - 12 || e.clientX > listRect.right + 12 || e.clientY < listRect.top || e.clientY > listRect.bottom) {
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

    drag.insertInfo = {
      beforeId: insertIdx > 0 ? groupCards[insertIdx - 1].dataset.noteId : null,
      afterId: insertIdx < groupCards.length ? groupCards[insertIdx].dataset.noteId : null,
    };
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
      if (cur.hoverTarget.dataset.shareSpace) {
        await moveNoteToNotebook(cur.noteId, cur.hoverTarget.dataset.shareSpace, {
          api,
          state,
          notify,
          flushPendingSave,
          refreshNoteList,
          renderNoteMetaBar,
        });
        return;
      }
      await handleDropShareNote(cur.noteId, cur.noteTitle, cur.hoverTarget.dataset.shareDevice || '', cur.hoverTarget.dataset.shareLabel || '');
      return;
    }
    if (cur.hoverNavChip) {
      const nbId = cur.hoverNavChip.dataset.nb || '';
      if (nbId) {
        if (isSpaceId(nbId) && cur.noteLocked) {
          notify('已加锁', 'warn');
          return;
        }
        await moveNoteToNotebook(cur.noteId, nbId, {
          api,
          state,
          notify,
          flushPendingSave,
          refreshNoteList,
          renderNoteMetaBar,
        });
      }
      return;
    }
    if (cur.insertInfo) {
      const res = await api.reorder_note(cur.noteId, cur.insertInfo.beforeId, cur.insertInfo.afterId);
      if (res.ok) await refreshNoteList();
      else notify(res.error || '排序失败', 'error');
    }
  });

  window.addEventListener('pointercancel', cleanupDrag);
  window.addEventListener('blur', cleanupDrag);
  document.addEventListener('visibilitychange', () => { if (document.hidden) cleanupDrag(); });
  window.addEventListener('keydown', (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === 'Escape' && drag) cleanupDrag();
  });

  const sidebarEl = document.querySelector('.sidebar');
  if (sidebarEl) {
    let mdDragDepth = 0;
    const hasFiles = (e) => [...(e.dataTransfer?.types || [])].includes('Files');
    sidebarEl.addEventListener('dragenter', (e) => { if (!hasFiles(e)) return; e.preventDefault(); mdDragDepth++; sidebarEl.classList.add('is-md-dragover'); });
    sidebarEl.addEventListener('dragover', (e) => { if (!hasFiles(e)) return; e.preventDefault(); });
    sidebarEl.addEventListener('dragleave', (e) => { if (!hasFiles(e)) return; mdDragDepth = Math.max(0, mdDragDepth - 1); if (mdDragDepth === 0) sidebarEl.classList.remove('is-md-dragover'); });
    sidebarEl.addEventListener('drop', async (e) => {
      mdDragDepth = 0;
      sidebarEl.classList.remove('is-md-dragover');
      const mdFiles = [...(e.dataTransfer?.files || [])].filter((f) => /\.(md|markdown|txt)$/i.test(f.name));
      if (!mdFiles.length) return;
      e.preventDefault();
      const nbId = state.filterView === 'notebook' && state.filterNotebookId ? state.filterNotebookId : state.config.notebooks[0]?.id || 'nb-default';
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
