/**
 * 润记 (RunNote) — 图文笔记内嵌文档 / 表格 / 演示卡片与内置预览及轻量编辑器
 */

export const DOC_ICON_SVG =
  '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="8" y1="13" x2="16" y2="13"/><line x1="8" y1="17" x2="13" y2="17"/></svg>';

import {
  countPdfAnnotationStrokes,
  openInlinePdfViewerModal,
  parsePdfAnnotationsAttr,
  serializePdfAnnotationsAttr,
} from './text/pdf-viewer.js';
import { startTtsForText } from '../tts_player.js';

const EXT_INFO = {
  '.docx': { mime: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', kind: 'doc' },
  '.doc': { mime: 'application/msword', kind: 'doc' },
  '.txt': { mime: 'text/plain', kind: 'doc' },
  '.md': { mime: 'text/markdown', kind: 'doc' },
  '.rtf': { mime: 'application/rtf', kind: 'doc' },
  '.xlsx': { mime: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', kind: 'sheet' },
  '.xls': { mime: 'application/vnd.ms-excel', kind: 'sheet' },
  '.csv': { mime: 'text/csv', kind: 'sheet' },
  '.tsv': { mime: 'text/tab-separated-values', kind: 'sheet' },
  '.pptx': { mime: 'application/vnd.openxmlformats-officedocument.presentationml.presentation', kind: 'ppt' },
  '.ppt': { mime: 'application/vnd.ms-powerpoint', kind: 'ppt' },
  '.pdf': { mime: 'application/pdf', kind: 'pdf' },
};

function esc(str = '') {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

export function inferDocMeta(fileName = '', mime = '') {
  const name = String(fileName || '').trim();
  const dot = name.lastIndexOf('.');
  const ext = dot >= 0 ? name.slice(dot).toLowerCase() : '';
  if (EXT_INFO[ext]) {
    return { mime: EXT_INFO[ext].mime, docKind: EXT_INFO[ext].kind, ext };
  }
  const m = String(mime || '').toLowerCase();
  if (m.includes('pdf')) return { mime: 'application/pdf', docKind: 'pdf', ext: '.pdf' };
  if (m.includes('spreadsheet') || m.includes('excel') || m.includes('csv') || m.includes('tab-separated')) {
    return { mime: m || EXT_INFO['.xlsx'].mime, docKind: 'sheet', ext: ext || '.xlsx' };
  }
  if (m.includes('presentation') || m.includes('powerpoint')) {
    return { mime: m || EXT_INFO['.pptx'].mime, docKind: 'ppt', ext: ext || '.pptx' };
  }
  return { mime: m || EXT_INFO['.docx'].mime, docKind: 'doc', ext: ext || '.docx' };
}

export function isOfficeAttachmentFile(file, { includePdf = false } = {}) {
  if (!file) return false;
  const name = String(file.name || '').toLowerCase();
  const dot = name.lastIndexOf('.');
  const ext = dot >= 0 ? name.slice(dot) : '';
  if (!includePdf && ext === '.pdf') return false;
  return Boolean(EXT_INFO[ext]);
}

export function formatDocSize(bytes = 0) {
  const n = Number(bytes) || 0;
  if (n <= 0) return '';
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${Math.max(1, Math.round(n / 1024))} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

function kindBadgeIcon(kind = 'doc') {
  if (kind === 'sheet') {
    return '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2"/><line x1="3" y1="9" x2="21" y2="9"/><line x1="3" y1="15" x2="21" y2="15"/><line x1="9" y1="3" x2="9" y2="21"/></svg>';
  }
  if (kind === 'ppt') {
    return '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="3" width="20" height="14" rx="2"/><line x1="8" y1="21" x2="16" y2="21"/><line x1="12" y1="17" x2="12" y2="21"/></svg>';
  }
  if (kind === 'pdf') {
    return '';
  }
  return '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="8" y1="13" x2="16" y2="13"/><line x1="8" y1="17" x2="13" y2="17"/></svg>';
}

function kindBadgeLabel(kind = 'doc') {
  if (kind === 'sheet') return '表格';
  if (kind === 'ppt') return '演示';
  if (kind === 'pdf') return 'PDF';
  return '文档';
}

function colLetters(idx) {
  let n = Math.max(0, idx) + 1;
  let s = '';
  while (n > 0) {
    const rem = (n - 1) % 26;
    s = String.fromCharCode(65 + rem) + s;
    n = Math.floor((n - 1) / 26);
  }
  return s;
}

export function openInsertDocPopover(anchorBtn, { onImportFile, onCreateBlank }) {
  document.querySelectorAll('.doc-insert-popover').forEach((el) => el.remove());
  const pop = document.createElement('div');
  pop.className = 'doc-insert-popover';
  pop.innerHTML = `
    <button type="button" class="doc-insert-item" data-act="import">导入文件</button>
    <button type="button" class="doc-insert-item" data-act="doc">新建文档</button>
    <button type="button" class="doc-insert-item" data-act="sheet">新建表格</button>
    <button type="button" class="doc-insert-item" data-act="ppt">新建演示</button>
  `;
  document.body.appendChild(pop);

  const r = anchorBtn.getBoundingClientRect();
  const left = Math.max(10, Math.min(window.innerWidth - 170, r.left));
  const top = Math.min(window.innerHeight - 180, r.bottom + 6);
  pop.style.left = `${left}px`;
  pop.style.top = `${top}px`;

  let closed = false;
  const close = () => {
    if (closed) return;
    closed = true;
    window.removeEventListener('runnote:close-modals', close);
    window.removeEventListener('keydown', onPopKey, true);
    document.removeEventListener('mousedown', onDocDown, true);
    pop.remove();
  };
  const onPopKey = (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopImmediatePropagation();
      close();
    }
  };
  const onDocDown = (e) => {
    if (!pop.contains(e.target) && e.target !== anchorBtn && !anchorBtn.contains(e.target)) {
      close();
    }
  };
  window.addEventListener('runnote:close-modals', close);
  window.addEventListener('keydown', onPopKey, true);
  setTimeout(() => {
    if (!closed) document.addEventListener('mousedown', onDocDown, true);
  }, 0);

  pop.addEventListener('click', (e) => {
    const item = e.target.closest('[data-act]');
    if (!item) return;
    const act = item.dataset.act;
    close();
    if (act === 'import') onImportFile?.();
    else onCreateBlank?.(act);
  });
}

export function mountDocBlockController({ hostEl, docData, ctx, readOnly = false, onMutate, onDeleteDoc }) {
  const initAnns = parsePdfAnnotationsAttr(
    hostEl?.getAttribute?.('data-pdf-annotations') || '',
    docData.pdfAnnotations
  );
  let state = {
    id: docData.id,
    assetId: docData.assetId || '',
    fileName: docData.fileName || '未命名文档.docx',
    mime: docData.mime || EXT_INFO['.docx'].mime,
    docKind: docData.docKind || docData.kind || inferDocMeta(docData.fileName, docData.mime).docKind,
    sizeBytes: Number(docData.sizeBytes || docData.fileSize) || 0,
    pageCount: Number(docData.pageCount) || 0,
    previewText: String(docData.previewText || ''),
    pdfAnnotations: initAnns,
    updatedAt: docData.updatedAt || new Date().toISOString(),
  };

  function syncAnnotationsAttr() {
    if (state.docKind !== 'pdf') return;
    const raw = serializePdfAnnotationsAttr(state.pdfAnnotations);
    if (raw) hostEl.setAttribute('data-pdf-annotations', raw);
    else hostEl.removeAttribute('data-pdf-annotations');
  }

  function render() {
    const kind = state.docKind || 'doc';
    const sizeTxt = formatDocSize(state.sizeBytes);
    const metaParts = [];
    if (kind === 'pdf' && state.pageCount > 0) metaParts.push(`${state.pageCount} 页`);
    if (sizeTxt) metaParts.push(sizeTxt);
    if (kind === 'pdf' && countPdfAnnotationStrokes(state.pdfAnnotations) > 0) metaParts.push('已批注');
    const subTxt = metaParts.join(' · ');
    syncAnnotationsAttr();
    hostEl.innerHTML = `
      <div class="rn-doc-card-inner" role="button" tabindex="0">
        <div class="rn-doc-card-left">
          <span class="doc-kind-badge is-${esc(kind)}">${kindBadgeIcon(kind)}<span>${esc(kindBadgeLabel(kind))}</span></span>
          <div class="rn-doc-card-meta">
            <div class="rn-doc-card-name">${esc(state.fileName)}</div>
            ${subTxt ? `<div class="rn-doc-card-sub">${esc(subTxt)}</div>` : ''}
          </div>
        </div>
        <div class="rn-doc-card-actions">
          <button type="button" class="text-tool-btn" data-doc-act="export">导出</button>
          ${readOnly ? '' : '<button type="button" class="text-tool-btn danger-text" data-doc-act="delete">删除</button>'}
        </div>
      </div>
    `;
  }

  async function triggerExport() {
    if (!state.assetId) return;
    if (ctx.api?.isDesktop?.() && ctx.api?.office_export_asset) {
      const res = await ctx.api.office_export_asset(state.assetId, state.fileName);
      if (res?.ok) ctx.onNotify?.('已导出', 'info');
      else if (!res?.cancelled) ctx.onNotify?.(res?.error || '导出失败', 'error');
      return;
    }
    const url = await ctx.getAssetUrl?.(state.assetId);
    if (!url) return;
    const a = document.createElement('a');
    a.href = url;
    a.download = state.fileName || '文档';
    a.click();
  }

  function openModal(startInEditMode = false) {
    if (state.docKind === 'pdf') {
      openInlinePdfViewerModal({
        hostEl,
        docData: state,
        ctx,
        readOnly,
        onSaveAnnotations:
          !readOnly && onMutate
            ? (nextAnnotations, resolvedPages) => {
                state = {
                  ...state,
                  pdfAnnotations: nextAnnotations,
                  pageCount: Number(resolvedPages) || state.pageCount,
                  updatedAt: new Date().toISOString(),
                };
                render();
                onMutate(state);
              }
            : null,
      });
      return;
    }
    openDocPreviewAndEditModal({
      docData: state,
      ctx,
      readOnly,
      startInEditMode: startInEditMode && !readOnly,
      onUpdateDoc:
        !readOnly && onMutate
          ? (updated) => {
              state = { ...state, ...updated, updatedAt: new Date().toISOString() };
              render();
              onMutate(state);
            }
          : null,
    });
  }

  const onClick = (e) => {
    const actBtn = e.target.closest('[data-doc-act]');
    if (actBtn) {
      e.preventDefault();
      e.stopPropagation();
      const act = actBtn.dataset.docAct;
      if (act === 'export') triggerExport();
      else if (act === 'delete' && !readOnly) onDeleteDoc?.();
      return;
    }
    e.preventDefault();
    e.stopPropagation();
    openModal(false);
  };

  hostEl.addEventListener('click', onClick);
  render();

  return {
    openEditor() {
      openModal(true);
    },
    updateData(next) {
      state = { ...state, ...next };
      render();
    },
    destroy() {
      hostEl.removeEventListener('click', onClick);
    },
  };
}

export async function openDocPreviewAndEditModal({
  docData,
  ctx,
  readOnly = false,
  startInEditMode = false,
  onUpdateDoc: rawOnUpdateDoc = null,
  onSaved = null,
}) {
  if (!docData?.assetId) {
    ctx.onNotify?.('文档资源缺失', 'error');
    return;
  }
  const onUpdateDoc = !readOnly ? rawOnUpdateDoc || onSaved : null;
  const IS_MAC =
    /Mac|iPod|iPhone|iPad/.test((typeof navigator !== 'undefined' && navigator.platform) || '') ||
    (typeof document !== 'undefined' && document.documentElement?.dataset?.platform === 'macos');

  const backdrop = document.createElement('div');
  backdrop.className = 'doc-modal-backdrop';
  backdrop.innerHTML = `
    <div class="doc-modal-shell" role="dialog" aria-modal="true">
      <header class="doc-modal-head" id="doc-modal-head"></header>
      <div class="doc-modal-body" id="doc-modal-body">
        <div style="margin:auto;color:var(--text-muted);font-size:13.5px;">加载中…</div>
      </div>
    </div>
  `;
  document.body.appendChild(backdrop);

  const headEl = backdrop.querySelector('#doc-modal-head');
  const bodyEl = backdrop.querySelector('#doc-modal-body');

  let closed = false;
  let isEditing = false;
  let saving = false;
  let parsed = null;
  let pdfSessionId = '';
  let pdfPage = 1;
  let pdfPageCount = 1;
  let curSheetIdx = 0;
  let curSlideIdx = 0;

  let draftName = docData.fileName || '未命名文档';
  let draftText = '';
  let draftSheets = [];
  let draftSlides = [];

  const cleanupAndClose = () => {
    if (closed) return;
    closed = true;
    window.removeEventListener('runnote:close-modals', cleanupAndClose);
    window.removeEventListener('keydown', onKeyDown, true);
    if (pdfSessionId && ctx.api?.pdf_close_session) {
      ctx.api.pdf_close_session(pdfSessionId).catch(() => {});
    }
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
    const mod = IS_MAC ? (e.metaKey && !e.ctrlKey) : (e.ctrlKey && !e.metaKey);
    if (mod && !e.altKey && !e.shiftKey && e.key.toLowerCase() === 's') {
      e.preventDefault();
      e.stopImmediatePropagation();
      if (isEditing) saveEdits();
    }
  };
  window.addEventListener('runnote:close-modals', cleanupAndClose);
  window.addEventListener('keydown', onKeyDown, true);
  backdrop.addEventListener('mousedown', (e) => {
    if (e.target === backdrop) cleanupAndClose();
  });

  function resetDraftFromParsed() {
    draftName = parsed?.fileName || docData.fileName || '未命名文档';
    draftText = String(parsed?.editableText ?? '');
    draftSheets = structuredClone(parsed?.sheets || [{ name: 'Sheet1', rows: [['']] }]);
    draftSlides = structuredClone(parsed?.slides || [{ title: '', body: '' }]);
    curSheetIdx = Math.min(curSheetIdx, Math.max(0, draftSheets.length - 1));
    curSlideIdx = Math.min(curSlideIdx, Math.max(0, draftSlides.length - 1));
  }

  function renderHeader() {
    const kind = parsed?.docKind || docData.docKind || 'doc';
    const canEdit = Boolean(parsed?.editable && !parsed?.truncated && onUpdateDoc);
    const canOpenExt = Boolean(ctx.api?.isDesktop?.() && ctx.api?.office_open_external);
    headEl.innerHTML = `
      <div class="doc-modal-head-left">
        <span class="doc-kind-badge is-${esc(kind)}">${kindBadgeIcon(kind)}<span>${esc(kindBadgeLabel(kind))}</span></span>
        ${
          isEditing
            ? `<input id="doc-title-edit" class="doc-modal-title-input" type="text" value="${esc(draftName)}" />`
            : `<div class="doc-modal-title">${esc(draftName)}</div>`
        }
      </div>
      <div class="doc-modal-head-actions">
        ${
          isEditing
            ? `<button type="button" class="btn btn-primary btn-sm" data-m-act="save" ${saving ? 'disabled' : ''}>保存</button>
               <button type="button" class="btn btn-soft btn-sm" data-m-act="cancel-edit" ${saving ? 'disabled' : ''}>取消</button>`
            : `${canEdit ? '<button type="button" class="btn btn-primary btn-sm" data-m-act="edit">编辑</button>' : ''}
               <button type="button" class="btn btn-soft btn-sm" data-m-act="tts">朗读</button>
               ${canOpenExt ? '<button type="button" class="btn btn-soft btn-sm" data-m-act="open-ext">外部打开</button>' : ''}
               <button type="button" class="btn btn-soft btn-sm" data-m-act="export">导出</button>
               <button type="button" class="btn btn-soft btn-sm" data-m-act="close">关闭</button>`
        }
      </div>
    `;
    const titleInp = headEl.querySelector('#doc-title-edit');
    if (titleInp) {
      titleInp.addEventListener('input', () => {
        draftName = titleInp.value;
      });
    }
  }

  async function renderPdfBody() {
    bodyEl.innerHTML = `
      <div class="doc-ppt-bar">
        <div class="doc-ppt-pills">
          <button type="button" class="btn btn-soft btn-sm" data-pdf-nav="-1" ${pdfPage <= 1 ? 'disabled' : ''}>上一页</button>
          <span style="font-size:13px;color:var(--text-secondary);padding:0 8px;">${pdfPage} / ${pdfPageCount}</span>
          <button type="button" class="btn btn-soft btn-sm" data-pdf-nav="1" ${pdfPage >= pdfPageCount ? 'disabled' : ''}>下一页</button>
        </div>
      </div>
      <div class="doc-pdf-stage" id="doc-pdf-stage">
        <div style="color:var(--text-muted);font-size:13px;">渲染中…</div>
      </div>
    `;
    if (!pdfSessionId || !ctx.api?.pdf_render_page) {
      bodyEl.querySelector('#doc-pdf-stage').innerHTML = '<div style="color:var(--text-muted);">点击右上角导出查看</div>';
      return;
    }
    const r = await ctx.api.pdf_render_page(pdfSessionId, pdfPage, 1400);
    if (closed) return;
    const stage = bodyEl.querySelector('#doc-pdf-stage');
    if (!stage) return;
    if (r?.ok && r.dataUrl) {
      stage.innerHTML = `<img class="doc-pdf-img" src="${r.dataUrl}" alt="PDF" />`;
    } else {
      stage.innerHTML = `<div style="color:var(--danger);">${esc(r?.error || '渲染失败')}</div>`;
    }
  }

  function renderWordBody() {
    if (isEditing) {
      bodyEl.innerHTML = `<textarea id="doc-word-ta" class="doc-word-editor" placeholder="输入内容…">${esc(draftText)}</textarea>`;
      const ta = bodyEl.querySelector('#doc-word-ta');
      ta?.addEventListener('input', () => {
        draftText = ta.value;
      });
      ta?.focus();
      return;
    }
    const blocks = parsed?.blocks || [];
    if (!blocks.length) {
      bodyEl.innerHTML = `<div class="doc-word-sheet"><p style="color:var(--text-muted);">（空白文档）</p></div>`;
      return;
    }
    const htmlParts = blocks.map((b) => {
      if (b.type === 'h1') return `<h1>${esc(b.text)}</h1>`;
      if (b.type === 'h2') return `<h2>${esc(b.text)}</h2>`;
      if (b.type === 'h3') return `<h3>${esc(b.text)}</h3>`;
      if (b.type === 'table' && Array.isArray(b.rows) && b.rows.length) {
        const [hdr, ...rest] = b.rows;
        const ths = hdr.map((c) => `<th>${esc(c)}</th>`).join('');
        const trs = rest.map((r) => `<tr>${r.map((c) => `<td>${esc(c)}</td>`).join('')}</tr>`).join('');
        return `<table><thead><tr>${ths}</tr></thead><tbody>${trs}</tbody></table>`;
      }
      return `<p>${esc(b.text)}</p>`;
    });
    bodyEl.innerHTML = `<div class="doc-word-sheet">${htmlParts.join('')}</div>`;
  }

  function renderSheetBody() {
    const sheets = isEditing ? draftSheets : (parsed?.sheets || [{ name: 'Sheet1', rows: [['']] }]);
    curSheetIdx = Math.max(0, Math.min(curSheetIdx, sheets.length - 1));
    const cur = sheets[curSheetIdx] || { name: 'Sheet1', rows: [['']] };
    const rows = cur.rows?.length ? cur.rows : [['']];
    const colCount = Math.max(1, ...rows.map((r) => r.length));

    const tabsHtml = sheets
      .map(
        (sh, i) =>
          `<button type="button" class="doc-sheet-tab${i === curSheetIdx ? ' active' : ''}" data-sh-idx="${i}">${esc(sh.name || `Sheet${i + 1}`)}</button>`
      )
      .join('');

    const editBtns = isEditing
      ? `<div style="display:flex;gap:6px;flex-wrap:wrap;">
           <button type="button" class="btn btn-soft btn-sm" data-sh-act="add-row">+ 行</button>
           <button type="button" class="btn btn-soft btn-sm" data-sh-act="add-col">+ 列</button>
           ${
             parsed?.format !== 'csv' && parsed?.format !== 'tsv'
               ? `<button type="button" class="btn btn-soft btn-sm" data-sh-act="add-sheet">+ 工作表</button>
                  ${sheets.length > 1 ? '<button type="button" class="btn btn-soft btn-sm" data-sh-act="del-sheet">删表</button>' : ''}`
               : ''
           }
         </div>`
      : '';

    const colHeaders = Array.from({ length: colCount }, (_, c) => `<th>${colLetters(c)}</th>`).join('');
    const trsHtml = rows
      .map((r, rIdx) => {
        const cellsHtml = Array.from({ length: colCount }, (_, cIdx) => {
          const val = r[cIdx] ?? '';
          if (isEditing) {
            return `<td><input class="doc-sheet-cell-input" type="text" data-r="${rIdx}" data-c="${cIdx}" value="${esc(val)}" /></td>`;
          }
          return `<td><div class="doc-sheet-cell-view">${esc(val)}</div></td>`;
        }).join('');
        return `<tr><td class="row-num">${rIdx + 1}</td>${cellsHtml}</tr>`;
      })
      .join('');

    bodyEl.innerHTML = `
      <div class="doc-sheet-bar">
        <div class="doc-sheet-tabs">${tabsHtml}</div>
        ${editBtns}
      </div>
      <div class="doc-sheet-grid-wrap">
        <table class="doc-sheet-table">
          <thead><tr><th class="row-num">#</th>${colHeaders}</tr></thead>
          <tbody>${trsHtml}</tbody>
        </table>
      </div>
    `;
  }

  function renderPptBody() {
    const slides = isEditing ? draftSlides : (parsed?.slides || [{ title: '', body: '' }]);
    curSlideIdx = Math.max(0, Math.min(curSlideIdx, slides.length - 1));
    const cur = slides[curSlideIdx] || { title: '', body: '' };

    const pillsHtml = slides
      .map(
        (_, i) =>
          `<button type="button" class="doc-sheet-tab${i === curSlideIdx ? ' active' : ''}" data-sl-idx="${i}">第 ${i + 1} 页</button>`
      )
      .join('');

    const navRight = isEditing
      ? `<div style="display:flex;gap:6px;">
           <button type="button" class="btn btn-soft btn-sm" data-sl-act="add">+ 页</button>
           ${slides.length > 1 ? '<button type="button" class="btn btn-soft btn-sm" data-sl-act="del">删页</button>' : ''}
         </div>`
      : `<div style="display:flex;gap:6px;align-items:center;">
           <button type="button" class="btn btn-soft btn-sm" data-sl-nav="-1" ${curSlideIdx <= 0 ? 'disabled' : ''}>上一页</button>
           <span style="font-size:12.5px;color:var(--text-muted);">${curSlideIdx + 1} / ${slides.length}</span>
           <button type="button" class="btn btn-soft btn-sm" data-sl-nav="1" ${curSlideIdx >= slides.length - 1 ? 'disabled' : ''}>下一页</button>
         </div>`;

    if (isEditing) {
      bodyEl.innerHTML = `
        <div class="doc-ppt-bar">
          <div class="doc-ppt-pills">${pillsHtml}</div>
          ${navRight}
        </div>
        <div class="doc-ppt-edit-form">
          <input id="doc-ppt-title-inp" class="doc-ppt-title-field" type="text" placeholder="页标题" value="${esc(cur.title || '')}" />
          <textarea id="doc-ppt-body-ta" class="doc-ppt-body-field" placeholder="页内容">${esc(cur.body || '')}</textarea>
        </div>
      `;
      const tInp = bodyEl.querySelector('#doc-ppt-title-inp');
      const bTa = bodyEl.querySelector('#doc-ppt-body-ta');
      tInp?.addEventListener('input', () => {
        draftSlides[curSlideIdx].title = tInp.value;
      });
      bTa?.addEventListener('input', () => {
        draftSlides[curSlideIdx].body = bTa.value;
      });
      return;
    }

    bodyEl.innerHTML = `
      <div class="doc-ppt-bar">
        <div class="doc-ppt-pills">${pillsHtml}</div>
        ${navRight}
      </div>
      <div class="doc-ppt-stage">
        <div class="doc-ppt-slide-card">
          <div class="doc-ppt-slide-title">${esc(cur.title || `第 ${curSlideIdx + 1} 页`)}</div>
          <div class="doc-ppt-slide-body">${esc(cur.body || '')}</div>
        </div>
      </div>
    `;
  }

  function renderExternalOnlyBody() {
    const sizeTxt = formatDocSize(parsed?.sizeBytes || docData.sizeBytes);
    bodyEl.innerHTML = `
      <div class="doc-word-sheet" style="text-align:center;padding:48px 24px;">
        <div style="font-size:16px;font-weight:600;margin-bottom:6px;">${esc(draftName)}</div>
        ${sizeTxt ? `<div style="font-size:13px;color:var(--text-muted);margin-bottom:18px;">${esc(sizeTxt)}</div>` : ''}
        <div style="display:flex;justify-content:center;gap:10px;">
          ${ctx.api?.isDesktop?.() ? '<button type="button" class="btn btn-primary btn-sm" data-m-act="open-ext">外部打开</button>' : ''}
          <button type="button" class="btn btn-soft btn-sm" data-m-act="export">导出</button>
        </div>
      </div>
    `;
  }

  function renderAll() {
    renderHeader();
    if (!parsed) return;
    if (parsed.externalOnly) {
      renderExternalOnlyBody();
      return;
    }
    if (parsed.docKind === 'pdf') {
      renderPdfBody();
    } else if (parsed.docKind === 'sheet') {
      renderSheetBody();
    } else if (parsed.docKind === 'ppt') {
      renderPptBody();
    } else {
      renderWordBody();
    }
  }

  async function saveEdits() {
    if (saving || !isEditing || !onUpdateDoc) return;
    if (!ctx.api?.office_save_edited) {
      ctx.onNotify?.('当前环境不支持保存', 'error');
      return;
    }
    saving = true;
    renderHeader();
    try {
      const cleanName = (draftName || '').trim() || docData.fileName || '未命名文档';
      const payload = {
        docKind: parsed.docKind,
        editableText: draftText,
        sheets: draftSheets,
        slides: draftSlides,
      };
      const saveRes = await ctx.api.office_save_edited(payload, cleanName, docData.mime);
      if (closed) return;
      if (!saveRes?.ok) {
        ctx.onNotify?.(saveRes?.error || '保存失败', 'error');
        return;
      }
      docData = {
        ...docData,
        assetId: saveRes.assetId,
        fileName: saveRes.fileName,
        mime: saveRes.mime,
        docKind: saveRes.docKind,
        sizeBytes: saveRes.sizeBytes,
      };
      const reParsed = await ctx.api.office_parse_asset(docData.assetId, docData.fileName, docData.mime);
      if (closed) return;
      if (reParsed?.ok) {
        parsed = reParsed;
        resetDraftFromParsed();
      }
      isEditing = false;
      onUpdateDoc({
        assetId: docData.assetId,
        fileName: docData.fileName,
        mime: docData.mime,
        docKind: docData.docKind,
        sizeBytes: docData.sizeBytes,
      });
      ctx.onNotify?.('已保存', 'info');
    } finally {
      saving = false;
      if (!closed) renderAll();
    }
  }

  backdrop.addEventListener('input', (e) => {
    const cellInp = e.target.closest('.doc-sheet-cell-input');
    if (cellInp && isEditing) {
      const r = Number(cellInp.dataset.r);
      const c = Number(cellInp.dataset.c);
      const cur = draftSheets[curSheetIdx];
      if (cur) {
        while (cur.rows.length <= r) cur.rows.push([]);
        while (cur.rows[r].length <= c) cur.rows[r].push('');
        cur.rows[r][c] = cellInp.value;
      }
    }
  });

  backdrop.addEventListener('click', async (e) => {
    const mBtn = e.target.closest('[data-m-act]');
    if (mBtn) {
      const act = mBtn.dataset.mAct;
      if (act === 'close') cleanupAndClose();
      else if (act === 'edit') {
        resetDraftFromParsed();
        isEditing = true;
        renderAll();
      } else if (act === 'cancel-edit') {
        resetDraftFromParsed();
        isEditing = false;
        renderAll();
      } else if (act === 'save') {
        await saveEdits();
      } else if (act === 'tts') {
        const speakSrc = parsed?.editableText || parsed?.previewText || docData?.previewText || draftText || '';
        startTtsForText(speakSrc);
      } else if (act === 'open-ext' && ctx.api?.office_open_external) {
        const r = await ctx.api.office_open_external(docData.assetId, draftName || docData.fileName);
        if (!r?.ok) ctx.onNotify?.(r?.error || '打开失败', 'error');
      } else if (act === 'export') {
        if (ctx.api?.isDesktop?.() && ctx.api?.office_export_asset) {
          const r = await ctx.api.office_export_asset(docData.assetId, draftName || docData.fileName);
          if (r?.ok) ctx.onNotify?.('已导出', 'info');
          else if (!r?.cancelled) ctx.onNotify?.(r?.error || '导出失败', 'error');
        }
      }
      return;
    }

    const shTab = e.target.closest('[data-sh-idx]');
    if (shTab) {
      curSheetIdx = Number(shTab.dataset.shIdx) || 0;
      renderSheetBody();
      return;
    }

    const shAct = e.target.closest('[data-sh-act]');
    if (shAct && isEditing) {
      const act = shAct.dataset.shAct;
      const cur = draftSheets[curSheetIdx];
      if (!cur) return;
      const cols = Math.max(1, ...cur.rows.map((r) => r.length));
      if (act === 'add-row') {
        cur.rows.push(Array(cols).fill(''));
      } else if (act === 'add-col') {
        cur.rows.forEach((r) => {
          while (r.length < cols) r.push('');
          r.push('');
        });
      } else if (act === 'add-sheet') {
        draftSheets.push({ name: `Sheet${draftSheets.length + 1}`, rows: [['', ''], ['', '']] });
        curSheetIdx = draftSheets.length - 1;
      } else if (act === 'del-sheet' && draftSheets.length > 1) {
        draftSheets.splice(curSheetIdx, 1);
        curSheetIdx = Math.max(0, curSheetIdx - 1);
      }
      renderSheetBody();
      return;
    }

    const slPill = e.target.closest('[data-sl-idx]');
    if (slPill) {
      curSlideIdx = Number(slPill.dataset.slIdx) || 0;
      renderPptBody();
      return;
    }

    const slNav = e.target.closest('[data-sl-nav]');
    if (slNav) {
      const delta = Number(slNav.dataset.slNav) || 0;
      const slides = parsed?.slides || [];
      curSlideIdx = Math.max(0, Math.min(slides.length - 1, curSlideIdx + delta));
      renderPptBody();
      return;
    }

    const slAct = e.target.closest('[data-sl-act]');
    if (slAct && isEditing) {
      const act = slAct.dataset.slAct;
      if (act === 'add') {
        draftSlides.splice(curSlideIdx + 1, 0, { title: '', body: '' });
        curSlideIdx += 1;
      } else if (act === 'del' && draftSlides.length > 1) {
        draftSlides.splice(curSlideIdx, 1);
        curSlideIdx = Math.max(0, curSlideIdx - 1);
      }
      renderPptBody();
      return;
    }

    const pdfNav = e.target.closest('[data-pdf-nav]');
    if (pdfNav) {
      const delta = Number(pdfNav.dataset.pdfNav) || 0;
      pdfPage = Math.max(1, Math.min(pdfPageCount, pdfPage + delta));
      await renderPdfBody();
    }
  });

  renderHeader();

  try {
    const res = await ctx.api?.office_parse_asset?.(docData.assetId, docData.fileName, docData.mime);
    if (closed) return;
    if (!res?.ok) {
      bodyEl.innerHTML = `<div style="margin:auto;color:var(--danger);">${esc(res?.error || '打开文档失败')}</div>`;
      return;
    }
    parsed = res;
    if (parsed.pdfSession?.sessionId) {
      pdfSessionId = parsed.pdfSession.sessionId;
      pdfPageCount = Math.max(1, Number(parsed.pdfSession.pageCount) || 1);
      pdfPage = 1;
    }
    resetDraftFromParsed();
    isEditing = Boolean(startInEditMode && parsed.editable && !parsed.truncated && onUpdateDoc);
    renderAll();
  } catch (err) {
    if (!closed) {
      bodyEl.innerHTML = `<div style="margin:auto;color:var(--danger);">${esc(err?.message || '打开文档失败')}</div>`;
    }
  }
}
