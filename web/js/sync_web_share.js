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
  let timeTxt = '即将过期';
  if (diff >= 86400) timeTxt = `${Math.ceil(diff / 86400)} 天后失效`;
  else if (diff >= 3600) timeTxt = `${Math.ceil(diff / 3600)} 小时后失效`;
  else if (diff > 0) timeTxt = `${Math.max(1, Math.ceil(diff / 60))} 分钟后失效`;
  return burn ? `${timeTxt} · 阅后即焚` : timeTxt;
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

  const backdrop = document.createElement('div');
  backdrop.className = 'modal-backdrop';
  backdrop.innerHTML = `
    <div class="modal-card" style="max-width:460px;">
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

    const listHtml = shares.length
      ? `<div style="display:flex;flex-direction:column;gap:8px;">
           <div style="font-size:12px;color:var(--text-muted);">已生成的链接</div>
           <div class="sync-list">
             ${shares
               .map(
                 (s) =>
                   `<div class="sync-item-card">
                      <div class="sync-item-info" style="min-width:0;flex:1;">
                        <div class="sync-item-title" style="font-size:12px;font-family:var(--font-mono,monospace);">${escapeHtml(s.url)}</div>
                        <div class="sync-item-meta">${escapeHtml(fmtExpireHint(s.expiresAt, s.burnAfterRead))}</div>
                      </div>
                      <div style="display:flex;gap:6px;">
                        <button class="btn btn-soft btn-sm" data-ws-copy="${escapeHtml(s.url)}" type="button">复制</button>
                        <button class="btn btn-danger btn-sm" data-ws-revoke="${escapeHtml(s.id)}" type="button">撤销</button>
                      </div>
                    </div>`
               )
               .join('')}
           </div>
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
      ${listHtml}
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
