/**
 * 润记 (RunNote) — 图文笔记图片布局（实时环绕重排 / 边缘与四角拖动缩放 / 右键长按识图 / 全屏预览）与交互表格控制器
 */

export const IMAGE_DRAG_DEADZONE_PX = 3;
export const IMAGE_MOVE_DEADZONE_PX = 10;
export const TOUCH_MOVE_DEADZONE_PX = 12;
export const IMAGE_EDGE_RESIZE_BAND_PX = 12;
export const RIGHT_LONG_PRESS_OCR_MS = 420;
export const TOUCH_LONG_PRESS_OCR_MS = 460;
export const IMAGE_DRAG_AUTOSCROLL_ZONE_PX = 48;
export const FOUR_SIDED_WRAP_GAP_X_PX = 16;
export const FOUR_SIDED_WRAP_GAP_Y_PX = 6;
export const FOUR_SIDED_MIN_SIDE_COL_PX = 52;
export const FREE_WRAP_EDGE_MAGNET_PX = 10;
export const WRAP_PREVIEW_LABELS = { left: '左环绕', right: '右环绕', none: '上下包裹' };
export const RESIZE_HANDLE_EDGES = ['nw', 'n', 'ne', 'e', 'se', 's', 'sw', 'w'];

export function hasFreeWrapCoords(fig) {
  if (!fig || !fig.dataset) return false;
  const wr = fig.dataset.wrap;
  if (wr !== 'left' && wr !== 'right' && wr !== 'around') return false;
  return fig.hasAttribute('data-x') || fig.hasAttribute('data-y') || wr === 'around';
}

export function resolveImageDragWrapMode(relXRatio, prevWrap = null) {
  const r = Math.max(0, Math.min(1, Number.isFinite(Number(relXRatio)) ? Number(relXRatio) : 0.5));
  if (prevWrap === 'left') {
    if (r <= 0.375) return 'left';
    if (r > 0.69) return 'right';
    return 'none';
  }
  if (prevWrap === 'right') {
    if (r >= 0.625) return 'right';
    if (r < 0.31) return 'left';
    return 'none';
  }
  if (prevWrap === 'none') {
    if (r < 0.31) return 'left';
    if (r > 0.69) return 'right';
    return 'none';
  }
  if (r < 0.33) return 'left';
  if (r > 0.67) return 'right';
  return 'none';
}

export function applyFigureWrapMode(fig, nextWrap) {
  const keepFreeCoords = Boolean(arguments[2]?.keepFreeCoords);
  if (!fig) return 'none';
  if (nextWrap === 'around') {
    if ((Number(fig.dataset.width) || 100) > 65) {
      fig.dataset.width = '45';
      fig.style.width = '45%';
    }
    const w = Math.max(20, Math.min(65, Number(fig.dataset.width) || 45));
    const centerX = Number(((100 - w) * 0.5).toFixed(1));
    fig.dataset.wrap = 'left';
    fig.dataset.x = String(centerX);
    if (!fig.hasAttribute('data-y')) fig.dataset.y = '0';
    fig.classList.add('is-free-wrap');
    return 'around';
  }
  const mode = nextWrap === 'left' || nextWrap === 'right' ? nextWrap : 'none';
  if (mode === 'left' || mode === 'right') {
    fig.dataset.wrap = mode;
    if ((Number(fig.dataset.width) || 100) > 65) {
      fig.dataset.width = '45';
      fig.style.width = '45%';
    }
    if (!keepFreeCoords) {
      fig.removeAttribute('data-x');
      fig.removeAttribute('data-y');
      fig.classList.remove('is-free-wrap');
      fig.style.left = '';
      fig.style.top = '';
    }
  } else {
    fig.removeAttribute('data-wrap');
    fig.removeAttribute('data-x');
    fig.removeAttribute('data-y');
    fig.classList.remove('is-free-wrap');
    fig.style.left = '';
    fig.style.top = '';
  }
  return mode;
}

export function computeContinuousWrapPlacement({
  ghostLeft = 0,
  ghostTop = 0,
  previewW = 240,
  previewH = 160,
  clientX = 0,
  contentLeft = 0,
  contentTop = 0,
  contentWidth = 716,
  firstTextTop = NaN,
  lastTextBottom = NaN,
} = {}) {
  const safeW = Math.max(180, Number(contentWidth) || 716);
  const figW = Math.max(32, Math.min(safeW, Number(previewW) || safeW * 0.45));
  const figH = Math.max(24, Number(previewH) || 120);
  const hasTextFlow =
    Number.isFinite(firstTextTop) && Number.isFinite(lastTextBottom) && lastTextBottom > firstTextTop + 4;
  const overlapsTextY =
    hasTextFlow && ghostTop >= firstTextTop - 20 && ghostTop < lastTextBottom - 8;

  if (overlapsTextY) {
    const maxLeftPx = Math.max(0, safeW - figW);
    const rawLeftPx = Math.max(0, Math.min(maxLeftPx, ghostLeft - contentLeft));
    let leftPx = rawLeftPx;
    if (rawLeftPx <= FREE_WRAP_EDGE_MAGNET_PX) leftPx = 0;
    else if (maxLeftPx - rawLeftPx <= FREE_WRAP_EDGE_MAGNET_PX) leftPx = maxLeftPx;

    const xPct = Number(((leftPx / safeW) * 100).toFixed(1));
    const widthPct = (figW / safeW) * 100;
    const wrap = xPct + widthPct * 0.5 <= 50 ? 'left' : 'right';
    const yInContent = Math.max(0, Math.round(ghostTop - contentTop));
    const badgeKey =
      leftPx <= 1.5 ? 'left' : maxLeftPx - leftPx <= 1.5 ? 'right' : 'around';
    return {
      mode: 'free',
      wrap,
      xPct,
      leftPx,
      yInContent,
      badgeKey,
      badgeLabel: badgeKey === 'around' ? '四周环绕' : (WRAP_PREVIEW_LABELS[badgeKey] || '四周环绕'),
    };
  }

  const relX = Math.max(0, Math.min(1, ((clientX || ghostLeft + figW * 0.5) - contentLeft) / safeW));
  if (hasTextFlow && relX < 0.24) {
    return { mode: 'float', wrap: 'left', xPct: 0, leftPx: 0, yInContent: 0, badgeKey: 'left', badgeLabel: '左环绕' };
  }
  if (hasTextFlow && relX > 0.76) {
    const maxL = Math.max(0, safeW - figW);
    const xP = Number(((maxL / safeW) * 100).toFixed(1));
    return { mode: 'float', wrap: 'right', xPct: xP, leftPx: maxL, yInContent: 0, badgeKey: 'right', badgeLabel: '右环绕' };
  }
  return { mode: 'none', wrap: 'none', xPct: null, leftPx: 0, yInContent: 0, badgeKey: 'none', badgeLabel: '上下包裹' };
}

export function detectFigureResizeEdge(figRect, clientX, clientY, bandPx = IMAGE_EDGE_RESIZE_BAND_PX) {
  if (!figRect) return '';
  const left = Number(figRect.left);
  const top = Number(figRect.top);
  const width = Number.isFinite(Number(figRect.width))
    ? Number(figRect.width)
    : Number(figRect.right) - left;
  const height = Number.isFinite(Number(figRect.height))
    ? Number(figRect.height)
    : Number(figRect.bottom) - top;
  if (!Number.isFinite(left) || !Number.isFinite(top) || !(width > 0) || !(height > 0)) return '';
  const right = Number.isFinite(Number(figRect.right)) ? Number(figRect.right) : left + width;
  const bottom = Number.isFinite(Number(figRect.bottom)) ? Number(figRect.bottom) : top + height;
  const x = Number(clientX);
  const y = Number(clientY);
  if (!Number.isFinite(x) || !Number.isFinite(y)) return '';
  if (x < left || x > right || y < top || y > bottom) return '';

  const rawBand = Number.isFinite(Number(bandPx)) && Number(bandPx) > 0 ? Number(bandPx) : IMAGE_EDGE_RESIZE_BAND_PX;
  const bandX = Math.max(4, Math.min(rawBand, width * 0.3));
  const bandY = Math.max(4, Math.min(rawBand, height * 0.3));

  const nearW = x - left <= bandX;
  const nearE = right - x <= bandX;
  const nearN = y - top <= bandY;
  const nearS = bottom - y <= bandY;

  if (nearN && nearW) return 'nw';
  if (nearN && nearE) return 'ne';
  if (nearS && nearW) return 'sw';
  if (nearS && nearE) return 'se';
  if (nearW) return 'w';
  if (nearE) return 'e';
  if (nearN) return 'n';
  if (nearS) return 's';
  return '';
}

export function resizeCursorForEdge(edge) {
  if (edge === 'nw' || edge === 'se') return 'nwse-resize';
  if (edge === 'ne' || edge === 'sw') return 'nesw-resize';
  if (edge === 'w' || edge === 'e') return 'ew-resize';
  if (edge === 'n' || edge === 's') return 'ns-resize';
  return 'grab';
}

export function computeEdgeDragImageResizePct({
  startPct,
  dxPx = 0,
  dyPx = 0,
  hostWidthPx = 716,
  aspectRatio = 1.5,
  edge = 'e',
  isCentered,
  isWrapped = false,
} = {}) {
  const wrapped = Boolean(isWrapped);
  const centered = isCentered !== undefined ? Boolean(isCentered) : !wrapped;
  const maxPct = wrapped ? 65 : 100;
  const safeHost = Math.max(240, Number(hostWidthPx) || 0);
  const basePct = Math.max(
    20,
    Math.min(maxPct, Number.isFinite(Number(startPct)) ? Number(startPct) : wrapped ? 45 : 100)
  );
  const ar = Number.isFinite(Number(aspectRatio)) && Number(aspectRatio) > 0.05 ? Number(aspectRatio) : 1.5;
  const dx = Number(dxPx) || 0;
  const dy = Number(dyPx) || 0;
  const hScale = centered ? 2 : 1;
  const normEdge = String(edge || 'e').toLowerCase();

  let deltaWidthPx = 0;
  if (normEdge === 'e') {
    deltaWidthPx = dx * hScale;
  } else if (normEdge === 'w') {
    deltaWidthPx = -dx * hScale;
  } else if (normEdge === 's') {
    deltaWidthPx = dy * ar;
  } else if (normEdge === 'n') {
    deltaWidthPx = -dy * ar;
  } else if (normEdge === 'se' || normEdge === 'sw' || normEdge === 'ne' || normEdge === 'nw') {
    const signedDx = (normEdge.includes('w') ? -dx : dx) * hScale;
    const signedDy = (normEdge.includes('n') ? -dy : dy) * ar;
    deltaWidthPx = 0.5 * (signedDx + signedDy);
  } else {
    deltaWidthPx = dx * hScale;
  }

  const deltaPct = (deltaWidthPx / safeHost) * 100;
  return Math.max(20, Math.min(maxPct, basePct + deltaPct));
}

