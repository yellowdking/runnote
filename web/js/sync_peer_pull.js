import api from './bridge.js';
import icons from './icons.js';

const SHORT_TYPE_LABELS = {
  text: '图文',
  sketch: '涂鸦',
  mindmap: '导图',
  topology: '拓扑',
  voice: '语音',
};

const SYNC_STATE_LABELS = {
  new: '新增',
  updated: '有更新',
  synced: '已同步',
};

export async function openPeerPullModal(device, ctx) {
  const { $, state, els, escapeHtml, formatTime, notify, handlePulledNotes, onBack } = ctx;
  const devId = String(device?.id || '').trim();
  const devLabel = String(device?.label || '已配对设备').trim();
  if (!devId) return;

  const backdrop = document.createElement('div');
  backdrop.className = 'modal-backdrop';
  backdrop.innerHTML = `
    <div class="modal-card sync-modal-card" style="max-width:520px;">
      <div class="modal-header">
        <div style="display:flex;align-items:center;gap:8px;min-width:0;">
          ${icons.ui('inbox', 17)}
          <h2 class="modal-title" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">获取 · ${escapeHtml(devLabel)}</h2>
        </div>
        <button class="icon-btn" id="pp-close">${icons.ui('close', 16)}</button>
      </div>
      <div class="modal-body" id="pp-body" style="gap:10px;"></div>
    </div>
  `;
  els.modalRoot.appendChild(backdrop);

  const closeSelf = () => {
    backdrop.remove();
    if (typeof onBack === 'function') onBack();
  };

  backdrop.querySelector('#pp-close')?.addEventListener('click', closeSelf);
  backdrop.addEventListener('click', (e) => {
    if (e.target === backdrop) closeSelf();
  });

  const bodyEl = backdrop.querySelector('#pp-body');
  let loading = true;
  let pulling = false;
  let errorMsg = '';
  let notes = [];
  let query = '';
  const selected = new Set();

  const getFiltered = () => {
    const q = query.trim().toLowerCase();
    if (!q) return notes;
    return notes.filter((n) => String(n.title || '').toLowerCase().includes(q));
  };

  const updateListAndCounts = () => {
    const listEl = bodyEl.querySelector('#pp-list');
    if (!listEl) return;
    const visible = getFiltered();
    listEl.innerHTML = visible.length
      ? visible
          .map((n) => {
            const t = SHORT_TYPE_LABELS[n.type] ? n.type : 'text';
            const checked = selected.has(n.id) ? 'checked' : '';
            const tagTxt = SYNC_STATE_LABELS[n.syncState] || '';
            return `
              <label class="sync-item-card" style="cursor:pointer;">
                <input type="checkbox" data-pp-chk="${escapeHtml(n.id)}" ${checked} ${pulling ? 'disabled' : ''} />
                <span class="sync-type-badge type-${escapeHtml(t)}">${SHORT_TYPE_LABELS[t]}</span>
                <div class="sync-item-info" style="min-width:0;flex:1;">
                  <div class="sync-item-title">${escapeHtml(n.title || '无标题')}</div>
                  <div class="sync-item-meta">${escapeHtml(tagTxt)}${n.updatedAt ? ` · ${formatTime(n.updatedAt)}` : ''}</div>
                </div>
              </label>
            `;
          })
          .join('')
      : `<div style="padding:20px;text-align:center;color:var(--text-muted);font-size:13px;">暂无可获取笔记</div>`;

    listEl.querySelectorAll('[data-pp-chk]').forEach((chk) => {
      chk.addEventListener('change', () => {
        const nid = chk.dataset.ppChk;
        if (!nid) return;
        if (chk.checked) {
          if (selected.size >= 50) {
            chk.checked = false;
            notify('单次最多获取 50 篇', 'warn');
            return;
          }
          selected.add(nid);
        } else {
          selected.delete(nid);
        }
        syncActionButtons();
      });
    });
    syncActionButtons();
  };

  const syncActionButtons = () => {
    const btn = bodyEl.querySelector('#pp-pull');
    if (btn) {
      btn.disabled = pulling || selected.size === 0;
      btn.textContent = pulling ? '获取中…' : `获取 (${selected.size})`;
    }
    const tog = bodyEl.querySelector('#pp-sel-toggle');
    if (tog) {
      tog.textContent = selected.size > 0 ? '清空' : '全选';
    }
  };

  const render = () => {
    if (!backdrop.isConnected) return;
    if (loading) {
      bodyEl.innerHTML = `<div style="padding:28px 12px;text-align:center;color:var(--text-muted);font-size:13px;">正在获取目录…</div>`;
      return;
    }
    if (errorMsg) {
      bodyEl.innerHTML = `
        <div style="padding:20px 12px;text-align:center;color:var(--text-muted);font-size:13px;">${escapeHtml(errorMsg)}</div>
        <div style="display:flex;justify-content:center;gap:8px;">
          <button id="pp-retry" class="btn btn-primary btn-sm" type="button">重试</button>
          <button id="pp-done" class="btn btn-soft btn-sm" type="button">关闭</button>
        </div>
      `;
      bodyEl.querySelector('#pp-retry')?.addEventListener('click', loadCatalog);
      bodyEl.querySelector('#pp-done')?.addEventListener('click', closeSelf);
      return;
    }

    const pendingCount = notes.filter((n) => n.syncState !== 'synced').length;
    bodyEl.innerHTML = `
      <div style="display:flex;gap:8px;align-items:center;">
        <input id="pp-search" class="run-input" type="text" placeholder="搜索笔记标题" value="${escapeHtml(query)}" autocomplete="off" style="flex:1;" ${pulling ? 'disabled' : ''} />
        <button id="pp-refresh" class="btn btn-soft btn-sm" type="button" ${pulling ? 'disabled' : ''}>${icons.ui('refresh', 14)}</button>
      </div>
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:12px;color:var(--text-muted);">
        <span>共 ${notes.length} 篇${pendingCount > 0 ? ` · 待更新 ${pendingCount} 篇` : ''}</span>
        <div style="display:flex;gap:6px;">
          ${pendingCount > 0 ? `<button id="pp-sel-updates" class="btn btn-ghost btn-sm" type="button" ${pulling ? 'disabled' : ''}>选未同步</button>` : ''}
          <button id="pp-sel-toggle" class="btn btn-ghost btn-sm" type="button" ${pulling ? 'disabled' : ''}>${selected.size > 0 ? '清空' : '全选'}</button>
        </div>
      </div>
      <div id="pp-list" class="sync-list" style="max-height:320px;overflow-y:auto;"></div>
      <div style="display:flex;justify-content:flex-end;gap:8px;">
        <button id="pp-cancel" class="btn btn-soft btn-sm" type="button" ${pulling ? 'disabled' : ''}>关闭</button>
        <button id="pp-pull" class="btn btn-primary btn-sm" type="button" ${pulling || selected.size === 0 ? 'disabled' : ''}>${pulling ? '获取中…' : `获取 (${selected.size})`}</button>
      </div>
    `;

    updateListAndCounts();

    bodyEl.querySelector('#pp-search')?.addEventListener('input', (e) => {
      query = e.target.value || '';
      updateListAndCounts();
    });

    bodyEl.querySelector('#pp-refresh')?.addEventListener('click', loadCatalog);
    bodyEl.querySelector('#pp-cancel')?.addEventListener('click', closeSelf);

    bodyEl.querySelector('#pp-sel-updates')?.addEventListener('click', () => {
      selected.clear();
      for (const n of notes) {
        if (n.syncState !== 'synced' && selected.size < 50) selected.add(n.id);
      }
      updateListAndCounts();
    });

    bodyEl.querySelector('#pp-sel-toggle')?.addEventListener('click', () => {
      if (selected.size > 0) {
        selected.clear();
      } else {
        for (const n of getFiltered()) {
          if (selected.size < 50) selected.add(n.id);
        }
      }
      updateListAndCounts();
    });

    bodyEl.querySelector('#pp-pull')?.addEventListener('click', async () => {
      if (pulling || selected.size === 0) return;
      pulling = true;
      render();
      const res = await api.sync_pull_peer_notes(devId, [...selected]);
      pulling = false;
      if (!backdrop.isConnected || !state?.status?.unlocked) return;
      if (!res?.ok) {
        notify(res?.error || '获取失败', 'error');
        render();
        return;
      }
      await handlePulledNotes(res);
      selected.clear();
      await loadCatalog();
    });
  };

  const loadCatalog = async () => {
    loading = true;
    errorMsg = '';
    selected.clear();
    render();
    const res = await api.sync_fetch_peer_catalog(devId);
    loading = false;
    if (!backdrop.isConnected || !state?.status?.unlocked) return;
    if (!res?.ok) {
      errorMsg = res?.error || '获取目录失败';
      render();
      return;
    }
    notes = Array.isArray(res.notes) ? res.notes : [];
    render();
  };

  await loadCatalog();
}
