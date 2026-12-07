/**
 * 润记 (RunNote) — 图文图片布局模块 (左键直拖线性缩放 / 拖拽移动 / 左·右·块环绕 / 双击与胶囊预览灯箱)
 */

export const IMAGE_DRAG_DEADZONE_PX = 3;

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
  const effWidth = width !== null ? width : wrap === 'left' || wrap === 'right' ? 45 : 100;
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

export function computeLinearImageResizePct(startPct, dxPx, hostWidthPx, dir = 1) {
  const safeHost = Math.max(240, Number(hostWidthPx) || 0);
  const basePct = Math.max(20, Math.min(100, Number.isFinite(Number(startPct)) ? Number(startPct) : 100));
  const deltaPct = (((Number(dxPx) || 0) * (dir === -1 ? -1 : 1)) / safeHost) * 100;
  return Math.max(20, Math.min(100, basePct + deltaPct));
}

export function computeInitialImageWidthPct(naturalWidth, hostWidthPx = 716) {
  const natW = Number(naturalWidth) || 0;
  const safeHost = Math.max(240, Number(hostWidthPx) || 716);
  if (natW > 0 && natW < safeHost * 0.95) {
    return Math.max(25, Math.min(100, Math.round((natW / safeHost) * 100)));
  }
  return 100;
}

export function computeLightboxWheelScale(currentScale, deltaY, deltaMode = 0) {
  const base = Number.isFinite(Number(currentScale)) ? Number(currentScale) : 1;
  const dy = Number(deltaY) || 0;
  const rawDy = deltaMode === 1 ? dy * 18 : deltaMode === 2 ? dy * 120 : dy;
  const clampedDy = Math.max(-64, Math.min(64, rawDy));
  return Math.max(0.25, Math.min(5, base * (1 - clampedDy * 0.0022)));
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
    const w = Number.isFinite(rawW) && rawW >= 20 && rawW <= 100 ? Math.round(rawW) : wrap !== 'none' ? 45 : 100;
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
  cloneRoot.querySelectorAll('.rn-voice-block, .rn-doc-block, .rn-video-block').forEach((vb) => {
    vb.innerHTML = '';
  });
}

export function readFileAsDataUrl(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = reject;
    reader.readAsDataURL(file);
  });
}

export function probeImageNaturalWidth(src) {
  return new Promise((resolve) => {
    if (!src) {
      resolve(0);
      return;
    }
    const img = new Image();
    img.onload = () => resolve(Number(img.naturalWidth || img.width) || 0);
    img.onerror = () => resolve(0);
    img.src = src;
  });
}