export function computePinchImageWidthPct(startPct, scaleRatio, isWrapped = false) {
  const maxPct = isWrapped ? 65 : 100;
  const base = Math.max(20, Math.min(maxPct, Number.isFinite(Number(startPct)) ? Number(startPct) : 100));
  const ratio = Number.isFinite(Number(scaleRatio)) && Number(scaleRatio) > 0 ? Number(scaleRatio) : 1;
  return Math.max(20, Math.min(maxPct, base * ratio));
}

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
  let x = null;
  let y = null;
  let matched = false;
  for (const part of meta.split(',')) {
    const tok = part.trim().toLowerCase();
    if (/^w=\d+$/.test(tok)) {
      width = Math.max(20, Math.min(100, Number(tok.slice(2))));
      matched = true;
    } else if (/^wrap=(none|left|right|around)$/.test(tok)) {
      const wv = tok.slice(5);
      wrap = wv === 'around' ? 'left' : wv;
      if (wv === 'around' && x === null) x = 27.5;
      matched = true;
    } else if (/^x=\d+(?:\.\d+)?$/.test(tok)) {
      x = Math.max(0, Math.min(85, Number(Number(tok.slice(2)).toFixed(1))));
      matched = true;
    } else if (/^y=\d+(?:\.\d+)?$/.test(tok)) {
      y = Math.max(0, Math.min(50000, Math.round(Number(tok.slice(2)))));
      matched = true;
    }
  }
  if (!matched) {
    return { alt: s || '图片', width: 100, wrap: 'none' };
  }
  const effWidth = width !== null ? width : wrap === 'left' || wrap === 'right' ? 45 : 100;
  const out = { alt: base, width: effWidth, wrap };
  if (wrap !== 'none' && x !== null) out.x = Math.min(100 - effWidth, x);
  if (wrap !== 'none' && y !== null) out.y = y;
  return out;
}

export function formatImageAltMeta(baseAlt = '图片', width = 100, wrap = 'none', x = null, y = null) {
  const cleanBase = String(baseAlt || '图片').split('|')[0].replace(/\]/g, '').trim() || '图片';
  const w = Math.max(20, Math.min(100, Math.round(Number(width) || 100)));
  const wr = wrap === 'left' || wrap === 'right' ? wrap : wrap === 'around' ? 'left' : 'none';
  const parts = [];
  if (w !== 100) parts.push(`w=${w}`);
  if (wr !== 'none') {
    parts.push(`wrap=${wr}`);
    const hasX = x !== null && x !== undefined && x !== '' && Number.isFinite(Number(x));
    const hasY = y !== null && y !== undefined && y !== '' && Number.isFinite(Number(y));
    if (hasX || (hasY && Number(y) > 0)) {
      const effX = hasX ? Math.max(0, Math.min(100 - w, Number(Number(x).toFixed(1)))) : wr === 'right' ? 100 - w : 0;
      const effY = hasY ? Math.max(0, Math.round(Number(y))) : 0;
      const isDefaultEdge =
        effY === 0 && ((wr === 'left' && effX <= 0.5) || (wr === 'right' && Math.abs(effX - (100 - w)) <= 0.5));
      if (!isDefaultEdge) {
        parts.push(`x=${effX}`);
        if (effY > 0) parts.push(`y=${effY}`);
      }
    }
  }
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

function _captureEditableCharSelection(editable) {
  if (typeof window === 'undefined' || !editable) return null;
  const sel = window.getSelection?.();
  if (!sel || !sel.rangeCount) return null;
  const range = sel.getRangeAt(0);
  if (!editable.contains(range.startContainer) || !editable.contains(range.endContainer)) return null;

  const measurePoint = (container, offset) => {
    let blk = container.nodeType === 1 ? container : container.parentElement;
    while (blk && blk.parentElement !== editable) blk = blk.parentElement;
    if (!blk || blk.classList?.contains('text-image-wrap')) return null;
    let chars = 0;
    let done = false;
    const walk = (n) => {
      if (done) return;
      if (n === container && n.nodeType === 1) {
        for (let i = 0; i < offset && i < n.childNodes.length; i++) walk(n.childNodes[i]);
        done = true;
        return;
      }
      if (n.nodeType === 3) {
        if (n === container) {
          chars += Math.min(offset, n.nodeValue.length);
          done = true;
        } else {
          chars += n.nodeValue.length;
        }
        return;
      }
      if (n.nodeType === 1) {
        if (n.classList?.contains('rn-wrap-strut')) return;
        for (let i = 0; i < n.childNodes.length; i++) {
          walk(n.childNodes[i]);
          if (done) return;
        }
      }
    };
    walk(blk);
    return { blk, chars };
  };

  const sPt = measurePoint(range.startContainer, range.startOffset);
  const ePt = range.collapsed ? sPt : measurePoint(range.endContainer, range.endOffset);
  return sPt && ePt ? { sPt, ePt } : null;
}

function _restoreEditableCharSelection(editable, saved) {
  if (!saved || typeof window === 'undefined' || !editable) return;
  const resolvePoint = ({ blk, chars }) => {
    if (!blk || !editable.contains(blk)) return null;
    let rem = chars;
    let lastText = null;
    const walker = document.createTreeWalker(blk, NodeFilter.SHOW_TEXT);
    let tn;
    while ((tn = walker.nextNode())) {
      if (tn.parentElement?.closest?.('.rn-wrap-strut')) continue;
      lastText = tn;
      if (rem <= tn.nodeValue.length) return { node: tn, offset: rem };
      rem -= tn.nodeValue.length;
    }
    if (lastText) return { node: lastText, offset: lastText.nodeValue.length };
    return { node: blk, offset: 0 };
  };
  const sp = resolvePoint(saved.sPt);
  const ep = saved.sPt === saved.ePt ? sp : resolvePoint(saved.ePt);
  if (!sp || !ep) return;
  try {
    const sel = window.getSelection();
    const r = document.createRange();
    r.setStart(sp.node, sp.offset);
    r.setEnd(ep.node, ep.offset);
    sel.removeAllRanges();
    sel.addRange(r);
  } catch (_) {}
}

export function clearWrapStruts(editable) {
  if (!editable) return;
  const parents = new Set();
  editable.querySelectorAll('.rn-wrap-strut').forEach((s) => {
    if (s.parentNode) parents.add(s.parentNode);
    s.remove();
  });
  parents.forEach((p) => {
    try {
      p.normalize();
    } catch (_) {}
  });
}

function _findFigureAnchorBlock(editable, fig) {
  let cur = fig.nextElementSibling;
  while (cur) {
    if (!cur.classList?.contains('text-image-wrap')) return cur;
    cur = cur.nextElementSibling;
  }
  cur = fig.previousElementSibling;
  while (cur) {
    if (!cur.classList?.contains('text-image-wrap')) return cur;
    cur = cur.previousElementSibling;
  }
  return null;
}

function _isAsciiWordChar(ch) {
  return Boolean(ch) && /[A-Za-z0-9_]/.test(ch);
}

