/**
 * 单篇笔记二级隐私锁前端交互模块 (web/js/note_lock.js)
 */

let biometricAvailableCache = false;

export function hasNoteLock(note, summary = null) {
  return Boolean(note?.noteLock?.enabled || note?.noteLocked || summary?.noteLocked);
}

export function isNoteBiometricAllowed(note, summary = null) {
  if (note?.noteLock && typeof note.noteLock.biometricAllowed === 'boolean') return note.noteLock.biometricAllowed;
  if (typeof note?.noteLockBiometric === 'boolean') return note.noteLockBiometric;
  return Boolean(summary?.noteLockBiometric);
}

export function getCachedBiometricAvailable() {
  return biometricAvailableCache;
}

export async function refreshBiometricStatus(api) {
  try {
    const res = await api.get_biometric_status();
    biometricAvailableCache = Boolean(res?.ok && res.available);
  } catch {
    biometricAvailableCache = false;
  }
  return biometricAvailableCache;
}

export function syncNoteLockButtonUI(btnEl, note, summary, icons) {
  if (!btnEl) return;
  if (!note || note.trashed) {
    btnEl.classList.add('hidden');
    return;
  }
  btnEl.classList.remove('hidden');
  const locked = hasNoteLock(note, summary);
  btnEl.innerHTML = icons.ui(locked ? 'lock' : 'unlock', 15);
  btnEl.title = locked ? '已加锁' : '加锁';
  btnEl.classList.toggle('active', locked);
}

export function applyLockedNoteChrome(els, locked) {
  const isLocked = Boolean(locked);
  if (els.titleInput) els.titleInput.readOnly = isLocked;
  if (isLocked) {
    els.noteMetaBar?.classList.add('hidden');
    els.saveStatusPill?.classList.add('hidden');
    els.btnToggleHistory?.classList.add('hidden');
    els.btnExportMenu?.classList.add('hidden');
  }
}

export function openSetNoteLockModal(ctx, { isChange = false } = {}) {
  const { api, state, els, icons, notify, closePopovers, closeModals, refreshNoteList, renderNoteMetaBar, refreshTodoPendingCount } = ctx;
  const note = state.activeNote;
  if (!note) return;
  const targetId = note.id;
  const summary = state.notes.find((x) => x.id === targetId);
  const defaultBio = isChange ? isNoteBiometricAllowed(note, summary) : true;

  closePopovers();
  closeModals();
  const backdrop = document.createElement('div');
  backdrop.className = 'modal-backdrop';
  backdrop.innerHTML = `
    <div class="modal-card note-lock-modal-card">
      <div class="modal-header">
        <h2 class="modal-title">${isChange ? '修改口令' : '加锁'}</h2>
        <button class="icon-btn" id="nl-modal-close" type="button">${icons.ui('close', 16)}</button>
      </div>
      <div class="modal-body">
        <form id="nl-set-form" class="note-lock-form">
          <input id="nl-pwd1" class="run-input" type="password" placeholder="口令" autocomplete="new-password" />
          <input id="nl-pwd2" class="run-input" type="password" placeholder="确认口令" autocomplete="new-password" />
          <label class="note-lock-bio-row">
            <span>允许生物识别</span>
            <span class="run-switch">
              <input id="nl-bio-allow" type="checkbox" ${defaultBio ? 'checked' : ''} />
              <span class="run-switch-track"></span>
            </span>
          </label>
          <div id="nl-set-err" class="auth-error hidden"></div>
          <div class="note-lock-modal-actions">
            <button id="nl-btn-cancel" type="button" class="btn btn-soft btn-sm">取消</button>
            <button type="submit" class="btn btn-primary btn-sm">确定</button>
          </div>
        </form>
      </div>
    </div>`;
  els.modalRoot.appendChild(backdrop);

  const pwd1 = backdrop.querySelector('#nl-pwd1');
  const pwd2 = backdrop.querySelector('#nl-pwd2');
  const bioAllow = backdrop.querySelector('#nl-bio-allow');
  const errEl = backdrop.querySelector('#nl-set-err');
  const showErr = (msg) => {
    errEl.textContent = msg;
    errEl.classList.remove('hidden');
  };

  backdrop.querySelector('#nl-modal-close').addEventListener('click', closeModals);
  backdrop.querySelector('#nl-btn-cancel').addEventListener('click', closeModals);
  backdrop.addEventListener('click', (e) => { if (e.target === backdrop) closeModals(); });

  backdrop.querySelector('#nl-set-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    errEl.classList.add('hidden');
    const p1 = pwd1.value;
    if (!p1 || p1.trim().length < 4) { showErr('口令至少需要 4 位字符'); pwd1.focus(); return; }
    if (p1 !== pwd2.value) { showErr('两次口令不一致'); pwd2.focus(); return; }
    const res = await api.set_note_lock(targetId, p1, Boolean(bioAllow.checked), '');
    if (!res?.ok) { showErr(res?.error || '操作失败'); return; }
    if (state.activeNote?.id === targetId) {
      state.activeNote.noteLock = res.noteLock;
      state.activeNote.noteLocked = true;
      state.activeNote.noteLockBiometric = Boolean(res.noteLock?.biometricAllowed);
      if (res.updatedAt) state.activeNote.updatedAt = res.updatedAt;
      if (res.syncMeta) state.activeNote.syncMeta = res.syncMeta;
      renderNoteMetaBar();
    }
    await refreshNoteList();
    refreshTodoPendingCount?.();
    closeModals();
    notify(isChange ? '口令已更新' : '已加锁', 'info');
  });
  setTimeout(() => pwd1?.focus(), 40);
}