export function transcodeFileToPngDataUrl(file) {
  return new Promise((resolve) => {
    const objUrl = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => {
      try {
        const w = img.naturalWidth || img.width;
        const h = img.naturalHeight || img.height;
        if (!w || !h) {
          URL.revokeObjectURL(objUrl);
          resolve('');
          return;
        }
        const c = document.createElement('canvas');
        c.width = w;
        c.height = h;
        c.getContext('2d').drawImage(img, 0, 0);
        URL.revokeObjectURL(objUrl);
        resolve(c.toDataURL('image/png'));
      } catch {
        URL.revokeObjectURL(objUrl);
        resolve('');
      }
    };
    img.onerror = () => {
      URL.revokeObjectURL(objUrl);
      resolve('');
    };
    img.src = objUrl;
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
  const onLbKey = (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopImmediatePropagation();
      closeLb();
    }
  };
  const closeLb = () => {
    if (lbClosed) return;
    lbClosed = true;
    window.removeEventListener('runnote:close-modals', closeLb);
    window.removeEventListener('keydown', onLbKey, true);
    origRemove();
  };
  lb.remove = closeLb;
  window.addEventListener('runnote:close-modals', closeLb);
  window.addEventListener('keydown', onLbKey, true);

  applyTransform();
  document.body.appendChild(lb);
  return lb;
}

export function bindImageLayoutController({
  editable,
  imgActionsPill,
  getHoveredFigure,
  clearHoveredFigure,
  onSelectFigure,
  emitChange,
}) {
  let suppressImgClickUntil = 0;
  let resizeSession = null;
  let moveSession = null;

  const clearSelectedFigures = (exceptFig = null) => {
    editable.querySelectorAll('figure.text-image-wrap.is-selected').forEach((el) => {
      if (el !== exceptFig) el.classList.remove('is-selected');
    });
  };

  const selectFigure = (fig) => {
    clearSelectedFigures(fig);
    if (fig) fig.classList.add('is-selected');
  };

  const ensureResizeBadge = (fig, pct) => {
    let badge = fig.querySelector('.text-img-size-badge');
    if (!badge) {
      badge = document.createElement('span');
      badge.className = 'text-img-size-badge';
      fig.appendChild(badge);
    }
    badge.textContent = `${pct}%`;
    return badge;
  };

  const measureFigureResizeContext = (fig) => {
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
    return { contentWidth, startPct, initW: Math.round(startPct) };
  };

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
      const nextWrap = wrapBtn.dataset.imgWrap;
      const prevWrap = fig.dataset.wrap || 'none';
      if (nextWrap === 'none') {
        fig.removeAttribute('data-wrap');
      } else {
        fig.dataset.wrap = nextWrap;
        const curW = Number(fig.dataset.width) || 100;
        if (prevWrap === 'none' && curW > 65) {
          fig.dataset.width = '45';
          fig.style.width = '45%';
        }
      }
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

  const onDocPointerDown = (e) => {
    if (!e.target.closest?.('figure.text-image-wrap') && !imgActionsPill.contains(e.target)) {
      clearSelectedFigures(null);
    }
  };

  const onPointerDown = (e) => {
    if (e.button !== 0) return;

    const mh = e.target.closest('.text-img-move-handle');
    if (mh) {
      const fig = mh.closest('figure.text-image-wrap');
      if (!fig) return;
      e.preventDefault();
      e.stopPropagation();
      selectFigure(fig);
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
    if (rh) {
      const fig = rh.closest('figure.text-image-wrap');
      if (!fig) return;
      e.preventDefault();
      e.stopPropagation();
      selectFigure(fig);
      try {
        rh.setPointerCapture?.(e.pointerId);
      } catch (_) {}
      const { contentWidth, startPct, initW } = measureFigureResizeContext(fig);
      const badge = ensureResizeBadge(fig, initW);
      fig.classList.add('is-resizing');
      resizeSession = {
        fig,
        handle: rh,
        pointerId: e.pointerId,
        badge,
        downX: e.clientX,
        downY: e.clientY,
        anchorX: e.clientX,
        anchorY: e.clientY,
        started: true,
        startPct,
        lastPct: initW,
        hostWidth: contentWidth,
        dir: fig.dataset.wrap === 'right' ? -1 : 1,
      };
      imgActionsPill.classList.add('hidden');
      return;
    }

    const fig = e.target.closest('figure.text-image-wrap');
    if (fig && editable.contains(fig)) {
      e.preventDefault();
      selectFigure(fig);
      const { contentWidth, startPct, initW } = measureFigureResizeContext(fig);
      resizeSession = {
        fig,
        handle: fig,
        pointerId: e.pointerId,
        badge: null,
        downX: e.clientX,
        downY: e.clientY,
        anchorX: e.clientX,
        anchorY: e.clientY,
        started: false,
        startPct,
        lastPct: initW,
        hostWidth: contentWidth,
        dir: fig.dataset.wrap === 'right' ? -1 : 1,
      };
    }
  };

  const onPointerMove = (e) => {
    if (resizeSession) {
      if (e.pointerId !== undefined && resizeSession.pointerId !== undefined && e.pointerId !== resizeSession.pointerId) {
        return;
      }
      if (!resizeSession.started) {
        const dist = Math.hypot(e.clientX - resizeSession.downX, e.clientY - resizeSession.downY);
        if (dist < IMAGE_DRAG_DEADZONE_PX) return;
        resizeSession.started = true;
        resizeSession.anchorX = e.clientX;
        resizeSession.anchorY = e.clientY;
        try {
          resizeSession.handle?.setPointerCapture?.(resizeSession.pointerId);
        } catch (_) {}
        resizeSession.badge = ensureResizeBadge(resizeSession.fig, resizeSession.lastPct);
        resizeSession.fig.classList.add('is-resizing');
        imgActionsPill.classList.add('hidden');
      }
      e.preventDefault();
      const dx = e.clientX - resizeSession.anchorX;
      const rawPct = computeLinearImageResizePct(
        resizeSession.startPct,
        dx,
        resizeSession.hostWidth,
        resizeSession.dir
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

  const onPointerUp = (e) => {
    if (resizeSession) {
      if (e && e.pointerId !== undefined && resizeSession.pointerId !== undefined && e.pointerId !== resizeSession.pointerId) {
        return;
      }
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
      } else {
        selectFigure(session.fig);
        onSelectFigure?.(session.fig);
      }
    }
    if (moveSession) {
      const { fig, dropLine, targetBlock, placeAfter, moved } = moveSession;
      dropLine.remove();
      fig.classList.remove('is-moving-source');
      moveSession = null;
      suppressImgClickUntil = Date.now() + 280;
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

  const onDragStart = (e) => {
    if (e.target.closest?.('figure.text-image-wrap')) {
      e.preventDefault();
    }
  };

  document.addEventListener('pointerdown', onDocPointerDown, true);
  editable.addEventListener('pointerdown', onPointerDown);
  editable.addEventListener('dragstart', onDragStart);
  window.addEventListener('pointermove', onPointerMove);
  window.addEventListener('pointerup', onPointerUp);
  window.addEventListener('pointercancel', onPointerUp);

  return {
    selectFigure,
    clearSelectedFigures,
    syncWrapButtons,
    shouldSuppressImageClick: () => Date.now() < suppressImgClickUntil,
    destroy() {
      document.removeEventListener('pointerdown', onDocPointerDown, true);
      editable.removeEventListener('pointerdown', onPointerDown);
      editable.removeEventListener('dragstart', onDragStart);
      window.removeEventListener('pointermove', onPointerMove);
      window.removeEventListener('pointerup', onPointerUp);
      window.removeEventListener('pointercancel', onPointerUp);
    },
  };
}