export function reflowFourSidedWrap(
  editable,
  { preserveSelection = false, pinnedFig = null, pinnedLeftPx = null, pinnedTopInContent = null } = {}
) {
  if (!editable || typeof document === 'undefined' || !editable.isConnected) return 0;
  const savedSel = preserveSelection ? _captureEditableCharSelection(editable) : null;
  clearWrapStruts(editable);

  const allFigs = [...editable.querySelectorAll('figure.text-image-wrap, figure.rn-image-block')];
  const freeFigs = [];
  for (const f of allFigs) {
    if (hasFreeWrapCoords(f) || f === pinnedFig) {
      freeFigs.push(f);
    } else {
      f.classList.remove('is-free-wrap');
      f.style.left = '';
      f.style.top = '';
    }
  }

  if (!freeFigs.length) {
    editable.style.minHeight = '';
    if (savedSel) _restoreEditableCharSelection(editable, savedSel);
    return 0;
  }

  const cs = window.getComputedStyle(editable);
  const padL = parseFloat(cs.paddingLeft) || 0;
  const padR = parseFloat(cs.paddingRight) || 0;
  const padT = parseFloat(cs.paddingTop) || 0;
  const padB = parseFloat(cs.paddingBottom) || 0;
  const edRect = editable.getBoundingClientRect();
  const rawW = (edRect.width > 0 ? edRect.width : editable.clientWidth) - padL - padR;
  const contentW = Math.max(180, rawW || 716);
  const lineH = parseFloat(cs.lineHeight) || 26;

  let totalStruts = 0;
  let maxBottom = 0;

  for (const fig of freeFigs) {
    fig.classList.add('is-free-wrap');
    const wPct = Math.max(20, Math.min(65, Number(fig.dataset.width) || 45));
    fig.style.width = `${wPct}%`;

    let xLeftPx = 0;
    let topInEditable = padT;
    if (fig === pinnedFig && pinnedLeftPx !== null && pinnedTopInContent !== null) {
      xLeftPx = Math.max(0, Math.min(contentW * (1 - wPct / 100), Number(pinnedLeftPx) || 0));
      topInEditable = padT + Math.max(0, Number(pinnedTopInContent) || 0);
    } else {
      const rawX = Number(fig.dataset.x);
      const effXPct = Number.isFinite(rawX)
        ? Math.max(0, Math.min(100 - wPct, rawX))
        : fig.dataset.wrap === 'right'
          ? 100 - wPct
          : fig.dataset.wrap === 'around'
            ? (100 - wPct) * 0.5
            : 0;
      xLeftPx = (effXPct / 100) * contentW;
      const anchorBlk = _findFigureAnchorBlock(editable, fig);
      const yOff = Math.max(0, Number(fig.dataset.y) || 0);
      const anchorTop = anchorBlk ? anchorBlk.offsetTop : padT;
      topInEditable = anchorTop + yOff;
    }

    fig.style.left = `${(padL + xLeftPx).toFixed(1)}px`;
    fig.style.top = `${topInEditable.toFixed(1)}px`;

    const figW = fig.offsetWidth || (contentW * wPct) / 100;
    const figH = fig.offsetHeight || 0;
    if (figH >= 8 && typeof document.caretRangeFromPoint === 'function') {
      const freshEdRect = editable.getBoundingClientRect();
      const contentLeftClient = freshEdRect.left + padL;
      const contentRightClient = contentLeftClient + contentW;
      const leftSpace = xLeftPx;
      const rightSpace = contentW - (xLeftPx + figW);
      const isFlushLeft = leftSpace < FOUR_SIDED_MIN_SIDE_COL_PX;
      const isFlushRight = rightSpace < FOUR_SIDED_MIN_SIDE_COL_PX;
      const exLeft = isFlushLeft ? 0 : xLeftPx - FOUR_SIDED_WRAP_GAP_X_PX;
      const exRight = isFlushRight ? contentW : xLeftPx + figW + FOUR_SIDED_WRAP_GAP_X_PX;
      const exTopClient = freshEdRect.top + topInEditable - FOUR_SIDED_WRAP_GAP_Y_PX;
      const exBottomClient = freshEdRect.top + topInEditable + figH + FOUR_SIDED_WRAP_GAP_Y_PX;

      const prevVis = freeFigs.map((f) => f.style.visibility);
      freeFigs.forEach((f) => {
        f.style.visibility = 'hidden';
      });
      try {
        let probeY = Math.max(freshEdRect.top + padT + 4, exTopClient + 4);
        let guard = 0;
        let lastLineTop = -99999;

        while (probeY <= exBottomClient && guard++ < 64) {
          const probeX = contentLeftClient + Math.max(2, exLeft + 2);
          const range = document.caretRangeFromPoint(probeX, probeY);
          if (!range || !editable.contains(range.startContainer)) {
            probeY += lineH * 0.5;
            continue;
          }
          let node = range.startContainer;
          let offset = range.startOffset;
          if (
            node.nodeType === 1 &&
            (node.classList?.contains('text-image-wrap') ||
              node.closest?.('.text-image-wrap, .rn-voice-block, .rn-doc-block, .rn-video-block, table, pre'))
          ) {
            probeY += lineH * 0.5;
            continue;
          }
          if (node.nodeType !== 3) {
            probeY += lineH * 0.5;
            continue;
          }
          if (
            node.parentElement?.closest?.(
              '.text-image-wrap, .rn-wrap-strut, .rn-voice-block, .rn-doc-block, .rn-video-block, table, pre'
            )
          ) {
            probeY += lineH * 0.5;
            continue;
          }

          const textLen = node.nodeValue.length;
          if (!textLen) {
            probeY += lineH * 0.5;
            continue;
          }

          const charRange = document.createRange();
          let splitOffset = offset;
          let charRect = null;
          if (offset < textLen) {
            charRange.setStart(node, offset);
            charRange.setEnd(node, offset + 1);
            charRect = charRange.getClientRects()[0] || null;
          }
          if (!charRect && offset > 0) {
            charRange.setStart(node, offset - 1);
            charRange.setEnd(node, offset);
            const prevRect = charRange.getClientRects()[0] || null;
            if (prevRect) {
              if (prevRect.right <= contentLeftClient + exLeft + 1) {
                probeY = prevRect.bottom + 5;
                continue;
              }
              charRect = prevRect;
            }
          }
          if (!charRect) {
            probeY += lineH * 0.5;
            continue;
          }
          if (charRect.bottom <= exTopClient + 2) {
            probeY = charRect.bottom + 5;
            continue;
          }
          if (charRect.top >= exBottomClient - 2) {
            break;
          }
          if (Math.abs(charRect.top - lastLineTop) < 4) {
            probeY = charRect.bottom + 5;
            continue;
          }

          if (isFlushLeft) {
            while (splitOffset > 0) {
              const prRange = document.createRange();
              prRange.setStart(node, splitOffset - 1);
              prRange.setEnd(node, splitOffset);
              const pr = prRange.getClientRects()[0];
              if (!pr || Math.abs(pr.top - charRect.top) > 6) break;
              splitOffset--;
              charRect = pr;
            }
          } else {
            while (splitOffset > 0) {
              const prRange = document.createRange();
              prRange.setStart(node, splitOffset - 1);
              prRange.setEnd(node, splitOffset);
              const pr = prRange.getClientRects()[0];
              if (!pr || Math.abs(pr.top - charRect.top) > 6) break;
              if (pr.right > contentLeftClient + exLeft + 0.5) {
                splitOffset--;
                charRect = pr;
              } else {
                break;
              }
            }
            if (splitOffset < textLen) {
              const crRange = document.createRange();
              crRange.setStart(node, splitOffset);
              crRange.setEnd(node, splitOffset + 1);
              const cr = crRange.getClientRects()[0];
              if (cr && Math.abs(cr.top - charRect.top) <= 6 && cr.right <= contentLeftClient + exLeft + 0.5) {
                splitOffset++;
              }
            }
            // Keep English/ASCII words whole across the image gap when there is preceding text on this line
            const txt = node.nodeValue;
            if (splitOffset > 0 && splitOffset < textLen && _isAsciiWordChar(txt[splitOffset - 1]) && _isAsciiWordChar(txt[splitOffset])) {
              let wordStart = splitOffset;
              while (wordStart > 0 && _isAsciiWordChar(txt[wordStart - 1])) {
                const wr = document.createRange();
                wr.setStart(node, wordStart - 1);
                wr.setEnd(node, wordStart);
                const wRect = wr.getClientRects()[0];
                if (!wRect || Math.abs(wRect.top - charRect.top) > 6) break;
                wordStart--;
              }
              if (wordStart > 0) {
                const beforeWordR = document.createRange();
                beforeWordR.setStart(node, wordStart - 1);
                beforeWordR.setEnd(node, wordStart);
                const bwr = beforeWordR.getClientRects()[0];
                if (bwr && Math.abs(bwr.top - charRect.top) <= 6) {
                  splitOffset = wordStart;
                }
              }
            }
          }

          // Guard atomic inline elements (e.g. a.rn-wikilink / contenteditable="false")
          const atomicEl = node.parentElement?.closest?.('a.rn-wikilink, [contenteditable="false"]');
          let actualClientX = contentLeftClient + exLeft;
          let insertParent = null;
          let insertBeforeNode = null;

          if (atomicEl && editable.contains(atomicEl) && atomicEl !== editable) {
            const ar = atomicEl.getBoundingClientRect();
            actualClientX = Math.max(contentLeftClient, ar.left);
            insertParent = atomicEl.parentNode;
            insertBeforeNode = atomicEl;
          } else {
            if (isFlushLeft) {
              actualClientX = Math.max(contentLeftClient, charRect.left);
              if (splitOffset === 0 && node.parentElement && node.parentElement !== editable) {
                const inlineAnc = node.parentElement;
                if (!['P', 'DIV', 'LI', 'BLOCKQUOTE', 'H1', 'H2', 'H3', 'H4'].includes(inlineAnc.tagName)) {
                  const ir = inlineAnc.getBoundingClientRect();
                  if (Math.abs(ir.top - charRect.top) <= 6 && ir.left <= actualClientX + 2) {
                    actualClientX = Math.max(contentLeftClient, ir.left);
                    insertParent = inlineAnc.parentNode;
                    insertBeforeNode = inlineAnc;
                  }
                }
              }
            } else if (splitOffset > 0) {
              const leftEndR = document.createRange();
              leftEndR.setStart(node, splitOffset - 1);
              leftEndR.setEnd(node, splitOffset);
              const lr = leftEndR.getClientRects()[0];
              if (lr && Math.abs(lr.top - charRect.top) <= 6) {
                actualClientX = Math.max(contentLeftClient, lr.right);
              }
            } else {
              actualClientX = Math.max(contentLeftClient, charRect.left);
            }
            if (!insertParent) {
              const afterNode = node.splitText(splitOffset);
              insertParent = afterNode.parentNode;
              insertBeforeNode = afterNode;
            }
          }

          let blockRightClient = contentRightClient;
          let blkEl = (insertParent?.nodeType === 1 ? insertParent : node.parentElement);
          while (blkEl && blkEl.parentElement !== editable) blkEl = blkEl.parentElement;
          if (blkEl && blkEl !== editable) {
            const bcs = window.getComputedStyle(blkEl);
            const bRect = blkEl.getBoundingClientRect();
            const bPadR = (parseFloat(bcs.paddingRight) || 0) + (parseFloat(bcs.borderRightWidth) || 0);
            if (bRect.width > 40) blockRightClient = Math.min(contentRightClient, bRect.right - bPadR);
          }

          const targetRightClient = isFlushRight
            ? blockRightClient - 1.5
            : Math.min(blockRightClient - 1.5, contentLeftClient + exRight);
          const strutW = Math.floor((targetRightClient - actualClientX) * 10) / 10;

          if (strutW > 3 && insertParent) {
            const strut = document.createElement('span');
            strut.className = 'rn-wrap-strut';
            strut.setAttribute('contenteditable', 'false');
            strut.style.width = `${strutW}px`;
            insertParent.insertBefore(strut, insertBeforeNode);
            totalStruts++;
          }

          lastLineTop = charRect.top;
          probeY = charRect.bottom + 5;
        }
      } finally {
        freeFigs.forEach((f, idx) => {
          f.style.visibility = prevVis[idx];
        });
      }
    }

    if (fig === pinnedFig && pinnedLeftPx !== null && pinnedTopInContent !== null) {
      const textBlocks = [...editable.children].filter(
        (el) => !el.classList?.contains('text-image-wrap') && !el.classList?.contains('rn-image-block')
      );
      if (textBlocks.length) {
        let targetBlock = textBlocks[0];
        for (const blk of textBlocks) {
          if (blk.offsetTop <= topInEditable + 3) targetBlock = blk;
          else break;
        }
        if (targetBlock && targetBlock.previousElementSibling !== fig) {
          targetBlock.before(fig);
        }
        const relY = Math.max(0, Math.round(topInEditable - targetBlock.offsetTop));
        fig.dataset.y = String(relY);
      } else {
        fig.dataset.y = String(Math.max(0, Math.round(topInEditable - padT)));
      }
    }

    maxBottom = Math.max(maxBottom, topInEditable + Math.max(figH, 48) + padB + 20);
  }

  editable.style.minHeight = maxBottom > 0 ? `${Math.ceil(maxBottom)}px` : '';
  if (savedSel) _restoreEditableCharSelection(editable, savedSel);
  return totalStruts;
}

export function decorateFigureControls(editable) {
  if (!editable) return;
  let hasFree = false;
  editable.querySelectorAll('figure.text-image-wrap, figure.rn-image-block').forEach((fig) => {
    fig.classList.add('text-image-wrap');
    fig.setAttribute('contenteditable', 'false');
    const rawWrap = fig.dataset.wrap;
    const wrap =
      rawWrap === 'left' || rawWrap === 'right' ? rawWrap : rawWrap === 'around' ? 'left' : 'none';
    if (rawWrap === 'around' && !fig.hasAttribute('data-x')) {
      const curW = Math.max(20, Math.min(65, Number(fig.dataset.width) || 45));
      fig.dataset.x = String(Number(((100 - curW) * 0.5).toFixed(1)));
    }
    if (wrap === 'none') {
      fig.removeAttribute('data-wrap');
      fig.removeAttribute('data-x');
      fig.removeAttribute('data-y');
      fig.classList.remove('is-free-wrap');
    } else {
      fig.dataset.wrap = wrap;
      if (hasFreeWrapCoords(fig)) {
        fig.classList.add('is-free-wrap');
        hasFree = true;
      } else {
        fig.classList.remove('is-free-wrap');
      }
    }
    const rawW = Number(fig.dataset.width);
    const w = Number.isFinite(rawW) && rawW >= 20 && rawW <= 100 ? Math.round(rawW) : wrap !== 'none' ? 45 : 100;
    fig.dataset.width = String(w);
    fig.style.width = `${w}%`;
    fig.querySelectorAll('img').forEach((img) => {
      img.draggable = false;
      img.setAttribute('draggable', 'false');
    });

    fig.querySelectorAll('.text-img-move-handle, .text-img-resize-handle:not([data-edge])').forEach((el) => el.remove());
    for (const edge of RESIZE_HANDLE_EDGES) {
      if (!fig.querySelector(`.text-img-resize-handle[data-edge="${edge}"]`)) {
        const rh = document.createElement('span');
        rh.className = `text-img-resize-handle is-edge-${edge}`;
        rh.dataset.edge = edge;
        fig.appendChild(rh);
      }
    }
  });
  if (hasFree && typeof requestAnimationFrame === 'function') {
    requestAnimationFrame(() => reflowFourSidedWrap(editable));
  }
}

