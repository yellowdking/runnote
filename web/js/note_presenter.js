/**
 * 润记 (RunNote) — 锁定预览与演示标注模块
 * 基于 `./editors/text/preview-ink.js` 与 `./core/registry.js` 实现多类型只读演示与无损墨迹批注。
 */

import api from './bridge.js';
import { noteTypeRegistry } from './core/registry.js';
import {
  PEN_COLORS,
  PRESENTER_ICON_SVG,
  isAllowedPresenterKey,
  lockPreviewStageReadOnly,
  mountPreviewInkController,
} from './editors/text/preview-ink.js';
import icons from './icons.js';

export { PRESENTER_ICON_SVG };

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
  const noteType = noteTypeRegistry.has(noteSnap.type) ? noteSnap.type : 'text';
  const modulePath = noteTypeRegistry.resolveModulePath(noteType);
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
  let textScroller = null;
  let sketchCanvas = null;

  const inkCtrl = mountPreviewInkController({
    backdrop,
    canvas,
    getScrollY: () => (textScroller ? textScroller.scrollTop : 0),
    onExit: closeNotePresenter,
  });

  const onCanvasWheel = (e) => {
    if (textScroller) {
      textScroller.scrollTop += e.deltaY;
      inkCtrl.renderInk();
    }
  };
  canvas.addEventListener('wheel', onCanvasWheel, { passive: true });

  const onSketchLeftPan = (e) => {
    if (!e.isTrusted || e.button !== 0 || inkCtrl.getActiveTool() !== 'browse') return;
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

  const unlockStage = lockPreviewStageReadOnly(stageEl, () => inkCtrl.getActiveTool());

  const onKeyDownCapture = (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (document.querySelector('.doc-modal-backdrop')) return;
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
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z' && inkCtrl.hasStrokes()) {
      e.preventDefault();
      e.stopImmediatePropagation();
      inkCtrl.undoStroke();
      return;
    }
    const activeTool = inkCtrl.getActiveTool();
    if (isAllowedPresenterKey(e, activeTool)) {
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
        inkCtrl.renderInk();
      }
      return;
    }
    e.preventDefault();
    e.stopImmediatePropagation();
  };

  const onResize = () => inkCtrl.syncCanvasSize();
  const onForceClose = () => closeNotePresenter();

  window.addEventListener('keydown', onKeyDownCapture, true);
  window.addEventListener('resize', onResize);
  window.addEventListener('runnote:close-modals', onForceClose);
  window.addEventListener('runnote:note-switched', onForceClose);

  activePresenterCleanup = () => {
    if (closed) return;
    closed = true;
    inkCtrl.destroy();
    unlockStage();
    sketchCanvas?.removeEventListener('pointerdown', onSketchLeftPan, true);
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
    const mod = await import(modulePath);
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
    textScroller?.addEventListener('scroll', () => inkCtrl.renderInk(), { passive: true });
    inkCtrl.syncCanvasSize();
  } catch (err) {
    console.error('[RunNote] openNotePresenter failed:', err);
    closeNotePresenter();
  }
}
