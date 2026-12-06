/**
 * 润记 (RunNote) — 锁定预览与演示标注模块
 * 进入预览后锁定笔记只读展示，支持画笔、荧光笔、激光笔、橡皮、撤销、清屏等即时讲解标注（退出自动清空，不污染原笔记）。
 */

import api from './bridge.js';
import icons from './icons.js';

const PRESENTER_EDITOR_MODULES = {
  text: './editors/text-editor.js',
  sketch: './editors/sketch-editor.js',
  mindmap: './editors/mindmap-editor.js',
  topology: './editors/topology-editor.js',
  voice: './editors/voice-editor.js',
};

const PEN_COLORS = [
  { key: 'red', hex: '#D94B4B' },
  { key: 'amber', hex: '#E08A2E' },
  { key: 'jade', hex: '#4B8B78' },
  { key: 'blue', hex: '#3B7DD8' },
  { key: 'ink', hex: '#232B27' },
];

export const PRESENTER_ICON_SVG =
  '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><rect x="2.5" y="3.5" width="19" height="14" rx="2.5"/><path d="M10 8.2L15.2 10.5L10 12.8V8.2Z"/><path d="M8 20.5H16"/><path d="M12 17.5V20.5"/></svg>';

let activePresenterCleanup = null;

export function closeNotePresenter() {
  if (typeof activePresenterCleanup === 'function') {
    const fn = activePresenterCleanup;
    activePresenterCleanup = null;
    try {
      fn();
    } catch {}
  }
}