export function stripTransientMediaDom(cloneRoot) {
  if (!cloneRoot) return;
  clearWrapStruts(cloneRoot);
  cloneRoot
    .querySelectorAll(
      '.text-img-move-handle, .text-img-resize-handle, .text-img-size-badge, .text-img-drag-ghost, .note-drop-wrap-badge, .rn-wrap-strut'
    )
    .forEach((el) => el.remove());
  cloneRoot.querySelectorAll('figure.text-image-wrap, figure.rn-image-block').forEach((fig) => {
    fig.classList.remove(
      'is-resizing',
      'is-moving-source',
      'is-live-reflow-slot',
      'is-selected',
      'is-ocr-holding',
      'is-free-wrap'
    );
    fig.removeAttribute('data-hover-edge');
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

export function openZoomLightbox(src, icons, opts = {}) {
  if (!src) return null;
  const hasDownload = typeof opts?.onDownload === 'function';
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
      ${hasDownload ? '<button type="button" class="text-tool-btn" data-lb="download">下载</button>' : ''}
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
  let clickCloseTimer = null;

  const clearClickClose = () => {
    if (clickCloseTimer) {
      clearTimeout(clickCloseTimer);
      clickCloseTimer = null;
    }
  };

  const applyTransform = () => {
    img.style.transform = `translate3d(${tx}px, ${ty}px, 0) scale(${scale})`;
    if (resetBtn) resetBtn.textContent = `${Math.round(scale * 100)}%`;
    stage.style.cursor = scale > 1.02 ? (panning ? 'grabbing' : 'grab') : 'default';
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

  const toggleZoom = (e) => {
    e.stopPropagation();
    clearClickClose();
    setScale(scale > 1.1 ? 1 : 2.2);
  };
  img.addEventListener('dblclick', toggleZoom);
  stage.addEventListener('dblclick', toggleZoom);

  lb.addEventListener('click', (e) => {
    if (moved) {
      moved = false;
      return;
    }
    const toolbarBtn = e.target.closest('.lightbox-toolbar [data-lb]');
    if (toolbarBtn) {
      clearClickClose();
      const act = toolbarBtn.dataset.lb;
      if (act === 'in') setScale(scale * 1.25);
      else if (act === 'out') setScale(scale / 1.25);
      else if (act === 'reset') {
        tx = 0;
        ty = 0;
        setScale(1);
      } else if (act === 'download') {
        opts.onDownload?.();
      }
      return;
    }
    if (e.target.closest('.lightbox-toolbar')) {
      clearClickClose();
      return;
    }
    if (e.detail >= 2) {
      clearClickClose();
      return;
    }
    clearClickClose();
    clickCloseTimer = setTimeout(() => {
      clickCloseTimer = null;
      closeLb();
    }, 240);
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
    clearClickClose();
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

function findEditorScrollContainer(editable, explicitScrollArea = null) {
  if (explicitScrollArea) return explicitScrollArea;
  const direct = editable?.closest?.('.text-editor-scroll, .text-scroll');
  if (direct) return direct;
  let cur = editable?.parentElement || null;
  while (cur && cur !== document.body && cur !== document.documentElement) {
    const oy = window.getComputedStyle(cur).overflowY;
    if ((oy === 'auto' || oy === 'scroll') && cur.scrollHeight >= cur.clientHeight) {
      return cur;
    }
    cur = cur.parentElement;
  }
  return document.scrollingElement || document.documentElement;
}

export function bindImageLayoutController({
  editable,
  scrollArea = null,
  imgActionsPill,
  getHoveredFigure,
  clearHoveredFigure,
  onSelectFigure,
  onPreviewFigure,
  onContextOcrFigure,
  emitChange,
}) {
  let suppressImgClickUntil = 0;
  let pendingSelectSession = null;
  let resizeSession = null;
  let moveSession = null;
  let wheelPinchState = null;
  let gesturePinchState = null;
  let touchPinchSession = null;
  let touchLongPress = null;
  let rightLongPress = null;
  let lastHoverCursorFig = null;
  const activeTouches = new Map();

  const clearHoverEdgeCursor = (fig = lastHoverCursorFig) => {
    if (!fig) return;
    delete fig.dataset.hoverEdge;
    fig.style.cursor = '';
    if (fig === lastHoverCursorFig) lastHoverCursorFig = null;
  };

  const updateHoverCursorForFigure = (hoverFig, clientX, clientY, hoverRh = null) => {
    if (!hoverFig || !editable.contains(hoverFig)) return;
    if (lastHoverCursorFig && lastHoverCursorFig !== hoverFig) {
      clearHoverEdgeCursor(lastHoverCursorFig);
    }
    if (!hoverFig.classList.contains('is-selected')) {
      delete hoverFig.dataset.hoverEdge;
      hoverFig.style.cursor = 'pointer';
      lastHoverCursorFig = hoverFig;
      return;
    }
    const edge =
      hoverRh?.dataset?.edge || detectFigureResizeEdge(hoverFig.getBoundingClientRect(), clientX, clientY);
    if (edge) {
      hoverFig.dataset.hoverEdge = edge;
      hoverFig.style.cursor = resizeCursorForEdge(edge);
    } else {
      delete hoverFig.dataset.hoverEdge;
      hoverFig.style.cursor = 'grab';
    }
    lastHoverCursorFig = hoverFig;
  };

  const clearSelectedFigures = (exceptFig = null) => {
    editable.querySelectorAll('figure.text-image-wrap.is-selected').forEach((el) => {
      if (el !== exceptFig) {
        el.classList.remove('is-selected');
        if (el === lastHoverCursorFig) clearHoverEdgeCursor(el);
        else {
          delete el.dataset.hoverEdge;
          el.style.cursor = '';
        }
      }
    });
  };

  const deselectAllFigures = () => {
    pendingSelectSession = null;
    clearSelectedFigures(null);
    clearHoverEdgeCursor(lastHoverCursorFig);
    imgActionsPill?.classList.add('hidden');
    clearHoveredFigure?.();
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

  const cancelTouchLongPress = () => {
    if (touchLongPress?.timer) clearTimeout(touchLongPress.timer);
    if (touchLongPress?.fig) touchLongPress.fig.classList.remove('is-ocr-holding');
    touchLongPress = null;
  };

  const cancelRightLongPress = () => {
    if (rightLongPress?.timer) clearTimeout(rightLongPress.timer);
    if (rightLongPress?.fig) rightLongPress.fig.classList.remove('is-ocr-holding');
    rightLongPress = null;
  };

  const clearWheelPinchState = (commit = false) => {
    if (!wheelPinchState) return;
    if (wheelPinchState.timer) clearTimeout(wheelPinchState.timer);
    const { fig, floatPct } = wheelPinchState;
    wheelPinchState = null;
    if (fig) {
      const finalPct = Math.round(floatPct);
      fig.dataset.width = String(finalPct);
      fig.style.width = `${finalPct}%`;
      fig.classList.remove('is-resizing');
      fig.querySelector('.text-img-size-badge')?.remove();
    }
    if (commit) emitChange({ immediateHistory: false });
  };

  let isImeComposing = false;
  let reflowRaf = 0;

  const scheduleFourSidedReflow = (preserveSelection = false) => {
    if (reflowRaf) cancelAnimationFrame(reflowRaf);
    reflowRaf = requestAnimationFrame(() => {
      reflowRaf = 0;
      if (!isImeComposing && !(moveSession && moveSession.started)) {
        reflowFourSidedWrap(editable, { preserveSelection });
      }
    });
  };

  const syncWrapButtons = (fig) => {
    if (!fig || !imgActionsPill) return;
    const rawW = Math.max(20, Math.min(100, Number(fig.dataset.width) || 45));
    let wr = fig.dataset.wrap === 'left' || fig.dataset.wrap === 'right' ? fig.dataset.wrap : 'none';
    if (wr !== 'none' && hasFreeWrapCoords(fig)) {
      const xVal = Number(fig.dataset.x);
      const yVal = Number(fig.dataset.y) || 0;
      const isFlushLeft = Number.isFinite(xVal) && xVal <= 0.8 && yVal <= 4;
      const isFlushRight = Number.isFinite(xVal) && Math.abs(xVal - (100 - rawW)) <= 0.8 && yVal <= 4;
      if (!isFlushLeft && !isFlushRight) wr = 'around';
    }
    imgActionsPill.querySelectorAll('[data-img-wrap]').forEach((b) => {
      b.classList.toggle('active', b.dataset.imgWrap === wr);
    });
  };

  const stopMoveAutoScroll = (sess = moveSession) => {
    if (!sess) return;
    sess.autoScrollStep = 0;
    if (sess.autoScrollRaf) {
      cancelAnimationFrame(sess.autoScrollRaf);
      sess.autoScrollRaf = 0;
    }
  };

  const cleanupMoveSession = (restoreOriginal = false) => {
    if (!moveSession) return null;
    const prev = moveSession;
    moveSession = null;
    stopMoveAutoScroll(prev);
    prev.ghost?.remove();
    prev.wrapBadge?.remove();
    document.body.classList.remove('is-dragging-text-img');
    if (prev.fig) {
      try {
        prev.fig.releasePointerCapture?.(prev.pointerId);
      } catch (_) {}
      prev.fig.classList.remove('is-moving-source', 'is-live-reflow-slot');
      prev.fig.style.cursor = '';
      if (restoreOriginal && prev.started) {
        if (prev.origWrap) prev.fig.dataset.wrap = prev.origWrap;
        else prev.fig.removeAttribute('data-wrap');
        if (prev.origX !== null) prev.fig.dataset.x = prev.origX;
        else prev.fig.removeAttribute('data-x');
        if (prev.origY !== null) prev.fig.dataset.y = prev.origY;
        else prev.fig.removeAttribute('data-y');
        prev.fig.classList.toggle('is-free-wrap', Boolean(prev.origWasFree));
        if (!prev.origWasFree) {
          prev.fig.style.left = '';
          prev.fig.style.top = '';
        }
        prev.fig.dataset.width = prev.origWidth;
        prev.fig.style.width = `${prev.origWidth}%`;
        if (prev.origParent && (prev.origParent === editable || editable.contains(prev.origParent))) {
          if (prev.origNextSibling && prev.origNextSibling.parentNode === prev.origParent) {
            prev.origParent.insertBefore(prev.fig, prev.origNextSibling);
          } else {
            prev.origParent.appendChild(prev.fig);
          }
        }
        reflowFourSidedWrap(editable);
        syncWrapButtons(prev.fig);
      }
    }
    return prev;
  };

  const cancelResizeSession = (restoreOriginal = false) => {
    if (!resizeSession) return null;
    const prev = resizeSession;
    resizeSession = null;
    if (prev.fig) {
      try {
        prev.handle?.releasePointerCapture?.(prev.pointerId);
      } catch (_) {}
      prev.fig.classList.remove('is-resizing');
      prev.fig.style.cursor = '';
      prev.badge?.remove();
      if (restoreOriginal && prev.started) {
        const origW = Math.round(prev.startPct);
        prev.fig.dataset.width = String(origW);
        prev.fig.style.width = `${origW}%`;
        if (prev.startXPct !== null) prev.fig.dataset.x = String(prev.startXPct);
        reflowFourSidedWrap(editable);
      }
    }
    return prev;
  };

  const measureEditableContentBox = () => {
    const edRect = editable.getBoundingClientRect();
    const cs = window.getComputedStyle(editable);
    const padL = parseFloat(cs.paddingLeft) || 0;
    const padR = parseFloat(cs.paddingRight) || 0;
    const padT = parseFloat(cs.paddingTop) || 0;
    const contentLeft = edRect.left + padL;
    const contentTop = edRect.top + padT;
    const rawW = (edRect.width > 0 ? edRect.width : editable.clientWidth) - padL - padR;
    const contentWidth = Math.max(180, rawW || 716);
    return { contentLeft, contentTop, contentWidth, padL, padT };
  };

  const measureFigureResizeContext = (fig) => {
    const containerEl = fig.parentElement && editable.contains(fig.parentElement) ? fig.parentElement : editable;
    const cs = window.getComputedStyle(containerEl);
    const padH = (parseFloat(cs.paddingLeft) || 0) + (parseFloat(cs.paddingRight) || 0);
    const cRect = containerEl.getBoundingClientRect();
    const rawHostW = (cRect.width > 0 ? cRect.width : containerEl.clientWidth) - padH;
    const contentWidth = Math.max(240, rawHostW || 716);
    const figRect = fig.getBoundingClientRect();
    const imgEl = fig.querySelector('img');
    const natW = Number(imgEl?.naturalWidth) || 0;
    const natH = Number(imgEl?.naturalHeight) || 0;
    const aspectRatio =
      figRect.width > 8 && figRect.height > 8
        ? figRect.width / figRect.height
        : natW > 0 && natH > 0
          ? natW / natH
          : 1.5;
    const isWrapped = fig.dataset.wrap === 'left' || fig.dataset.wrap === 'right';
    const maxPct = isWrapped ? 65 : 100;
    const dataPct = Number(fig.dataset.width);
    const measuredPct =
      figRect.width > 16 && rawHostW > 40
        ? (figRect.width / contentWidth) * 100
        : Number.isFinite(dataPct) && dataPct >= 20 && dataPct <= 100
          ? dataPct
          : isWrapped
            ? 45
            : 100;
    const startPct = Math.max(20, Math.min(maxPct, measuredPct));
    return {
      contentWidth,
      figRect,
      aspectRatio,
      isWrapped,
      isCentered: !isWrapped,
      startPct,
      initW: Math.round(startPct),
    };
  };

  const computeCurrentSlotIndex = (fig) => {
    let slot = 0;
    for (const child of editable.children) {
      if (child === fig) return slot;
      slot++;
    }
    return slot;
  };

  const preparePendingMoveSession = (
    fig,
    clientX,
    clientY,
    pointerId,
    pointerType = 'mouse',
    wasAlreadySelected = true
  ) => {
    cleanupMoveSession(false);
    const { contentWidth } = measureEditableContentBox();
    const { figRect, aspectRatio } = measureFigureResizeContext(fig);
    const origWrap = fig.dataset.wrap === 'left' || fig.dataset.wrap === 'right' ? fig.dataset.wrap : '';
    const origWidthNum = Math.max(20, Math.min(100, Number(fig.dataset.width) || (origWrap ? 45 : 100)));
    const grabRatioX =
      figRect.width > 8 ? Math.max(0.05, Math.min(0.95, (clientX - figRect.left) / figRect.width)) : 0.5;
    const grabRatioY =
      figRect.height > 8 ? Math.max(0.05, Math.min(0.95, (clientY - figRect.top) / figRect.height)) : 0.5;
    const wrapSenseWidth = Math.max(80, Math.min(figRect.width || contentWidth * 0.45, contentWidth * 0.5));

    moveSession = {
      fig,
      pointerId,
      pointerType,
      wasAlreadySelected,
      started: false,
      moved: false,
      downX: clientX,
      downY: clientY,
      lastClientX: clientX,
      lastClientY: clientY,
      grabRatioX,
      grabRatioY,
      aspectRatio,
      wrapSenseWidth,
      origParent: fig.parentNode,
      origNextSibling: fig.nextSibling,
      origWrap,
      origX: fig.hasAttribute('data-x') ? fig.getAttribute('data-x') : null,
      origY: fig.hasAttribute('data-y') ? fig.getAttribute('data-y') : null,
      origWasFree: hasFreeWrapCoords(fig),
      origWidth: String(Math.round(origWidthNum)),
      origWidthNum,
      wrapMode: origWrap || 'none',
      placementMode: hasFreeWrapCoords(fig) ? 'free' : origWrap ? 'float' : 'none',
      freeXPct: fig.hasAttribute('data-x') ? Number(fig.dataset.x) : null,
      targetBlock: null,
      placeAfter: false,
      slotIndex: computeCurrentSlotIndex(fig),
      ghost: null,
      wrapBadge: null,
      scrollEl: findEditorScrollContainer(editable, scrollArea),
      autoScrollStep: 0,
      autoScrollRaf: 0,
    };
  };

  const activateMoveSession = () => {
    if (!moveSession || moveSession.started) return;
    const { fig } = moveSession;
    moveSession.started = true;
    moveSession.moved = true;
    moveSession.slotIndex = computeCurrentSlotIndex(fig);

    const ghost = document.createElement('div');
    ghost.className = 'text-img-drag-ghost';
    const srcImg = fig.querySelector('img');
    if (srcImg) {
      const ghostImg = document.createElement('img');
      const srcVal = srcImg.currentSrc || srcImg.getAttribute('src') || '';
      if (srcVal) ghostImg.src = srcVal;
      ghostImg.alt = srcImg.alt || '图片';
      ghostImg.draggable = false;
      ghost.appendChild(ghostImg);
    }
    const wrapBadge = document.createElement('div');
    wrapBadge.className = 'note-drop-wrap-badge text-img-drag-wrap-badge';
    wrapBadge.textContent =
      moveSession.placementMode === 'free' ? '四周环绕' : WRAP_PREVIEW_LABELS[moveSession.wrapMode] || '上下包裹';
    ghost.appendChild(wrapBadge);
    document.body.appendChild(ghost);

    moveSession.ghost = ghost;
    moveSession.wrapBadge = wrapBadge;
    clearHoverEdgeCursor(fig);
    fig.classList.add('is-moving-source', 'is-live-reflow-slot');
    fig.style.cursor = 'grabbing';
    document.body.classList.add('is-dragging-text-img');
    imgActionsPill?.classList.add('hidden');
    try {
      fig.setPointerCapture?.(moveSession.pointerId);
    } catch (_) {}
  };

  const updateMoveAutoScroll = (clientY) => {
    if (!moveSession || !moveSession.started) return;
    const sc = moveSession.scrollEl;
    if (!sc) return;
    const isDocEl = sc === document.documentElement || sc === document.body;
    const sRect = isDocEl ? { top: 0, bottom: window.innerHeight } : sc.getBoundingClientRect();
    const topEdge = Math.max(0, sRect.top);
    const bottomEdge = Math.min(window.innerHeight, sRect.bottom);
    const maxScroll = Math.max(0, sc.scrollHeight - sc.clientHeight);
    let step = 0;

    if (maxScroll > 0) {
      if (clientY < topEdge + IMAGE_DRAG_AUTOSCROLL_ZONE_PX && sc.scrollTop > 0) {
        const ratio = Math.min(1, (topEdge + IMAGE_DRAG_AUTOSCROLL_ZONE_PX - clientY) / IMAGE_DRAG_AUTOSCROLL_ZONE_PX);
        step = -Math.ceil(2 + 12 * ratio);
      } else if (clientY > bottomEdge - IMAGE_DRAG_AUTOSCROLL_ZONE_PX && sc.scrollTop < maxScroll) {
        const ratio = Math.min(
          1,
          (clientY - (bottomEdge - IMAGE_DRAG_AUTOSCROLL_ZONE_PX)) / IMAGE_DRAG_AUTOSCROLL_ZONE_PX
        );
        step = Math.ceil(2 + 12 * ratio);
      }
    }

    moveSession.autoScrollStep = step;
    if (step !== 0 && !moveSession.autoScrollRaf) {
      const tick = () => {
        if (!moveSession || !moveSession.started || !moveSession.autoScrollStep) {
          if (moveSession) moveSession.autoScrollRaf = 0;
          return;
        }
        const prevTop = sc.scrollTop;
        sc.scrollTop = Math.max(0, Math.min(sc.scrollHeight - sc.clientHeight, prevTop + moveSession.autoScrollStep));
        if (sc.scrollTop !== prevTop) {
          performLiveMoveReflow(moveSession.lastClientX, moveSession.lastClientY, false);
        }
        moveSession.autoScrollRaf = requestAnimationFrame(tick);
      };
      moveSession.autoScrollRaf = requestAnimationFrame(tick);
    } else if (step === 0 && moveSession.autoScrollRaf) {
      cancelAnimationFrame(moveSession.autoScrollRaf);
      moveSession.autoScrollRaf = 0;
    }
  };

  const performLiveMoveReflow = (clientX, clientY, checkAutoScroll = true) => {
    if (!moveSession || !moveSession.started) return;
    moveSession.lastClientX = clientX;
    moveSession.lastClientY = clientY;

    const { fig } = moveSession;
    const { contentLeft, contentTop, contentWidth } = measureEditableContentBox();

    const textBlocks = [...editable.children].filter(
      (el) => el !== fig && !el.classList?.contains('text-image-wrap') && !el.classList?.contains('rn-image-block')
    );

    // Compute wrapped candidate size first (45% if image started > 65%, else preserve user's custom width)
    const wrappedPct = moveSession.origWidthNum > 65 ? 45 : Math.round(moveSession.origWidthNum);
    const wrappedPreviewW = Math.max(48, Math.round(contentWidth * (wrappedPct / 100)));
    const wrappedPreviewH = Math.max(32, Math.round(wrappedPreviewW / moveSession.aspectRatio));
    const candGhostLeft = clientX - wrappedPreviewW * moveSession.grabRatioX;
    const candGhostTop = clientY - wrappedPreviewH * moveSession.grabRatioY;

    let firstTextTop = NaN;
    let lastTextBottom = NaN;
    if (textBlocks.length) {
      const firstBlk = textBlocks[0];
      const lastBlk = textBlocks[textBlocks.length - 1];
      const fRect = firstBlk.getBoundingClientRect();
      const lRect = lastBlk.getBoundingClientRect();
      const figInNormalFlow =
        !fig.classList.contains('is-free-wrap') && fig.dataset.wrap !== 'left' && fig.dataset.wrap !== 'right';
      if (figInNormalFlow && editable.contains(fig)) {
        const figRect = fig.getBoundingClientRect();
        const precedesFirst = Boolean(fig.compareDocumentPosition(firstBlk) & Node.DOCUMENT_POSITION_FOLLOWING);
        const precedesLast = Boolean(fig.compareDocumentPosition(lastBlk) & Node.DOCUMENT_POSITION_FOLLOWING);
        firstTextTop = precedesFirst ? Math.min(fRect.top, figRect.top) : fRect.top;
        lastTextBottom = precedesLast ? Math.max(firstTextTop + 36, lRect.bottom - figRect.height) : lRect.bottom;
      } else {
        firstTextTop = fRect.top;
        lastTextBottom = lRect.bottom;
      }
    }

    const placement = computeContinuousWrapPlacement({
      ghostLeft: candGhostLeft,
      ghostTop: candGhostTop,
      previewW: wrappedPreviewW,
      previewH: wrappedPreviewH,
      clientX,
      contentLeft,
      contentTop,
      contentWidth,
      firstTextTop,
      lastTextBottom,
    });

    const wrapMode = placement.wrap;
    const isWrappedPlacement = placement.mode === 'free' || placement.mode === 'float';
    const livePct = isWrappedPlacement ? wrappedPct : Math.round(moveSession.origWidthNum);
    const previewW = Math.max(48, Math.round(contentWidth * (livePct / 100)));
    const previewH = Math.max(32, Math.round(previewW / moveSession.aspectRatio));
    const ghostLeft = clientX - previewW * moveSession.grabRatioX;
    const ghostTop = clientY - previewH * moveSession.grabRatioY;

    if (moveSession.ghost) {
      moveSession.ghost.style.width = `${previewW}px`;
      moveSession.ghost.style.transform = `translate3d(${ghostLeft.toFixed(1)}px, ${ghostTop.toFixed(1)}px, 0)`;
    }
    if (moveSession.wrapBadge) {
      moveSession.wrapBadge.textContent = placement.badgeLabel || WRAP_PREVIEW_LABELS[wrapMode] || '上下包裹';
      moveSession.wrapBadge.dataset.wrapMode = placement.badgeKey || wrapMode;
    }

    if (!textBlocks.length) {
      applyFigureWrapMode(fig, 'none');
      fig.dataset.width = String(livePct);
      fig.style.width = `${livePct}%`;
      reflowFourSidedWrap(editable);
      moveSession.wrapMode = 'none';
      moveSession.placementMode = 'none';
      moveSession.freeXPct = null;
      moveSession.targetBlock = null;
      moveSession.placeAfter = false;
      moveSession.slotIndex = 0;
      if (checkAutoScroll) updateMoveAutoScroll(clientY);
      return;
    }

    if (placement.mode === 'free') {
      fig.dataset.wrap = wrapMode;
      fig.dataset.width = String(livePct);
      fig.dataset.x = String(placement.xPct);
      fig.classList.add('is-free-wrap');
      reflowFourSidedWrap(editable, {
        pinnedFig: fig,
        pinnedLeftPx: placement.leftPx,
        pinnedTopInContent: placement.yInContent,
      });
      moveSession.wrapMode = wrapMode;
      moveSession.placementMode = 'free';
      moveSession.freeXPct = placement.xPct;
      if (checkAutoScroll) updateMoveAutoScroll(clientY);
      return;
    }

    // Standalone Top/Bottom ('none') or outer edge float above/below text flow
    applyFigureWrapMode(fig, wrapMode, { keepFreeCoords: false });
    fig.dataset.width = String(livePct);
    fig.style.width = `${livePct}%`;
    reflowFourSidedWrap(editable);

    const rects = textBlocks.map((blk) => blk.getBoundingClientRect());
    const blockAnchorY = ghostTop + previewH * 0.5;
    let foundSlot = textBlocks.length;
    for (let i = 0; i < textBlocks.length; i++) {
      if (blockAnchorY < rects[i].top + rects[i].height * 0.5) {
        foundSlot = i;
        break;
      }
    }
    const nextPlaceAfter = foundSlot >= textBlocks.length;
    const targetBlock = nextPlaceAfter ? textBlocks[textBlocks.length - 1] : textBlocks[foundSlot];
    if (targetBlock && editable.contains(targetBlock)) {
      if (nextPlaceAfter) {
        if (targetBlock.nextElementSibling !== fig) {
          targetBlock.after(fig);
        }
      } else if (targetBlock.previousElementSibling !== fig) {
        targetBlock.before(fig);
      }
    }

    moveSession.wrapMode = wrapMode;
    moveSession.placementMode = placement.mode;
    moveSession.freeXPct = null;
    moveSession.slotIndex = foundSlot;
    moveSession.targetBlock = targetBlock;
    moveSession.placeAfter = nextPlaceAfter;

    if (checkAutoScroll) updateMoveAutoScroll(clientY);
  };

  imgActionsPill?.addEventListener('click', (e) => {
    const fig = getHoveredFigure?.() || editable.querySelector('figure.text-image-wrap.is-selected');
    if (!fig) return;
    const wrapBtn = e.target.closest('[data-img-wrap]');
    if (wrapBtn) {
      applyFigureWrapMode(fig, wrapBtn.dataset.imgWrap);
      reflowFourSidedWrap(editable);
      syncWrapButtons(fig);
      emitChange();
      return;
    }
    if (e.target.closest('[data-img-act="delete"]')) {
      fig.remove();
      if (!editable.children.length) editable.innerHTML = '<p><br></p>';
      reflowFourSidedWrap(editable);
      imgActionsPill.classList.add('hidden');
      clearHoveredFigure?.();
      emitChange();
    }
  });

  const onDocPointerDown = (e) => {
    if (!e.target?.closest?.('figure.text-image-wrap') && !imgActionsPill?.contains?.(e.target)) {
      deselectAllFigures();
    }
  };

  const onEditableInput = () => {
    if (editable.querySelector('figure.text-image-wrap.is-selected')) {
      deselectAllFigures();
    }
    if (!isImeComposing && editable.querySelector('figure.text-image-wrap[data-x], figure.text-image-wrap[data-y]')) {
      reflowFourSidedWrap(editable, { preserveSelection: true });
    }
  };

  const onCompositionStart = () => {
    isImeComposing = true;
  };

  const onCompositionEnd = () => {
    isImeComposing = false;
    if (editable.querySelector('figure.text-image-wrap[data-x], figure.text-image-wrap[data-y]')) {
      scheduleFourSidedReflow(true);
    }
  };

  const onMediaLoadCapture = (e) => {
    if (e.target?.tagName === 'IMG' && editable.contains(e.target)) {
      scheduleFourSidedReflow(false);
    }
  };

  const onEditableKeyDown = (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (
      e.key === 'Control' ||
      e.key === 'Meta' ||
      e.key === 'Alt' ||
      e.key === 'Shift' ||
      e.key === 'CapsLock' ||
      e.key === 'Escape'
    ) {
      return;
    }
    if (editable.querySelector('figure.text-image-wrap.is-selected')) {
      deselectAllFigures();
    }
  };

  const onContextMenu = (e) => {
    const fig = e.target.closest('figure.text-image-wrap');
    if (!fig || !editable.contains(fig)) return;
    // Prevent browser context menu; OCR triggers only after holding right-click >= RIGHT_LONG_PRESS_OCR_MS
    e.preventDefault();
    e.stopPropagation();
  };

  const onWheel = (e) => {
    if (!e.ctrlKey) return;
    const fig = e.target.closest('figure.text-image-wrap');
    if (!fig || !editable.contains(fig)) return;
    e.preventDefault();
    e.stopPropagation();
    imgActionsPill?.classList.add('hidden');
    selectFigure(fig);

    const isWrapped = fig.dataset.wrap === 'left' || fig.dataset.wrap === 'right';
    const maxPct = isWrapped ? 65 : 100;
    if (!wheelPinchState || wheelPinchState.fig !== fig) {
      clearWheelPinchState(false);
      const { startPct } = measureFigureResizeContext(fig);
      wheelPinchState = {
        fig,
        floatPct: Math.max(20, Math.min(maxPct, startPct)),
        timer: null,
      };
    }
    const rawDy = e.deltaMode === 1 ? e.deltaY * 18 : e.deltaMode === 2 ? e.deltaY * 120 : e.deltaY;
    const clampedDy = Math.max(-60, Math.min(60, rawDy));
    const nextRaw = Math.max(20, Math.min(maxPct, wheelPinchState.floatPct - clampedDy * 0.35));
    wheelPinchState.floatPct = nextRaw;
    const pct = Math.round(nextRaw);
    fig.dataset.width = String(pct);
    fig.style.width = `${nextRaw.toFixed(2)}%`;
    if (hasFreeWrapCoords(fig)) {
      if (fig.hasAttribute('data-x')) {
        fig.dataset.x = String(Math.max(0, Math.min(100 - pct, Number(fig.dataset.x) || 0)));
      }
      reflowFourSidedWrap(editable);
    }
    fig.classList.add('is-resizing');
    ensureResizeBadge(fig, pct);
    if (wheelPinchState.timer) clearTimeout(wheelPinchState.timer);
    wheelPinchState.timer = setTimeout(() => {
      clearWheelPinchState(true);
    }, 350);
  };

  const onGestureStart = (e) => {
    const fig = e.target.closest?.('figure.text-image-wrap');
    if (!fig || !editable.contains(fig)) return;
    e.preventDefault();
    imgActionsPill?.classList.add('hidden');
    selectFigure(fig);
    const { startPct, initW } = measureFigureResizeContext(fig);
    fig.classList.add('is-resizing');
    ensureResizeBadge(fig, initW);
    gesturePinchState = { fig, startPct, lastPct: initW };
  };

  const onGestureChange = (e) => {
    if (!gesturePinchState) return;
    e.preventDefault();
    const { fig, startPct } = gesturePinchState;
    const isWrapped = fig.dataset.wrap === 'left' || fig.dataset.wrap === 'right';
    const rawPct = computePinchImageWidthPct(startPct, e.scale || 1, isWrapped);
    const pct = Math.round(rawPct);
    gesturePinchState.lastPct = pct;
    fig.dataset.width = String(pct);
    fig.style.width = `${rawPct.toFixed(2)}%`;
    ensureResizeBadge(fig, pct);
  };

  const onGestureEnd = () => {
    if (!gesturePinchState) return;
    const { fig, lastPct } = gesturePinchState;
    gesturePinchState = null;
    fig.dataset.width = String(lastPct);
    fig.style.width = `${lastPct}%`;
    fig.classList.remove('is-resizing');
    fig.querySelector('.text-img-size-badge')?.remove();
    emitChange({ immediateHistory: false });
  };

  const startRightClickLongPress = (fig, e) => {
    e.preventDefault();
    e.stopPropagation();
    pendingSelectSession = null;
    cancelRightLongPress();
    cancelTouchLongPress();
    cancelResizeSession(true);
    cleanupMoveSession(true);
    imgActionsPill?.classList.add('hidden');
    selectFigure(fig);
    fig.classList.add('is-ocr-holding');
    const sx = e.clientX;
    const sy = e.clientY;
    const pid = e.pointerId;
    rightLongPress = {
      pointerId: pid,
      fig,
      startX: sx,
      startY: sy,
      timer: setTimeout(() => {
        rightLongPress = null;
        fig.classList.remove('is-ocr-holding');
        suppressImgClickUntil = Date.now() + 400;
        imgActionsPill?.classList.add('hidden');
        selectFigure(fig);
        onContextOcrFigure?.(fig, { left: sx, right: sx, top: sy, bottom: sy });
      }, RIGHT_LONG_PRESS_OCR_MS),
    };
  };

  const startEdgeResizeSession = (fig, edge, rh, e) => {
    e.preventDefault();
    if (rh) e.stopPropagation();
    pendingSelectSession = null;
    cancelTouchLongPress();
    cancelRightLongPress();
    cleanupMoveSession(false);
    selectFigure(fig);
    if (rh) {
      try {
        rh.setPointerCapture?.(e.pointerId);
      } catch (_) {}
    }
    const { contentWidth, aspectRatio, isWrapped, isCentered, startPct, initW } = measureFigureResizeContext(fig);
    const isFree = hasFreeWrapCoords(fig);
    const startXPct = isFree ? Math.max(0, Math.min(100 - startPct, Number(fig.dataset.x) || 0)) : null;
    fig.style.cursor = resizeCursorForEdge(edge);
    resizeSession = {
      fig,
      handle: rh || fig,
      fromHandle: Boolean(rh),
      edge,
      pointerId: e.pointerId,
      badge: null,
      downX: e.clientX,
      downY: e.clientY,
      anchorX: e.clientX,
      anchorY: e.clientY,
      started: false,
      startPct,
      startXPct,
      isFree,
      lastPct: initW,
      hostWidth: contentWidth,
      aspectRatio,
      isWrapped: isWrapped || isFree,
      isCentered: !isWrapped && !isFree,
      dir: fig.dataset.wrap === 'right' ? -1 : 1,
    };
  };

  const startTouchLongPressTimer = (fig, sx, sy, pid) => {
    cancelTouchLongPress();
    touchLongPress = {
      pointerId: pid,
      fig,
      startX: sx,
      startY: sy,
      timer: setTimeout(() => {
        touchLongPress = null;
        pendingSelectSession = null;
        fig.classList.remove('is-ocr-holding');
        if (moveSession && !moveSession.started) cleanupMoveSession(false);
        if (resizeSession && !resizeSession.started) cancelResizeSession(false);
        suppressImgClickUntil = Date.now() + 400;
        imgActionsPill?.classList.add('hidden');
        selectFigure(fig);
        onContextOcrFigure?.(fig, { left: sx, right: sx, top: sy, bottom: sy });
      }, TOUCH_LONG_PRESS_OCR_MS),
    };
  };

  const onPointerDown = (e) => {
    const rh = e.target.closest?.('.text-img-resize-handle');
    const fig = (rh || e.target)?.closest?.('figure.text-image-wrap');
    if (!fig || !editable.contains(fig)) return;
    const isSelected = fig.classList.contains('is-selected');

    // Desktop right-click (or macOS Ctrl + left-click) long-press OCR (works selected or unselected)
    if (e.pointerType !== 'touch' && (e.button === 2 || (e.button === 0 && e.ctrlKey))) {
      startRightClickLongPress(fig, e);
      return;
    }

    if (e.pointerType === 'touch') {
      activeTouches.set(e.pointerId, { clientX: e.clientX, clientY: e.clientY, fig });
      if (activeTouches.size >= 2) {
        pendingSelectSession = null;
        cancelTouchLongPress();
        cancelResizeSession(true);
        cleanupMoveSession(true);
        const pts = [...activeTouches.values()];
        const pinchFig = pts[0].fig;
        selectFigure(pinchFig);
        imgActionsPill?.classList.add('hidden');
        const startDist = Math.max(24, Math.hypot(pts[1].clientX - pts[0].clientX, pts[1].clientY - pts[0].clientY));
        const { startPct, initW } = measureFigureResizeContext(pinchFig);
        pinchFig.classList.add('is-resizing');
        touchPinchSession = {
          fig: pinchFig,
          startDist,
          startPct,
          lastPct: initW,
          badge: ensureResizeBadge(pinchFig, initW),
        };
        e.preventDefault();
        return;
      }

      const sx = e.clientX;
      const sy = e.clientY;
      const pid = e.pointerId;

      // Unselected touch: pass 1-finger swipe through to native .text-editor-scroll pan-y; tap selects; stationary hold triggers OCR
      if (!isSelected) {
        cancelResizeSession(false);
        cleanupMoveSession(false);
        pendingSelectSession = {
          fig,
          pointerId: pid,
          pointerType: 'touch',
          downX: sx,
          downY: sy,
          exceeded: false,
        };
        startTouchLongPressTimer(fig, sx, sy, pid);
        return;
      }

      if (rh) {
        startEdgeResizeSession(fig, rh.dataset.edge || 'se', rh, e);
        return;
      }

      pendingSelectSession = null;
      preparePendingMoveSession(fig, sx, sy, pid, 'touch', true);
      startTouchLongPressTimer(fig, sx, sy, pid);
      return;
    }

    if (e.button !== 0) return;

    // Unselected mouse left-down: click-to-select candidate only (never starts moveSession or resizeSession)
    if (!isSelected) {
      e.preventDefault();
      cancelRightLongPress();
      cancelResizeSession(false);
      cleanupMoveSession(false);
      pendingSelectSession = {
        fig,
        pointerId: e.pointerId,
        pointerType: e.pointerType || 'mouse',
        downX: e.clientX,
        downY: e.clientY,
        exceeded: false,
      };
      return;
    }

    const detectedEdge = rh?.dataset?.edge || detectFigureResizeEdge(fig.getBoundingClientRect(), e.clientX, e.clientY);
    if (detectedEdge) {
      startEdgeResizeSession(fig, detectedEdge, rh, e);
      return;
    }

    // Selected mouse left-down inside image interior -> 2D live move & wrap after >= IMAGE_MOVE_DEADZONE_PX (10px)
    e.preventDefault();
    pendingSelectSession = null;
    cancelRightLongPress();
    selectFigure(fig);
    preparePendingMoveSession(fig, e.clientX, e.clientY, e.pointerId, e.pointerType || 'mouse', true);
  };

  const onPointerMove = (e) => {
    if (rightLongPress) {
      if (e.pointerId === undefined || rightLongPress.pointerId === undefined || e.pointerId === rightLongPress.pointerId) {
        if (Math.hypot(e.clientX - rightLongPress.startX, e.clientY - rightLongPress.startY) > 10) {
          cancelRightLongPress();
        }
      }
    }

    if (e.pointerType === 'touch' && activeTouches.has(e.pointerId)) {
      const rec = activeTouches.get(e.pointerId);
      rec.clientX = e.clientX;
      rec.clientY = e.clientY;
      if (touchLongPress && touchLongPress.pointerId === e.pointerId) {
        if (Math.hypot(e.clientX - touchLongPress.startX, e.clientY - touchLongPress.startY) >= 10) {
          cancelTouchLongPress();
        }
      }
      if (touchPinchSession && activeTouches.size >= 2) {
        e.preventDefault();
        const pts = [...activeTouches.values()];
        const dist = Math.max(12, Math.hypot(pts[1].clientX - pts[0].clientX, pts[1].clientY - pts[0].clientY));
        const { fig, startDist, startPct } = touchPinchSession;
        const isWrapped = fig.dataset.wrap === 'left' || fig.dataset.wrap === 'right';
        const rawPct = computePinchImageWidthPct(startPct, dist / startDist, isWrapped);
        const pct = Math.round(rawPct);
        touchPinchSession.lastPct = pct;
        fig.dataset.width = String(pct);
        fig.style.width = `${rawPct.toFixed(2)}%`;
        if (touchPinchSession.badge) touchPinchSession.badge.textContent = `${pct}%`;
        return;
      }
    }

    if (pendingSelectSession) {
      if (
        e.pointerId === undefined ||
        pendingSelectSession.pointerId === undefined ||
        e.pointerId === pendingSelectSession.pointerId
      ) {
        const dist = Math.hypot(e.clientX - pendingSelectSession.downX, e.clientY - pendingSelectSession.downY);
        const maxTapMove = pendingSelectSession.pointerType === 'touch' ? 10 : 12;
        if (pendingSelectSession.pointerType === 'touch' ? dist >= maxTapMove : dist > maxTapMove) {
          pendingSelectSession.exceeded = true;
        }
      }
      return;
    }

    if (resizeSession) {
      if (
        e.pointerId !== undefined &&
        resizeSession.pointerId !== undefined &&
        e.pointerId !== resizeSession.pointerId
      ) {
        return;
      }
      if (!resizeSession.started) {
        const dist = Math.hypot(e.clientX - resizeSession.downX, e.clientY - resizeSession.downY);
        if (dist < IMAGE_DRAG_DEADZONE_PX) return;
        cancelTouchLongPress();
        resizeSession.started = true;
        resizeSession.anchorX = e.clientX;
        resizeSession.anchorY = e.clientY;
        try {
          resizeSession.handle?.setPointerCapture?.(resizeSession.pointerId);
        } catch (_) {}
        resizeSession.badge = ensureResizeBadge(resizeSession.fig, resizeSession.lastPct);
        resizeSession.fig.classList.add('is-resizing');
        imgActionsPill?.classList.add('hidden');
      }
      e.preventDefault();
      const dx = e.clientX - resizeSession.anchorX;
      const dy = e.clientY - resizeSession.anchorY;
      const rawPct = computeEdgeDragImageResizePct({
        startPct: resizeSession.startPct,
        dxPx: dx,
        dyPx: dy,
        hostWidthPx: resizeSession.hostWidth,
        aspectRatio: resizeSession.aspectRatio,
        edge: resizeSession.edge,
        isCentered: resizeSession.isCentered,
        isWrapped: resizeSession.isWrapped,
      });
      const pct = Math.round(rawPct);
      resizeSession.lastPct = pct;
      resizeSession.fig.dataset.width = String(pct);
      resizeSession.fig.style.width = `${rawPct.toFixed(2)}%`;
      if (resizeSession.isFree && resizeSession.startXPct !== null) {
        const rightAnchor = resizeSession.startXPct + resizeSession.startPct;
        const nextX = resizeSession.edge.includes('w')
          ? Math.max(0, Math.min(100 - rawPct, rightAnchor - rawPct))
          : Math.max(0, Math.min(100 - rawPct, resizeSession.startXPct));
        resizeSession.fig.dataset.x = String(Number(nextX.toFixed(1)));
        reflowFourSidedWrap(editable);
      }
      if (resizeSession.badge) resizeSession.badge.textContent = `${pct}%`;
      return;
    }

    if (moveSession) {
      if (
        e.pointerId !== undefined &&
        moveSession.pointerId !== undefined &&
        e.pointerId !== moveSession.pointerId
      ) {
        return;
      }
      if (!moveSession.started) {
        const dist = Math.hypot(e.clientX - moveSession.downX, e.clientY - moveSession.downY);
        const deadzone = moveSession.pointerType === 'touch' ? TOUCH_MOVE_DEADZONE_PX : IMAGE_MOVE_DEADZONE_PX;
        if (dist < deadzone) return;
        cancelTouchLongPress();
        cancelRightLongPress();
        activateMoveSession();
      }
      e.preventDefault();
      performLiveMoveReflow(e.clientX, e.clientY, true);
      return;
    }

    // Idle hover over figure: unselected -> pointer cursor; selected -> directional resize or grab cursor
    if (e.pointerType !== 'touch' && !rightLongPress) {
      const hoverRh = e.target?.closest?.('.text-img-resize-handle');
      const hoverFig = (hoverRh || e.target)?.closest?.('figure.text-image-wrap');
      if (lastHoverCursorFig && lastHoverCursorFig !== hoverFig) {
        clearHoverEdgeCursor(lastHoverCursorFig);
      }
      if (hoverFig && editable.contains(hoverFig)) {
        updateHoverCursorForFigure(hoverFig, e.clientX, e.clientY, hoverRh);
      }
    }
  };

  const onPointerUp = (e) => {
    if (rightLongPress) {
      if (!e || e.pointerId === undefined || rightLongPress.pointerId === undefined || e.pointerId === rightLongPress.pointerId) {
        cancelRightLongPress();
      }
    }

    if (e && e.pointerType === 'touch') {
      if (touchLongPress && touchLongPress.pointerId === e.pointerId) {
        cancelTouchLongPress();
      }
      activeTouches.delete(e.pointerId);
      if (touchPinchSession && activeTouches.size < 2) {
        const ps = touchPinchSession;
        touchPinchSession = null;
        ps.fig.dataset.width = String(ps.lastPct);
        ps.fig.style.width = `${ps.lastPct}%`;
        ps.fig.classList.remove('is-resizing');
        ps.badge?.remove();
        suppressImgClickUntil = Date.now() + 280;
        emitChange({ immediateHistory: false });
        return;
      }
    }

    if (pendingSelectSession) {
      if (
        e &&
        e.pointerId !== undefined &&
        pendingSelectSession.pointerId !== undefined &&
        e.pointerId !== pendingSelectSession.pointerId
      ) {
        return;
      }
      const sess = pendingSelectSession;
      pendingSelectSession = null;
      const dist = e ? Math.hypot(e.clientX - sess.downX, e.clientY - sess.downY) : 0;
      const isTouch = sess.pointerType === 'touch';
      const withinTap = !sess.exceeded && (isTouch ? dist < 10 : dist <= 12);
      if (withinTap && editable.contains(sess.fig)) {
        if (isTouch) suppressImgClickUntil = Date.now() + 320;
        selectFigure(sess.fig);
        onSelectFigure?.(sess.fig);
        if (!isTouch && e) {
          updateHoverCursorForFigure(sess.fig, e.clientX, e.clientY);
        }
      } else {
        suppressImgClickUntil = Date.now() + 320;
      }
      return;
    }

    if (resizeSession) {
      if (e && e.pointerId !== undefined && resizeSession.pointerId !== undefined && e.pointerId !== resizeSession.pointerId) {
        return;
      }
      const session = resizeSession;
      resizeSession = null;
      try {
        session.handle?.releasePointerCapture?.(session.pointerId);
      } catch (_) {}
      if (session.started) {
        if (Number.isFinite(session.lastPct)) {
          session.fig.dataset.width = String(session.lastPct);
          session.fig.style.width = `${session.lastPct}%`;
          if (session.isFree && session.fig.hasAttribute('data-x')) {
            session.fig.dataset.x = String(
              Math.max(0, Math.min(100 - session.lastPct, Number(Number(session.fig.dataset.x).toFixed(1))))
            );
          }
        }
        session.fig.classList.remove('is-resizing');
        session.fig.style.cursor = '';
        session.badge?.remove();
        if (session.isFree) reflowFourSidedWrap(editable);
        suppressImgClickUntil = Date.now() + 280;
        selectFigure(session.fig);
        onSelectFigure?.(session.fig);
        emitChange();
      } else {
        session.fig.style.cursor = '';
        selectFigure(session.fig);
        onSelectFigure?.(session.fig);
      }
      return;
    }

    if (moveSession) {
      if (e && e.pointerId !== undefined && moveSession.pointerId !== undefined && e.pointerId !== moveSession.pointerId) {
        return;
      }
      const prev = cleanupMoveSession(false);
      if (prev && prev.started && prev.moved) {
        suppressImgClickUntil = Date.now() + 280;
        const { fig, wrapMode, origWidthNum, placementMode, freeXPct } = prev;
        const isWrappedDrop = placementMode === 'free' || wrapMode === 'left' || wrapMode === 'right';
        const finalPct = isWrappedDrop && origWidthNum > 65 ? 45 : Math.round(origWidthNum);
        if (placementMode === 'free') {
          const effX = Math.max(0, Math.min(100 - finalPct, Number(freeXPct) || 0));
          const effY = Math.max(0, Math.round(Number(fig.dataset.y) || 0));
          const isTopLeftEdge = effY <= 4 && effX <= 0.5;
          const isTopRightEdge = effY <= 4 && Math.abs(effX - (100 - finalPct)) <= 0.5;
          if (isTopLeftEdge) {
            applyFigureWrapMode(fig, 'left', { keepFreeCoords: false });
          } else if (isTopRightEdge) {
            applyFigureWrapMode(fig, 'right', { keepFreeCoords: false });
          } else {
            applyFigureWrapMode(fig, wrapMode, { keepFreeCoords: true });
            fig.dataset.x = String(Number(effX.toFixed(1)));
            fig.dataset.y = String(effY);
            fig.classList.add('is-free-wrap');
          }
        } else {
          applyFigureWrapMode(fig, wrapMode, { keepFreeCoords: false });
        }
        fig.dataset.width = String(finalPct);
        fig.style.width = `${finalPct}%`;
        if (!hasFreeWrapCoords(fig) && editable.lastElementChild === fig) {
          const p = document.createElement('p');
          p.innerHTML = '<br>';
          fig.after(p);
        }
        reflowFourSidedWrap(editable);
        selectFigure(fig);
        syncWrapButtons(fig);
        onSelectFigure?.(fig);
        emitChange();
      } else if (prev?.fig) {
        const dist = e ? Math.hypot(e.clientX - prev.downX, e.clientY - prev.downY) : 0;
        if (prev.pointerType === 'touch' && prev.wasAlreadySelected && dist < TOUCH_MOVE_DEADZONE_PX) {
          suppressImgClickUntil = Date.now() + 320;
          selectFigure(prev.fig);
          onPreviewFigure?.(prev.fig);
        } else {
          selectFigure(prev.fig);
          onSelectFigure?.(prev.fig);
        }
      }
    }
  };

  const onPointerCancel = (e) => {
    pendingSelectSession = null;
    cancelRightLongPress();
    if (e && e.pointerType === 'touch') {
      cancelTouchLongPress();
      activeTouches.delete(e.pointerId);
      if (touchPinchSession) {
        const ps = touchPinchSession;
        touchPinchSession = null;
        const origW = Math.round(ps.startPct);
        ps.fig.dataset.width = String(origW);
        ps.fig.style.width = `${origW}%`;
        ps.fig.classList.remove('is-resizing');
        ps.badge?.remove();
      }
    }
    if (resizeSession) cancelResizeSession(true);
    if (moveSession) cleanupMoveSession(true);
  };

  const onWindowBlur = () => {
    cancelRightLongPress();
    cancelTouchLongPress();
  };

  const onKeyDown = (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === 'Escape') {
      if ((moveSession && moveSession.started) || (resizeSession && resizeSession.started)) {
        e.preventDefault();
        e.stopImmediatePropagation();
        cancelRightLongPress();
        cancelTouchLongPress();
        if (moveSession) cleanupMoveSession(true);
        if (resizeSession) cancelResizeSession(true);
      }
    }
  };

  const onDragStart = (e) => {
    if (e.target.closest?.('figure.text-image-wrap')) {
      e.preventDefault();
    }
  };

  let editableResizeObserver = null;
  let lastObservedWidth = 0;
  if (typeof ResizeObserver === 'function') {
    editableResizeObserver = new ResizeObserver((entries) => {
      const w = Math.round(entries[0]?.contentRect?.width || editable.clientWidth || 0);
      if (w > 0 && Math.abs(w - lastObservedWidth) >= 2) {
        lastObservedWidth = w;
        if (editable.querySelector('figure.text-image-wrap[data-x], figure.text-image-wrap[data-y]')) {
          scheduleFourSidedReflow(false);
        }
      }
    });
    editableResizeObserver.observe(editable);
  }

  document.addEventListener('pointerdown', onDocPointerDown, true);
  editable.addEventListener('pointerdown', onPointerDown);
  editable.addEventListener('input', onEditableInput);
  editable.addEventListener('compositionstart', onCompositionStart);
  editable.addEventListener('compositionend', onCompositionEnd);
  editable.addEventListener('load', onMediaLoadCapture, true);
  editable.addEventListener('keydown', onEditableKeyDown);
  editable.addEventListener('contextmenu', onContextMenu);
  editable.addEventListener('wheel', onWheel, { passive: false });
  editable.addEventListener('gesturestart', onGestureStart);
  editable.addEventListener('gesturechange', onGestureChange);
  editable.addEventListener('gestureend', onGestureEnd);
  editable.addEventListener('dragstart', onDragStart);
  window.addEventListener('pointermove', onPointerMove);
  window.addEventListener('pointerup', onPointerUp);
  window.addEventListener('pointercancel', onPointerCancel);
  window.addEventListener('blur', onWindowBlur);
  window.addEventListener('keydown', onKeyDown, true);

  return {
    selectFigure,
    clearSelectedFigures,
    syncWrapButtons,
    refreshWrapLayout: () => reflowFourSidedWrap(editable),
    isInteracting: () =>
      Boolean(
        (moveSession && moveSession.started) ||
          (resizeSession && resizeSession.started) ||
          touchPinchSession ||
          rightLongPress
      ),
    shouldSuppressImageClick: () => Date.now() < suppressImgClickUntil,
    destroy() {
      if (reflowRaf) {
        cancelAnimationFrame(reflowRaf);
        reflowRaf = 0;
      }
      editableResizeObserver?.disconnect();
      editableResizeObserver = null;
      pendingSelectSession = null;
      cancelRightLongPress();
      cancelTouchLongPress();
      clearWheelPinchState(false);
      cancelResizeSession(false);
      cleanupMoveSession(false);
      clearHoverEdgeCursor(lastHoverCursorFig);
      activeTouches.clear();
      document.removeEventListener('pointerdown', onDocPointerDown, true);
      editable.removeEventListener('pointerdown', onPointerDown);
      editable.removeEventListener('input', onEditableInput);
      editable.removeEventListener('compositionstart', onCompositionStart);
      editable.removeEventListener('compositionend', onCompositionEnd);
      editable.removeEventListener('load', onMediaLoadCapture, true);
      editable.removeEventListener('keydown', onEditableKeyDown);
      editable.removeEventListener('contextmenu', onContextMenu);
      editable.removeEventListener('wheel', onWheel);
      editable.removeEventListener('gesturestart', onGestureStart);
      editable.removeEventListener('gesturechange', onGestureChange);
      editable.removeEventListener('gestureend', onGestureEnd);
      editable.removeEventListener('dragstart', onDragStart);
      window.removeEventListener('pointermove', onPointerMove);
      window.removeEventListener('pointerup', onPointerUp);
      window.removeEventListener('pointercancel', onPointerCancel);
      window.removeEventListener('blur', onWindowBlur);
      window.removeEventListener('keydown', onKeyDown, true);
    },
  };
}
export function bindMediaAndTableController({
  wrap,
  scrollArea,
  editable,
  imgActionsPill,
  getHoveredFigure,
  clearHoveredFigure,
  onSelectFigure,
  onPreviewFigure,
  onContextOcrFigure,
  emitChange,
  restoreEditableRange,
  captureEditableRange,
}) {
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

  const imageLayoutCtrl = bindImageLayoutController({
    editable,
    scrollArea,
    imgActionsPill,
    getHoveredFigure,
    clearHoveredFigure,
    onSelectFigure,
    onPreviewFigure,
    onContextOcrFigure,
    emitChange,
  });

  return {
    insertTableAtCursor,
    updateTableBar,
    hideTableBar: () => tableBar.classList.add('hidden'),
    selectFigure: imageLayoutCtrl.selectFigure,
    clearSelectedFigures: imageLayoutCtrl.clearSelectedFigures,
    syncWrapButtons: imageLayoutCtrl.syncWrapButtons,
    refreshWrapLayout: imageLayoutCtrl.refreshWrapLayout,
    isInteracting: imageLayoutCtrl.isInteracting,
    shouldSuppressImageClick: imageLayoutCtrl.shouldSuppressImageClick,
    destroy() {
      editable.removeEventListener('keydown', onTableKeyDown);
      imageLayoutCtrl.destroy();
      tableBar.remove();
    },
  };
}