export async function openRemoveNoteLockModal(ctx) {
  const { api, state, els, icons, notify, closePopovers, closeModals, refreshNoteList, renderNoteMetaBar, refreshTodoPendingCount } = ctx;
  const note = state.activeNote;
  if (!note) return;
  const targetId = note.id;
  const summary = state.notes.find((x) => x.id === targetId);
  const canBio = (await refreshBiometricStatus(api)) && isNoteBiometricAllowed(note, summary);

  closePopovers();
  closeModals();
  const backdrop = document.createElement('div');
  backdrop.className = 'modal-backdrop';
  backdrop.innerHTML = `
    <div class="modal-card note-lock-modal-card">
      <div class="modal-header">
        <h2 class="modal-title">移除锁</h2>
        <button class="icon-btn" id="nl-rm-close" type="button">${icons.ui('close', 16)}</button>
      </div>
      <div class="modal-body">
        <form id="nl-rm-form" class="note-lock-form">
          <input id="nl-rm-pwd" class="run-input" type="password" placeholder="口令" autocomplete="current-password" />
          <div id="nl-rm-err" class="auth-error hidden"></div>
          <div class="note-lock-modal-actions">
            ${canBio ? `<button id="nl-rm-bio" type="button" class="btn btn-soft btn-sm">生物识别解锁</button>` : ''}
            <button id="nl-rm-cancel" type="button" class="btn btn-soft btn-sm">取消</button>
            <button type="submit" class="btn btn-primary btn-sm">确定</button>
          </div>
        </form>
      </div>
    </div>`;
  els.modalRoot.appendChild(backdrop);

  const pwdInput = backdrop.querySelector('#nl-rm-pwd');
  const errEl = backdrop.querySelector('#nl-rm-err');
  const applyRemoved = async (res) => {
    if (!res?.ok) {
      errEl.textContent = res?.error || '验证未通过';
      errEl.classList.remove('hidden');
      return;
    }
    if (state.activeNote?.id === targetId) {
      delete state.activeNote.noteLock;
      state.activeNote.noteLocked = false;
      state.activeNote.noteLockBiometric = false;
      if (res.updatedAt) state.activeNote.updatedAt = res.updatedAt;
      if (res.syncMeta) state.activeNote.syncMeta = res.syncMeta;
      renderNoteMetaBar();
    }
    await refreshNoteList();
    refreshTodoPendingCount?.();
    closeModals();
    notify('已移除锁', 'info');
  };

  backdrop.querySelector('#nl-rm-close').addEventListener('click', closeModals);
  backdrop.querySelector('#nl-rm-cancel').addEventListener('click', closeModals);
  backdrop.addEventListener('click', (e) => { if (e.target === backdrop) closeModals(); });

  backdrop.querySelector('#nl-rm-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    errEl.classList.add('hidden');
    if (!pwdInput.value) { errEl.textContent = '请输入口令'; errEl.classList.remove('hidden'); pwdInput.focus(); return; }
    await applyRemoved(await api.remove_note_lock(targetId, pwdInput.value, false));
  });

  backdrop.querySelector('#nl-rm-bio')?.addEventListener('click', async (ev) => {
    const btn = ev.currentTarget;
    btn.disabled = true;
    errEl.classList.add('hidden');
    try { await applyRemoved(await api.remove_note_lock(targetId, '', true)); } finally { btn.disabled = false; }
  });
  setTimeout(() => pwdInput?.focus(), 40);
}

