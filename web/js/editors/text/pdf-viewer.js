/**
 * 润记 (RunNote) — PDF 内嵌阅读批注模态框与图文长图 2x 渲染器
 */

import { PEN_COLORS } from './preview-ink.js';

const CANVAS_FONT_SANS = '-apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei UI", "Segoe UI", sans-serif';
const ZOOM_STEPS = [0.75, 0.9, 1.0, 1.15, 1.3, 1.5, 1.8, 2.2];

function esc(str = '') {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function clamp01(v) {
  const n = Number(v);
  if (!Number.isFinite(n)) return 0;
  return Math.max(0, Math.min(1, Math.round(n * 10000) / 10000));
}

export function normalizePdfAnnotationsMap(raw) {
  let obj = raw;
  if (typeof obj === 'string') {
    const trimmed = obj.trim();
    if (!trimmed || trimmed.length > 512000) return {};
    try {
      obj = JSON.parse(trimmed);
    } catch {
      return {};
    }
  }
  if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return {};
  const out = {};
  for (const [k, strokes] of Object.entries(obj)) {
    const pageIdx = Number(k);
    if (!Number.isInteger(pageIdx) || pageIdx < 0 || !Array.isArray(strokes)) continue;
    const cleanStrokes = [];
    for (const s of strokes) {
      if (!s || typeof s !== 'object' || !Array.isArray(s.points)) continue;
      const tool = s.tool === 'highlighter' || s.kind === 'highlighter' ? 'highlighter' : 'pen';
      const pts = [];
      for (const p of s.points) {
        if (Array.isArray(p) && p.length >= 2) {
          pts.push([clamp01(p[0]), clamp01(p[1])]);
        } else if (p && typeof p === 'object' && 'x' in p && 'y' in p) {
          pts.push([clamp01(p.x), clamp01(p.y)]);
        }
      }
      if (!pts.length) continue;
      const w = Number(s.width);
      cleanStrokes.push({
        tool,
        color: typeof s.color === 'string' && s.color.trim() ? s.color.trim().slice(0, 24) : '#D94B4B',
        width: Number.isFinite(w) && w > 0 ? Math.min(48, Math.max(1, w)) : tool === 'highlighter' ? 18 : 3.5,
        points: pts,
      });
    }
    if (cleanStrokes.length) {
      out[String(pageIdx)] = cleanStrokes;
    }
  }
  return out;
}

export function parsePdfAnnotationsAttr(rawAttr, fallbackObj = null) {
  if (typeof rawAttr === 'string' && rawAttr.trim()) {
    const parsed = normalizePdfAnnotationsMap(rawAttr);
    if (Object.keys(parsed).length > 0) return parsed;
  }
  if (fallbackObj && typeof fallbackObj === 'object') {
    return normalizePdfAnnotationsMap(fallbackObj);
  }
  return {};
}

export function serializePdfAnnotationsAttr(annsObj) {
  const clean = normalizePdfAnnotationsMap(annsObj);
  return Object.keys(clean).length > 0 ? JSON.stringify(clean) : '';
}

export function countPdfAnnotationStrokes(annsObj) {
  const clean = normalizePdfAnnotationsMap(annsObj);
  let count = 0;
  for (const list of Object.values(clean)) {
    count += list.length;
  }
  return count;
}

export async function openInlinePdfViewerModal({
  hostEl = null,
  docData,
  ctx,
  readOnly = false,
  onSaveAnnotations = null,
}) {
  if (!docData?.assetId) {
    ctx?.onNotify?.('文档资源缺失', 'error');
    return;
  }

  const IS_MAC =
    /Mac|iPod|iPhone|iPad/.test((typeof navigator !== 'undefined' && navigator.platform) || '') ||
    (typeof document !== 'undefined' && document.documentElement?.dataset?.platform === 'macos');

  const initialAnns = parsePdfAnnotationsAttr(
    hostEl?.getAttribute?.('data-pdf-annotations') || '',
    docData.pdfAnnotations
  );
  const pageAnnotations = structuredClone(initialAnns);

  let closed = false;
  let pageIndex = 0;
  let pageCount = Math.max(1, Number(docData.pageCount) || 1);
  let zoomIdx = 2; // 1.0
  let activeTool = 'browse'; // 'browse' | 'pen' | 'highlighter' | 'eraser'
  let activeColor = PEN_COLORS[0].hex;
  let currentStroke = null;
  let drawing = false;
  let renderSeq = 0;
  let exporting = false;
  const pageImageCache = new Map();

  const backdrop = document.createElement('div');
  backdrop.className = 'doc-modal-backdrop';
  backdrop.innerHTML = `
    <div class="doc-modal-shell is-pdf-viewer" role="dialog" aria-modal="true">
      <header class="doc-modal-head">
        <div class="doc-modal-head-left">
          <span class="doc-kind-badge is-pdf">PDF</span>
          <div class="doc-modal-title">${esc(docData.fileName || '文档.pdf')}</div>
        </div>
        <div class="doc-modal-head-actions">
          <button type="button" class="btn btn-soft btn-sm" data-pdf-act="export-annotated">导出带批注 PDF</button>
          ${!readOnly ? '<button type="button" class="btn btn-primary btn-sm" data-pdf-act="save-annotations">保存批注</button>' : ''}
          <button type="button" class="btn btn-soft btn-sm" data-pdf-act="close">关闭</button>
        </div>
      </header>
      <div class="rn-pdf-toolbar">
        <div class="rn-pdf-tool-group">
          <button type="button" class="btn btn-soft btn-sm" data-pdf-nav="-1">上一页</button>
          <span class="rn-pdf-page-indicator" data-pdf-indicator>1 / ${pageCount}</span>
          <button type="button" class="btn btn-soft btn-sm" data-pdf-nav="1">下一页</button>
        </div>
        <div class="rn-pdf-tool-group">
          <button type="button" class="btn btn-soft btn-sm" data-pdf-zoom="-1">-</button>
          <span class="rn-pdf-zoom-label" data-pdf-zoom-label>100%</span>
          <button type="button" class="btn btn-soft btn-sm" data-pdf-zoom="1">+</button>
        </div>
        ${
          !readOnly
            ? `<div class="rn-pdf-tool-group">
                <button type="button" class="text-tool-btn active" data-pdf-tool="browse">阅读</button>
                <button type="button" class="text-tool-btn" data-pdf-tool="pen">画笔</button>
                <button type="button" class="text-tool-btn" data-pdf-tool="highlighter">荧光笔</button>
                <button type="button" class="text-tool-btn" data-pdf-tool="eraser">橡皮</button>
                <button type="button" class="text-tool-btn" data-pdf-act="clear-page">清空</button>
                <div class="rn-pdf-colors">
                  ${PEN_COLORS.map(
                    (c, idx) =>
                      `<button type="button" class="rn-pdf-color-dot${idx === 0 ? ' active' : ''}" data-pdf-color="${c.hex}" style="background:${c.hex};"></button>`
                  ).join('')}
                </div>
              </div>`
            : ''
        }
      </div>
      <div class="rn-pdf-viewport" data-pdf-viewport>
        <div class="rn-pdf-page-frame" data-pdf-frame>
          <img class="rn-pdf-page-img hidden" data-pdf-img alt="PDF" draggable="false" />
          <canvas class="rn-pdf-ink-canvas" data-pdf-canvas></canvas>
          <div class="rn-pdf-loading" data-pdf-status>加载中…</div>
        </div>
      </div>
    </div>
  `;
  document.body.appendChild(backdrop);

  const indicatorEl = backdrop.querySelector('[data-pdf-indicator]');
  const zoomLabelEl = backdrop.querySelector('[data-pdf-zoom-label]');
  const prevBtn = backdrop.querySelector('[data-pdf-nav="-1"]');
  const nextBtn = backdrop.querySelector('[data-pdf-nav="1"]');
  const zoomOutBtn = backdrop.querySelector('[data-pdf-zoom="-1"]');
  const zoomInBtn = backdrop.querySelector('[data-pdf-zoom="1"]');
  const frameEl = backdrop.querySelector('[data-pdf-frame]');
  const imgEl = backdrop.querySelector('[data-pdf-img]');
  const canvas = backdrop.querySelector('[data-pdf-canvas]');
  const statusEl = backdrop.querySelector('[data-pdf-status]');
  const ctx2d = canvas.getContext('2d');

  let basePageWidth = 780;
  let basePageHeight = 1100;

  function getPageStrokes(idx = pageIndex) {
    const key = String(idx);
    if (!Array.isArray(pageAnnotations[key])) {
      pageAnnotations[key] = [];
    }
    return pageAnnotations[key];
  }

  function syncToolbarState() {
    if (indicatorEl) indicatorEl.textContent = `${pageIndex + 1} / ${pageCount}`;
    if (prevBtn) prevBtn.disabled = pageIndex <= 0;
    if (nextBtn) nextBtn.disabled = pageIndex >= pageCount - 1;
    const zoomVal = ZOOM_STEPS[zoomIdx] || 1.0;
    if (zoomLabelEl) zoomLabelEl.textContent = `${Math.round(zoomVal * 100)}%`;
    if (zoomOutBtn) zoomOutBtn.disabled = zoomIdx <= 0;
    if (zoomInBtn) zoomInBtn.disabled = zoomIdx >= ZOOM_STEPS.length - 1;

    backdrop.querySelectorAll('[data-pdf-tool]').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.pdfTool === activeTool);
    });
    backdrop.querySelectorAll('[data-pdf-color]').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.pdfColor === activeColor);
    });
    canvas.style.pointerEvents = readOnly || activeTool === 'browse' ? 'none' : 'auto';
    canvas.style.cursor = activeTool === 'eraser' ? 'cell' : activeTool === 'browse' ? 'default' : 'crosshair';
  }

  function applyZoomDimensions() {
    const zoomVal = ZOOM_STEPS[zoomIdx] || 1.0;
    const dispW = Math.max(240, Math.round(basePageWidth * zoomVal));
    const dispH = Math.max(240, Math.round(basePageHeight * zoomVal));
    frameEl.style.width = `${dispW}px`;
    frameEl.style.height = `${dispH}px`;
    const dpr = Math.max(1, window.devicePixelRatio || 1);
    canvas.width = Math.floor(dispW * dpr);
    canvas.height = Math.floor(dispH * dpr);
    canvas.style.width = `${dispW}px`;
    canvas.style.height = `${dispH}px`;
    ctx2d.setTransform(dpr, 0, 0, dpr, 0, 0);
    renderInkOverlay(dispW, dispH);
  }

  function renderInkOverlay(dispW = frameEl.clientWidth, dispH = frameEl.clientHeight) {
    if (!dispW || !dispH) return;
    ctx2d.clearRect(0, 0, dispW, dispH);
    const list = getPageStrokes(pageIndex);
    const strokes = currentStroke ? [...list, currentStroke] : list;
    const scaleFactor = dispW / 900;

    for (const s of strokes) {
      const pts = s.points || [];
      if (!pts.length) continue;
      ctx2d.save();
      ctx2d.lineCap = 'round';
      ctx2d.lineJoin = 'round';
      ctx2d.strokeStyle = s.color || '#D94B4B';
      ctx2d.lineWidth = Math.max(1.5, (Number(s.width) || 3.5) * scaleFactor);
      ctx2d.globalAlpha = s.tool === 'highlighter' ? 0.36 : 0.96;
      ctx2d.beginPath();
      const x0 = pts[0][0] * dispW;
      const y0 = pts[0][1] * dispH;
      ctx2d.moveTo(x0, y0);
      if (pts.length === 1) {
        ctx2d.lineTo(x0 + 0.1, y0 + 0.1);
      } else {
        for (let i = 1; i < pts.length - 1; i++) {
          const cx = pts[i][0] * dispW;
          const cy = pts[i][1] * dispH;
          const mx = (cx + pts[i + 1][0] * dispW) * 0.5;
          const my = (cy + pts[i + 1][1] * dispH) * 0.5;
          ctx2d.quadraticCurveTo(cx, cy, mx, my);
        }
        const last = pts[pts.length - 1];
        ctx2d.lineTo(last[0] * dispW, last[1] * dispH);
      }
      ctx2d.stroke();
      ctx2d.restore();
    }
  }

  async function loadPage(targetIdx) {
    const seq = ++renderSeq;
    pageIndex = Math.max(0, Math.min(pageCount - 1, targetIdx));
    syncToolbarState();
    statusEl.textContent = '渲染中…';
    statusEl.classList.remove('hidden');

    let cached = pageImageCache.get(pageIndex);
    if (!cached) {
      const renderFn = ctx.api?.pdfAttachmentRenderPage || ctx.api?.pdf_attachment_render_page;
      if (!renderFn) {
        statusEl.textContent = '当前环境不支持预览';
        return;
      }
      const res = await renderFn.call(ctx.api, docData.assetId, pageIndex, 1.8);
      if (closed || seq !== renderSeq) return;
      if (!res?.ok || !res.dataUrl) {
        statusEl.textContent = res?.error || '渲染失败';
        return;
      }
      pageCount = Math.max(1, Number(res.pageCount) || pageCount);
      cached = {
        dataUrl: res.dataUrl,
        width: Number(res.width) || 1071,
        height: Number(res.height) || 1516,
      };
      pageImageCache.set(pageIndex, cached);
    }

    const fitW = 780;
    const aspect = cached.height / Math.max(1, cached.width);
    basePageWidth = fitW;
    basePageHeight = Math.round(fitW * aspect);
    imgEl.src = cached.dataUrl;
    imgEl.classList.remove('hidden');
    statusEl.classList.add('hidden');
    syncToolbarState();
    applyZoomDimensions();
  }

  function distToSegSq(px, py, ax, ay, bx, by) {
    const vx = bx - ax;
    const vy = by - ay;
    const lenSq = vx * vx + vy * vy;
    if (lenSq <= 1e-8) return (px - ax) ** 2 + (py - ay) ** 2;
    const t = Math.max(0, Math.min(1, ((px - ax) * vx + (py - ay) * vy) / lenSq));
    return (px - (ax + t * vx)) ** 2 + (py - (ay + t * vy)) ** 2;
  }

  function eraseAtNormalized(nx, ny) {
    const strokes = getPageStrokes(pageIndex);
    const tolSq = 0.022 ** 2;
    let changed = false;
    for (let i = strokes.length - 1; i >= 0; i--) {
      const pts = strokes[i].points || [];
      let hit = false;
      if (pts.length === 1) {
        hit = (pts[0][0] - nx) ** 2 + (pts[0][1] - ny) ** 2 <= tolSq;
      } else {
        for (let j = 0; j < pts.length - 1; j++) {
          if (distToSegSq(nx, ny, pts[j][0], pts[j][1], pts[j + 1][0], pts[j + 1][1]) <= tolSq) {
            hit = true;
            break;
          }
        }
      }
      if (hit) {
        strokes.splice(i, 1);
        changed = true;
      }
    }
    if (changed) renderInkOverlay();
  }

  function pointerToNormalized(e) {
    const rect = canvas.getBoundingClientRect();
    const nx = clamp01((e.clientX - rect.left) / Math.max(1, rect.width));
    const ny = clamp01((e.clientY - rect.top) / Math.max(1, rect.height));
    return [nx, ny];
  }

  canvas.addEventListener('pointerdown', (e) => {
    if (readOnly || activeTool === 'browse' || e.button !== 0) return;
    e.preventDefault();
    drawing = true;
    canvas.setPointerCapture?.(e.pointerId);
    const [nx, ny] = pointerToNormalized(e);
    if (activeTool === 'eraser') {
      eraseAtNormalized(nx, ny);
    } else {
      currentStroke = {
        tool: activeTool === 'highlighter' ? 'highlighter' : 'pen',
        color: activeColor,
        width: activeTool === 'highlighter' ? 18 : 3.5,
        points: [[nx, ny]],
      };
      renderInkOverlay();
    }
  });

  canvas.addEventListener('pointermove', (e) => {
    if (!drawing || readOnly || activeTool === 'browse') return;
    const [nx, ny] = pointerToNormalized(e);
    if (activeTool === 'eraser') {
      eraseAtNormalized(nx, ny);
    } else if (currentStroke) {
      currentStroke.points.push([nx, ny]);
      renderInkOverlay();
    }
  });

  const finishStroke = () => {
    if (!drawing) return;
    drawing = false;
    if (currentStroke) {
      getPageStrokes(pageIndex).push(currentStroke);
      currentStroke = null;
      renderInkOverlay();
    }
  };
  canvas.addEventListener('pointerup', finishStroke);
  canvas.addEventListener('pointercancel', finishStroke);

  function persistAnnotations(silent = false) {
    if (readOnly) return;
    const clean = normalizePdfAnnotationsMap(pageAnnotations);
    const serialized = serializePdfAnnotationsAttr(clean);
    if (hostEl) {
      if (serialized) hostEl.setAttribute('data-pdf-annotations', serialized);
      else hostEl.removeAttribute('data-pdf-annotations');
    }
    onSaveAnnotations?.(clean, pageCount);
    if (!silent) ctx?.onNotify?.('已保存批注', 'info');
  }

  async function exportAnnotatedPdf() {
    if (exporting) return;
    const exportFn = ctx.api?.pdfAttachmentExportAnnotated || ctx.api?.pdf_attachment_export_annotated;
    if (!exportFn) {
      ctx?.onNotify?.('当前环境不支持导出', 'error');
      return;
    }
    exporting = true;
    try {
      const clean = normalizePdfAnnotationsMap(pageAnnotations);
      const baseStem = String(docData.fileName || '文档.pdf').replace(/\.pdf$/i, '');
      const res = await exportFn.call(ctx.api, docData.assetId, clean, `${baseStem}-批注.pdf`);
      if (res?.ok) {
        ctx?.onNotify?.('已导出 PDF', 'info');
      } else if (!res?.cancelled) {
        ctx?.onNotify?.(res?.error || '导出失败', 'error');
      }
    } finally {
      exporting = false;
    }
  }

  const cleanupAndClose = () => {
    if (closed) return;
    closed = true;
    window.removeEventListener('runnote:close-modals', cleanupAndClose);
    window.removeEventListener('keydown', onKeyDown, true);
    backdrop.remove();
  };

  const onKeyDown = (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopImmediatePropagation();
      cleanupAndClose();
      return;
    }
    const mod = IS_MAC ? e.metaKey && !e.ctrlKey : e.ctrlKey && !e.metaKey;
    if (mod && !e.altKey && !e.shiftKey && e.key.toLowerCase() === 's') {
      e.preventDefault();
      e.stopImmediatePropagation();
      persistAnnotations(false);
      return;
    }
    if (!mod && !e.altKey && activeTool === 'browse') {
      if (e.key === 'ArrowLeft' || e.key === 'PageUp') {
        if (pageIndex > 0) {
          e.preventDefault();
          loadPage(pageIndex - 1);
        }
      } else if (e.key === 'ArrowRight' || e.key === 'PageDown') {
        if (pageIndex < pageCount - 1) {
          e.preventDefault();
          loadPage(pageIndex + 1);
        }
      }
    }
  };

  window.addEventListener('runnote:close-modals', cleanupAndClose);
  window.addEventListener('keydown', onKeyDown, true);
  backdrop.addEventListener('mousedown', (e) => {
    if (e.target === backdrop) cleanupAndClose();
  });

  backdrop.addEventListener('click', async (e) => {
    const navBtn = e.target.closest('[data-pdf-nav]');
    if (navBtn) {
      const delta = Number(navBtn.dataset.pdfNav) || 0;
      const next = Math.max(0, Math.min(pageCount - 1, pageIndex + delta));
      if (next !== pageIndex) await loadPage(next);
      return;
    }
    const zoomBtn = e.target.closest('[data-pdf-zoom]');
    if (zoomBtn) {
      const delta = Number(zoomBtn.dataset.pdfZoom) || 0;
      zoomIdx = Math.max(0, Math.min(ZOOM_STEPS.length - 1, zoomIdx + delta));
      syncToolbarState();
      applyZoomDimensions();
      return;
    }
    const toolBtn = e.target.closest('[data-pdf-tool]');
    if (toolBtn && !readOnly) {
      activeTool = toolBtn.dataset.pdfTool;
      syncToolbarState();
      return;
    }
    const colorBtn = e.target.closest('[data-pdf-color]');
    if (colorBtn && !readOnly) {
      activeColor = colorBtn.dataset.pdfColor;
      if (activeTool === 'browse' || activeTool === 'eraser') activeTool = 'pen';
      syncToolbarState();
      return;
    }
    const actBtn = e.target.closest('[data-pdf-act]');
    if (actBtn) {
      const act = actBtn.dataset.pdfAct;
      if (act === 'close') cleanupAndClose();
      else if (act === 'clear-page' && !readOnly) {
        pageAnnotations[String(pageIndex)] = [];
        renderInkOverlay();
      } else if (act === 'save-annotations') {
        persistAnnotations(false);
      } else if (act === 'export-annotated') {
        await exportAnnotatedPdf();
      }
    }
  });

  syncToolbarState();
  await loadPage(0);
}

