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

export function renderNavSectionHtml({
  state,
  icons,
  escapeHtml,
  todoPendingCount,
  typeLabels,
  voiceIconSvg,
}) {
  const localNbs = getLocalNotebooks(state);
  const spaces = getSpaces(state);
  const todoBadge =
    todoPendingCount > 0
      ? `<span class="nav-chip-badge">${todoPendingCount > 99 ? '99+' : todoPendingCount}</span>`
      : '';
  const isTypeFiltered = state.filterType !== 'all';
  const typeChipIcon = !isTypeFiltered
    ? ''
    : state.filterType === 'voice'
      ? voiceIconSvg
      : icons.modeIcon(state.filterType, 12);
  const typeChipLabel = typeLabels[state.filterType] || '类型';
  const inNav = !state.todoBoardOpen && !state.graphViewOpen;
  const chip = (cls, attr, body) => `<button class="nav-chip${cls}" ${attr}>${body}</button>`;

  const chips = [
    chip(inNav && state.filterView === 'all' ? ' active' : '', 'data-view="all"', `${icons.ui('folder', 12)}<span>全部</span>`),
    chip(inNav && state.filterView === 'favorite' ? ' active' : '', 'data-view="favorite"', `${icons.ui('star', 12)}<span>星标</span>`),
    chip(state.todoBoardOpen ? ' active' : '', 'data-action="open-todos"', `${icons.ui('checklist', 12)}<span>待办</span>${todoBadge}`),
    chip(state.graphViewOpen ? ' active' : '', 'data-action="open-graph"', `${icons.ui('topology', 12)}<span>图谱</span>`),
    chip(isTypeFiltered ? ' active' : '', 'data-action="pick-type" title="按类型筛选"', `${typeChipIcon}<span>${escapeHtml(typeChipLabel)}</span><span class="nav-chip-caret">▾</span>`),
    ...localNbs.map((nb) =>
      chip(
        inNav && state.filterView === 'notebook' && state.filterNotebookId === nb.id ? ' active' : '',
        `data-view="notebook" data-nb="${escapeHtml(nb.id)}"`,
        `<span>${escapeHtml(nb.name)}</span>`
      )
    ),
    ...(spaces.length
      ? [
          '<span class="nav-chip-divider" aria-hidden="true"></span>',
          ...spaces.map((sp) =>
            chip(
              ` is-space${inNav && state.filterView === 'notebook' && state.filterNotebookId === sp.id ? ' active' : ''}`,
              `data-view="notebook" data-nb="${escapeHtml(sp.id)}"`,
              `${spaceIconSvg(12)}<span>${escapeHtml(sp.name)}</span>`
            )
          ),
        ]
      : []),
    chip(inNav && state.filterView === 'trash' ? ' active' : '', 'data-view="trash"', `${icons.ui('trash', 12)}<span>回收站</span>`),
    chip('', 'data-action="add-notebook" title="新建笔记本"', icons.ui('plus', 12)),
  ];
  return chips.join('');
}