export async function handleNoteLockButtonClick(anchorEl, ctx) {
  const { api, state, icons, notify, closePopovers, openPopoverNear, flushPendingSave, refreshNoteList, refreshTodoPendingCount, lockActiveNoteInStage } = ctx;
  if (!state.activeNote || state.activeNote.trashed) return;
  if (state.activeNoteLocked) { document.getElementById('nl-gate-pwd')?.focus(); return; }
  if (!(await flushPendingSave())) return;
  const note = state.activeNote;
  if (!note) return;
  const summary = state.notes.find((x) => x.id === note.id);
  if (!hasNoteLock(note, summary)) {
    openSetNoteLockModal(ctx, { isChange: false });
    return;
  }
  openPopoverNear(
    anchorEl,
    `<button class="menu-item" data-nl-act="relock">${icons.ui('lock', 15)}<span>立即锁定</span></button>
     <button class="menu-item" data-nl-act="change">${icons.ui('shield', 15)}<span>修改口令</span></button>
     <button class="menu-item danger" data-nl-act="remove">${icons.ui('unlock', 15)}<span>移除锁</span></button>`,
    (pop) => {
      pop.querySelector('[data-nl-act="relock"]')?.addEventListener('click', async () => {
        closePopovers();
        const nid = state.activeNote?.id;
        if (!nid || !(await flushPendingSave())) return;
        const res = await api.relock_note(nid);
        if (!res?.ok) { notify(res?.error || '操作失败', 'error'); return; }
        await refreshNoteList();
        refreshTodoPendingCount?.();
        if (state.activeNote?.id === nid) await lockActiveNoteInStage(nid, res.summary);
      });
      pop.querySelector('[data-nl-act="change"]')?.addEventListener('click', () => { closePopovers(); openSetNoteLockModal(ctx, { isChange: true }); });
      pop.querySelector('[data-nl-act="remove"]')?.addEventListener('click', () => { closePopovers(); openRemoveNoteLockModal(ctx); });
    }
  );
}

export async function renderLockedNoteGate(mountEl, note, ctx) {
  const { api, state, icons, escapeHtml, onNoteUnlocked } = ctx;
  const targetId = note.id;
  const bioAvail = await refreshBiometricStatus(api);
  if (!mountEl || state.activeNote?.id !== targetId || !state.activeNoteLocked) return;
  const showBio = Boolean(note.noteLockBiometric) && bioAvail;

  mountEl.innerHTML = `
    <div class="note-lock-gate">
      <div id="nl-gate-card" class="note-lock-card">
        <div class="note-lock-emblem">${icons.ui('lock', 24)}</div>
        <div class="note-lock-title">${escapeHtml(note.title || '无标题笔记')}</div>
        <div class="note-lock-status">已加锁</div>
        <form id="nl-gate-form" class="note-lock-gate-form">
          <input id="nl-gate-pwd" class="run-input" type="password" placeholder="输入口令" autocomplete="current-password" />
          <div id="nl-gate-err" class="auth-error hidden"></div>
          <button id="nl-gate-submit" type="submit" class="btn btn-primary note-lock-btn">解锁</button>
          ${showBio ? `<button id="nl-gate-bio" type="button" class="btn btn-soft note-lock-btn">生物识别解锁</button>` : ''}
        </form>
      </div>
    </div>`;

  const cardEl = mountEl.querySelector('#nl-gate-card');
  const pwdInput = mountEl.querySelector('#nl-gate-pwd');
  const errEl = mountEl.querySelector('#nl-gate-err');
  const submitBtn = mountEl.querySelector('#nl-gate-submit');
  const bioBtn = mountEl.querySelector('#nl-gate-bio');

  const showGateErr = (msg) => {
    if (!errEl) return;
    errEl.textContent = msg;
    errEl.classList.remove('hidden');
    if (cardEl) { cardEl.classList.remove('shake'); void cardEl.offsetWidth; cardEl.classList.add('shake'); }
  };

  mountEl.querySelector('#nl-gate-form')?.addEventListener('submit', async (e) => {
    e.preventDefault();
    const pwd = pwdInput.value;
    if (!pwd) { showGateErr('请输入口令'); pwdInput.focus(); return; }
    errEl.classList.add('hidden');
    submitBtn.disabled = true;
    try {
      const res = await api.unlock_note(targetId, pwd, false);
      if (!res?.ok || !res.note) { showGateErr(res?.error || '口令错误'); pwdInput.select(); return; }
      await onNoteUnlocked(res.note, res.summary);
    } finally {
      if (submitBtn.isConnected) submitBtn.disabled = false;
    }
  });

  bioBtn?.addEventListener('click', async () => {
    errEl.classList.add('hidden');
    bioBtn.disabled = true;
    try {
      const res = await api.unlock_note(targetId, '', true);
      if (!res?.ok || !res.note) { showGateErr(res?.error || '验证未通过'); pwdInput?.focus(); return; }
      await onNoteUnlocked(res.note, res.summary);
    } finally {
      if (bioBtn.isConnected) bioBtn.disabled = false;
    }
  });
  setTimeout(() => pwdInput?.focus(), 40);
}