export async function openNotePresenter({ state, flushPendingSave, closePopovers, closeModals, escapeHtml, notify }) {
  if (!state?.activeNote) return;
  closePopovers?.();
  closeModals?.();
  closeNotePresenter();

  if (typeof flushPendingSave === 'function') {
    const ok = await flushPendingSave();
    if (!ok || !state.activeNote) return;
  }

  const noteSnap = structuredClone(state.activeNote);
  const noteType = PRESENTER_EDITOR_MODULES[noteSnap.type] ? noteSnap.type : 'text';
  let closed = false;
  let editorInst = null;

  const backdrop = document.createElement('div');
  backdrop.className = 'note-presenter-backdrop';
  backdrop.innerHTML = `
    <div class="note-presenter-shell" role="dialog" aria-modal="true" aria-label="笔记预览">
      <header class="note-presenter-head">
        <div class="note-presenter-title">${escapeHtml(noteSnap.title || '无标题笔记')}</div>
        <button type="button" class="btn btn-soft btn-sm" data-p-act="exit">退出</button>
      </header>
      <div class="note-presenter-body">
        <div id="presenter-stage" class="history-preview-stage presenter-stage-host"></div>
        <canvas id="presenter-ink-canvas" class="presenter-ink-canvas"></canvas>
      </div>
      <div class="presenter-dock">
        <div class="presenter-tool-group">
          <button type="button" class="presenter-btn" data-p-tool="browse">浏览</button>
          <button type="button" class="presenter-btn active" data-p-tool="pen">画笔</button>
          <button type="button" class="presenter-btn" data-p-tool="highlighter">荧光笔</button>
          <button type="button" class="presenter-btn" data-p-tool="laser">激光笔</button>
          <button type="button" class="presenter-btn" data-p-tool="eraser">橡皮</button>
        </div>
        <div class="presenter-color-group">
          ${PEN_COLORS.map(
            (c, i) =>
              `<button type="button" class="presenter-color-dot${i === 0 ? ' active' : ''}" data-p-color="${c.hex}" style="background:${c.hex};" aria-label="${c.key}"></button>`
          ).join('')}
        </div>
        <div class="presenter-tool-group">
          <button type="button" class="presenter-btn" data-p-act="undo">撤销</button>
          <button type="button" class="presenter-btn" data-p-act="clear">清屏</button>
          <button type="button" class="presenter-btn primary" data-p-act="exit">退出</button>
        </div>
      </div>
    </div>
  `;
  document.body.appendChild(backdrop);

  const stageEl = backdrop.querySelector('#presenter-stage');
  const canvas = backdrop.querySelector('#presenter-ink-canvas');
  const ctx2d = canvas.getContext('2d');

  let activeTool = 'pen'; // 'browse' | 'pen' | 'highlighter' | 'laser' | 'eraser'
  let activeColor = PEN_COLORS[0].hex;
  const strokes = []; // { kind: 'pen'|'highlighter', color, width, points: [{x, y}] } (y includes scrollY for text)
  let currentStroke = null;
  let laserPoints = []; // { x, y, t }
  let rafId = null;
  let drawing = false;
  let erasedInGesture = false;
  let textScroller = null;
  let sketchCanvas = null;

  const getScrollY = () => (textScroller ? textScroller.scrollTop : 0);

  const syncCanvasSize = () => {
    if (!canvas.isConnected) return;
    const rect = canvas.parentElement.getBoundingClientRect();
    const dpr = Math.max(1, window.devicePixelRatio || 1);
    const w = Math.max(1, Math.floor(rect.width));
    const h = Math.max(1, Math.floor(rect.height));
    if (canvas.width !== Math.floor(w * dpr) || canvas.height !== Math.floor(h * dpr)) {
      canvas.width = Math.floor(w * dpr);
      canvas.height = Math.floor(h * dpr);
    }
    ctx2d.setTransform(dpr, 0, 0, dpr, 0, 0);
    renderInk();
  };

  const drawSmoothPath = (pts, offsetY = 0) => {
    if (!pts.length) return;
    ctx2d.beginPath();
    ctx2d.moveTo(pts[0].x, pts[0].y - offsetY);
    if (pts.length === 1) {
      ctx2d.lineTo(pts[0].x + 0.1, pts[0].y - offsetY + 0.1);
    } else {
      for (let i = 1; i < pts.length - 1; i++) {
        const mx = (pts[i].x + pts[i + 1].x) * 0.5;
        const my = (pts[i].y + pts[i + 1].y) * 0.5 - offsetY;
        ctx2d.quadraticCurveTo(pts[i].x, pts[i].y - offsetY, mx, my);
      }
      const last = pts[pts.length - 1];
      ctx2d.lineTo(last.x, last.y - offsetY);
    }
    ctx2d.stroke();
  };

  const renderInk = () => {
    if (!canvas.isConnected) return;
    const rect = canvas.getBoundingClientRect();
    ctx2d.clearRect(0, 0, rect.width, rect.height);
    const scrollY = getScrollY();

    const allStrokes = currentStroke ? [...strokes, currentStroke] : strokes;
    for (const s of allStrokes) {
      ctx2d.save();
      ctx2d.lineCap = 'round';
      ctx2d.lineJoin = 'round';
      ctx2d.strokeStyle = s.color;
      ctx2d.lineWidth = s.width;
      ctx2d.globalAlpha = s.kind === 'highlighter' ? 0.36 : 0.96;
      drawSmoothPath(s.points, scrollY);
      ctx2d.restore();
    }

    const now = performance.now();
    laserPoints = laserPoints.filter((p) => now - p.t < 820);
    if (laserPoints.length > 0) {
      for (let i = 1; i < laserPoints.length; i++) {
        const p0 = laserPoints[i - 1];
        const p1 = laserPoints[i];
        const age = (now - p1.t) / 820;
        const alpha = Math.max(0, 1 - age);
        ctx2d.save();
        ctx2d.lineCap = 'round';
        ctx2d.strokeStyle = '#FF3B30';
        ctx2d.globalAlpha = alpha * 0.85;
        ctx2d.lineWidth = 5 * (1 - age * 0.45);
        ctx2d.shadowColor = '#FF3B30';
        ctx2d.shadowBlur = 10;
        ctx2d.beginPath();
        ctx2d.moveTo(p0.x, p0.y);
        ctx2d.lineTo(p1.x, p1.y);
        ctx2d.stroke();
        ctx2d.restore();
      }
      const tip = laserPoints[laserPoints.length - 1];
      const tipAge = (now - tip.t) / 820;
      if (tipAge < 0.85) {
        ctx2d.save();
        ctx2d.fillStyle = '#FF3B30';
        ctx2d.shadowColor = '#FF3B30';
        ctx2d.shadowBlur = 14;
        ctx2d.globalAlpha = Math.max(0, 1 - tipAge);
        ctx2d.beginPath();
        ctx2d.arc(tip.x, tip.y, 5.5, 0, Math.PI * 2);
        ctx2d.fill();
        ctx2d.restore();
      }
      if (!rafId) {
        rafId = requestAnimationFrame(() => {
          rafId = null;
          renderInk();
        });
      }
    }
  };

  const distToSegSq = (px, py, ax, ay, bx, by) => {
    const vx = bx - ax;
    const vy = by - ay;
    const lenSq = vx * vx + vy * vy;
    if (lenSq <= 1e-6) return (px - ax) ** 2 + (py - ay) ** 2;
    const t = Math.max(0, Math.min(1, ((px - ax) * vx + (py - ay) * vy) / lenSq));
    return (px - (ax + t * vx)) ** 2 + (py - (ay + t * vy)) ** 2;
  };

  const eraseAt = (x, yWithScroll) => {
    const before = strokes.length;
    for (let i = strokes.length - 1; i >= 0; i--) {
      const s = strokes[i];
      const pts = s.points || [];
      if (!pts.length) continue;
      const rSq = ((s.width || 4) * 0.5 + 18) ** 2;
      let hit = false;
      if (pts.length === 1) {
        hit = (pts[0].x - x) ** 2 + (pts[0].y - yWithScroll) ** 2 <= rSq;
      } else {
        for (let j = 0; j < pts.length - 1; j++) {
          if (distToSegSq(x, yWithScroll, pts[j].x, pts[j].y, pts[j + 1].x, pts[j + 1].y) <= rSq) {
            hit = true;
            break;
          }
        }
      }
      if (hit) strokes.splice(i, 1);
    }
    if (strokes.length !== before) {
      erasedInGesture = true;
      renderInk();
    }
  };

  const syncToolUi = () => {
    backdrop.querySelectorAll('[data-p-tool]').forEach((b) => {
      b.classList.toggle('active', b.dataset.pTool === activeTool);
    });
    backdrop.querySelectorAll('[data-p-color]').forEach((b) => {
      b.classList.toggle('active', b.dataset.pColor === activeColor);
    });
    canvas.style.pointerEvents = activeTool === 'browse' ? 'none' : 'auto';
    canvas.style.cursor = activeTool === 'eraser' ? 'cell' : activeTool === 'browse' ? 'default' : 'crosshair';
  };

  let pointerDownPos = null;

  const onCanvasPointerDown = (e) => {
    if (
      activeTool === 'browse' ||
      e.button !== 0 ||
      document.querySelector('.doc-modal-backdrop') ||
      e.target?.closest?.('.doc-modal-backdrop')
    ) {
      return;
    }
    e.preventDefault();
    pointerDownPos = { clientX: e.clientX, clientY: e.clientY };
    drawing = true;
    erasedInGesture = false;
    canvas.setPointerCapture?.(e.pointerId);
    const rect = canvas.getBoundingClientRect();
    const x = e.clientX - rect.left;
    const y = e.clientY - rect.top;
    const docY = y + getScrollY();

    if (activeTool === 'eraser') {
      eraseAt(x, docY);
    } else if (activeTool === 'laser') {
      laserPoints.push({ x, y, t: performance.now() });
      renderInk();
    } else {
      currentStroke = {
        kind: activeTool === 'highlighter' ? 'highlighter' : 'pen',
        color: activeColor,
        width: activeTool === 'highlighter' ? 18 : 3.4,
        points: [{ x, y: docY }],
      };
      renderInk();
    }
  };

  const onCanvasPointerMove = (e) => {
    if (!drawing || activeTool === 'browse') return;
    const rect = canvas.getBoundingClientRect();
    const x = e.clientX - rect.left;
    const y = e.clientY - rect.top;
    const docY = y + getScrollY();

    if (activeTool === 'eraser') {
      eraseAt(x, docY);
    } else if (activeTool === 'laser') {
      laserPoints.push({ x, y, t: performance.now() });
      renderInk();
    } else if (currentStroke) {
      currentStroke.points.push({ x, y: docY });
      renderInk();
    }
  };

  const onCanvasPointerUp = (e) => {
    if (!drawing) return;
    drawing = false;
    const isTap =
      pointerDownPos &&
      e &&
      Math.hypot((e.clientX || 0) - pointerDownPos.clientX, (e.clientY || 0) - pointerDownPos.clientY) < 5;
    pointerDownPos = null;
    if (isTap && e && !(activeTool === 'eraser' && erasedInGesture)) {
      canvas.style.pointerEvents = 'none';
      const underEl = document.elementFromPoint(e.clientX, e.clientY);
      canvas.style.pointerEvents = activeTool === 'browse' ? 'none' : 'auto';
      if (underEl?.closest?.('.doc-modal-backdrop')) {
        currentStroke = null;
        renderInk();
        return;
      }
      const docCard = underEl?.closest?.('.rn-doc-block');
      if (docCard && activeTool !== 'eraser') {
        currentStroke = null;
        renderInk();
        docCard.click();
        return;
      }
    }
    if (currentStroke) {
      strokes.push(currentStroke);
      currentStroke = null;
      renderInk();
    }
  };

  // Forward wheel scroll to text scroller even when ink canvas captures pointer
  const onCanvasWheel = (e) => {
    if (textScroller) {
      textScroller.scrollTop += e.deltaY;
      renderInk();
    }
  };

  canvas.addEventListener('pointerdown', onCanvasPointerDown);
  canvas.addEventListener('pointermove', onCanvasPointerMove);
  canvas.addEventListener('pointerup', onCanvasPointerUp);
  canvas.addEventListener('pointercancel', onCanvasPointerUp);
  canvas.addEventListener('wheel', onCanvasWheel, { passive: true });

  backdrop.addEventListener('click', (e) => {
    const toolBtn = e.target.closest('[data-p-tool]');
    if (toolBtn) {
      activeTool = toolBtn.dataset.pTool;
      syncToolUi();
      return;
    }
    const colorBtn = e.target.closest('[data-p-color]');
    if (colorBtn) {
      activeColor = colorBtn.dataset.pColor;
      if (activeTool === 'browse' || activeTool === 'eraser' || activeTool === 'laser') {
        activeTool = 'pen';
      }
      syncToolUi();
      return;
    }
    const actBtn = e.target.closest('[data-p-act]');
    if (actBtn) {
      const act = actBtn.dataset.pAct;
      if (act === 'undo') {
        strokes.pop();
        renderInk();
      } else if (act === 'clear') {
        strokes.length = 0;
        laserPoints.length = 0;
        renderInk();
      } else if (act === 'exit') {
        closeNotePresenter();
      }
    }
  });

  const onSketchLeftPan = (e) => {
    if (!e.isTrusted || e.button !== 0 || activeTool !== 'browse') return;
    e.preventDefault();
    e.stopImmediatePropagation();
    const synth = new PointerEvent('pointerdown', {
      button: 1,
      buttons: 4,
      clientX: e.clientX,
      clientY: e.clientY,
      screenX: e.screenX,
      screenY: e.screenY,
      pointerId: e.pointerId,
      pointerType: e.pointerType || 'mouse',
      bubbles: true,
      cancelable: true,
    });
    e.currentTarget.dispatchEvent(synth);
  };

  const isAllowedPresenterKey = (e) => {
    const k = String(e.key || '').toLowerCase();
    if (e.key === 'Escape') return true;
    if (e.metaKey && e.ctrlKey && k === 'f') return true;
    if (e.metaKey && !e.ctrlKey && (k === 'q' || k === 'h' || k === 'm')) return true;
    if ((e.metaKey || e.ctrlKey) && !e.altKey && (k === 'c' || k === 'l')) return true;
    if (
      activeTool === 'browse' &&
      !e.metaKey &&
      !e.ctrlKey &&
      !e.altKey &&
      ['arrowup', 'arrowdown', 'arrowleft', 'arrowright', 'pageup', 'pagedown', 'home', 'end'].includes(k)
    ) {
      return true;
    }
    return false;
  };

  const blockMutateEvent = (e) => {
    if (e.type === 'keydown' && isAllowedPresenterKey(e)) return;
    e.preventDefault();
    e.stopPropagation();
  };

  const onKeyDownCapture = (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (document.querySelector('.doc-modal-backdrop')) {
      return;
    }
    if (e.key === 'Escape') {
      const lb = document.querySelector('.lightbox-backdrop');
      if (lb) {
        e.preventDefault();
        e.stopImmediatePropagation();
        lb.remove();
        return;
      }
      e.preventDefault();
      e.stopImmediatePropagation();
      closeNotePresenter();
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z' && strokes.length) {
      e.preventDefault();
      e.stopImmediatePropagation();
      strokes.pop();
      renderInk();
      return;
    }
    if (isAllowedPresenterKey(e)) {
      if (
        activeTool === 'browse' &&
        textScroller &&
        !textScroller.contains(document.activeElement) &&
        !e.metaKey &&
        !e.ctrlKey &&
        (e.key === 'ArrowDown' || e.key === 'ArrowUp' || e.key === 'PageDown' || e.key === 'PageUp')
      ) {
        const delta = e.key === 'ArrowDown' ? 60 : e.key === 'ArrowUp' ? -60 : e.key === 'PageDown' ? 320 : -320;
        textScroller.scrollTop += delta;
        renderInk();
      }
      return;
    }
    e.preventDefault();
    e.stopImmediatePropagation();
  };

  const onResize = () => syncCanvasSize();
  const onForceClose = () => closeNotePresenter();

  ['keydown', 'dblclick', 'paste', 'drop', 'beforeinput', 'contextmenu'].forEach((ev) => {
    stageEl.addEventListener(ev, blockMutateEvent, true);
  });
  window.addEventListener('keydown', onKeyDownCapture, true);
  window.addEventListener('resize', onResize);
  window.addEventListener('runnote:close-modals', onForceClose);
  window.addEventListener('runnote:note-switched', onForceClose);

  activePresenterCleanup = () => {
    if (closed) return;
    closed = true;
    if (rafId) cancelAnimationFrame(rafId);
    sketchCanvas?.removeEventListener('pointerdown', onSketchLeftPan, true);
    ['keydown', 'dblclick', 'paste', 'drop', 'beforeinput', 'contextmenu'].forEach((ev) => {
      stageEl.removeEventListener(ev, blockMutateEvent, true);
    });
    window.removeEventListener('keydown', onKeyDownCapture, true);
    window.removeEventListener('resize', onResize);
    window.removeEventListener('runnote:close-modals', onForceClose);
    window.removeEventListener('runnote:note-switched', onForceClose);
    try {
      editorInst?.destroy?.();
    } catch {}
    editorInst = null;
    backdrop.remove();
  };

  syncToolUi();
  syncCanvasSize();

  const previewApi = {
    ...api,
    save_note: async () => ({ ok: false }),
    create_note: async () => ({ ok: false }),
    save_asset: async () => ({ ok: false }),
    replace_note_asset: async () => ({ ok: false }),
    ocr_enqueue_auto_index: async () => ({ ok: false }),
    ocr_recognize_asset: async () => ({ ok: false }),
    ocr_recognize_data_url: async () => ({ ok: false }),
  };

  try {
    const mod = await import(PRESENTER_EDITOR_MODULES[noteType]);
    if (closed) return;
    editorInst = mod.createEditor(stageEl, noteSnap, {
      api: previewApi,
      readOnly: true,
      theme: state.config?.theme || 'light',
      icons,
      onChange() {},
      async onFlushSave() {},
      onNotify: notify,
      onOpenNote() {},
      onRequestInsertEmbed() {},
      async onRefreshEmbed() {
        return null;
      },
      async onSaveAsset() {
        return { ok: false };
      },
      async getAssetUrl(assetId) {
        return await api.getAssetUrl(assetId);
      },
      ocrAutoIndex() {
        return false;
      },
    });
    if (closed) {
      editorInst?.destroy?.();
      return;
    }
    if (noteType === 'text') {
      const editable = stageEl.querySelector('.text-content');
      if (editable) editable.contentEditable = 'false';
      stageEl.querySelectorAll('.text-todo-checkbox').forEach((cb) => {
        cb.disabled = true;
      });
    } else if (noteType === 'sketch') {
      sketchCanvas = stageEl.querySelector('.rn-sketch-canvas');
      if (sketchCanvas) {
        sketchCanvas.setPointerCapture = () => {};
        sketchCanvas.releasePointerCapture = () => {};
        sketchCanvas.addEventListener('pointerdown', onSketchLeftPan, true);
      }
    }
    textScroller = stageEl.querySelector('.text-editor-scroll, .voice-editor-shell, .voice-scroll-body');
    textScroller?.addEventListener('scroll', () => renderInk(), { passive: true });
    syncCanvasSize();
  } catch (err) {
    console.error('[RunNote] openNotePresenter failed:', err);
    closeNotePresenter();
  }
}
