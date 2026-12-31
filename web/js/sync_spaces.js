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

          return `<div class="sync-item-card" style="flex-direction:column;align-items:stretch;gap:4px;"><div style="display:flex;align-items:center;justify-content:space-between;gap:8px;"><div style="display:flex;align-items:center;gap:8px;min-width:0;"><span class="note-type-dot type-topology">${icons.ui('sync', 13)}</span><div class="sync-item-title">${escapeHtml(sp.name || '共享空间')}</div></div><div style="display:flex;gap:6px;flex-shrink:0;">${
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
