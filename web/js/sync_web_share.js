import api from './bridge.js';
import icons from './icons.js';

let $ = (id) => document.getElementById(id);
let state = null;
let els = null;
let escapeHtml = (s = '') => String(s);
let notify = () => {};
let closePopovers = () => {};
let closeModals = () => {};
let flushPendingSave = async () => true;
let copyToClipboardFn = async () => false;

const TTL_OPTIONS = [
  { sec: 3600, label: '1 小时' },
  { sec: 86400, label: '24 小时' },
  { sec: 7 * 86400, label: '7 天' },
];

export function bindWebShareContext(ctx) {
  if (ctx.$) $ = ctx.$;
  state = ctx.state;
  els = ctx.els;
  escapeHtml = ctx.escapeHtml;
  notify = ctx.notify;
  closePopovers = ctx.closePopovers;
  closeModals = ctx.closeModals;
  flushPendingSave = ctx.flushPendingSave;
  if (ctx.copyToClipboard) copyToClipboardFn = ctx.copyToClipboard;
}

function fmtExpireHint(expSec, burn) {
  const diff = Math.max(0, Number(expSec || 0) - Math.floor(Date.now() / 1000));
  let timeTxt = '即将失效';
  if (diff >= 86400) timeTxt = `${Math.ceil(diff / 86400)} 天后失效`;
  else if (diff >= 3600) timeTxt = `${Math.ceil(diff / 3600)} 小时后失效`;
  else if (diff > 0) timeTxt = `${Math.max(1, Math.ceil(diff / 60))} 分钟后失效`;
  return burn ? `${timeTxt} · 阅后即焚` : timeTxt;
}

function renderShareCardHtml(s, showTitle) {
  const head = showTitle
    ? `<div class="sync-item-title">${escapeHtml(s.title || '无标题')}</div>`
    : `<div class="sync-item-title" style="font-size:12px;font-family:var(--font-mono,monospace);">${escapeHtml(s.url)}</div>`;
  return `
    <div class="sync-item-card">
      <div class="sync-item-info" style="min-width:0;flex:1;">
        ${head}
        <div class="sync-item-meta">${escapeHtml(fmtExpireHint(s.expiresAt, s.burnAfterRead))}</div>
      </div>
      <div style="display:flex;gap:6px;flex-shrink:0;">
        <button class="btn btn-soft btn-sm" data-ws-copy="${escapeHtml(s.url)}" type="button">复制</button>
        <button class="btn btn-danger btn-sm" data-ws-revoke="${escapeHtml(s.id)}" type="button">撤销</button>
      </div>
    </div>
  `;
}

