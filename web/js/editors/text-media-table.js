/**
 * 润记 (RunNote) — 图文笔记图片布局（自由缩放 / 拖拽移动 / 文字环绕 / 全屏缩放预览）与交互表格控制器
 */

export function parseImageAltMeta(rawAlt = '') {
  const s = String(rawAlt || '').trim();
  const pipeIdx = s.lastIndexOf('|');
  if (pipeIdx < 0) {
    return { alt: s || '图片', width: 100, wrap: 'none' };
  }
  const base = s.slice(0, pipeIdx).trim() || '图片';
  const meta = s.slice(pipeIdx + 1);
  let width = null;
  let wrap = 'none';
  let matched = false;
  for (const part of meta.split(',')) {
    const tok = part.trim().toLowerCase();
    if (/^w=\d+$/.test(tok)) {
      width = Math.max(20, Math.min(100, Number(tok.slice(2))));
      matched = true;
    } else if (/^wrap=(none|left|right)$/.test(tok)) {
      wrap = tok.slice(5);
      matched = true;
    }
  }
  if (!matched) {
    return { alt: s || '图片', width: 100, wrap: 'none' };
  }
  const effWidth = width !== null ? width : (wrap === 'left' || wrap === 'right' ? 45 : 100);
  return { alt: base, width: effWidth, wrap };
}

export function formatImageAltMeta(baseAlt = '图片', width = 100, wrap = 'none') {
  const cleanBase = String(baseAlt || '图片').split('|')[0].replace(/\]/g, '').trim() || '图片';
  const w = Math.max(20, Math.min(100, Math.round(Number(width) || 100)));
  const wr = wrap === 'left' || wrap === 'right' ? wrap : 'none';
  const parts = [];
  if (w !== 100) parts.push(`w=${w}`);
  if (wr !== 'none') parts.push(`wrap=${wr}`);
  return parts.length ? `${cleanBase}|${parts.join(',')}` : cleanBase;
}

export function resolveImageDragWrapMode(relXRatio) {
  const r = Math.max(0, Math.min(1, Number.isFinite(Number(relXRatio)) ? Number(relXRatio) : 0.5));
  if (r < 0.33) return 'left';
  if (r > 0.67) return 'right';
  return 'none';
}

export function applyFigureWrapMode(fig, nextWrap) {
  if (!fig) return 'none';
  const mode = nextWrap === 'left' || nextWrap === 'right' ? nextWrap : 'none';
  if (mode === 'left' || mode === 'right') {
    fig.dataset.wrap = mode;
    if ((Number(fig.dataset.width) || 100) > 65) {
      fig.dataset.width = '45';
      fig.style.width = '45%';
    }
  } else {
    fig.removeAttribute('data-wrap');
  }
  return mode;
}

export function computePinchImageWidthPct(startPct, scaleRatio, isWrapped = false) {
  const maxPct = isWrapped ? 65 : 100;
  const base = Math.max(20, Math.min(maxPct, Number.isFinite(Number(startPct)) ? Number(startPct) : 100));
  const ratio = Number.isFinite(Number(scaleRatio)) && Number(scaleRatio) > 0 ? Number(scaleRatio) : 1;
  return Math.max(20, Math.min(maxPct, base * ratio));
}

export function computeLinearImageResizePct(startPct, dxPx, hostWidthPx, dir = 1) {
  const safeHost = Math.max(240, Number(hostWidthPx) || 0);
  const basePct = Math.max(20, Math.min(100, Number.isFinite(Number(startPct)) ? Number(startPct) : 100));
  const deltaPct = (((Number(dxPx) || 0) * (dir === -1 ? -1 : 1)) / safeHost) * 100;
  return Math.max(20, Math.min(100, basePct + deltaPct));
}

