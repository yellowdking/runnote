export function spaceIconSvg(size = 14) {
  return `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="9.2" cy="8.5" r="3.2"/><path d="M3.5 18.5a5.7 5.7 0 0 1 11.4 0"/><circle cx="16.4" cy="9.5" r="2.4"/><path d="M15.8 18.5h4.7a4.2 4.2 0 0 0-3.8-4.2"/></svg>`;
}

export function isSpaceId(id) {
  return String(id || '').trim().toLowerCase().startsWith('space_');
}

export function getSpaces(state) {
  return (state?.config?.notebooks || []).filter((nb) => isSpaceId(nb.id));
}

export function getLocalNotebooks(state) {
  return (state?.config?.notebooks || []).filter((nb) => !isSpaceId(nb.id));
}

export function getDefaultLocalNotebookId(state) {
  return getLocalNotebooks(state)[0]?.id || 'nb-default';
}

export function isSpaceNoteOwnedByMe(note, state) {
  const owner = String(note?.spaceOwnerId || '').trim().toLowerCase();
  const me = String(state?.localDeviceId || '').trim().toLowerCase();
  return !owner || !me || owner === me;
}

export function isReadOnlySpaceNote(note, state) {
  return Boolean(note && isSpaceId(note.notebookId) && !isSpaceNoteOwnedByMe(note, state));
}

export function resolveSpaceOwnerLabel(note, state) {
  if (isSpaceNoteOwnedByMe(note, state)) return '我共享';
  const owner = String(note?.spaceOwnerId || '').trim().toLowerCase();
  const peer = (state?.pairedDevices || []).find((d) => String(d.id || '').trim().toLowerCase() === owner);
  return peer?.label ? `来自 ${peer.label}` : '只读';
}

export function renderSpaceNavChipsHtml({ state, escapeHtml }) {
  const spaces = getSpaces(state);
  if (!spaces.length) return '';
  const inNav = !state.graphViewOpen;
  return `<span class="nav-chip-divider" aria-hidden="true"></span>${spaces
    .map(
      (sp) =>
        `<button class="nav-chip is-space${inNav && state.filterView === 'notebook' && state.filterNotebookId === sp.id ? ' active' : ''}" data-view="notebook" data-nb="${escapeHtml(sp.id)}">${spaceIconSvg(12)}<span>${escapeHtml(sp.name)}</span></button>`
    )
    .join('')}`;
}

function resolveSharedSpacesForNote(note, state) {
  if (!note || isSpaceId(note.notebookId)) return [];
  const validIds = new Set(getSpaces(state).map((sp) => String(sp.id || '').toLowerCase()));
  const raw = Array.isArray(note.sharedSpaces)
    ? note.sharedSpaces
    : Array.isArray((state?.notes || []).find((x) => x.id === note.id)?.sharedSpaces)
      ? state.notes.find((x) => x.id === note.id).sharedSpaces
      : [];
  return raw.filter((item) => item?.spaceId && item?.spaceNoteId && validIds.has(String(item.spaceId).toLowerCase()));
}