export async function openWebShareModal(noteId, noteTitle) {
  closePopovers();
  closeModals();

  if (state?.activeNote?.id === noteId) {
    if (!(await flushPendingSave())) return;
  }

  let ttlSec = 86400;
  let burnAfterRead = false;
  let busy = false;
  let latestShare = null;
  let shares = [];
  let historyOpen = false;

  const backdrop = document.createElement('div');
  backdrop.className = 'modal-backdrop';
  backdrop.innerHTML = `
    <div class="modal-card" style="max-width:450px;">
      <div class="modal-header">
        <div style="display:flex;align-items:center;gap:8px;">
          ${icons.ui('link', 17)}
          <h2 class="modal-title">网页链接</h2>
        </div>
        <button class="icon-btn" id="ws-close">${icons.ui('close', 16)}</button>
      </div>
      <div class="modal-body" id="ws-body" style="gap:12px;"></div>
    </div>
  `;
  els.modalRoot.appendChild(backdrop);

  $('ws-close').addEventListener('click', closeModals);
  backdrop.addEventListener('click', (e) => {
    if (e.target === backdrop) closeModals();
  });

  const bodyEl = $('ws-body');

  const refreshShares = async () => {
    const res = await api.web_share_list(noteId);
    if (res?.ok && Array.isArray(res.shares)) {
      shares = res.shares;
    }
  };

  const renderBody = () => {
    if (!backdrop.isConnected) return;
    const ttlBtns = TTL_OPTIONS.map(
      (o) =>
        `<button class="pill-tab${ttlSec === o.sec ? ' active' : ''}" data-ws-ttl="${o.sec}" type="button">${o.label}</button>`
    ).join('');

    const latestHtml = latestShare
      ? `<div class="setting-group">
           <div class="code-copy-box">
             <span class="code-copy-text" style="font-size:12px;" title="${escapeHtml(latestShare.url)}">${escapeHtml(latestShare.url)}</span>
             <button id="ws-copy-latest" class="btn btn-primary btn-sm" type="button">${icons.ui('copy', 13)}<span>复制</span></button>
           </div>
           <div style="font-size:12px;color:var(--text-muted);">${escapeHtml(fmtExpireHint(latestShare.expiresAt, latestShare.burnAfterRead))}</div>
         </div>`
      : '';

    const historyHtml = shares.length
      ? `<div style="display:flex;flex-direction:column;gap:8px;">
           <button id="ws-toggle-history" class="btn btn-ghost btn-sm" type="button" style="justify-content:flex-start;padding:4px 6px;color:var(--text-secondary);">
             <span>${historyOpen ? '▾' : '▸'} 已生成 ${shares.length} 条链接</span>
           </button>
           ${
             historyOpen
               ? `<div class="sync-list" style="max-height:190px;overflow-y:auto;padding-right:2px;">
                    ${shares.map((s) => renderShareCardHtml(s, false)).join('')}
                  </div>`
               : ''
           }
         </div>`
      : '';

    bodyEl.innerHTML = `
      <div class="setting-group">
        <div class="setting-row">
          <span style="color:var(--text-primary);font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(noteTitle || '无标题')}</span>
        </div>
        <div class="setting-row">
          <span style="font-size:13px;color:var(--text-secondary);">有效期</span>
          <div class="pill-tabs">${ttlBtns}</div>
        </div>
        <label class="setting-row" style="cursor:pointer;">
          <span style="font-size:13px;color:var(--text-secondary);">阅后即焚</span>
          <input id="ws-burn" type="checkbox" ${burnAfterRead ? 'checked' : ''} />
        </label>
        <div style="display:flex;justify-content:flex-end;">
          <button id="ws-create" class="btn btn-primary btn-sm" type="button" ${busy ? 'disabled' : ''}>${icons.ui('link', 14)}<span>${busy ? '生成中…' : '生成链接'}</span></button>
        </div>
      </div>
      ${latestHtml}
      ${historyHtml}
    `;

    bodyEl.querySelectorAll('[data-ws-ttl]').forEach((btn) => {
      btn.addEventListener('click', () => {
        ttlSec = Number(btn.dataset.wsTtl || 86400);
        renderBody();
      });
    });

    $('ws-burn')?.addEventListener('change', (e) => {
      burnAfterRead = Boolean(e.target.checked);
    });

    $('ws-toggle-history')?.addEventListener('click', () => {
      historyOpen = !historyOpen;
      renderBody();
    });

    $('ws-create')?.addEventListener('click', async () => {
      if (busy) return;
      busy = true;
      renderBody();
      try {
        const res = await api.web_share_create(noteId, ttlSec, burnAfterRead);
        if (!backdrop.isConnected) return;
        if (!res?.ok || !res.share) {
          notify(res?.error || '生成链接失败', 'error');
        } else {
          latestShare = res.share;
          await copyToClipboardFn(res.share.url, '已生成并复制链接');
          await refreshShares();
        }
      } finally {
        busy = false;
        renderBody();
      }
    });

    $('ws-copy-latest')?.addEventListener('click', () => {
      if (latestShare?.url) copyToClipboardFn(latestShare.url, '已复制链接');
    });

    bodyEl.querySelectorAll('[data-ws-copy]').forEach((btn) => {
      btn.addEventListener('click', () => copyToClipboardFn(btn.dataset.wsCopy || '', '已复制链接'));
    });

    bodyEl.querySelectorAll('[data-ws-revoke]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const sid = btn.dataset.wsRevoke || '';
        if (!sid) return;
        btn.disabled = true;
        const res = await api.web_share_revoke(sid);
        if (!backdrop.isConnected) return;
        if (res?.ok) {
          if (latestShare?.id === sid) latestShare = null;
          await refreshShares();
          notify('已撤销', 'info');
          renderBody();
        } else {
          btn.disabled = false;
          notify(res?.error || '撤销失败', 'error');
        }
      });
    });
  };

  renderBody();
  await refreshShares();
  renderBody();
}

