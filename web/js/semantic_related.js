/**
 * 润记 (RunNote) — 语义相关笔记推荐底栏 (`web/js/semantic_related.js`)
 */

import { buildWikiLinkAnchorHtml } from './editors/text/wikilinks.js';

export function mountSemanticRelatedBar(stageEl, opts) {
  const { api, icons, escapeHtml, notify, getNote, onFlushSave, onOpenNote, onLinkInserted } = opts;

  let destroyed = false;
  let reqSeq = 0;
  let collapsed = false;
  let relatedItems = [];

  stageEl.querySelectorAll('.rn-related-bar').forEach((el) => el.remove());

  const bar = document.createElement('section');
  bar.className = 'rn-related-bar hidden';
  bar.setAttribute('aria-label', '相关推荐');
  stageEl.appendChild(bar);

  function render() {
    if (destroyed) return;
    const note = getNote?.();
    if (!note || note.trashed || note.noteLocked || !relatedItems.length) {
      bar.classList.add('hidden');
      bar.innerHTML = '';
      return;
    }
    bar.classList.remove('hidden');
    bar.classList.toggle('is-collapsed', collapsed);
    const canInsertLink = note.type === 'text' && !note.trashed;

    const chipsHtml = collapsed
      ? ''
      : `<div class="rn-related-chips">
          ${relatedItems
            .map((item) => {
              const rType = item.type || 'text';
              const iconHtml = icons?.modeIcon ? icons.modeIcon(rType, 12) : icons?.ui?.('text', 12) || '';
              return `<span class="rn-related-chip">
                <button type="button" class="rn-related-open" data-rel-open="${escapeHtml(item.id)}" title="${escapeHtml(item.excerpt || item.title || '')}">
                  <span class="note-type-dot type-${escapeHtml(rType)}">${iconHtml}</span>
                  <span class="rn-related-title">${escapeHtml(item.title || '无标题')}</span>
                </button>
                ${
                  canInsertLink
                    ? `<button type="button" class="rn-related-link-btn" data-rel-link="${escapeHtml(item.id)}" data-rel-title="${escapeHtml(item.title || '无标题')}">+ 关联</button>`
                    : ''
                }
              </span>`;
            })
            .join('')}
        </div>`;

    bar.innerHTML = `
      <div class="rn-backlinks-head">
        <button type="button" class="rn-backlinks-toggle" data-rel-toggle="1">
          ${icons?.ui?.('sparkle', 12) || ''}
          <span>相关推荐</span>
          <span class="rn-backlinks-count">${relatedItems.length}</span>
        </button>
      </div>
      ${chipsHtml}
    `;
  }

  async function refresh() {
    if (destroyed) return;
    const note = getNote?.();
    if (!note || !note.id || note.trashed || note.noteLocked) {
      relatedItems = [];
      render();
      return;
    }
    const fn = api?.getRelatedNotes || api?.get_related_notes;
    if (!fn) return;
    const seq = ++reqSeq;
    const res = await fn(note.id, 4);
    if (destroyed || seq !== reqSeq) return;
    relatedItems = res?.ok && Array.isArray(res.related) ? res.related : [];
    render();
  }

  bar.addEventListener('click', async (e) => {
    if (e.target.closest('[data-rel-toggle]')) {
      collapsed = !collapsed;
      render();
      return;
    }
    const openBtn = e.target.closest('[data-rel-open]');
    if (openBtn) {
      const tid = openBtn.dataset.relOpen;
      const cur = getNote?.();
      if (tid && cur) {
        await onFlushSave?.();
        if (!destroyed) onOpenNote?.(tid, { fromNoteId: cur.id, fromTitle: cur.title });
      }
      return;
    }
    const linkBtn = e.target.closest('[data-rel-link]');
    if (linkBtn) {
      const tid = linkBtn.dataset.relLink || '';
      const ttitle = linkBtn.dataset.relTitle || '无标题';
      const editable = document.querySelector('.editor-mount .text-content');
      if (editable && editable.isContentEditable) {
        const anchorHtml = buildWikiLinkAnchorHtml(tid, ttitle);
        const p = document.createElement('p');
        p.innerHTML = `${anchorHtml}&nbsp;`;
        editable.appendChild(p);
        editable.dispatchEvent(new Event('input', { bubbles: true }));
        await onFlushSave?.();
        relatedItems = relatedItems.filter((x) => x.id !== tid);
        render();
        onLinkInserted?.();
        notify?.('已关联', 'info');
      }
    }
  });

  refresh();

  return {
    refresh,
    destroy() {
      if (destroyed) return;
      destroyed = true;
      bar.remove();
    },
  };
}