export function decorateFigureControls(editable) {
  if (!editable) return;
  editable.querySelectorAll('figure.text-image-wrap, figure.rn-image-block').forEach((fig) => {
    fig.classList.add('text-image-wrap');
    fig.setAttribute('contenteditable', 'false');
    const wrap = fig.dataset.wrap === 'left' || fig.dataset.wrap === 'right' ? fig.dataset.wrap : 'none';
    if (wrap === 'none') fig.removeAttribute('data-wrap');
    else fig.dataset.wrap = wrap;
    const rawW = Number(fig.dataset.width);
    const w = Number.isFinite(rawW) && rawW >= 20 && rawW <= 100 ? Math.round(rawW) : (wrap !== 'none' ? 45 : 100);
    fig.dataset.width = String(w);
    fig.style.width = `${w}%`;
    fig.querySelectorAll('img').forEach((img) => {
      img.draggable = false;
      img.setAttribute('draggable', 'false');
    });

    if (!fig.querySelector('.text-img-move-handle')) {
      const mh = document.createElement('span');
      mh.className = 'text-img-move-handle';
      mh.title = '拖拽调整位置';
      mh.textContent = '⋮⋮';
      fig.appendChild(mh);
    }
    if (!fig.querySelector('.text-img-resize-handle')) {
      const rh = document.createElement('span');
      rh.className = 'text-img-resize-handle';
      rh.title = '拖拽缩放大小';
      fig.appendChild(rh);
    }
  });
}

export function stripTransientMediaDom(cloneRoot) {
  if (!cloneRoot) return;
  cloneRoot
    .querySelectorAll('.text-img-move-handle, .text-img-resize-handle, .text-img-size-badge')
    .forEach((el) => el.remove());
  cloneRoot.querySelectorAll('figure.text-image-wrap, figure.rn-image-block').forEach((fig) => {
    fig.classList.remove('is-resizing', 'is-moving-source', 'is-selected');
    fig.removeAttribute('style');
  });
  cloneRoot.querySelectorAll('.rn-voice-block, .rn-doc-block').forEach((vb) => {
    vb.innerHTML = '';
  });
}

export function openZoomLightbox(src, icons) {
  if (!src) return null;
  const lb = document.createElement('div');
  lb.className = 'lightbox-backdrop lightbox-zoomable';
  lb.innerHTML = `
    <div class="lightbox-stage">
      <img class="lightbox-zoom-img" src="${src}" alt="图片预览" draggable="false" />
    </div>
    <div class="lightbox-toolbar">
      <button type="button" class="text-tool-btn" data-lb="out">−</button>
      <button type="button" class="text-tool-btn" data-lb="reset">100%</button>
      <button type="button" class="text-tool-btn" data-lb="in">+</button>
      <button type="button" class="icon-btn lightbox-close" data-lb="close" title="关闭">${icons.ui('close', 16)}</button>
    </div>
  `;

  const stage = lb.querySelector('.lightbox-stage');
  const img = lb.querySelector('.lightbox-zoom-img');
  const resetBtn = lb.querySelector('[data-lb="reset"]');
  let scale = 1;
  let tx = 0;
  let ty = 0;
  let panning = false;
  let startX = 0;
  let startY = 0;
  let moved = false;

  const applyTransform = () => {
    img.style.transform = `translate3d(${tx}px, ${ty}px, 0) scale(${scale})`;
    if (resetBtn) resetBtn.textContent = `${Math.round(scale * 100)}%`;
    stage.style.cursor = scale > 1.02 ? (panning ? 'grabbing' : 'grab') : 'zoom-in';
  };

  const setScale = (next) => {
    scale = Math.max(0.25, Math.min(5, next));
    if (scale <= 1.02) {
      tx = 0;
      ty = 0;
    }
    applyTransform();
  };

  lb.addEventListener(
    'wheel',
    (e) => {
      e.preventDefault();
      const rawDy = e.deltaMode === 1 ? e.deltaY * 18 : e.deltaMode === 2 ? e.deltaY * 120 : e.deltaY;
      const clampedDy = Math.max(-64, Math.min(64, rawDy));
      setScale(scale * (1 - clampedDy * 0.0022));
    },
    { passive: false }
  );

  stage.addEventListener('pointerdown', (e) => {
    if (e.button !== 0) return;
    moved = false;
    if (scale <= 1.02) return;
    panning = true;
    startX = e.clientX - tx;
    startY = e.clientY - ty;
    stage.setPointerCapture?.(e.pointerId);
    applyTransform();
  });

  stage.addEventListener('pointermove', (e) => {
    if (!panning) return;
    const nx = e.clientX - startX;
    const ny = e.clientY - startY;
    if (Math.hypot(nx - tx, ny - ty) > 3) moved = true;
    tx = nx;
    ty = ny;
    applyTransform();
  });

  const endPan = () => {
    panning = false;
    applyTransform();
  };
  stage.addEventListener('pointerup', endPan);
  stage.addEventListener('pointercancel', endPan);

  img.addEventListener('dblclick', (e) => {
    e.stopPropagation();
    setScale(scale > 1.1 ? 1 : 2.2);
  });

  lb.addEventListener('click', (e) => {
    if (moved) {
      moved = false;
      return;
    }
    const act = e.target.closest('[data-lb]')?.dataset.lb;
    if (act === 'in') setScale(scale * 1.25);
    else if (act === 'out') setScale(scale / 1.25);
    else if (act === 'reset') {
      tx = 0;
      ty = 0;
      setScale(1);
    } else if (act === 'close' || e.target === lb || e.target === stage) {
      lb.remove();
    }
  });

  let lbClosed = false;
  const origRemove = lb.remove.bind(lb);
  const closeLb = () => {
    if (lbClosed) return;
    lbClosed = true;
    window.removeEventListener('runnote:close-modals', closeLb);
    window.removeEventListener('keydown', onLbKey, true);
    origRemove();
  };
  lb.remove = closeLb;
  const onLbKey = (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopImmediatePropagation();
      closeLb();
    }
  };
  window.addEventListener('runnote:close-modals', closeLb);
  window.addEventListener('keydown', onLbKey, true);

  applyTransform();
  document.body.appendChild(lb);
  return lb;
}