export function renderNoteCardHtml(n, { state, icons, escapeHtml, formatTime, modeMeta, voiceIconSvg }) {
  const isActive = state.activeNote?.id === n.id;
  const inSpace = !n.trashed && isSpaceId(n.notebookId);
  const isMine = !inSpace || isSpaceNoteOwnedByMe(n, state);
  const ownerPillHtml = inSpace
    ? `<span class="mini-space-pill">${spaceIconSvg(10)}<span>${escapeHtml(resolveSpaceOwnerLabel(n, state))}</span></span>`
    : '';
  const maxTags = inSpace ? 1 : 2;
  const tagsHtml = (n.tags || [])
    .slice(0, maxTags)
    .map((t) => `<span class="mini-tag">#${escapeHtml(t)}</span>`)
    .join('');
  const lockMark = n.noteLocked ? `<span class="note-lock-mini" title="已加锁">${icons.ui('lock', 11)}</span>` : '';
  const badges = !inSpace ? `${n.pinned ? icons.ui('pin', 12) : ''}${n.favorite ? icons.ui('starFilled', 12) : ''}` : '';
  const syncDot =
    !inSpace && n.syncBadge === 'dirty'
      ? `<span class="note-sync-dot dirty" title="待同步">${icons.ui('sync', 11)}</span>`
      : !inSpace && n.syncBadge === 'synced'
        ? `<span class="note-sync-dot synced" title="已同步">${icons.ui('sync', 11)}</span>`
        : '';

  let quickActions = '';
  if (n.trashed) {
    quickActions = `<button class="icon-btn" data-card-act="restore" title="还原">${icons.ui('restore', 13)}</button>
       <button class="icon-btn" data-card-act="purge" title="彻底删除">${icons.ui('trash', 13)}</button>`;
  } else if (inSpace) {
    quickActions = `<button class="icon-btn" data-card-act="copy-local" title="复制到笔记本">${icons.ui('copy', 13)}</button>${
      isMine ? `<button class="icon-btn" data-card-act="unshare" title="取消共享">${icons.ui('close', 13)}</button>` : ''
    }`;
  } else {
    const sharedList = resolveSharedSpacesForNote(n, state);
    const isShared = sharedList.length > 0;
    const shareSpaceBtn = !n.noteLocked
      ? `<button class="icon-btn${isShared ? ' is-shared-act' : ''}" data-card-act="space" title="${isShared ? '已共享（点击取消或管理）' : '共享到空间'}">${spaceIconSvg(13)}</button>`
      : '';
    quickActions = `${shareSpaceBtn}<button class="icon-btn" data-card-act="pin" title="${n.pinned ? '取消置顶' : '置顶'}">${icons.ui('pin', 13)}</button>
       <button class="icon-btn" data-card-act="fav" title="${n.favorite ? '取消星标' : '星标'}">${icons.ui(n.favorite ? 'starFilled' : 'star', 13)}</button>
       <button class="icon-btn" data-card-act="trash" title="移入回收站">${icons.ui('trash', 13)}</button>`;
  }

  const metaLeft = n.noteLocked
    ? `<span class="note-locked-excerpt">${escapeHtml(n.excerpt || '已加锁')}</span>`
    : `${ownerPillHtml}${tagsHtml}` || (n.type === 'voice' ? '语音' : modeMeta[n.type]?.label || '');

  return `
    <div class="note-card${isActive ? ' active' : ''}${inSpace ? ' is-in-space' : ''}" data-note-id="${escapeHtml(n.id)}" data-pinned="${n.pinned ? '1' : '0'}">
      <div class="note-card-header">
        <span class="note-type-dot type-${escapeHtml(n.type)}">${n.type === 'voice' ? voiceIconSvg : icons.modeIcon(n.type, 13)}</span>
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
}

export function syncNoteSpaceMetaBar(els, state, icons, escapeHtml) {
  const n = state.activeNote;
  if (!n || !els.btnNoteSpace) return;
  const localNbs = getLocalNotebooks(state);
  const spaces = getSpaces(state);
  const isTrashed = Boolean(n.trashed);
  const isLocked = Boolean(n.noteLock?.enabled || state.activeNoteLocked);
  const curSpace = isSpaceId(n.notebookId) ? spaces.find((sp) => sp.id === n.notebookId) : null;
  const readOnly = isReadOnlySpaceNote(n, state);

  els.notebookSelect.innerHTML = localNbs
    .map((nb) => `<option value="${escapeHtml(nb.id)}">${escapeHtml(nb.name)}</option>`)
    .join('');

  if (els.titleInput) els.titleInput.readOnly = readOnly;
  if (els.tagInput) els.tagInput.classList.toggle('hidden', readOnly);
  if (els.editorMount) els.editorMount.classList.toggle('is-readonly-space', readOnly);

  if (curSpace && !isTrashed) {
    els.notebookSelect.classList.add('hidden');
    els.btnNoteSpace.classList.remove('hidden');
    if (readOnly) {
      els.btnNoteSpace.classList.remove('active');
      els.btnNoteSpace.classList.add('is-copy');
      els.btnNoteSpace.title = '复制到笔记本';
      els.btnNoteSpace.innerHTML = `${icons.ui('copy', 13)}<span>复制到笔记本</span>`;
    } else {
      els.btnNoteSpace.classList.remove('is-copy');
      els.btnNoteSpace.classList.add('active');
      els.btnNoteSpace.title = '取消共享';
      els.btnNoteSpace.innerHTML = `${spaceIconSvg(13)}<span class="meta-space-label">${escapeHtml(curSpace.name)}</span><span class="meta-space-rm" data-space-unshare="1" title="取消共享">×</span>`;
    }
  } else {
    els.notebookSelect.classList.remove('hidden');
    const validLocal = localNbs.some((nb) => nb.id === n.notebookId) ? n.notebookId : getDefaultLocalNotebookId(state);
    els.notebookSelect.value = validLocal;
    els.btnNoteSpace.classList.remove('active', 'is-copy');
    if (isTrashed || isLocked) {
      els.btnNoteSpace.classList.add('hidden');
    } else {
      els.btnNoteSpace.classList.remove('hidden');
      const sharedList = resolveSharedSpacesForNote(n, state);
      if (sharedList.length > 0) {
        els.btnNoteSpace.classList.add('active');
        els.btnNoteSpace.title = '已共享，点击取消共享';
        const lbl = sharedList.length === 1 ? '已共享' : `已共享 (${sharedList.length})`;
        els.btnNoteSpace.innerHTML = `${spaceIconSvg(13)}<span class="meta-space-label">${lbl}</span><span class="meta-space-rm" title="取消共享">×</span>`;
      } else {
        els.btnNoteSpace.title = '共享到空间';
        els.btnNoteSpace.innerHTML = `${spaceIconSvg(13)}<span>共享</span>`;
      }
    }
  }
}

export async function shareNoteToSpace(noteId, spaceId, ctx) {
  const { api, state, notify, flushPendingSave, refreshNoteList, renderNoteMetaBar } = ctx;
  const summary = (state.notes || []).find((x) => x.id === noteId);
  if (summary?.noteLocked || (state.activeNote?.id === noteId && (state.activeNote.noteLock?.enabled || state.activeNoteLocked))) {
    notify('已加锁', 'warn');
    return false;
  }
  if (state.activeNote?.id === noteId && !state.activeNoteLocked) {
    if (!(await flushPendingSave())) return false;
  }
  const res = await api.sync_share_note_to_space(noteId, spaceId);
  if (!res?.ok) {
    notify(res?.error || '共享失败', 'error');
    return false;
  }
  if (state.activeNote?.id === noteId && res.noteId) {
    const cur = Array.isArray(state.activeNote.sharedSpaces) ? state.activeNote.sharedSpaces : [];
    const sid = String(res.spaceId || spaceId).toLowerCase();
    state.activeNote.sharedSpaces = [
      ...cur.filter((x) => String(x.spaceId || '').toLowerCase() !== sid),
      { spaceId: sid, spaceNoteId: res.noteId },
    ];
    renderNoteMetaBar?.();
  }
  await refreshNoteList();
  notify(res.updated ? '已更新空间' : '已共享到空间', 'info');
  return true;
}

export async function unshareSpaceNote(noteId, ctx) {
  const { api, state, notify, closeActiveNote, refreshNoteList, renderNoteMetaBar } = ctx;
  const res = await api.sync_unshare_space_note(noteId);
  if (!res?.ok) {
    notify(res?.error || '取消共享失败', 'error');
    return false;
  }
  if (state.activeNote?.id === noteId && closeActiveNote) {
    await closeActiveNote({ skipFlush: true });
  } else if (state.activeNote && Array.isArray(state.activeNote.sharedSpaces)) {
    state.activeNote.sharedSpaces = state.activeNote.sharedSpaces.filter((x) => x.spaceNoteId !== noteId);
    renderNoteMetaBar?.();
  }
  await refreshNoteList();
  notify('已取消共享', 'info');
  return true;
}

export async function copySpaceNoteToLocal(noteId, targetNbId, ctx) {
  const { api, notify, refreshNoteList } = ctx;
  const res = await api.sync_copy_space_note_to_local(noteId, targetNbId || '');
  if (!res?.ok) {
    notify(res?.error || '复制失败', 'error');
    return false;
  }
  await refreshNoteList();
  notify('已复制到笔记本', 'info');
  return true;
}

export async function moveNoteToNotebook(noteId, targetNbId, ctx) {
  const { api, state, notify, flushPendingSave, refreshNoteList, renderNoteMetaBar } = ctx;
  const summary = (state.notes || []).find((x) => x.id === noteId);
  const srcIsSpace = isSpaceId(state.activeNote?.id === noteId ? state.activeNote.notebookId : summary?.notebookId);
  if (isSpaceId(targetNbId)) {
    return await shareNoteToSpace(noteId, targetNbId, ctx);
  }
  if (srcIsSpace) {
    return await copySpaceNoteToLocal(noteId, targetNbId, ctx);
  }
  if (state.activeNote?.id === noteId && !state.activeNoteLocked) {
    if (!(await flushPendingSave())) return false;
  }
  const got = state.activeNote?.id === noteId ? { ok: true, note: state.activeNote } : await api.get_note(noteId);
  if (!got?.ok || !got.note) return false;
  const saved = await api.save_note({ ...got.note, notebookId: targetNbId });
  if (!saved?.ok) {
    notify(saved?.error || '移动失败', 'error');
    return false;
  }
  if (state.activeNote?.id === noteId) {
    state.activeNote.notebookId = targetNbId;
    renderNoteMetaBar();
  }
  await refreshNoteList();
  notify('已移动', 'info');
  return true;
}

export async function openNoteSpacePopover(anchorEl, noteId, ctx) {
  const { state, els, icons, escapeHtml, closePopovers, openSyncModal } = ctx;
  closePopovers();
  const spaces = getSpaces(state);
  if (!spaces.length) {
    openSyncModal('spaces', { autoCreateSpace: true });
    return;
  }
  const targetNote = state.activeNote?.id === noteId ? state.activeNote : (state.notes || []).find((x) => x.id === noteId);
  const sharedList = resolveSharedSpacesForNote(targetNote, state);
  const sharedBySpaceId = new Map(sharedList.map((x) => [String(x.spaceId).toLowerCase(), x.spaceNoteId]));

  if (spaces.length === 1) {
    const onlySid = String(spaces[0].id).toLowerCase();
    const existingCopyId = sharedBySpaceId.get(onlySid);
    if (existingCopyId) {
      await unshareSpaceNote(existingCopyId, ctx);
    } else {
      await shareNoteToSpace(noteId, spaces[0].id, ctx);
    }
    return;
  }
  const pop = document.createElement('div');
  pop.className = 'popover-menu';
  pop.style.minWidth = '178px';
  pop.innerHTML = `${spaces
    .map((sp) => {
      const sid = String(sp.id).toLowerCase();
      const copyId = sharedBySpaceId.get(sid) || '';
      const activeCls = copyId ? ' is-shared' : '';
      const tail = copyId ? `<span style="font-size:11px;color:var(--accent);flex-shrink:0;">已共享 ×</span>` : '';
      return `<button class="space-pop-item${activeCls}" type="button" data-pick-space="${escapeHtml(sp.id)}" data-unshare-copy="${escapeHtml(copyId)}"><span style="display:inline-flex;align-items:center;gap:6px;min-width:0;">${spaceIconSvg(13)}<span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(sp.name)}</span></span>${tail}</button>`;
    })
    .join('')}<div style="height:1px;background:var(--border-soft);margin:4px 0;"></div><button class="space-pop-item" type="button" data-pick-space="__create__"><span style="display:inline-flex;align-items:center;gap:6px;">${icons.ui('plus', 13)}<span>新建空间</span></span></button>`;

  els.popoverRoot.appendChild(pop);
  const rect = anchorEl.getBoundingClientRect();
  const pw = pop.offsetWidth || 182;
  const ph = pop.offsetHeight || 120;
  pop.style.left = `${Math.max(8, Math.min(window.innerWidth - pw - 8, rect.left))}px`;
  pop.style.top = `${rect.bottom + ph + 10 > window.innerHeight ? Math.max(8, rect.top - ph - 6) : rect.bottom + 6}px`;

  pop.querySelectorAll('[data-pick-space]').forEach((btn) => {
    btn.addEventListener('click', async (e) => {
      e.stopPropagation();
      const val = btn.dataset.pickSpace;
      const copyId = btn.dataset.unshareCopy;
      closePopovers();
      if (val === '__create__') {
        openSyncModal('spaces', { autoCreateSpace: true });
        return;
      }
      if (copyId) {
        await unshareSpaceNote(copyId, ctx);
      } else {
        await shareNoteToSpace(noteId, val, ctx);
      }
    });
  });
}

export function bindNoteSpaceMetaControls(els, ctx) {
  const { state, scheduleSave } = ctx;
  els.notebookSelect.addEventListener('change', () => {
    if (!state.activeNote || isReadOnlySpaceNote(state.activeNote, state)) return;
    state.activeNote.notebookId = els.notebookSelect.value;
    scheduleSave();
  });

  els.btnNoteSpace?.addEventListener('click', async (e) => {
    e.stopPropagation();
    const n = state.activeNote;
    if (!n) return;
    if (isReadOnlySpaceNote(n, state)) {
      await copySpaceNoteToLocal(n.id, '', ctx);
      return;
    }
    if (isSpaceId(n.notebookId)) {
      await unshareSpaceNote(n.id, ctx);
      return;
    }
    await openNoteSpacePopover(els.btnNoteSpace, n.id, ctx);
  });
}

export function renderSendTabSpacesHtml({ spaces, activeNote, activeNoteLocked, icons, escapeHtml }) {
  if (!activeNote || isSpaceId(activeNote.notebookId)) return '';
  const isLocked = Boolean(activeNote.noteLock?.enabled || activeNoteLocked);
  if (isLocked) {
    return `<div class="send-space-row"><div class="send-space-head"><span style="display:inline-flex;align-items:center;gap:5px;">${spaceIconSvg(13)}<span>共享到空间</span></span><span style="color:var(--text-muted);font-size:11.5px;">已加锁</span></div></div>`;
  }
  const chips = spaces.length
    ? spaces
        .map(
          (sp) =>
            `<button class="send-space-chip" type="button" data-send-space="${escapeHtml(sp.id)}">${spaceIconSvg(12)}<span>${escapeHtml(sp.name || '共享空间')}</span></button>`
        )
        .join('')
    : `<button class="send-space-chip" type="button" data-send-space-create="1">${icons.ui('plus', 12)}<span>新建空间</span></button>`;
  return `<div class="send-space-row"><div class="send-space-head"><span style="display:inline-flex;align-items:center;gap:5px;">${spaceIconSvg(13)}<span>共享到空间</span></span>${spaces.length ? `<button class="btn btn-ghost btn-sm" type="button" data-send-space-manage="1" style="height:22px;padding:0 6px;font-size:11.5px;">管理</button>` : ''}</div><div class="send-space-chips">${chips}</div></div>`;
}

export function wireSendTabSpaces({ bodyEl, ctx, onOpenSpacesTab, onMoved }) {
  bodyEl.querySelector('[data-send-space-create]')?.addEventListener('click', () => onOpenSpacesTab(true));
  bodyEl.querySelector('[data-send-space-manage]')?.addEventListener('click', () => onOpenSpacesTab(false));
  bodyEl.querySelectorAll('[data-send-space]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const note = ctx.state.activeNote;
      if (!note) return;
      const ok = await shareNoteToSpace(note.id, btn.dataset.sendSpace, ctx);
      if (ok && onMoved) onMoved();
    });
  });
}

export function renderSpacesTabHtml({
  spaces,
  invites,
  devices,
  createOpen,
  inviteTargetId,
  escapeHtml,
  icons,
}) {
  const inviteCards = invites.length
    ? `<div class="setting-group" style="gap:8px;"><div style="font-size:12.5px;font-weight:600;color:var(--text-primary);">空间邀请</div>${invites
        .map(
          (inv) =>
            `<div class="sync-item-card"><div class="sync-item-info"><div class="sync-item-title">${escapeHtml(inv.name || '共享空间')}</div><div class="sync-item-meta">来自 ${escapeHtml(inv.fromLabel || '已配对设备')}</div></div><div style="display:flex;gap:6px;"><button class="btn btn-primary btn-sm" data-space-accept="${escapeHtml(inv.spaceId)}" type="button">同意</button><button class="btn btn-soft btn-sm" data-space-decline="${escapeHtml(inv.spaceId)}" type="button">拒绝</button></div></div>`
        )
        .join('')}</div>`
    : '';

  const createForm = createOpen
    ? `<div class="setting-group" style="gap:8px;"><input id="space-create-name" class="run-input" type="text" maxlength="48" placeholder="空间名称" autocomplete="off" />${
        devices.length
          ? `<div style="display:flex;flex-wrap:wrap;gap:6px;">${devices
              .map(
                (d) =>
                  `<label style="display:inline-flex;align-items:center;gap:5px;padding:4px 10px;border-radius:999px;background:var(--bg-elevated);border:1px solid var(--border-subtle);font-size:12px;cursor:pointer;"><input type="checkbox" data-space-create-dev="${escapeHtml(d.id)}" /><span>${escapeHtml(d.label || '已配对设备')}</span></label>`
              )
              .join('')}</div>`
          : `<div style="font-size:12px;color:var(--text-muted);">暂无已配对设备，可先创建后邀请</div>`
      }<div style="display:flex;justify-content:flex-end;gap:8px;"><button id="btn-space-create-cancel" class="btn btn-ghost btn-sm" type="button">取消</button><button id="btn-space-create-submit" class="btn btn-primary btn-sm" type="button">创建</button></div></div>`
    : '';

  const spaceCards = spaces.length
    ? spaces
        .map((sp) => {
          const isOwner = sp.isOwner !== false;
          const members = Array.isArray(sp.members) ? sp.members : [];
          const memberIds = new Set(members.map((m) => String(m.deviceId || '').toLowerCase()));
          const availDevs = isOwner ? devices.filter((d) => !memberIds.has(String(d.id || '').toLowerCase())) : [];
          const memberHtml = isOwner
            ? members.length
              ? `<div style="display:flex;flex-wrap:wrap;gap:6px;margin-top:6px;">${members
                  .map((m) => {
                    const st = m.status === 'active' ? '已加入' : '待同意';
                    return `<span style="display:inline-flex;align-items:center;gap:5px;padding:2px 8px;border-radius:999px;background:var(--bg-elevated);border:1px solid var(--border-subtle);font-size:11.5px;color:var(--text-secondary);"><span>${escapeHtml(m.label || '设备')} · ${st}</span><button type="button" data-space-rm-member="${escapeHtml(sp.id)}" data-member-id="${escapeHtml(m.deviceId)}" style="border:none;background:none;color:var(--text-muted);cursor:pointer;padding:0 2px;font-size:12px;" title="移除">×</button></span>`;
                  })
                  .join('')}</div>`
              : `<div class="sync-item-meta" style="margin-top:4px;">仅本机</div>`
            : `<div class="sync-item-meta" style="margin-top:4px;">由 ${escapeHtml(sp.ownerLabel || '已配对设备')} 创建</div>`;

          const inviteRow =
            isOwner && inviteTargetId === sp.id && availDevs.length
              ? `<div style="display:flex;gap:6px;align-items:center;margin-top:8px;width:100%;"><select id="space-invite-select" class="run-select" style="flex:1;">${availDevs
                  .map((d) => `<option value="${escapeHtml(d.id)}">${escapeHtml(d.label || d.id)}</option>`)
                  .join('')}</select><button class="btn btn-primary btn-sm" data-space-invite-go="${escapeHtml(sp.id)}" type="button">邀请</button><button class="btn btn-ghost btn-sm" id="btn-space-invite-cancel" type="button">取消</button></div>`
              : '';

          return `<div class="sync-item-card" style="flex-direction:column;align-items:stretch;gap:4px;"><div style="display:flex;align-items:center;justify-content:space-between;gap:8px;"><div style="display:flex;align-items:center;gap:8px;min-width:0;"><span class="note-type-dot type-text">${spaceIconSvg(13)}</span><div class="sync-item-title">${escapeHtml(sp.name || '共享空间')}</div></div><div style="display:flex;gap:6px;flex-shrink:0;">${
            availDevs.length
              ? `<button class="btn btn-soft btn-sm" data-space-invite-open="${escapeHtml(sp.id)}" type="button">邀请</button>`
              : ''
          }<button class="btn btn-soft btn-sm" data-space-reconcile="${escapeHtml(sp.id)}" type="button">同步</button><button class="btn btn-danger btn-sm" data-space-leave="${escapeHtml(sp.id)}" type="button">${isOwner ? '解散' : '退出'}</button></div></div>${memberHtml}${inviteRow}</div>`;
        })
        .join('')
    : `<div style="padding:18px;text-align:center;color:var(--text-muted);font-size:13px;">暂无共享空间</div>`;

  return `${inviteCards}<div style="display:flex;justify-content:flex-end;"><button id="btn-space-create-open" class="btn btn-primary btn-sm" type="button">${icons.ui('plus', 14)}<span>新建空间</span></button></div>${createForm}<div class="sync-list">${spaceCards}</div>`;
}

export function wireSpacesTab({
  $,
  bodyEl,
  api,
  notify,
  onSpacesChanged,
  setCreateOpen,
  setInviteTargetId,
  render,
}) {
  $('btn-space-create-open')?.addEventListener('click', () => {
    setCreateOpen(true);
    setInviteTargetId(null);
    render();
    setTimeout(() => $('space-create-name')?.focus(), 30);
  });

  $('btn-space-create-cancel')?.addEventListener('click', () => {
    setCreateOpen(false);
    render();
  });

  $('btn-space-create-submit')?.addEventListener('click', async () => {
    const name = $('space-create-name')?.value.trim() || '';
    if (!name) return notify('请输入空间名称', 'warn');
    const devIds = [...bodyEl.querySelectorAll('[data-space-create-dev]:checked')]
      .map((el) => el.dataset.spaceCreateDev)
      .filter(Boolean);
    const res = await api.sync_create_space(name, 'jade', devIds);
    if (!res?.ok) return notify(res?.error || '创建失败', 'error');
    setCreateOpen(false);
    await onSpacesChanged(res.config);
    notify(res.invitedCount > 0 ? '已创建并发送邀请' : '已创建', 'info');
  });

  bodyEl.querySelectorAll('[data-space-accept]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const res = await api.sync_respond_space_invite(btn.dataset.spaceAccept, true);
      if (!res?.ok) return notify(res?.error || '加入失败', 'error');
      await onSpacesChanged(res.config);
      notify('已加入', 'info');
    });
  });

  bodyEl.querySelectorAll('[data-space-decline]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const res = await api.sync_respond_space_invite(btn.dataset.spaceDecline, false);
      if (!res?.ok) return notify(res?.error || '操作失败', 'error');
      await onSpacesChanged();
      notify('已拒绝', 'info');
    });
  });

  bodyEl.querySelectorAll('[data-space-invite-open]').forEach((btn) => {
    btn.addEventListener('click', () => {
      setCreateOpen(false);
      setInviteTargetId(btn.dataset.spaceInviteOpen);
      render();
    });
  });

  $('btn-space-invite-cancel')?.addEventListener('click', () => {
    setInviteTargetId(null);
    render();
  });

  bodyEl.querySelectorAll('[data-space-invite-go]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const devId = $('space-invite-select')?.value;
      if (!devId) return;
      const res = await api.sync_invite_space(btn.dataset.spaceInviteGo, [devId]);
      if (!res?.ok) return notify(res?.error || '邀请失败', 'error');
      setInviteTargetId(null);
      await onSpacesChanged();
      notify('已发送邀请', 'info');
    });
  });

  bodyEl.querySelectorAll('[data-space-rm-member]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const res = await api.sync_leave_space(btn.dataset.spaceRmMember, btn.dataset.memberId || '');
      if (!res?.ok) return notify(res?.error || '移除失败', 'error');
      await onSpacesChanged();
      notify('已移除', 'info');
    });
  });

  bodyEl.querySelectorAll('[data-space-reconcile]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const res = await api.sync_reconcile_spaces(btn.dataset.spaceReconcile);
      if (!res?.ok) return notify(res?.error || '同步失败', 'error');
      await onSpacesChanged();
      notify('已同步', 'info');
    });
  });

  bodyEl.querySelectorAll('[data-space-leave]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const res = await api.sync_leave_space(btn.dataset.spaceLeave, '');
      if (!res?.ok) return notify(res?.error || '退出失败', 'error');
      await onSpacesChanged(res.config);
      notify('已退出空间', 'info');
    });
  });
}
