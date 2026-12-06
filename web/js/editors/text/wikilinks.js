/**
 * 润记 (RunNote) — 双向链接 `[[笔记名]]` 自动补全、新建关联与点击跳转控制器 (`web/js/editors/text/wikilinks.js`)
 */

const SAFE_NOTE_ID_RE = /^[A-Za-z0-9_-]{1,96}$/;

function escapeHtml(str = '') {
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

export function parseWikiLinkInner(raw = '') {
  const s = String(raw || '').trim();
  if (!s) return { noteId: '', noteTitle: '' };
  const pipeIdx = s.indexOf('|');
  if (pipeIdx > 0) {
    const candId = s.slice(0, pipeIdx).trim();
    const candTitle = s.slice(pipeIdx + 1).trim();
    if (SAFE_NOTE_ID_RE.test(candId) && candTitle) {
      return { noteId: candId, noteTitle: candTitle };
    }
  }
  return { noteId: '', noteTitle: s };
}

export function buildWikiLinkAnchorHtml(noteId = '', noteTitle = '') {
  const cleanId = SAFE_NOTE_ID_RE.test(String(noteId || '').trim()) ? String(noteId).trim() : '';
  const cleanTitle = String(noteTitle || '').trim() || '未命名笔记';
  return `<a class="rn-wikilink" contenteditable="false" data-note-id="${escapeHtml(cleanId)}" data-note-title="${escapeHtml(cleanTitle)}">[[${escapeHtml(cleanTitle)}]]</a>`;
}

export function createWikiLinkElement(noteId = '', noteTitle = '') {
  const cleanId = SAFE_NOTE_ID_RE.test(String(noteId || '').trim()) ? String(noteId).trim() : '';
  const cleanTitle = String(noteTitle || '').trim() || '未命名笔记';
  const a = document.createElement('a');
  a.className = 'rn-wikilink';
  a.setAttribute('contenteditable', 'false');
  a.dataset.noteId = cleanId;
  a.dataset.noteTitle = cleanTitle;
  a.textContent = `[[${cleanTitle}]]`;
  return a;
}

export function bindWikiLinksController({
  editable,
  scrollArea,
  note,
  ctx,
  icons,
  emitChange,
  restoreEditableRange,
  captureEditableRange,
}) {
  let popEl = null;
  let listEl = null;
  let searchInputEl = null;
  let triggerState = null; // { mode: 'inline'|'toolbar', textNode?, startOffset?, endOffset?, query: '' }
  let cachedNotes = [];
  let renderedItems = [];
  let activeIndex = 0;
  let openSeq = 0;
  let lastImeEndTs = 0;
  let destroyed = false;

  const onCompEnd = () => {
    lastImeEndTs = Date.now();
  };
  window.addEventListener('compositionend', onCompEnd, true);

  function closePopover() {
    triggerState = null;
    renderedItems = [];
    activeIndex = 0;
    if (popEl) {
      popEl.remove();
      popEl = null;
      listEl = null;
      searchInputEl = null;
    }
  }

  async function loadCandidateNotes(seq) {
    const res = await ctx.api?.list_notes?.({ trashed: false });
    if (destroyed || seq !== openSeq) return null;
    const all = Array.isArray(res?.notes) ? res.notes : [];
    cachedNotes = all.filter((n) => n && n.id && n.id !== note.id && !n.trashed);
    return cachedNotes;
  }

  function computeItems(query = '') {
    const q = String(query || '').trim();
    const qLc = q.toLowerCase();
    const matches = cachedNotes
      .filter((n) => !qLc || String(n.title || '').toLowerCase().includes(qLc))
      .slice(0, 8)
      .map((n) => ({
        isCreate: false,
        id: n.id,
        title: n.title || '无标题笔记',
        type: n.type || 'text',
      }));
    const hasExact =
      Boolean(qLc) &&
      cachedNotes.some((n) => String(n.title || '').trim().toLowerCase() === qLc);
    if (q && !hasExact) {
      matches.push({
        isCreate: true,
        id: '',
        title: q,
        type: 'text',
      });
    }
    return matches;
  }

  function renderList() {
    if (!popEl || !listEl || !triggerState) return;
    renderedItems = computeItems(triggerState.query);
    if (activeIndex >= renderedItems.length) {
      activeIndex = Math.max(0, renderedItems.length - 1);
    }
    if (!renderedItems.length) {
      listEl.innerHTML = `<div class="rn-wikilink-empty">暂无其他笔记</div>`;
      return;
    }
    listEl.innerHTML = renderedItems
      .map((it, idx) => {
        const cls = `rn-wikilink-opt${idx === activeIndex ? ' is-active' : ''}${it.isCreate ? ' is-create' : ''}`;
        if (it.isCreate) {
          return `<button type="button" class="${cls}" data-wl-idx="${idx}">
            <span class="rn-wikilink-opt-icon">${icons.ui('plus', 13)}</span>
            <span class="rn-wikilink-opt-title">新建并关联「${escapeHtml(it.title)}」</span>
          </button>`;
        }
        const modeIcon = icons.modeIcon ? icons.modeIcon(it.type, 13) : icons.ui('text', 13);
        return `<button type="button" class="${cls}" data-wl-idx="${idx}">
          <span class="note-type-dot type-${escapeHtml(it.type)}">${modeIcon}</span>
          <span class="rn-wikilink-opt-title">${escapeHtml(it.title)}</span>
        </button>`;
      })
      .join('');
  }

  function positionPopover(rect) {
    if (!popEl || !rect) return;
    const pw = popEl.offsetWidth || 248;
    const ph = popEl.offsetHeight || 220;
    const left = Math.max(12, Math.min(window.innerWidth - pw - 12, rect.left));
    const preferBelow = rect.bottom + 6 + ph < window.innerHeight - 8;
    const top = preferBelow ? rect.bottom + 6 : Math.max(12, rect.top - ph - 6);
    popEl.style.left = `${Math.round(left)}px`;
    popEl.style.top = `${Math.round(top)}px`;
  }

  function ensurePopoverDom(withInput, anchorRect) {
    if (!popEl) {
      popEl = document.createElement('div');
      popEl.className = 'rn-wikilink-popover';
      popEl.innerHTML = `
        ${withInput ? '<div class="rn-wikilink-search-row"><input type="text" class="run-input rn-wikilink-input" placeholder="搜索或新建…" autocomplete="off" /></div>' : ''}
        <div class="rn-wikilink-list"></div>
      `;
      document.body.appendChild(popEl);
      listEl = popEl.querySelector('.rn-wikilink-list');
      searchInputEl = popEl.querySelector('.rn-wikilink-input');

      popEl.addEventListener('mousedown', (e) => {
        if (e.target !== searchInputEl) e.preventDefault();
      });
      popEl.addEventListener('click', (e) => {
        const btn = e.target.closest('[data-wl-idx]');
        if (!btn) return;
        const idx = Number(btn.dataset.wlIdx);
        if (Number.isFinite(idx) && renderedItems[idx]) {
          selectItem(renderedItems[idx]);
        }
      });
      if (searchInputEl) {
        searchInputEl.addEventListener('input', () => {
          if (!triggerState) return;
          triggerState.query = searchInputEl.value;
          activeIndex = 0;
          renderList();
        });
        searchInputEl.addEventListener('keydown', (e) => {
          if (e.isComposing || e.keyCode === 229 || Date.now() - lastImeEndTs < 35) return;
          if (handleNavKey(e)) return;
        });
      }
    }
    positionPopover(anchorRect);
  }

  async function selectItem(item) {
    if (!item || !triggerState || destroyed) return;
    const snapTrigger = { ...triggerState };
    closePopover();

    let targetId = item.id || '';
    let targetTitle = item.title || '未命名笔记';
    if (item.isCreate) {
      const resolveFn = ctx.api?.linksResolveOrCreate || ctx.api?.links_resolve_or_create;
      if (resolveFn) {
        const res = await resolveFn(targetTitle, true);
        if (!res?.ok || !res.note) {
          ctx.onNotify?.(res?.error || '创建失败', 'error');
          return;
        }
        targetId = res.note.id;
        targetTitle = res.note.title || targetTitle;
        if (res.created) {
          await ctx.onNotesChanged?.();
        }
      }
    }

    const chip = createWikiLinkElement(targetId, targetTitle);
    const trailingSpace = document.createTextNode(' ');

    if (snapTrigger.mode === 'inline' && snapTrigger.textNode && editable.contains(snapTrigger.textNode)) {
      const tNode = snapTrigger.textNode;
      const fullTxt = tNode.textContent || '';
      const startOff = Math.max(0, Math.min(fullTxt.length, snapTrigger.startOffset));
      let endOff = Math.max(startOff, Math.min(fullTxt.length, snapTrigger.endOffset));
      if (fullTxt.slice(endOff, endOff + 2) === ']]') {
        endOff += 2;
      }
      editable.focus();
      const range = document.createRange();
      range.setStart(tNode, startOff);
      range.setEnd(tNode, endOff);
      range.deleteContents();
      range.insertNode(trailingSpace);
      range.insertNode(chip);

      const caret = document.createRange();
      caret.setStartAfter(trailingSpace);
      caret.collapse(true);
      const sel = window.getSelection();
      sel?.removeAllRanges();
      sel?.addRange(caret);
      captureEditableRange();
      emitChange();
      return;
    }

    restoreEditableRange();
    const sel = window.getSelection();
    if (sel && sel.rangeCount > 0 && editable.contains(sel.anchorNode)) {
      const range = sel.getRangeAt(0);
      range.deleteContents();
      range.insertNode(trailingSpace);
      range.insertNode(chip);
      const caret = document.createRange();
      caret.setStartAfter(trailingSpace);
      caret.collapse(true);
      sel.removeAllRanges();
      sel.addRange(caret);
    } else {
      let lastP = editable.lastElementChild;
      if (!lastP || lastP.tagName !== 'P') {
        lastP = document.createElement('p');
        editable.appendChild(lastP);
      }
      lastP.appendChild(chip);
      lastP.appendChild(trailingSpace);
    }
    captureEditableRange();
    emitChange();
  }

  function detectInlineTrigger() {
    if (ctx.readOnly) return null;
    const sel = window.getSelection();
    if (!sel || !sel.isCollapsed || !sel.anchorNode || !editable.contains(sel.anchorNode)) {
      return null;
    }
    const node = sel.anchorNode;
    if (node.nodeType !== Node.TEXT_NODE) return null;
    const parentEl = node.parentElement;
    if (parentEl?.closest('pre, code, a.rn-wikilink')) return null;

    const offset = sel.anchorOffset;
    const before = (node.textContent || '').slice(0, offset);
    const openIdx = before.lastIndexOf('[[');
    if (openIdx < 0) return null;
    const afterOpen = before.slice(openIdx + 2);
    if (afterOpen.includes(']') || afterOpen.includes('\n') || afterOpen.length > 64) {
      return null;
    }
    const caretRange = sel.getRangeAt(0).cloneRange();
    const rect = caretRange.getBoundingClientRect();
    const fallbackRect = parentEl?.getBoundingClientRect?.() || editable.getBoundingClientRect();
    const effRect = rect && (rect.width > 0 || rect.height > 0) ? rect : fallbackRect;
    return {
      mode: 'inline',
      textNode: node,
      startOffset: openIdx,
      endOffset: offset,
      query: afterOpen,
      rect: effRect,
    };
  }

  async function checkInlineAutocomplete() {
    const hit = detectInlineTrigger();
    if (!hit) {
      if (triggerState?.mode === 'inline') closePopover();
      return;
    }
    const isFreshOpen = !popEl || triggerState?.mode !== 'inline';
    triggerState = hit;
    if (isFreshOpen) {
      closePopover();
      triggerState = hit;
      activeIndex = 0;
      const seq = ++openSeq;
      ensurePopoverDom(false, hit.rect);
      await loadCandidateNotes(seq);
      if (!triggerState || seq !== openSeq) return;
    }
    renderList();
    positionPopover(hit.rect);
  }

  async function openFromToolbar(anchorBtn) {
    if (!anchorBtn || destroyed) return;
    if (popEl && triggerState?.mode === 'toolbar') {
      closePopover();
      return;
    }
    captureEditableRange();
    closePopover();
    const rect = anchorBtn.getBoundingClientRect();
    triggerState = { mode: 'toolbar', query: '' };
    activeIndex = 0;
    const seq = ++openSeq;
    ensurePopoverDom(true, rect);
    searchInputEl?.focus();
    await loadCandidateNotes(seq);
    if (!triggerState || seq !== openSeq) return;
    renderList();
    positionPopover(rect);
  }

  function handleNavKey(e) {
    if (!popEl || !triggerState) return false;
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      const wasToolbar = triggerState.mode === 'toolbar';
      closePopover();
      if (wasToolbar) restoreEditableRange();
      return true;
    }
    if (!renderedItems.length) return false;
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      e.stopPropagation();
      activeIndex = (activeIndex + 1) % renderedItems.length;
      renderList();
      return true;
    }
    if (e.key === 'ArrowUp') {
      e.preventDefault();
      e.stopPropagation();
      activeIndex = (activeIndex - 1 + renderedItems.length) % renderedItems.length;
      renderList();
      return true;
    }
    if (e.key === 'Enter' || e.key === 'Tab') {
      e.preventDefault();
      e.stopPropagation();
      selectItem(renderedItems[activeIndex]);
      return true;
    }
    return false;
  }

  const onEditableKeyDown = (e) => {
    if (e.isComposing || e.keyCode === 229 || Date.now() - lastImeEndTs < 35) return;
    if (popEl && triggerState?.mode === 'inline') {
      handleNavKey(e);
    }
  };

  const onEditableInput = () => {
    checkInlineAutocomplete();
  };

  const onEditableClick = async (e) => {
    const linkEl = e.target.closest('a.rn-wikilink');
    if (!linkEl || !editable.contains(linkEl)) return;
    e.preventDefault();
    e.stopPropagation();
    closePopover();

    const rawId = (linkEl.dataset.noteId || '').trim();
    const rawTitle = (
      linkEl.dataset.noteTitle ||
      (linkEl.textContent || '').replace(/^\[\[/, '').replace(/\]\]$/, '') ||
      ''
    ).trim();
    if (!rawId && !rawTitle) return;

    await ctx.onFlushSave?.();
    if (destroyed) return;

    const resolveFn = ctx.api?.linksResolveOrCreate || ctx.api?.links_resolve_or_create;
    if (resolveFn) {
      const token = rawId && rawTitle ? `${rawId}|${rawTitle}` : rawId || rawTitle;
      const res = await resolveFn(token, true);
      if (destroyed) return;
      if (!res?.ok || !res.note) {
        ctx.onNotify?.(res?.error || '无法打开关联笔记', 'error');
        return;
      }
      if (!rawId && res.note.id) {
        linkEl.dataset.noteId = res.note.id;
        emitChange();
        await ctx.onFlushSave?.();
      }
      if (res.created) {
        await ctx.onNotesChanged?.();
      }
      ctx.onOpenNote?.(res.note.id, { fromNoteId: note.id, fromTitle: note.title });
    } else if (rawId) {
      ctx.onOpenNote?.(rawId, { fromNoteId: note.id, fromTitle: note.title });
    }
  };

  const onDocPointerDown = (e) => {
    if (!popEl) return;
    if (popEl.contains(e.target)) return;
    if (e.target?.closest?.('[data-cmd="wikilink"]')) return;
    closePopover();
  };

  const onScrollOrSwitch = () => closePopover();

  editable.addEventListener('keydown', onEditableKeyDown, true);
  editable.addEventListener('input', onEditableInput);
  editable.addEventListener('click', onEditableClick);
  scrollArea?.addEventListener('scroll', onScrollOrSwitch);
  document.addEventListener('pointerdown', onDocPointerDown, true);
  window.addEventListener('runnote:close-modals', onScrollOrSwitch);
  window.addEventListener('runnote:note-switched', onScrollOrSwitch);

  return {
    openFromToolbar,
    closePopover,
    destroy() {
      if (destroyed) return;
      destroyed = true;
      closePopover();
      window.removeEventListener('compositionend', onCompEnd, true);
      editable.removeEventListener('keydown', onEditableKeyDown, true);
      editable.removeEventListener('input', onEditableInput);
      editable.removeEventListener('click', onEditableClick);
      scrollArea?.removeEventListener('scroll', onScrollOrSwitch);
      document.removeEventListener('pointerdown', onDocPointerDown, true);
      window.removeEventListener('runnote:close-modals', onScrollOrSwitch);
      window.removeEventListener('runnote:note-switched', onScrollOrSwitch);
    },
  };
}
