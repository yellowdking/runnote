/**
 * 润记 (RunNote) — 涂鸦画板智能伴生胶囊：图形规整 / 撤回规整 / 手写转文字 (`web/js/editors/sketch-smart-companion.js`)
 * 零侵入伴生挂载：绝不修改 `web/js/editors/sketch-editor.js`。
 */

import { copyToClipboard } from '../sync_modal.js';

let savedUndoState = { noteId: '', strokes: null };

export function mountSketchSmartCompanion(stageEl, opts) {
  const {
    api,
    icons,
    escapeHtml,
    notify,
    getNote,
    getLiveContent,
    onApplySketchContent,
    onCreateTextFromHandwriting,
  } = opts;

  const hostEl = stageEl.querySelector('#editor-mount') || stageEl;

  let destroyed = false;
  let busy = false;
  let ocrPopoverEl = null;

  stageEl.querySelectorAll('.rn-sketch-smart-bar, .rn-sketch-hw-popover').forEach((el) => el.remove());

  const cur = getNote?.();
  if (!cur || cur.trashed || cur.type !== 'sketch') {
    return { destroy() {} };
  }

  let undoStrokesSnapshot =
    savedUndoState.noteId === cur.id && Array.isArray(savedUndoState.strokes)
      ? savedUndoState.strokes
      : null;
  if (savedUndoState.noteId !== cur.id) {
    savedUndoState = { noteId: '', strokes: null };
  }

  const bar = document.createElement('div');
  bar.className = 'rn-sketch-smart-bar';
  hostEl.appendChild(bar);

  function closeHwPopover() {
    if (ocrPopoverEl) {
      ocrPopoverEl.remove();
      ocrPopoverEl = null;
    }
  }

  function render() {
    if (destroyed) return;
    bar.innerHTML = `
      <button type="button" class="rn-sketch-smart-pill" data-sks-act="beautify" ${busy ? 'disabled' : ''}>
        ${icons?.ui?.('sparkle', 13) || ''}
        <span>图形规整</span>
      </button>
      ${
        undoStrokesSnapshot
          ? `<button type="button" class="rn-sketch-smart-pill is-undo" data-sks-act="undo-beautify" ${busy ? 'disabled' : ''}>
              <span>撤回规整</span>
            </button>`
          : ''
      }
      <button type="button" class="rn-sketch-smart-pill" data-sks-act="handwriting" ${busy ? 'disabled' : ''}>
        ${icons?.ui?.('scan', 13) || ''}
        <span>手写转文字</span>
      </button>
    `;
  }

  function openHandwritingPopover(recognizedText) {
    closeHwPopover();
    const pop = document.createElement('div');
    pop.className = 'rn-sketch-hw-popover';
    pop.innerHTML = `
      <div class="rn-sketch-hw-head">
        <span>手写转文字</span>
        <button type="button" class="icon-btn" style="width:24px;height:24px;" data-hw-act="close">${icons?.ui?.('close', 13) || '×'}</button>
      </div>
      <textarea class="ocr-result-textarea" data-hw-ta placeholder="未识别到文字">${escapeHtml(recognizedText || '')}</textarea>
      <div class="ocr-result-footer">
        <button type="button" class="btn btn-soft btn-sm" data-hw-act="copy">复制</button>
        <button type="button" class="btn btn-primary btn-sm" data-hw-act="to-text">转为图文</button>
      </div>
    `;
    hostEl.appendChild(pop);
    ocrPopoverEl = pop;

    pop.addEventListener('click', async (e) => {
      e.stopPropagation();
      const act = e.target.closest('[data-hw-act]')?.dataset.hwAct;
      if (!act) return;
      const val = (pop.querySelector('[data-hw-ta]')?.value || '').trim();
      if (act === 'close') {
        closeHwPopover();
      } else if (act === 'copy') {
        if (!val) return;
        await copyToClipboard(val, '已复制');
      } else if (act === 'to-text') {
        if (!val) return notify?.('暂无可转换文字', 'warn');
        closeHwPopover();
        const noteObj = getNote?.();
        await onCreateTextFromHandwriting?.(noteObj?.title ? `${noteObj.title}` : '手写笔记', val);
      }
    });
  }

  bar.addEventListener('click', async (e) => {
    e.stopPropagation();
    const act = e.target.closest('[data-sks-act]')?.dataset.sksAct;
    if (!act || busy) return;

    const noteObj = getNote?.();
    if (!noteObj || noteObj.type !== 'sketch') return;
    const live = getLiveContent?.() || noteObj.content || {};
    const curStrokes = Array.isArray(live.strokes) ? live.strokes : [];

    if (act === 'beautify') {
      if (!curStrokes.length) {
        notify?.('画布暂无笔迹', 'warn');
        return;
      }
      busy = true;
      render();
      const fn = api?.beautifySketchStrokes || api?.beautify_sketch_strokes;
      const res = await fn(curStrokes);
      busy = false;
      if (destroyed) return;
      if (!res?.ok) {
        render();
        notify?.(res?.error || '规整失败', 'error');
        return;
      }
      if (!res.convertedCount) {
        render();
        notify?.('未检测到可规整图形', 'info');
        return;
      }
      undoStrokesSnapshot = structuredClone(curStrokes);
      savedUndoState = { noteId: noteObj.id, strokes: undoStrokesSnapshot };
      await onApplySketchContent?.({ ...live, strokes: res.strokes });
      if (!destroyed) render();
      notify?.(`已规整 ${res.convertedCount} 处图形`, 'info');
      return;
    }

    if (act === 'undo-beautify') {
      if (!undoStrokesSnapshot) return;
      const restored = structuredClone(undoStrokesSnapshot);
      undoStrokesSnapshot = null;
      savedUndoState = { noteId: '', strokes: null };
      busy = true;
      render();
      await onApplySketchContent?.({ ...live, strokes: restored });
      busy = false;
      if (!destroyed) render();
      notify?.('已撤回规整', 'info');
      return;
    }

    if (act === 'handwriting') {
      if (!curStrokes.length && !(Array.isArray(live.shapes) && live.shapes.length)) {
        notify?.('画布暂无内容', 'warn');
        return;
      }
      busy = true;
      render();
      const fn = api?.recognizeSketchHandwriting || api?.recognize_sketch_handwriting;
      const res = await fn(noteObj.id, curStrokes, '');
      busy = false;
      if (destroyed) return;
      render();
      if (!res?.ok) {
        notify?.(res?.error || '识别失败', 'error');
        return;
      }
      openHandwritingPopover(res.text || '');
      if (!res.text) notify?.('未识别到文字', 'warn');
    }
  });

  render();

  return {
    destroy() {
      if (destroyed) return;
      destroyed = true;
      closeHwPopover();
      bar.remove();
    },
  };
}