export function renderNoteCardHtml(n, { state, icons, escapeHtml, formatTime, modeMeta, voiceIconSvg }) {
  const isActive = state.activeNote?.id === n.id;
  const inSpace = !n.trashed && isSpaceId(n.notebookId);
  const spaceObj = inSpace ? getSpaces(state).find((sp) => sp.id === n.notebookId) : null;
  const inSameSpaceFilter =
    !state.todoBoardOpen &&
    !state.graphViewOpen &&
    state.filterView === 'notebook' &&
    state.filterNotebookId === n.notebookId;
  const showSpacePill = Boolean(spaceObj && !inSameSpaceFilter);
  const spacePillHtml = showSpacePill
    ? `<span class="mini-space-pill" title="${escapeHtml(spaceObj.name)}">${spaceIconSvg(10)}<span>${escapeHtml(spaceObj.name)}</span></span>`
    : '';
  const maxTags = showSpacePill ? 1 : 2;
  const tagsHtml = (n.tags || [])
    .slice(0, maxTags)
    .map((t) => `<span class="mini-tag">#${escapeHtml(t)}</span>`)
    .join('');
  const lockMark = n.noteLocked ? `<span class="note-lock-mini" title="已加锁">${icons.ui('lock', 11)}</span>` : '';
  const badges = `${n.pinned ? icons.ui('pin', 12) : ''}${n.favorite ? icons.ui('starFilled', 12) : ''}`;
  const syncDot =
    n.syncBadge === 'dirty'
      ? `<span class="note-sync-dot dirty" title="待同步">${icons.ui('sync', 11)}</span>`
      : !inSpace && n.syncBadge === 'synced'
        ? `<span class="note-sync-dot synced" title="已同步">${icons.ui('sync', 11)}</span>`
        : '';
  const spaceActionBtn =
    !n.trashed && !n.noteLocked
      ? `<button class="icon-btn${inSpace ? ' is-in-space' : ''}" data-card-act="space" title="${inSpace ? '共享空间' : '加入空间'}">${spaceIconSvg(13)}</button>`
      : '';
  const quickActions = n.trashed
    ? `<button class="icon-btn" data-card-act="restore" title="还原">${icons.ui('restore', 13)}</button>
       <button class="icon-btn" data-card-act="purge" title="彻底删除">${icons.ui('trash', 13)}</button>`
    : `${spaceActionBtn}<button class="icon-btn" data-card-act="pin" title="${n.pinned ? '取消置顶' : '置顶'}">${icons.ui('pin', 13)}</button>
       <button class="icon-btn" data-card-act="fav" title="${n.favorite ? '取消星标' : '星标'}">${icons.ui(n.favorite ? 'starFilled' : 'star', 13)}</button>
       <button class="icon-btn" data-card-act="trash" title="移入回收站">${icons.ui('trash', 13)}</button>`;
  const metaLeft = n.noteLocked
    ? `<span class="note-locked-excerpt">${escapeHtml(n.excerpt || '已加锁')}</span>`
    : `${spacePillHtml}${tagsHtml}` || (n.type === 'voice' ? '语音' : modeMeta[n.type]?.label || '');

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

  els.notebookSelect.innerHTML = localNbs
    .map((nb) => `<option value="${escapeHtml(nb.id)}">${escapeHtml(nb.name)}</option>`)
    .join('');

  if (curSpace && !isTrashed) {
    els.notebookSelect.classList.add('hidden');
    els.btnNoteSpace.classList.remove('hidden');
    els.btnNoteSpace.classList.add('active');
    els.btnNoteSpace.title = curSpace.name;
    els.btnNoteSpace.innerHTML = `${spaceIconSvg(13)}<span class="meta-space-label">${escapeHtml(curSpace.name)}</span><span class="meta-space-rm" data-space-rm="1" title="移出空间">×</span>`;
  } else {
    els.notebookSelect.classList.remove('hidden');
    const validLocal = localNbs.some((nb) => nb.id === n.notebookId) ? n.notebookId : getDefaultLocalNotebookId(state);
    els.notebookSelect.value = validLocal;
    if (isTrashed || isLocked) {
      els.btnNoteSpace.classList.add('hidden');
    } else {
      els.btnNoteSpace.classList.remove('hidden', 'active');
      els.btnNoteSpace.title = '加入空间';
      els.btnNoteSpace.innerHTML = `${spaceIconSvg(13)}<span>空间</span>`;
    }
  }
}