export async function openAllWebSharesModal() {
  closePopovers();
  closeModals();

  let loading = true;
  let busy = false;
  let shares = [];

  const backdrop = document.createElement('div');
  backdrop.className = 'modal-backdrop';
  backdrop.innerHTML = `
    <div class="modal-card" style="max-width:480px;">
      <div class="modal-header">
        <div style="display:flex;align-items:center;gap:8px;">
          ${icons.ui('link', 17)}
          <h2 class="modal-title">分享链接</h2>
        </div>
        <button class="icon-btn" id="ws-all-close">${icons.ui('close', 16)}</button>
      </div>
      <div class="modal-body" id="ws-all-body" style="gap:10px;"></div>
    </div>
  `;
  els.modalRoot.appendChild(backdrop);

  $('ws-all-close').addEventListener('click', closeModals);
  backdrop.addEventListener('click', (e) => {
    if (e.target === backdrop) closeModals();
  });

  const bodyEl = $('ws-all-body');

  const refreshAll = async () => {
    loading = true;
    renderBody();
    const res = await api.web_share_list('');
    if (!backdrop.isConnected) return;
    loading = false;
    shares = res?.ok && Array.isArray(res.shares) ? res.shares : [];
    renderBody();
  };

  const renderBody = () => {
    if (!backdrop.isConnected) return;
    if (loading) {
      bodyEl.innerHTML = `<div style="padding:28px;text-align:center;color:var(--text-muted);font-size:13px;">正在检查…</div>`;
      return;
    }
    if (!shares.length) {
      bodyEl.innerHTML = `<div style="padding:28px;text-align:center;color:var(--text-muted);font-size:13px;">暂无有效链接</div>`;
      return;
    }
    const barHtml =
      shares.length >= 2
        ? `<div style="display:flex;align-items:center;justify-content:space-between;">
             <span style="font-size:12px;color:var(--text-muted);">共 ${shares.length} 条有效链接</span>
             <button id="ws-all-revoke" class="btn btn-danger btn-sm" type="button" ${busy ? 'disabled' : ''}>全部撤销</button>
           </div>`
        : '';

    bodyEl.innerHTML = `
      ${barHtml}
      <div class="sync-list" style="max-height:360px;overflow-y:auto;padding-right:2px;">
        ${shares.map((s) => renderShareCardHtml(s, true)).join('')}
      </div>
    `;

    $('ws-all-revoke')?.addEventListener('click', async () => {
      if (busy) return;
      busy = true;
      renderBody();
      const res = await api.web_share_revoke_all('');
      busy = false;
      if (!backdrop.isConnected) return;
      if (res?.ok) {
        shares = [];
        notify('已全部撤销', 'info');
      } else {
        notify(res?.error || '撤销失败', 'error');
      }
      renderBody();
    });

    bodyEl.querySelectorAll('[data-ws-copy]').forEach((btn) => {
      btn.addEventListener('click', () => copyToClipboardFn(btn.dataset.wsCopy || '', '已复制链接'));
    });

    bodyEl.querySelectorAll('[data-ws-revoke]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const sid = btn.dataset.wsRevoke || '';
        if (!sid || busy) return;
        btn.disabled = true;
        const res = await api.web_share_revoke(sid);
        if (!backdrop.isConnected) return;
        if (res?.ok) {
          shares = shares.filter((s) => s.id !== sid);
          notify('已撤销', 'info');
          renderBody();
        } else {
          btn.disabled = false;
          notify(res?.error || '撤销失败', 'error');
        }
      });
    });
  };

  await refreshAll();
}
