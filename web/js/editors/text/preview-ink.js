/**
 * 润记 (RunNote) — 演示预览只读锁定与画笔 / 荧光笔 / 激光笔 / 橡皮画布批注引擎
 */

export const PEN_COLORS = [
  { key: 'red', hex: '#D94B4B' },
  { key: 'amber', hex: '#E08A2E' },
  { key: 'jade', hex: '#4B8B78' },
  { key: 'blue', hex: '#3B7DD8' },
  { key: 'ink', hex: '#232B27' },
];

export const PRESENTER_ICON_SVG =
  '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><rect x="2.5" y="3.5" width="19" height="14" rx="2.5"/><path d="M10 8.2L15.2 10.5L10 12.8V8.2Z"/><path d="M8 20.5H16"/><path d="M12 17.5V20.5"/></svg>';

export function isAllowedPresenterKey(e, activeTool = 'browse') {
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
}

export function lockPreviewStageReadOnly(stageEl, getActiveTool) {
  const editable = stageEl?.querySelector?.('.text-content');
  if (editable) editable.contentEditable = 'false';
  stageEl?.querySelectorAll?.('.text-todo-checkbox')?.forEach((cb) => {
    cb.disabled = true;
  });

  const blockMutateEvent = (e) => {
    if (e.type === 'keydown' && isAllowedPresenterKey(e, getActiveTool?.())) return;
    e.preventDefault();
    e.stopPropagation();
  };

  const blockedEvents = ['keydown', 'dblclick', 'paste', 'drop', 'beforeinput', 'contextmenu'];
  blockedEvents.forEach((ev) => stageEl?.addEventListener?.(ev, blockMutateEvent, true));
  return () => {
    blockedEvents.forEach((ev) => stageEl?.removeEventListener?.(ev, blockMutateEvent, true));
  };
}

export function mountPreviewInkController({
  backdrop,
  canvas,
  getScrollY,
  onExit,
}) {
  const ctx2d = canvas.getContext('2d');
  let activeTool = 'pen';
  let activeColor = PEN_COLORS[0].hex;
  const strokes = [];
  let currentStroke = null;
  let laserPoints = [];
  let rafId = null;
  let drawing = false;
  let erasedInGesture = false;
  let pointerDownPos = null;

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
    const scrollY = getScrollY ? getScrollY() : 0;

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
    const docY = y + (getScrollY ? getScrollY() : 0);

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
    const docY = y + (getScrollY ? getScrollY() : 0);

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

  const onBackdropClick = (e) => {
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
        onExit?.();
      }
    }
  };

  canvas.addEventListener('pointerdown', onCanvasPointerDown);
  canvas.addEventListener('pointermove', onCanvasPointerMove);
  canvas.addEventListener('pointerup', onCanvasPointerUp);
  canvas.addEventListener('pointercancel', onCanvasPointerUp);
  backdrop.addEventListener('click', onBackdropClick);

  syncToolUi();
  syncCanvasSize();

  return {
    getActiveTool: () => activeTool,
    hasStrokes: () => strokes.length > 0,
    undoStroke() {
      if (!strokes.length) return false;
      strokes.pop();
      renderInk();
      return true;
    },
    renderInk,
    syncCanvasSize,
    destroy() {
      if (rafId) cancelAnimationFrame(rafId);
      canvas.removeEventListener('pointerdown', onCanvasPointerDown);
      canvas.removeEventListener('pointermove', onCanvasPointerMove);
      canvas.removeEventListener('pointerup', onCanvasPointerUp);
      canvas.removeEventListener('pointercancel', onCanvasPointerUp);
      backdrop.removeEventListener('click', onBackdropClick);
    },
  };
}