export async function moveNoteToNotebook(noteId, targetNbId, ctx) {
  const { api, state, notify, flushPendingSave, refreshNoteList, renderNoteMetaBar } = ctx;
  const summary = (state.notes || []).find((x) => x.id === noteId);
  const targetIsSpace = isSpaceId(targetNbId);
  if (targetIsSpace && (summary?.noteLocked || (state.activeNote?.id === noteId && (state.activeNote.noteLock?.enabled || state.activeNoteLocked)))) {
    notify('已加锁', 'warn');
    return false;
  }
  const prevNb = state.activeNote?.id === noteId ? state.activeNote.notebookId : summary?.notebookId;
  if (prevNb === targetNbId) return true;

  if (state.activeNote?.id === noteId && !state.activeNoteLocked) {
    if (!(await flushPendingSave())) return false;
  }

  let noteObj = null;
  if (state.activeNote?.id === noteId && !state.activeNoteLocked) {
    noteObj = { ...state.activeNote, notebookId: targetNbId };
  } else {
    const got = await api.get_note(noteId);
    if (!got?.ok || !got.note || got.locked) {
      notify(got?.locked ? '已加锁' : got?.error || '移动失败', 'warn');
      return false;
    }
    noteObj = { ...got.note, notebookId: targetNbId };
  }

  const saved = await api.save_note(noteObj);
  if (!saved?.ok) {
    notify(saved?.error || '移动失败', 'error');
    return false;
  }
  if (state.activeNote?.id === noteId) {
    state.activeNote.notebookId = targetNbId;
    if (saved.updatedAt) state.activeNote.updatedAt = saved.updatedAt;
    if (saved.syncMeta || saved.summary?.syncMeta) {
      state.activeNote.syncMeta = saved.syncMeta || saved.summary.syncMeta;
    }
    renderNoteMetaBar();
  }
  await refreshNoteList();
  if (targetIsSpace) {
    api.sync_push_space_note(noteId).catch(() => {});
    notify(isSpaceId(prevNb) ? '已切换' : '已加入', 'info');
  } else if (isSpaceId(prevNb)) {
    notify('已移出', 'info');
  } else {
    notify('已移动', 'info');
  }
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
  const summary = (state.notes || []).find((x) => x.id === noteId);
  const curNb = state.activeNote?.id === noteId ? state.activeNote.notebookId : summary?.notebookId;
  const inSpace = isSpaceId(curNb);

  if (spaces.length === 1) {
    const targetNb = curNb === spaces[0].id ? getDefaultLocalNotebookId(state) : spaces[0].id;
    await moveNoteToNotebook(noteId, targetNb, ctx);
    return;
  }

  const pop = document.createElement('div');
  pop.className = 'popover-menu';
  pop.style.minWidth = '168px';
  pop.innerHTML = `${spaces
    .map(
      (sp) =>
        `<button class="space-pop-item${curNb === sp.id ? ' active' : ''}" type="button" data-pick-space="${escapeHtml(sp.id)}"><span style="display:inline-flex;align-items:center;gap:6px;min-width:0;">${spaceIconSvg(13)}<span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(sp.name)}</span></span>${curNb === sp.id ? icons.ui('check', 13) : ''}</button>`
    )
    .join('')}${
    inSpace
      ? `<div style="height:1px;background:var(--border-soft);margin:4px 0;"></div><button class="space-pop-item danger" type="button" data-pick-space="__local__"><span>移出空间</span></button>`
      : ''
  }<div style="height:1px;background:var(--border-soft);margin:4px 0;"></div><button class="space-pop-item" type="button" data-pick-space="__create__"><span style="display:inline-flex;align-items:center;gap:6px;">${icons.ui('plus', 13)}<span>新建空间</span></span></button>`;

  els.popoverRoot.appendChild(pop);
  const rect = anchorEl.getBoundingClientRect();
  const pw = pop.offsetWidth || 172;
  const ph = pop.offsetHeight || 120;
  const left = Math.max(8, Math.min(window.innerWidth - pw - 8, rect.left));
  const top = rect.bottom + ph + 10 > window.innerHeight ? Math.max(8, rect.top - ph - 6) : rect.bottom + 6;
  pop.style.left = `${left}px`;
  pop.style.top = `${top}px`;

  pop.querySelectorAll('[data-pick-space]').forEach((btn) => {
    btn.addEventListener('click', async (e) => {
      e.stopPropagation();
      const val = btn.dataset.pickSpace;
      closePopovers();
      if (val === '__create__') {
        openSyncModal('spaces', { autoCreateSpace: true });
        return;
      }
      if (val === '__local__') {
        await moveNoteToNotebook(noteId, getDefaultLocalNotebookId(state), ctx);
        return;
      }
      await moveNoteToNotebook(noteId, val, ctx);
    });
  });
}

export function bindNoteSpaceMetaControls(els, ctx) {
  const { state, scheduleSave } = ctx;
  els.notebookSelect.addEventListener('change', () => {
    if (!state.activeNote) return;
    state.activeNote.notebookId = els.notebookSelect.value;
    scheduleSave();
  });

  els.btnNoteSpace?.addEventListener('click', async (e) => {
    e.stopPropagation();
    if (!state.activeNote) return;
    if (e.target.closest('[data-space-rm]')) {
      await moveNoteToNotebook(state.activeNote.id, getDefaultLocalNotebookId(state), ctx);
      return;
    }
    await openNoteSpacePopover(els.btnNoteSpace, state.activeNote.id, ctx);
  });
}