function wrapCanvasParagraph(ctx2d, text, maxW) {
  const lines = [];
  for (const raw of String(text || '').replace(/\r\n/g, '\n').split('\n')) {
    if (!raw) {
      lines.push('');
      continue;
    }
    let cur = '';
    for (const ch of raw) {
      if (cur && ctx2d.measureText(cur + ch).width > maxW) {
        lines.push(cur);
        cur = ch;
      } else {
        cur += ch;
      }
    }
    lines.push(cur);
  }
  return lines.length ? lines : [''];
}

function loadImgElement(src) {
  return new Promise((resolve) => {
    if (!src) return resolve(null);
    const im = new Image();
    im.onload = () => resolve(im);
    im.onerror = () => resolve(null);
    im.src = src;
  });
}

export async function renderTextNoteLongCanvas({ editable, embeds = [], note = {}, theme = 'light', getAssetUrl }) {
  const logicalW = 620;
  const padX = 44;
  const contentW = logicalW - padX * 2;
  const isDark = theme === 'dark';
  const paperBg = isDark ? '#18292E' : '#F7FCFC';
  const fg = isDark ? '#E6F4F5' : '#142A2E';
  const muted = isDark ? '#94B5BA' : '#47666B';
  const accent = isDark ? '#5CC6C4' : '#2E8B8A';
  const ruleCol = isDark ? 'rgba(176,232,236,0.14)' : '#D5E6E7';

  const probe = document.createElement('canvas').getContext('2d');
  const ops = [];
  let y = 44;

  probe.font = `600 22px ${CANVAS_FONT_SANS}`;
  for (const tl of wrapCanvasParagraph(probe, note.title || '无标题笔记', contentW)) {
    ops.push({ kind: 'text', x: padX, y, text: tl, font: `600 22px ${CANVAS_FONT_SANS}`, color: fg });
    y += 32;
  }
  if (Array.isArray(note.tags) && note.tags.length) {
    const tagLine = note.tags.map((t) => `#${t}`).join('  ');
    ops.push({ kind: 'text', x: padX, y: y + 2, text: tagLine, font: `12px ${CANVAS_FONT_SANS}`, color: accent });
    y += 22;
  }
  y += 10;
  ops.push({ kind: 'rule', y });
  y += 20;

  for (const child of editable?.childNodes || []) {
    if (child.nodeType === Node.TEXT_NODE) {
      const txt = child.textContent.trim();
      if (!txt) continue;
      probe.font = `15px ${CANVAS_FONT_SANS}`;
      for (const ln of wrapCanvasParagraph(probe, txt, contentW)) {
        ops.push({ kind: 'text', x: padX, y, text: ln, font: `15px ${CANVAS_FONT_SANS}`, color: fg });
        y += 26;
      }
      y += 8;
      continue;
    }
    if (child.nodeType !== Node.ELEMENT_NODE) continue;
    const tag = child.tagName.toLowerCase();

    if (child.classList.contains('text-image-wrap') || child.classList.contains('rn-image-block')) {
      const imgNode = child.querySelector('img');
      const src = imgNode?.getAttribute('src') || (imgNode?.dataset?.assetId && getAssetUrl ? await getAssetUrl(imgNode.dataset.assetId) : '');
      const loaded = await loadImgElement(src);
      if (loaded && loaded.naturalWidth > 0) {
        const wPct = Math.max(20, Math.min(100, Number(child.dataset.width) || 100)) / 100;
        const targetW = Math.round(contentW * wPct);
        const targetH = Math.max(24, Math.round(loaded.naturalHeight * (targetW / loaded.naturalWidth)));
        ops.push({ kind: 'img', x: padX, y: y + 4, w: targetW, h: targetH, img: loaded });
        y += targetH + 18;
      }
      continue;
    }
    if (child.classList.contains('rn-doc-block')) {
      const name = child.querySelector('.rn-doc-card-name')?.textContent?.trim() || '内嵌文档';
      const badge = child.querySelector('.doc-kind-badge')?.textContent?.trim() || '文档';
      ops.push({ kind: 'pill', x: padX, y, text: `[${badge}] ${name}` });
      y += 38;
      continue;
    }
    if (child.classList.contains('rn-voice-block')) {
      ops.push({ kind: 'pill', x: padX, y, text: '[语音片段]' });
      y += 38;
      continue;
    }
    if (tag === 'hr') {
      ops.push({ kind: 'rule', y: y + 6 });
      y += 18;
      continue;
    }
    if (tag === 'table') {
      const rows = [...child.querySelectorAll('tr')].map((tr) =>
        [...tr.querySelectorAll('th,td')].map((c) => (c.innerText || c.textContent || '').trim())
      );
      probe.font = `13.5px ${CANVAS_FONT_SANS}`;
      for (const r of rows) {
        const rowStr = r.join('  |  ');
        for (const ln of wrapCanvasParagraph(probe, rowStr, contentW - 12)) {
          ops.push({ kind: 'text', x: padX + 6, y, text: ln, font: `13.5px ${CANVAS_FONT_SANS}`, color: fg });
          y += 23;
        }
      }
      y += 10;
      continue;
    }

    let font = `15px ${CANVAS_FONT_SANS}`;
    let lh = 26;
    let indent = 0;
    let color = fg;
    let rawText = (child.innerText || child.textContent || '').replace(/\n+$/, '');
    if (child.classList.contains('text-todo-item')) {
      const done = child.querySelector('.text-todo-checkbox')?.checked;
      rawText = `${done ? '[✓]' : '[ ]'} ${child.querySelector('.text-todo-text')?.textContent?.trim() || ''}`;
    } else if (tag === 'h1') {
      font = `600 20px ${CANVAS_FONT_SANS}`;
      lh = 30;
      y += 6;
    } else if (tag === 'h2') {
      font = `600 17.5px ${CANVAS_FONT_SANS}`;
      lh = 28;
      y += 4;
    } else if (tag === 'h3') {
      font = `600 16px ${CANVAS_FONT_SANS}`;
      lh = 26;
    } else if (tag === 'blockquote') {
      color = muted;
      indent = 14;
    } else if (tag === 'ul' || tag === 'ol') {
      const items = [...child.querySelectorAll(':scope > li')];
      probe.font = font;
      items.forEach((li, i) => {
        const prefix = tag === 'ol' ? `${i + 1}. ` : '• ';
        for (const ln of wrapCanvasParagraph(probe, prefix + (li.innerText || li.textContent || '').trim(), contentW - 10)) {
          ops.push({ kind: 'text', x: padX + 8, y, text: ln, font, color: fg });
          y += lh;
        }
      });
      y += 8;
      continue;
    }

    if (!rawText.trim()) {
      y += 12;
      continue;
    }
    probe.font = font;
    const startY = y;
    for (const ln of wrapCanvasParagraph(probe, rawText, contentW - indent)) {
      ops.push({ kind: 'text', x: padX + indent, y, text: ln, font, color });
      y += lh;
    }
    if (tag === 'blockquote') {
      ops.push({ kind: 'qbar', x: padX + 2, y0: startY + 2, y1: Math.max(startY + 16, y - 6) });
    }
    y += 8;
  }

  for (const emb of embeds || []) {
    if (!emb?.assetId || !getAssetUrl) continue;
    const url = await getAssetUrl(emb.assetId);
    const loaded = await loadImgElement(url);
    if (loaded && loaded.naturalWidth > 0) {
      const tw = contentW;
      const th = Math.max(40, Math.round(loaded.naturalHeight * (tw / loaded.naturalWidth)));
      ops.push({ kind: 'img', x: padX, y: y + 6, w: tw, h: th, img: loaded });
      y += th + 20;
    }
  }

  const totalH = Math.max(380, y + 44);
  const canvas = document.createElement('canvas');
  canvas.width = logicalW * 2;
  canvas.height = totalH * 2;
  const g = canvas.getContext('2d');
  g.scale(2, 2);
  g.fillStyle = paperBg;
  g.fillRect(0, 0, logicalW, totalH);
  g.textBaseline = 'top';

  for (const op of ops) {
    if (op.kind === 'text') {
      g.font = op.font;
      g.fillStyle = op.color;
      g.fillText(op.text, op.x, op.y);
    } else if (op.kind === 'rule') {
      g.strokeStyle = ruleCol;
      g.lineWidth = 1;
      g.beginPath();
      g.moveTo(padX, op.y);
      g.lineTo(logicalW - padX, op.y);
      g.stroke();
    } else if (op.kind === 'qbar') {
      g.fillStyle = accent;
      g.fillRect(op.x, op.y0, 3, op.y1 - op.y0);
    } else if (op.kind === 'pill') {
      g.fillStyle = isDark ? 'rgba(255,255,255,0.06)' : '#F2EFE9';
      g.fillRect(op.x, op.y, contentW, 28);
      g.font = `500 13px ${CANVAS_FONT_SANS}`;
      g.fillStyle = muted;
      g.fillText(op.text, op.x + 10, op.y + 7);
    } else if (op.kind === 'img' && op.img) {
      g.drawImage(op.img, op.x, op.y, op.w, op.h);
    }
  }
  return canvas.toDataURL('image/png');
}