export function bindMediaAndTableController({
  wrap,
  scrollArea,
  editable,
  imgActionsPill,
  getHoveredFigure,
  clearHoveredFigure,
  emitChange,
  restoreEditableRange,
  captureEditableRange,
}) {
  let suppressImgClickUntil = 0;

  // Floating table contextual bar
  const tableBar = document.createElement('div');
  tableBar.className = 'text-table-actions hidden';
  tableBar.innerHTML = `
    <button type="button" class="text-tool-btn" data-tact="add-row">+行</button>
    <button type="button" class="text-tool-btn" data-tact="del-row">−行</button>
    <button type="button" class="text-tool-btn" data-tact="add-col">+列</button>
    <button type="button" class="text-tool-btn" data-tact="del-col">−列</button>
    <button type="button" class="text-tool-btn" data-tact="align-left">左</button>
    <button type="button" class="text-tool-btn" data-tact="align-center">中</button>
    <button type="button" class="text-tool-btn" data-tact="align-right">右</button>
    <button type="button" class="text-tool-btn danger-text" data-tact="del-table">删表</button>
  `;
  wrap.appendChild(tableBar);

  let activeTableCell = null;

  const findSelectionCell = () => {
    const sel = window.getSelection();
    if (!sel || !sel.rangeCount || !editable.contains(sel.anchorNode)) return null;
    const base = sel.anchorNode.nodeType === Node.ELEMENT_NODE ? sel.anchorNode : sel.anchorNode.parentElement;
    return base?.closest?.('td, th') || null;
  };

  const updateTableBar = () => {
    const cell = findSelectionCell();
    if (!cell || !editable.contains(cell)) {
      activeTableCell = null;
      tableBar.classList.add('hidden');
      return;
    }
    activeTableCell = cell;
    const tbl = cell.closest('table');
    if (!tbl) {
      tableBar.classList.add('hidden');
      return;
    }
    const rect = tbl.getBoundingClientRect();
    tableBar.classList.remove('hidden');
    const bw = tableBar.offsetWidth || 260;
    const left = Math.max(12, Math.min(window.innerWidth - bw - 12, rect.left));
    const top = Math.max(54, rect.top - 36);
    tableBar.style.left = `${left}px`;
    tableBar.style.top = `${top}px`;
  };

  const focusCell = (cell) => {
    if (!cell) return;
    editable.focus();
    const r = document.createRange();
    r.selectNodeContents(cell);
    r.collapse(false);
    const sel = window.getSelection();
    sel?.removeAllRanges();
    sel?.addRange(r);
    updateTableBar();
  };

  const insertTableAtCursor = (rows = 3, cols = 3) => {
    restoreEditableRange();
    const ths = Array.from({ length: cols }, (_, i) => `<th>列 ${i + 1}</th>`).join('');
    const bodyTrs = Array.from({ length: Math.max(1, rows - 1) }, () => {
      const tds = Array.from({ length: cols }, () => '<td><br></td>').join('');
      return `<tr>${tds}</tr>`;
    }).join('');
    const html = `<table><thead><tr>${ths}</tr></thead><tbody>${bodyTrs}</tbody></table><p><br></p>`;
    document.execCommand('insertHTML', false, html);
    captureEditableRange();
    emitChange();
    const tables = editable.querySelectorAll('table');
    const lastTbl = tables[tables.length - 1];
    const firstTd = lastTbl?.querySelector('tbody td') || lastTbl?.querySelector('th');
    if (firstTd) focusCell(firstTd);
  };

  tableBar.addEventListener('mousedown', (e) => {
    const btn = e.target.closest('[data-tact]');
    if (!btn || !activeTableCell || !editable.contains(activeTableCell)) return;
    e.preventDefault();
    const act = btn.dataset.tact;
    const cell = activeTableCell;
    const tr = cell.closest('tr');
    const tbl = cell.closest('table');
    if (!tr || !tbl) return;
    const cellsInRow = [...tr.children];
    const colIdx = Math.max(0, cellsInRow.indexOf(cell));

    if (act === 'add-row') {
      let tbody = tbl.querySelector('tbody');
      if (!tbody) {
        tbody = document.createElement('tbody');
        tbl.appendChild(tbody);
      }
      const colCount = cellsInRow.length || 1;
      const newTr = document.createElement('tr');
      for (let c = 0; c < colCount; c++) {
        const td = document.createElement('td');
        const al = tbl.querySelector(`thead tr > *:nth-child(${c + 1})`)?.getAttribute('align');
        if (al) td.setAttribute('align', al);
        td.innerHTML = '<br>';
        newTr.appendChild(td);
      }
      if (tr.parentElement?.tagName === 'THEAD') {
        tbody.prepend(newTr);
      } else {
        tr.after(newTr);
      }
      emitChange();
      focusCell(newTr.children[0]);
    } else if (act === 'del-row') {
      if (tr.parentElement?.tagName === 'THEAD') return;
      const allBodyRows = [...tbl.querySelectorAll('tbody tr')];
      if (allBodyRows.length <= 1) {
        allBodyRows[0]?.querySelectorAll('td').forEach((td) => {
          td.innerHTML = '<br>';
        });
        emitChange();
        return;
      }
      const nextFocus = (tr.nextElementSibling || tr.previousElementSibling)?.children?.[colIdx];
      tr.remove();
      emitChange();
      if (nextFocus) focusCell(nextFocus);
      else updateTableBar();
    } else if (act === 'add-col') {
      tbl.querySelectorAll('tr').forEach((row) => {
        const isHead = row.parentElement?.tagName === 'THEAD' || row.querySelector('th');
        const el = document.createElement(isHead ? 'th' : 'td');
        el.innerHTML = isHead ? `列 ${row.children.length + 1}` : '<br>';
        const ref = row.children[colIdx];
        if (ref) ref.after(el);
        else row.appendChild(el);
      });
      emitChange();
      focusCell(tr.children[colIdx + 1] || cell);
    } else if (act === 'del-col') {
      if (cellsInRow.length <= 1) return;
      tbl.querySelectorAll('tr').forEach((row) => {
        row.children[colIdx]?.remove();
      });
      emitChange();
      const fallback = tr.children[Math.max(0, colIdx - 1)];
      if (fallback) focusCell(fallback);
      else updateTableBar();
    } else if (act.startsWith('align-')) {
      const al = act.slice(6);
      tbl.querySelectorAll('tr').forEach((row) => {
        const target = row.children[colIdx];
        if (target) target.setAttribute('align', al);
      });
      emitChange();
      focusCell(cell);
    } else if (act === 'del-table') {
      const nextP = tbl.nextElementSibling;
      tbl.remove();
      if (!editable.children.length) {
        editable.innerHTML = '<p><br></p>';
      }
      activeTableCell = null;
      tableBar.classList.add('hidden');
      emitChange();
      if (nextP) focusCell(nextP);
    }
  });

  const onTableKeyDown = (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key !== 'Tab') return;
    const cell = findSelectionCell();
    if (!cell) return;
    const tbl = cell.closest('table');
    if (!tbl) return;
    e.preventDefault();
    const allCells = [...tbl.querySelectorAll('th, td')];
    const idx = allCells.indexOf(cell);
    if (idx < 0) return;
    if (e.shiftKey) {
      if (idx > 0) focusCell(allCells[idx - 1]);
    } else if (idx < allCells.length - 1) {
      focusCell(allCells[idx + 1]);
    } else {
      let tbody = tbl.querySelector('tbody');
      if (!tbody) {
        tbody = document.createElement('tbody');
        tbl.appendChild(tbody);
      }
      const cols = tbl.querySelector('tr')?.children?.length || 1;
      const newTr = document.createElement('tr');
      for (let c = 0; c < cols; c++) {
        const td = document.createElement('td');
        td.innerHTML = '<br>';
        newTr.appendChild(td);
      }
      tbody.appendChild(newTr);
      emitChange();
      focusCell(newTr.children[0]);
    }
  };
  editable.addEventListener('keydown', onTableKeyDown);

  // Sync image wrap pill active state
  const syncWrapButtons = (fig) => {
    if (!fig) return;
    const wr = fig.dataset.wrap === 'left' || fig.dataset.wrap === 'right' ? fig.dataset.wrap : 'none';
    imgActionsPill.querySelectorAll('[data-img-wrap]').forEach((b) => {
      b.classList.toggle('active', b.dataset.imgWrap === wr);
    });
  };

  imgActionsPill.addEventListener('click', (e) => {
    const fig = getHoveredFigure?.();
    if (!fig) return;
    const wrapBtn = e.target.closest('[data-img-wrap]');
    if (wrapBtn) {
      applyFigureWrapMode(fig, wrapBtn.dataset.imgWrap);
      syncWrapButtons(fig);
      emitChange();
      return;
    }
    if (e.target.closest('[data-img-act="delete"]')) {
      fig.remove();
      if (!editable.children.length) editable.innerHTML = '<p><br></p>';
      imgActionsPill.classList.add('hidden');
      clearHoveredFigure?.();
      emitChange();
    }
  });

  // Pointer resize + pointer block-move for images
  let resizeSession = null;
  let moveSession = null;

  const onPointerDown = (e) => {
    if (e.button !== 0) return;
    const mh = e.target.closest('.text-img-move-handle');
    if (mh) {
      const fig = mh.closest('figure.text-image-wrap');
      if (!fig) return;
      e.preventDefault();
      e.stopPropagation();
      const dropLine = document.createElement('div');
      dropLine.className = 'note-drop-line';
      document.body.appendChild(dropLine);
      fig.classList.add('is-moving-source');
      moveSession = {
        fig,
        dropLine,
        targetBlock: null,
        placeAfter: false,
        moved: false,
        startY: e.clientY,
      };
      imgActionsPill.classList.add('hidden');
      return;
    }

    const rh = e.target.closest('.text-img-resize-handle');
    const fig = (rh || e.target).closest?.('figure.text-image-wrap');
    if (!fig || !editable.contains(fig)) return;
    e.preventDefault();
    if (rh) e.stopPropagation();
    const containerEl = fig.parentElement && editable.contains(fig.parentElement) ? fig.parentElement : editable;
    const cs = window.getComputedStyle(containerEl);
    const padH = (parseFloat(cs.paddingLeft) || 0) + (parseFloat(cs.paddingRight) || 0);
    const cRect = containerEl.getBoundingClientRect();
    const rawHostW = (cRect.width > 0 ? cRect.width : containerEl.clientWidth) - padH;
    const contentWidth = Math.max(240, rawHostW || 716);
    const figRect = fig.getBoundingClientRect();
    const dataPct = Number(fig.dataset.width);
    const measuredPct =
      figRect.width > 16 && rawHostW > 40
        ? (figRect.width / contentWidth) * 100
        : Number.isFinite(dataPct) && dataPct >= 20 && dataPct <= 100
          ? dataPct
          : 100;
    const startPct = Math.max(20, Math.min(100, measuredPct));
    const initW = Math.round(startPct);
    let badge = null;
    if (rh) {
      try {
        rh.setPointerCapture?.(e.pointerId);
      } catch (_) {}
      badge = fig.querySelector('.text-img-size-badge');
      if (!badge) {
        badge = document.createElement('span');
        badge.className = 'text-img-size-badge';
        fig.appendChild(badge);
      }
      badge.textContent = `${initW}%`;
      fig.classList.add('is-resizing');
      imgActionsPill.classList.add('hidden');
    }
    resizeSession = {
      fig,
      handle: rh || fig,
      pointerId: e.pointerId,
      badge,
      downX: e.clientX,
      downY: e.clientY,
      anchorX: e.clientX,
      started: Boolean(rh),
      startPct,
      lastPct: initW,
      hostWidth: contentWidth,
      dir: fig.dataset.wrap === 'right' ? -1 : 1,
    };
  };

  const onPointerMove = (e) => {
    if (resizeSession) {
      if (!resizeSession.started) {
        if (Math.hypot(e.clientX - resizeSession.downX, e.clientY - resizeSession.downY) < 3) return;
        resizeSession.started = true;
        resizeSession.anchorX = e.clientX;
        try {
          resizeSession.handle?.setPointerCapture?.(resizeSession.pointerId);
        } catch (_) {}
        let badge = resizeSession.fig.querySelector('.text-img-size-badge');
        if (!badge) {
          badge = document.createElement('span');
          badge.className = 'text-img-size-badge';
          resizeSession.fig.appendChild(badge);
        }
        badge.textContent = `${resizeSession.lastPct}%`;
        resizeSession.badge = badge;
        resizeSession.fig.classList.add('is-resizing');
        imgActionsPill.classList.add('hidden');
      }
      e.preventDefault();
      const rawPct = computeLinearImageResizePct(
        resizeSession.startPct,
        e.clientX - resizeSession.anchorX,
        resizeSession.hostWidth,
        resizeSession.dir,
      );
      const pct = Math.round(rawPct);
      resizeSession.lastPct = pct;
      resizeSession.fig.dataset.width = String(pct);
      resizeSession.fig.style.width = `${rawPct.toFixed(2)}%`;
      if (resizeSession.badge) resizeSession.badge.textContent = `${pct}%`;
      return;
    }
    if (moveSession) {
      e.preventDefault();
      if (Math.abs(e.clientY - moveSession.startY) > 4) moveSession.moved = true;
      const blocks = [...editable.children].filter((el) => el !== moveSession.fig);
      const edRect = editable.getBoundingClientRect();
      if (!blocks.length) {
        moveSession.dropLine.style.display = 'none';
        return;
      }
      let bestBlock = blocks[blocks.length - 1];
      let after = true;
      let lineY = bestBlock.getBoundingClientRect().bottom;
      for (const blk of blocks) {
        const r = blk.getBoundingClientRect();
        const mid = r.top + r.height / 2;
        if (e.clientY < mid) {
          bestBlock = blk;
          after = false;
          lineY = r.top;
          break;
        }
        bestBlock = blk;
        after = true;
        lineY = r.bottom;
      }
      moveSession.targetBlock = bestBlock;
      moveSession.placeAfter = after;
      moveSession.dropLine.style.display = 'block';
      moveSession.dropLine.style.left = `${edRect.left}px`;
      moveSession.dropLine.style.width = `${edRect.width}px`;
      moveSession.dropLine.style.top = `${lineY - 1}px`;
    }
  };

  const onPointerUp = () => {
    if (resizeSession) {
      const session = resizeSession;
      resizeSession = null;
      if (session.started) {
        if (Number.isFinite(session.lastPct)) {
          session.fig.style.width = `${session.lastPct}%`;
        }
        try {
          session.handle?.releasePointerCapture?.(session.pointerId);
        } catch (_) {}
        session.fig.classList.remove('is-resizing');
        session.badge?.remove();
        suppressImgClickUntil = Date.now() + 280;
        emitChange();
      }
    }
    if (moveSession) {
      const { fig, dropLine, targetBlock, placeAfter, moved } = moveSession;
      dropLine.remove();
      fig.classList.remove('is-moving-source');
      moveSession = null;
      suppressImgClickUntil = Date.now() + 260;
      if (moved && targetBlock && editable.contains(targetBlock)) {
        if (placeAfter) targetBlock.after(fig);
        else targetBlock.before(fig);
        if (editable.lastElementChild === fig) {
          const p = document.createElement('p');
          p.innerHTML = '<br>';
          fig.after(p);
        }
        emitChange();
      }
    }
  };

  editable.addEventListener('pointerdown', onPointerDown);
  window.addEventListener('pointermove', onPointerMove);
  window.addEventListener('pointerup', onPointerUp);
  window.addEventListener('pointercancel', onPointerUp);

  return {
    insertTableAtCursor,
    updateTableBar,
    hideTableBar: () => tableBar.classList.add('hidden'),
    syncWrapButtons,
    shouldSuppressImageClick: () => Date.now() < suppressImgClickUntil,
    destroy() {
      editable.removeEventListener('keydown', onTableKeyDown);
      editable.removeEventListener('pointerdown', onPointerDown);
      window.removeEventListener('pointermove', onPointerMove);
      window.removeEventListener('pointerup', onPointerUp);
      window.removeEventListener('pointercancel', onPointerUp);
      tableBar.remove();
    },
  };
}