export function renderSendTabSpacesHtml({ spaces, activeNote, activeNoteLocked, icons, escapeHtml }) {
  if (!activeNote) return '';
  const isLocked = Boolean(activeNote.noteLock?.enabled || activeNoteLocked);
  if (isLocked) {
    return `<div class="send-space-row"><div class="send-space-head"><span style="display:inline-flex;align-items:center;gap:5px;">${spaceIconSvg(13)}<span>共享空间</span></span><span style="color:var(--text-muted);font-size:11.5px;">已加锁</span></div></div>`;
  }
  const chips = spaces.length
    ? spaces
        .map((sp) => {
          const active = activeNote.notebookId === sp.id;
          return `<button class="send-space-chip${active ? ' active' : ''}" type="button" data-send-space="${escapeHtml(sp.id)}">${active ? icons.ui('check', 12) : spaceIconSvg(12)}<span>${escapeHtml(sp.name || '共享空间')}</span></button>`;
        })
        .join('')
    : `<button class="send-space-chip" type="button" data-send-space-create="1">${icons.ui('plus', 12)}<span>新建空间</span></button>`;
  return `<div class="send-space-row"><div class="send-space-head"><span style="display:inline-flex;align-items:center;gap:5px;">${spaceIconSvg(13)}<span>共享空间</span></span>${spaces.length ? `<button class="btn btn-ghost btn-sm" type="button" data-send-space-manage="1" style="height:22px;padding:0 6px;font-size:11.5px;">管理</button>` : ''}</div><div class="send-space-chips">${chips}</div></div>`;
}

export function wireSendTabSpaces({ bodyEl, ctx, onOpenSpacesTab, onMoved }) {
  bodyEl.querySelector('[data-send-space-create]')?.addEventListener('click', () => onOpenSpacesTab(true));
  bodyEl.querySelector('[data-send-space-manage]')?.addEventListener('click', () => onOpenSpacesTab(false));
  bodyEl.querySelectorAll('[data-send-space]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const note = ctx.state.activeNote;
      if (!note) return;
      const sid = btn.dataset.sendSpace;
      const targetNb = note.notebookId === sid ? getDefaultLocalNotebookId(ctx.state) : sid;
      const ok = await moveNoteToNotebook(note.id, targetNb, ctx);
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
          const members = Array.isArray(sp.members) ? sp.members : [];
          const memberIds = new Set(members.map((m) => String(m.deviceId || '').toLowerCase()));
          const availDevs = devices.filter((d) => !memberIds.has(String(d.id || '').toLowerCase()));
          const memberHtml = members.length
            ? `<div style="display:flex;flex-wrap:wrap;gap:6px;margin-top:6px;">${members
                .map((m) => {
                  const st = m.status === 'active' ? '已加入' : '待同意';
                  return `<span style="display:inline-flex;align-items:center;gap:5px;padding:2px 8px;border-radius:999px;background:var(--bg-elevated);border:1px solid var(--border-subtle);font-size:11.5px;color:var(--text-secondary);"><span>${escapeHtml(m.label || '设备')} · ${st}</span><button type="button" data-space-rm-member="${escapeHtml(sp.id)}" data-member-id="${escapeHtml(m.deviceId)}" style="border:none;background:none;color:var(--text-muted);cursor:pointer;padding:0 2px;font-size:12px;" title="移除">×</button></span>`;
                })
                .join('')}</div>`
            : `<div class="sync-item-meta" style="margin-top:4px;">暂未添加设备</div>`;

          const inviteRow =
            inviteTargetId === sp.id && availDevs.length
              ? `<div style="display:flex;gap:6px;align-items:center;margin-top:8px;width:100%;"><select id="space-invite-select" class="run-select" style="flex:1;">${availDevs
                  .map((d) => `<option value="${escapeHtml(d.id)}">${escapeHtml(d.label || d.id)}</option>`)
                  .join('')}</select><button class="btn btn-primary btn-sm" data-space-invite-go="${escapeHtml(sp.id)}" type="button">邀请</button><button class="btn btn-ghost btn-sm" id="btn-space-invite-cancel" type="button">取消</button></div>`
              : '';

          return `<div class="sync-item-card" style="flex-direction:column;align-items:stretch;gap:4px;"><div style="display:flex;align-items:center;justify-content:space-between;gap:8px;"><div style="display:flex;align-items:center;gap:8px;min-width:0;"><span class="note-type-dot type-text">${spaceIconSvg(13)}</span><div class="sync-item-title">${escapeHtml(sp.name || '共享空间')}</div></div><div style="display:flex;gap:6px;flex-shrink:0;">${
            availDevs.length
              ? `<button class="btn btn-soft btn-sm" data-space-invite-open="${escapeHtml(sp.id)}" type="button">邀请</button>`
              : ''
          }<button class="btn btn-soft btn-sm" data-space-reconcile="${escapeHtml(sp.id)}" type="button">同步</button><button class="btn btn-danger btn-sm" data-space-leave="${escapeHtml(sp.id)}" type="button">退出</button></div></div>${memberHtml}${inviteRow}</div>`;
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
      await onSpacesChanged();
      notify('已退出空间', 'info');
    });
  });
}
