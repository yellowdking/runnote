/**
 * 润记 (RunNote) — 图文笔记编辑器 (Text Editor)
 * 特性：富文本 / Markdown 快捷混合编辑、选中悬浮格式胶囊、Ctrl+V 加密贴图、
 *       内嵌涂鸦/导图/拓扑圆角快照卡片（直达原图 + 刷新快照）、Markdown/PNG/SVG 导出。
 */

import { inlineBlockRegistry } from '../core/registry.js';
import { openPdfZoneModal, openPerspectiveCropModal } from '../ocr_studio.js';
import {
  bindImageLayoutController,
  computeInitialImageWidthPct,
  decorateFigureControls,
  formatImageAltMeta,
  openZoomLightbox,
  parseImageAltMeta,
  probeImageNaturalWidth,
  readFileAsDataUrl,
  stripTransientMediaDom,
  transcodeFileToPngDataUrl,
} from './text/image-layout.js';
import { lockPreviewStageReadOnly, mountPreviewInkController } from './text/preview-ink.js';
import {
  parsePdfAnnotationsAttr,
  renderTextNoteLongCanvas,
  serializePdfAnnotationsAttr,
} from './text/pdf-viewer.js';
import {
  bindTableToolsController,
  serializeTableToMarkdown,
  tryParseGfmTableAt,
} from './text/table-tools.js';
import {
  bindWikiLinksController,
  buildWikiLinkAnchorHtml,
  parseWikiLinkInner,
} from './text/wikilinks.js';
import {
  VIDEO_ICON_SVG,
  importVideoFromBrowserFile,
  mountVideoBlockController,
} from './text/video-embed.js';

export { lockPreviewStageReadOnly, mountPreviewInkController };
import {
  TRANSLATE_ICON_SVG,
  VOICE_ICON_SVG,
  mountVoiceClipController,
  openTranslateModal,
  openVoiceNotePickerModal,
  probeAudioDurationMs,
} from './voice-editor.js';
import { convertVideoFileToGifDataUrl, isVideoFile } from './video-gif.js';
import {
  DOC_ICON_SVG,
  inferDocMeta,
  isOfficeAttachmentFile,
  mountDocBlockController,
  openInsertDocPopover,
} from './doc-attachment.js';

const IS_MAC =
  /Mac|iPod|iPhone|iPad/.test((typeof navigator !== 'undefined' && navigator.platform) || '') ||
  (typeof document !== 'undefined' && document.documentElement?.dataset?.platform === 'macos');
let lastImeEndTs = 0;
if (typeof window !== 'undefined') {
  window.addEventListener('compositionend', () => {
    lastImeEndTs = Date.now();
  }, true);
}
const CANVAS_FONT_SANS = '-apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei UI", "Segoe UI", sans-serif';
const SVG_FONT_SANS = '-apple-system, BlinkMacSystemFont, PingFang SC, Microsoft YaHei UI, Segoe UI, sans-serif';

function escapeHtml(str = '') {
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

/** 轻量 Markdown -> 安全 HTML（兼容后端模板纯 Markdown、GFM 管道表格与已有 HTML） */
function markdownToHtml(md = '') {
  if (!md || typeof md !== 'string') return '';
  const lines = md.replace(/\r\n/g, '\n').split('\n');
  const out = [];
  let inCode = false;
  let codeLines = [];
  let inUl = false;
  let inOl = false;
  let blankCount = 0;

  const flushUl = () => {
    if (inUl) {
      out.push('</ul>');
      inUl = false;
    }
  };
  const flushOl = () => {
    if (inOl) {
      out.push('</ol>');
      inOl = false;
    }
  };
  const flushLists = () => {
    flushUl();
    flushOl();
  };

  const inlineFormat = (text) => {
    const stashed = [];
    const stash = (frag) => {
      const tok = `\x00RNINL_${stashed.length}\x00`;
      stashed.push(frag);
      return tok;
    };
    let work = String(text || '').replace(/`([^`]+)`/g, (_, c) => stash(`<code>${escapeHtml(c)}</code>`));
    work = work.replace(/\[\[([^\[\]\r\n]+?)\]\]/g, (full, inner) => {
      const { noteId, noteTitle } = parseWikiLinkInner(inner);
      return noteTitle ? stash(buildWikiLinkAnchorHtml(noteId, noteTitle)) : escapeHtml(full);
    });
    let s = escapeHtml(work);
    s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
    s = s.replace(/\*([^*]+)\*/g, '<em>$1</em>');
    s = s.replace(/==([^=]+)==/g, '<mark>$1</mark>');
    return s.replace(/\x00RNINL_(\d+)\x00/g, (_, i) => stashed[Number(i)] || '');
  };

  for (let idx = 0; idx < lines.length; idx++) {
    const raw = lines[idx];
    if (raw.trim().startsWith('```')) {
      flushLists();
      blankCount = 0;
      if (!inCode) {
        inCode = true;
        codeLines = [];
      } else {
        out.push(`<pre><code>${escapeHtml(codeLines.join('\n'))}</code></pre>`);
        inCode = false;
      }
      continue;
    }
    if (inCode) {
      codeLines.push(raw);
      continue;
    }

    const line = raw;
    const stripped = line.trim();
    if (stripped === '') {
      flushLists();
      blankCount++;
      if (blankCount >= 2) {
        out.push('<p><br></p>');
      }
      continue;
    }
    blankCount = 0;

    const gfmTable = tryParseGfmTableAt(lines, idx, inlineFormat);
    if (gfmTable) {
      flushLists();
      out.push(gfmTable.html);
      idx = gfmTable.nextIdx;
      continue;
    }

    const todoMatch = line.match(/^\s*-\s+\[([ xX])\]\s+(.*)$/);
    if (todoMatch) {
      flushLists();
      const checked = todoMatch[1].toLowerCase() === 'x';
      const dueMatch = todoMatch[2].match(/@(\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2})?)/);
      const dueAttr = dueMatch ? ` data-due="${escapeHtml(dueMatch[1].replace('T', ' '))}"` : '';
      out.push(
        `<div class="text-todo-item${checked ? ' done' : ''}" data-todo="1"${dueAttr}>` +
          `<input type="checkbox" class="text-todo-checkbox"${checked ? ' checked' : ''} />` +
          `<span class="text-todo-text">${inlineFormat(todoMatch[2])}</span>` +
          `</div>`
      );
      continue;
    }

    const ulMatch = line.match(/^\s*[-*]\s+(.*)$/);
    if (ulMatch) {
      flushOl();
      if (!inUl) {
        out.push('<ul>');
        inUl = true;
      }
      out.push(`<li>${inlineFormat(ulMatch[1])}</li>`);
      continue;
    }

    const olMatch = line.match(/^\s*\d+\.\s+(.*)$/);
    if (olMatch) {
      flushUl();
      if (!inOl) {
        out.push('<ol>');
        inOl = true;
      }
      out.push(`<li>${inlineFormat(olMatch[1])}</li>`);
      continue;
    }
    flushLists();

    if (/^###\s+/.test(line)) {
      out.push(`<h3>${inlineFormat(line.replace(/^###\s+/, ''))}</h3>`);
    } else if (/^##\s+/.test(line)) {
      out.push(`<h2>${inlineFormat(line.replace(/^##\s+/, ''))}</h2>`);
    } else if (/^#\s+/.test(line)) {
      out.push(`<h1>${inlineFormat(line.replace(/^#\s+/, ''))}</h1>`);
    } else if (/^>\s?/.test(line)) {
      out.push(`<blockquote>${inlineFormat(line.replace(/^>\s?/, ''))}</blockquote>`);
    } else if (/^---+$/.test(stripped)) {
      out.push('<hr />');
    } else {
      const voiceBlockMatch = stripped.match(/^!\[[^\]]*\]\(voice:\/\/([A-Za-z0-9_-]{1,96})\)$/i);
      const docBlockMatch = stripped.match(/^!\[[^\]]*\]\(doc:\/\/([A-Za-z0-9_-]{1,96})\)$/i);
      const videoBlockMatch = stripped.match(/^!\[[^\]]*\]\(video:\/\/([A-Za-z0-9_-]{1,96})\)$/i);
      const assetImgMatch = stripped.match(/^!\[([^\]]*)\]\(asset:\/\/([a-f0-9]{64})\)$/i);
      if (voiceBlockMatch) {
        const vid = escapeHtml(voiceBlockMatch[1]);
        out.push(`<div class="rn-voice-block" contenteditable="false" data-voice-id="${vid}"></div>`);
      } else if (docBlockMatch) {
        const did = escapeHtml(docBlockMatch[1]);
        out.push(`<div class="rn-doc-block" contenteditable="false" data-doc-id="${did}"></div>`);
      } else if (videoBlockMatch) {
        const vbid = escapeHtml(videoBlockMatch[1]);
        out.push(`<div class="rn-video-block" contenteditable="false" data-video-id="${vbid}"></div>`);
      } else if (assetImgMatch) {
        const parsedImg = parseImageAltMeta(assetImgMatch[1] || '图片');
        const altText = escapeHtml(parsedImg.alt);
        const assetId = assetImgMatch[2].toLowerCase();
        const wrapAttr = parsedImg.wrap !== 'none' ? ` data-wrap="${parsedImg.wrap}"` : '';
        const xAttr = parsedImg.x !== undefined ? ` data-x="${parsedImg.x}"` : '';
        const yAttr = parsedImg.y !== undefined ? ` data-y="${parsedImg.y}"` : '';
        out.push(
          `<figure class="text-image-wrap rn-image-block" contenteditable="false" data-asset-id="${assetId}" data-width="${parsedImg.width}" style="width:${parsedImg.width}%"${wrapAttr}${xAttr}${yAttr}>` +
            `<img data-asset-id="${assetId}" alt="${altText}" draggable="false" />` +
            `</figure>`
        );
      } else {
        out.push(`<p>${inlineFormat(line)}</p>`);
      }
    }
  }
  flushLists();
  if (inCode) {
    out.push(`<pre><code>${escapeHtml(codeLines.join('\n'))}</code></pre>`);
  }
  return out.join('');
}

const SANITIZE_ALLOWED_TAGS = new Set([
  'p', 'br', 'h1', 'h2', 'h3', 'ul', 'ol', 'li', 'a',
  'blockquote', 'pre', 'code', 'strong', 'b', 'em', 'i', 'u', 's', 'mark', 'hr',
  'figure', 'figcaption', 'img', 'div', 'span', 'label', 'input',
  'table', 'thead', 'tbody', 'tfoot', 'tr', 'th', 'td',
]);
const SANITIZE_DROP_TAGS = new Set([
  'script', 'iframe', 'object', 'embed', 'style', 'base', 'link', 'meta',
  'noscript', 'template', 'svg', 'math', 'form', 'audio', 'video', 'source',
]);
const SAFE_DATA_IMAGE_RE = /^data:image\/(png|jpe?g|gif|webp|bmp|avif);base64,[a-z0-9+/=\s]+$/i;
const SAFE_ASSET_ID_RE = /^([a-f0-9]{64}|a-[a-z0-9]{4,24})$/i;

/** 严格白名单清洗 HTML（彻底阻断 <base>/<link>/<meta>/外链/事件处理器，保留加密图片与 checklist） */
function sanitizeHtml(html = '') {
  const tpl = document.createElement('template');
  tpl.innerHTML = String(html || '');

  // 先将后端模板的 <ul class="checklist"><li data-checked="..."> 转为交互式圆角待办项
  tpl.content.querySelectorAll('ul.checklist').forEach((ul) => {
    const frag = document.createDocumentFragment();
    ul.querySelectorAll(':scope > li').forEach((li) => {
      const checked = li.getAttribute('data-checked') === 'true';
      const item = document.createElement('div');
      item.className = `text-todo-item${checked ? ' done' : ''}`;
      item.dataset.todo = '1';
      const dueAttr = (li.getAttribute('data-due') || '').trim();
      if (/^\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2})?$/.test(dueAttr)) {
        item.dataset.due = dueAttr.replace('T', ' ');
      }
      item.innerHTML = `<input type="checkbox" class="text-todo-checkbox"${checked ? ' checked' : ''} /><span class="text-todo-text">${li.innerHTML}</span>`;
      frag.appendChild(item);
    });
    ul.replaceWith(frag);
  });

  const walk = (parent) => {
    for (const node of [...parent.childNodes]) {
      if (node.nodeType === Node.TEXT_NODE) continue;
      if (node.nodeType !== Node.ELEMENT_NODE) {
        node.remove();
        continue;
      }
      const tag = node.tagName.toLowerCase();
      if (SANITIZE_DROP_TAGS.has(tag)) {
        node.remove();
        continue;
      }
      if (!SANITIZE_ALLOWED_TAGS.has(tag)) {
        walk(node);
        const frag = document.createDocumentFragment();
        while (node.firstChild) frag.appendChild(node.firstChild);
        node.replaceWith(frag);
        continue;
      }
      if (tag === 'input') {
        const inputType = (node.getAttribute('type') || '').toLowerCase();
        if (inputType !== 'checkbox') {
          node.remove();
          continue;
        }
      }

      // 严格属性白名单
      const allowedAttrs = new Set(['class', 'title']);
      if (tag === 'img') {
        allowedAttrs.add('alt');
        allowedAttrs.add('data-asset-id');
        allowedAttrs.add('src');
        allowedAttrs.add('draggable');
      } else if (tag === 'figure') {
        allowedAttrs.add('data-asset-id');
        allowedAttrs.add('data-width');
        allowedAttrs.add('data-wrap');
        allowedAttrs.add('data-x');
        allowedAttrs.add('data-y');
        allowedAttrs.add('contenteditable');
      } else if (tag === 'span' && node.classList.contains('rn-wrap-strut')) {
        node.remove();
        continue;
      } else if (tag === 'div') {
        allowedAttrs.add('data-todo');
        allowedAttrs.add('data-due');
        allowedAttrs.add('data-voice-id');
        allowedAttrs.add('data-doc-id');
        allowedAttrs.add('data-video-id');
        allowedAttrs.add('data-pdf-annotations');
        allowedAttrs.add('contenteditable');
      } else if (tag === 'li') {
        allowedAttrs.add('data-checked');
        allowedAttrs.add('data-due');
      } else if (tag === 'input') {
        allowedAttrs.add('type');
        allowedAttrs.add('checked');
      } else if (tag === 'th' || tag === 'td') {
        allowedAttrs.add('align');
      } else if (tag === 'a') {
        if (!node.classList.contains('rn-wikilink') && !node.hasAttribute('data-note-title') && !node.hasAttribute('data-note-id')) {
          walk(node);
          const frag = document.createDocumentFragment();
          while (node.firstChild) frag.appendChild(node.firstChild);
          node.replaceWith(frag);
          continue;
        }
        allowedAttrs.add('data-note-id');
        allowedAttrs.add('data-note-title');
        allowedAttrs.add('contenteditable');
      }

      for (const attr of [...node.attributes]) {
        const name = attr.name.toLowerCase();
        const val = attr.value;
        if (name.startsWith('on') || !allowedAttrs.has(name)) {
          node.removeAttribute(attr.name);
          continue;
        }
        if (name === 'src') {
          const trimmed = val.trim();
          if (!SAFE_DATA_IMAGE_RE.test(trimmed)) {
            node.removeAttribute('src');
          }
        } else if (name === 'data-asset-id') {
          if (!SAFE_ASSET_ID_RE.test(val.trim())) {
            node.removeAttribute('data-asset-id');
          }
        } else if (name === 'data-voice-id' || name === 'data-doc-id' || name === 'data-video-id') {
          if (!/^[A-Za-z0-9_-]{1,96}$/.test(val.trim())) {
            node.removeAttribute(name);
          }
        } else if (name === 'data-note-id') {
          const cleanNid = val.trim();
          if (cleanNid && !/^[A-Za-z0-9_-]{1,96}$/.test(cleanNid)) {
            node.setAttribute('data-note-id', '');
          } else {
            node.setAttribute('data-note-id', cleanNid);
          }
        } else if (name === 'data-note-title') {
          node.setAttribute('data-note-title', val.trim().slice(0, 120));
        } else if (name === 'data-due') {
          const cleanDue = val.trim().replace('T', ' ');
          if (/^\d{4}-\d{2}-\d{2}(?: \d{2}:\d{2})?$/.test(cleanDue)) {
            node.setAttribute('data-due', cleanDue);
          } else {
            node.removeAttribute('data-due');
          }
        } else if (name === 'data-pdf-annotations') {
          const cleanAnns = serializePdfAnnotationsAttr(val);
          if (cleanAnns) node.setAttribute('data-pdf-annotations', cleanAnns);
          else node.removeAttribute('data-pdf-annotations');
        } else if (name === 'data-width') {
          const w = Number(val);
          if (!Number.isFinite(w) || w < 10 || w > 100) {
            node.removeAttribute('data-width');
          }
        } else if (name === 'data-wrap') {
          const cleanWrap = val.trim().toLowerCase();
          if (cleanWrap === 'left' || cleanWrap === 'right') {
            node.setAttribute('data-wrap', cleanWrap);
          } else if (cleanWrap === 'around') {
            node.setAttribute('data-wrap', 'left');
            if (!node.hasAttribute('data-x')) node.setAttribute('data-x', '27.5');
          } else {
            node.removeAttribute('data-wrap');
          }
        } else if (name === 'data-x') {
          const xv = Number(val);
          if (Number.isFinite(xv) && xv >= 0 && xv <= 85) {
            node.setAttribute('data-x', String(Number(xv.toFixed(1))));
          } else {
            node.removeAttribute('data-x');
          }
        } else if (name === 'data-y') {
          const yv = Number(val);
          if (Number.isFinite(yv) && yv >= 0 && yv <= 50000) {
            node.setAttribute('data-y', String(Math.round(yv)));
          } else {
            node.removeAttribute('data-y');
          }
        } else if (name === 'contenteditable') {
          if (val !== 'false') node.removeAttribute('contenteditable');
        } else if (name === 'draggable') {
          if (val !== 'false') node.removeAttribute('draggable');
        } else if (name === 'align') {
          const cleanAlign = val.trim().toLowerCase();
          if (['left', 'center', 'right'].includes(cleanAlign)) {
            node.setAttribute('align', cleanAlign);
          } else {
            node.removeAttribute('align');
          }
        }
      }

      if (tag === 'input') {
        node.setAttribute('type', 'checkbox');
      }
      if (tag === 'figure' && (node.classList.contains('text-image-wrap') || node.classList.contains('rn-image-block'))) {
        node.classList.add('text-image-wrap');
        node.classList.remove(
          'is-selected',
          'is-resizing',
          'is-moving-source',
          'is-live-reflow-slot',
          'is-ocr-holding',
          'is-free-wrap'
        );
        node.setAttribute('contenteditable', 'false');
        const wrapVal = node.getAttribute('data-wrap');
        if (wrapVal !== 'left' && wrapVal !== 'right') {
          node.removeAttribute('data-x');
          node.removeAttribute('data-y');
        }
        const rawW = Number(node.getAttribute('data-width'));
        const effW =
          Number.isFinite(rawW) && rawW >= 20 && rawW <= 100
            ? Math.round(rawW)
            : wrapVal === 'left' || wrapVal === 'right'
              ? 45
              : 100;
        node.setAttribute('data-width', String(effW));
        node.setAttribute('style', `width:${effW}%`);
      }
      if (tag === 'div' && node.getAttribute('data-voice-id')) {
        node.classList.add('rn-voice-block');
        node.setAttribute('contenteditable', 'false');
        node.innerHTML = '';
        continue;
      }
      if (tag === 'div' && node.getAttribute('data-doc-id')) {
        node.classList.add('rn-doc-block');
        node.setAttribute('contenteditable', 'false');
        node.innerHTML = '';
        continue;
      }
      if (tag === 'div' && node.getAttribute('data-video-id')) {
        node.classList.add('rn-video-block');
        node.setAttribute('contenteditable', 'false');
        node.innerHTML = '';
        continue;
      }
      if (tag === 'a') {
        node.classList.add('rn-wikilink');
        node.setAttribute('contenteditable', 'false');
        const tVal = (node.getAttribute('data-note-title') || node.textContent.replace(/^\[\[|\]\]$/g, '') || '').trim();
        node.setAttribute('data-note-title', tVal || '未命名笔记');
        node.textContent = `[[${tVal || '未命名笔记'}]]`;
        continue;
      }
      if (tag === 'img' && !node.getAttribute('src') && !node.getAttribute('data-asset-id')) {
        node.remove();
        continue;
      }
      if (tag === 'img') {
        node.setAttribute('draggable', 'false');
      }

      walk(node);
    }
  };

  walk(tpl.content);
  return tpl.innerHTML;
}

/** 将编辑器 DOM 转换为干净的 Markdown */
function domToMarkdown(rootEl, embeds = []) {
  const lines = [];

  const serializeInline = (node) => {
    if (node.nodeType === Node.TEXT_NODE) return node.textContent || '';
    if (node.nodeType !== Node.ELEMENT_NODE) return '';
    const tag = node.tagName.toLowerCase();
    if (tag === 'a' && node.classList.contains('rn-wikilink')) {
      const nid = (node.dataset.noteId || '').trim();
      const ntitle = (node.dataset.noteTitle || (node.textContent || '').replace(/^\[\[|\]\]$/g, '') || '').trim();
      if (!ntitle) return '';
      return nid ? `[[${nid}|${ntitle}]]` : `[[${ntitle}]]`;
    }
    const inner = [...node.childNodes].map(serializeInline).join('');
    if (tag === 'strong' || tag === 'b') return `**${inner}**`;
    if (tag === 'em' || tag === 'i') return `*${inner}*`;
    if (tag === 'mark') return `==${inner}==`;
    if (tag === 'code') return `\`${inner}\``;
    if (tag === 'br') return '\n';
    if (tag === 'img') return `![图片](asset://${node.dataset.assetId || 'inline'})`;
    return inner;
  };

  for (const child of rootEl.childNodes) {
    if (child.nodeType === Node.TEXT_NODE) {
      const t = child.textContent.trim();
      if (t) lines.push(t);
      continue;
    }
    if (child.nodeType !== Node.ELEMENT_NODE) continue;
    const tag = child.tagName.toLowerCase();

    if (child.classList.contains('text-todo-item')) {
      const checked = child.querySelector('.text-todo-checkbox')?.checked;
      const text = (child.querySelector('.text-todo-text')?.textContent || child.textContent || '').trim();
      const attrDue = (child.dataset.due || '').trim();
      const hasInlineDue = /@\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2})?/.test(text);
      const suffix = attrDue && !hasInlineDue ? ` @${attrDue}` : '';
      lines.push(`- [${checked ? 'x' : ' '}] ${text}${suffix}`.trimEnd());
    } else if (tag === 'h1') {
      lines.push(`# ${serializeInline(child).trim()}`);
    } else if (tag === 'h2') {
      lines.push(`## ${serializeInline(child).trim()}`);
    } else if (tag === 'h3') {
      lines.push(`### ${serializeInline(child).trim()}`);
    } else if (tag === 'blockquote') {
      lines.push(`> ${serializeInline(child).trim()}`);
    } else if (tag === 'pre') {
      lines.push('```\n' + (child.textContent || '').replace(/\n$/, '') + '\n```');
    } else if (tag === 'hr') {
      lines.push('---');
    } else if (tag === 'ul' || tag === 'ol') {
      let idx = 1;
      for (const li of child.querySelectorAll(':scope > li')) {
        const prefix = tag === 'ol' ? `${idx++}. ` : '- ';
        lines.push(prefix + serializeInline(li).trim());
      }
    } else if (tag === 'table') {
      const tblMd = serializeTableToMarkdown(child, serializeInline);
      if (tblMd) lines.push(tblMd);
    } else if (child.classList.contains('rn-voice-block') && child.dataset.voiceId) {
      lines.push(`![语音](voice://${child.dataset.voiceId})`);
    } else if (child.classList.contains('rn-doc-block') && child.dataset.docId) {
      lines.push(`![文档](doc://${child.dataset.docId})`);
    } else if (child.classList.contains('rn-video-block') && child.dataset.videoId) {
      lines.push(`![视频](video://${child.dataset.videoId})`);
    } else if (child.classList.contains('text-image-wrap') || child.classList.contains('rn-image-block')) {
      const assetId = child.dataset.assetId || child.querySelector('img')?.dataset.assetId || '';
      const rawAlt = child.querySelector('img')?.getAttribute('alt') || '图片';
      const parsedAlt = parseImageAltMeta(rawAlt);
      const w = Number(child.dataset.width) || parsedAlt.width || 100;
      const wr = child.dataset.wrap || parsedAlt.wrap || 'none';
      const xVal = child.hasAttribute('data-x') ? Number(child.dataset.x) : (parsedAlt.x ?? null);
      const yVal = child.hasAttribute('data-y') ? Number(child.dataset.y) : (parsedAlt.y ?? null);
      lines.push(`![${formatImageAltMeta(parsedAlt.alt, w, wr, xVal, yVal)}](asset://${assetId})`);
    } else {
      const text = serializeInline(child).trim();
      if (text) lines.push(text);
    }
  }

  if (embeds && embeds.length) {
    lines.push('', '---', '## 关联图示');
    for (const emb of embeds) {
      lines.push(`- [${emb.title || '未命名图示'}](runnote://note/${emb.sourceNoteId}) (${emb.type})`);
    }
  }
  return lines.join('\n\n').replace(/\n{3,}/g, '\n\n').trim() + '\n';
}

const VALID_DIAGRAM_TYPES = new Set(['sketch', 'mindmap', 'topology']);
const LEGACY_MD_DIAGRAM_FOOTER_RE =
  /(?:^|\n+)(?:---\s*\n+)?##\s*关联图示\s*\n+(?:-\s*\[[^\]]*\]\(runnote:\/\/note\/[^\)]*\)(?:\s*\([^\)]*\))?\s*\n*)+/g;

function stripLegacyDiagramFooterFromHtml(htmlStr = '') {
  return String(htmlStr || '').replace(
    /(?:<hr\s*\/?>\s*)?<h2[^>]*>\s*关联图示\s*<\/h2>\s*<ul>(?:\s*<li[^>]*>[\s\S]*?runnote:\/\/note\/[\s\S]*?<\/li>)+\s*<\/ul>/gi,
    ''
  );
}

function normalizeDiagramEmbeds(rawEmbeds) {
  const valid = [];
  const legacyAssetIds = [];
  if (!Array.isArray(rawEmbeds)) return { valid, legacyAssetIds };
  for (const item of rawEmbeds) {
    if (!item || typeof item !== 'object') continue;
    const srcId = typeof item.sourceNoteId === 'string' ? item.sourceNoteId.trim() : '';
    if (srcId && srcId.toLowerCase() !== 'undefined') {
      const dtype = typeof item.type === 'string' && VALID_DIAGRAM_TYPES.has(item.type.trim().toLowerCase())
        ? item.type.trim().toLowerCase()
        : 'sketch';
      valid.push({
        ...structuredClone(item),
        sourceNoteId: srcId,
        type: dtype,
        title: item.title || '未命名图示',
      });
    } else {
      const aid = typeof item.assetId === 'string' ? item.assetId.trim().toLowerCase() : '';
      if (/^[a-f0-9]{64}$/.test(aid) && !legacyAssetIds.includes(aid)) {
        legacyAssetIds.push(aid);
      }
    }
  }
  return { valid, legacyAssetIds };
}

export function createEditor(container, note, ctx) {
  let theme = ctx.theme || 'light';
  const icons = ctx.icons;
  const rawContent = note.content || {};
  const { valid: normalizedEmbeds, legacyAssetIds } = normalizeDiagramEmbeds(rawContent.embeds);
  let embeds = normalizedEmbeds;
  let voiceClips = Array.isArray(rawContent.voiceClips) ? structuredClone(rawContent.voiceClips) : [];
  let docAttachments = Array.isArray(rawContent.docAttachments) ? structuredClone(rawContent.docAttachments) : [];
  let videoAttachments = Array.isArray(rawContent.videoAttachments) ? structuredClone(rawContent.videoAttachments) : [];
  const voiceBlockControllers = new Map();
  const docBlockControllers = new Map();
  const videoBlockControllers = new Map();

  // 撤销栈（仅存剥离 Base64 后的轻量 cleanHtml，避免内存暴涨与撤销裂图）
  const history = [];
  let historyIdx = -1;
  let suppressHistory = false;
  let historyDebounceTimer = null;

  const cleanRawMd = rawContent.markdown
    ? String(rawContent.markdown).replace(LEGACY_MD_DIAGRAM_FOOTER_RE, '\n').trim()
    : '';
  let rawBaseHtml = stripLegacyDiagramFooterFromHtml(
    rawContent.html ||
      rawContent.bodyHtml ||
      (cleanRawMd ? markdownToHtml(cleanRawMd) : '') ||
      (typeof rawContent.body === 'string' && rawContent.body.includes('<')
        ? rawContent.body
        : markdownToHtml(String(rawContent.body || '').replace(LEGACY_MD_DIAGRAM_FOOTER_RE, '\n').trim()))
  );
  for (const aid of legacyAssetIds) {
    if (!rawBaseHtml.toLowerCase().includes(aid)) {
      rawBaseHtml += `<figure class="text-image-wrap rn-image-block" contenteditable="false" data-asset-id="${aid}" data-width="100"><img data-asset-id="${aid}" alt="图片" /></figure>`;
    }
  }
  const initialHtml = sanitizeHtml(rawBaseHtml);

  container.innerHTML = '';

  const wrap = document.createElement('div');
  wrap.className = 'text-editor-wrap';

  // 顶部柔润轻量格式条
  const toolbar = document.createElement('div');
  toolbar.className = 'text-toolbar-strip';
  toolbar.innerHTML = `
    <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
      <div class="text-toolbar-group">
        <button class="text-tool-btn" data-cmd="h1" title="一级标题 (# )">H1</button>
        <button class="text-tool-btn" data-cmd="h2" title="二级标题 (## )">H2</button>
        <button class="text-tool-btn" data-cmd="bold" title="粗体 (${IS_MAC ? '⌘B' : 'Ctrl+B'})"><b>B</b></button>
        <button class="text-tool-btn" data-cmd="italic" title="斜体 (${IS_MAC ? '⌘I' : 'Ctrl+I'})"><i>I</i></button>
        <button class="text-tool-btn" data-cmd="highlight" title="琥珀高亮">高亮</button>
        <button class="text-tool-btn" data-cmd="inlineCode" title="行内代码">${icons.ui('code', 14)}</button>
      </div>
      <div class="text-toolbar-group">
        <button class="text-tool-btn" data-cmd="ul" title="无序列表 (- )">• 列表</button>
        <button class="text-tool-btn" data-cmd="todo" title="待办清单 (- [ ] )">${icons.ui('checklist', 14)}<span>待办</span></button>
        <button class="text-tool-btn" data-cmd="quote" title="引用块 (> )">${icons.ui('quote', 14)}</button>
        <button class="text-tool-btn" data-cmd="codeblock" title="代码块 (\`\`\`)">代码块</button>
        <button class="text-tool-btn" data-cmd="table" title="插入表格">表格</button>
      </div>
      <div class="text-toolbar-group">
        <button class="text-tool-btn" data-cmd="insert-image" title="插入图片">${icons.ui('image', 14)}<span>图片</span></button>
        <button class="text-tool-btn" data-cmd="insert-video" title="插入视频">${VIDEO_ICON_SVG}<span>视频</span></button>
        <button class="text-tool-btn" data-cmd="insert-doc" title="插入文档">${DOC_ICON_SVG}<span>文档</span></button>
        <button class="text-tool-btn" data-cmd="insert-voice" title="插入语音">${VOICE_ICON_SVG}<span>语音</span></button>
        <button class="text-tool-btn" data-cmd="wikilink" title="关联笔记 ([[)">${icons.ui('link', 14)}<span>关联</span></button>
        <button class="text-tool-btn accent" data-cmd="embed" title="插入图示">${icons.ui('link', 14)}<span>插入图示</span></button>
        <button class="text-tool-btn" data-cmd="ocr-file" title="识图">${icons.ui('scan', 14)}<span>识图</span></button>
        <button class="text-tool-btn" data-cmd="translate" title="翻译">${TRANSLATE_ICON_SVG}<span>翻译</span></button>
      </div>
    </div>
    <span class="text-wordcount" id="te-wordcount">0 字</span>
  `;

  const imgFileInput = document.createElement('input');
  imgFileInput.type = 'file';
  imgFileInput.accept = 'image/*,video/*,.mp4,.mov,.webm,.m4v,.avi,.mkv,.ogv';
  imgFileInput.multiple = true;
  imgFileInput.style.display = 'none';
  wrap.appendChild(imgFileInput);

  const ocrFileInput = document.createElement('input');
  ocrFileInput.type = 'file';
  ocrFileInput.accept = 'image/*,application/pdf,.pdf';
  ocrFileInput.style.display = 'none';
  wrap.appendChild(ocrFileInput);

  const docFileInput = document.createElement('input');
  docFileInput.type = 'file';
  docFileInput.accept = '.pdf,.docx,.doc,.xlsx,.xls,.csv,.tsv,.pptx,.ppt,.txt,.md,.rtf';
  docFileInput.multiple = true;
  docFileInput.style.display = 'none';
  wrap.appendChild(docFileInput);

  const videoFileInput = document.createElement('input');
  videoFileInput.type = 'file';
  videoFileInput.accept = 'video/mp4,video/quicktime,video/webm,.mp4,.mov,.webm,.m4v';
  videoFileInput.style.display = 'none';
  wrap.appendChild(videoFileInput);

  const scrollArea = document.createElement('div');
  scrollArea.className = 'text-editor-scroll';

  const sheet = document.createElement('div');
  sheet.className = 'text-editor-sheet';

  const editable = document.createElement('div');
  editable.className = 'text-content';
  editable.contentEditable = 'true';
  editable.spellcheck = false;
  editable.dataset.placeholder = '开始输入…';
  editable.innerHTML = initialHtml || '<p><br></p>';

  const embedsSection = document.createElement('div');
  embedsSection.className = 'text-embeds-section hidden';

  sheet.appendChild(editable);
  sheet.appendChild(embedsSection);
  scrollArea.appendChild(sheet);
  wrap.appendChild(toolbar);
  wrap.appendChild(scrollArea);

  // 选中文字悬浮格式胶囊
  const selPill = document.createElement('div');
  selPill.className = 'text-selection-pill hidden';
  selPill.innerHTML = `
    <button class="text-tool-btn" data-cmd="bold" title="粗体"><b>B</b></button>
    <button class="text-tool-btn" data-cmd="italic" title="斜体"><i>I</i></button>
    <button class="text-tool-btn" data-cmd="highlight" title="高亮">高亮</button>
    <button class="text-tool-btn" data-cmd="inlineCode" title="行内代码">${icons.ui('code', 13)}</button>
    <button class="text-tool-btn" data-cmd="h2" title="标题">H2</button>
    <button class="text-tool-btn" data-cmd="todo" title="待办">${icons.ui('checklist', 13)}</button>
    <button class="text-tool-btn" data-cmd="translate" title="翻译">翻译</button>
  `;
  wrap.appendChild(selPill);

  // 图片悬停/选中操作胶囊 (预览 / 下载 / 识表 / 识图 / 删除)
  const imgActionsPill = document.createElement('div');
  imgActionsPill.className = 'text-image-actions hidden';
  imgActionsPill.innerHTML = `
    <button type="button" class="text-tool-btn" data-img-act="preview"><span>预览</span></button>
    <button type="button" class="text-tool-btn" data-img-act="download"><span>下载</span></button>
    <button type="button" class="text-tool-btn" data-img-act="ocr-table"><span>识表</span></button>
    <button type="button" class="text-tool-btn" data-img-act="ocr">${icons.ui('scan', 13)}<span>识图</span></button>
    <button type="button" class="text-tool-btn danger-text" data-img-act="delete"><span>删除</span></button>
  `;
  wrap.appendChild(imgActionsPill);

  container.appendChild(wrap);

  let hoveredFigure = null;
  let hideImgPillTimer = null;
  let activeOcrCard = null;
  let activeLightbox = null;
  let destroyed = false;

  function closeOcrCard() {
    if (activeOcrCard) {
      activeOcrCard.remove();
      activeOcrCard = null;
    }
  }

  function closeLightbox() {
    if (activeLightbox) {
      activeLightbox.remove();
      activeLightbox = null;
    }
  }

  function openLightbox(src, meta = {}) {
    if (!src) return;
    closeLightbox();
    activeLightbox = openZoomLightbox(src, icons, { onDownload: meta.onDownload });
  }

  async function downloadFigureMedia(fig, srcOverride = '') {
    const imgEl = fig?.querySelector('img');
    const assetId = fig?.dataset?.assetId || imgEl?.dataset?.assetId || '';
    const src = srcOverride || imgEl?.getAttribute('src') || '';
    const isGif = isGifFigure(fig) || /^data:image\/gif/i.test(src);
    const shortId = (assetId || Date.now().toString(36)).slice(0, 8);
    const suggestedName = isGif ? `runnote_gif_${shortId}.gif` : `runnote_img_${shortId}.png`;
    const fn = ctx.api?.export_media_asset || ctx.api?.exportMediaAsset;
    if (typeof fn === 'function') {
      const res = await fn(assetId, suggestedName, assetId ? '' : src);
      if (res?.ok) ctx.onNotify?.('已保存', 'info');
      else if (!res?.cancelled) ctx.onNotify?.(res?.error || '保存失败', 'error');
      return;
    }
    const dataUrl = src || (await resolveFigureDataUrl(fig));
    if (!dataUrl) {
      ctx.onNotify?.('保存失败', 'error');
      return;
    }
    const a = document.createElement('a');
    a.href = dataUrl;
    a.download = suggestedName;
    a.click();
    ctx.onNotify?.('已保存', 'info');
  }

  const MAX_OCR_FILE_BYTES = 15 * 1024 * 1024;
  const MAX_DROP_PDF_BYTES = 32 * 1024 * 1024;
  const isPdfFile = (f) => Boolean(f && (f.type === 'application/pdf' || /\.pdf$/i.test(f.name || '')));
  const hasGfmTableSeparator = (md = '') =>
    /(?:^|\n)\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*(?:\n|$)/.test(String(md || ''));

  let savedSelectionRange = null;

  function captureEditableRange() {
    const sel = window.getSelection();
    if (sel && sel.rangeCount > 0 && editable.contains(sel.anchorNode)) {
      savedSelectionRange = sel.getRangeAt(0).cloneRange();
    }
  }

  function restoreEditableRange() {
    editable.focus();
    const sel = window.getSelection();
    if (!sel) return;
    sel.removeAllRanges();
    if (savedSelectionRange && editable.contains(savedSelectionRange.startContainer)) {
      sel.addRange(savedSelectionRange);
    } else {
      const endRange = document.createRange();
      endRange.selectNodeContents(editable);
      endRange.collapse(false);
      sel.addRange(endRange);
    }
  }

  function insertPlainTextParagraphsAfter(targetEl, text) {
    const lines = String(text || '').split(/\r?\n/).filter((l) => l.trim() !== '');
    if (!lines.length) return;
    let cursor = targetEl;
    for (const line of lines) {
      const p = document.createElement('p');
      p.textContent = line;
      cursor.after(p);
      cursor = p;
    }
    emitChange();
  }

  function insertPlainTextAtCursor(text) {
    const lines = String(text || '').split(/\r?\n/);
    restoreEditableRange();
    const html = lines.map((l) => `<p>${escapeHtml(l) || '<br>'}</p>`).join('');
    document.execCommand('insertHTML', false, html);
    captureEditableRange();
    emitChange();
  }

  function insertMarkdownAfter(targetEl, mdText) {
    const clean = sanitizeHtml(markdownToHtml(String(mdText || '')));
    if (!clean) return;
    const tpl = document.createElement('template');
    tpl.innerHTML = clean;
    let cursor = targetEl;
    for (const node of [...tpl.content.childNodes]) {
      if (node.nodeType === Node.ELEMENT_NODE) {
        cursor.after(node);
        cursor = node;
      }
    }
    emitChange();
  }

  function insertMarkdownAtCursor(mdText) {
    const clean = sanitizeHtml(markdownToHtml(String(mdText || '')));
    if (!clean) return;
    restoreEditableRange();
    document.execCommand('insertHTML', false, clean);
    captureEditableRange();
    emitChange();
  }

  const ZONE_TAB_LABELS = { merged: '合并', main: '正文', header: '页眉', footer: '页脚' };

  function showOcrResultCard(
    anchorRect,
    {
      title = '识图结果',
      defaultFmt = 'text',
      targetFigure = null,
      runFormat = null,
      onRectify = null,
      zonesData = null,
    } = {}
  ) {
    closeOcrCard();
    let activeFmt = defaultFmt === 'markdown' ? 'markdown' : 'text';
    const activeZones = Array.isArray(zonesData?.activeZones) && zonesData.activeZones.length
      ? zonesData.activeZones
      : ['main'];
    const zoneTabKeys = zonesData && activeZones.length >= 2 ? ['merged', ...activeZones] : [];
    let activeZone = zoneTabKeys.length ? 'merged' : activeZones[0] || 'main';
    const cache = {};
    let inFlight = false;
    let reqSeq = 0;

    if (zonesData) {
      for (const zk of ['merged', 'main', 'header', 'footer']) {
        if (zonesData[zk]) {
          cache[`${zk}:text`] = String(zonesData[zk].text || '');
          cache[`${zk}:markdown`] = String(zonesData[zk].markdown ?? zonesData[zk].text ?? '');
        }
      }
    }

    const zoneTabsHtml = zoneTabKeys.length
      ? `<div class="ocr-fmt-tabs" style="align-self:flex-start;" data-ocr-zone-tabs>${zoneTabKeys
          .map(
            (zk) =>
              `<button type="button" class="ocr-fmt-btn${zk === activeZone ? ' active' : ''}" data-ocr-zone="${zk}">${ZONE_TAB_LABELS[zk] || zk}</button>`
          )
          .join('')}</div>`
      : '';

    const card = document.createElement('div');
    card.className = 'ocr-result-card';
    card.style.width = zoneTabKeys.length || onRectify ? '376px' : '340px';
    card.innerHTML = `
      <div class="ocr-result-head">
        <span data-ocr-title>${escapeHtml(runFormat && !zonesData ? '识别中…' : title)}</span>
        <div style="display:flex;align-items:center;gap:6px;">
          ${typeof onRectify === 'function' ? `<button type="button" class="ocr-rectify-pill" data-ocr-act="rectify">区域矫正</button>` : ''}
          <div class="ocr-fmt-tabs">
            <button type="button" class="ocr-fmt-btn${activeFmt === 'text' ? ' active' : ''}" data-ocr-fmt="text">文本</button>
            <button type="button" class="ocr-fmt-btn${activeFmt === 'markdown' ? ' active' : ''}" data-ocr-fmt="markdown">表格</button>
          </div>
          <button type="button" class="icon-btn" style="width:24px;height:24px;" data-ocr-act="close">${icons.ui('close', 14)}</button>
        </div>
      </div>
      ${zoneTabsHtml}
      <textarea class="ocr-result-textarea" data-ocr-text placeholder="识别中…"></textarea>
      <div class="ocr-result-footer">
        <button type="button" class="btn btn-soft btn-sm" data-ocr-act="translate">翻译</button>
        <button type="button" class="btn btn-soft btn-sm" data-ocr-act="copy">复制</button>
        <button type="button" class="btn btn-primary btn-sm" data-ocr-act="insert">${targetFigure ? '插入下方' : '插入'}</button>
      </div>
    `;
    document.body.appendChild(card);
    activeOcrCard = card;

    const cw = card.offsetWidth || 360;
    const ch = card.offsetHeight || 240;
    const left = Math.max(14, Math.min(window.innerWidth - cw - 14, (anchorRect?.left ?? window.innerWidth / 2 - cw / 2)));
    const top = Math.max(54, Math.min(window.innerHeight - ch - 14, (anchorRect?.bottom ?? 120) + 8));
    card.style.left = `${left}px`;
    card.style.top = `${top}px`;

    const titleEl = card.querySelector('[data-ocr-title]');
    const ta = card.querySelector('[data-ocr-text]');
    const fmtBtns = [...card.querySelectorAll('[data-ocr-fmt]')];
    const zoneBtns = [...card.querySelectorAll('[data-ocr-zone]')];

    const cacheKey = (zk = activeZone, fk = activeFmt) => `${zk}:${fk}`;

    const syncFmtUi = () => {
      for (const b of fmtBtns) {
        b.classList.toggle('active', b.dataset.ocrFmt === activeFmt);
        b.disabled = inFlight;
      }
      for (const zb of zoneBtns) {
        zb.classList.toggle('active', zb.dataset.ocrZone === activeZone);
        zb.disabled = inFlight;
      }
    };

    const loadFmt = async (fmt, zk = activeZone) => {
      activeFmt = fmt === 'markdown' ? 'markdown' : 'text';
      activeZone = zk;
      syncFmtUi();
      const ck = cacheKey(activeZone, activeFmt);
      if (Object.prototype.hasOwnProperty.call(cache, ck)) {
        titleEl.textContent = title;
        ta.value = cache[ck];
        return;
      }
      if (typeof runFormat !== 'function') return;
      const seq = ++reqSeq;
      inFlight = true;
      syncFmtUi();
      titleEl.textContent = '识别中…';
      ta.value = '';
      try {
        const res = await runFormat(activeFmt);
        if (!activeOcrCard || activeOcrCard !== card || seq !== reqSeq) return;
        if (!res?.ok) {
          titleEl.textContent = '识别失败';
          ta.value = res?.error || '识别失败';
          ctx.onNotify?.(res?.error || '识别失败', 'error');
        } else {
          const txt = res.text || '';
          cache[ck] = txt;
          if (activeFmt === 'markdown' && res.format === 'text' && !Object.prototype.hasOwnProperty.call(cache, cacheKey(activeZone, 'text'))) {
            cache[cacheKey(activeZone, 'text')] = txt;
          }
          titleEl.textContent = title;
          ta.value = txt;
          if (!txt) ctx.onNotify?.('未识别到文字', 'warn');
        }
      } catch {
        if (activeOcrCard === card && seq === reqSeq) {
          titleEl.textContent = '识别失败';
          ctx.onNotify?.('识别失败', 'error');
        }
      } finally {
        if (activeOcrCard === card && seq === reqSeq) {
          inFlight = false;
          syncFmtUi();
        }
      }
    };

    card.addEventListener('click', async (e) => {
      const zoneBtn = e.target.closest('[data-ocr-zone]');
      if (zoneBtn) {
        const nextZone = zoneBtn.dataset.ocrZone;
        if (!inFlight && nextZone && nextZone !== activeZone) {
          if (Object.prototype.hasOwnProperty.call(cache, cacheKey())) cache[cacheKey()] = ta.value;
          await loadFmt(activeFmt, nextZone);
        }
        return;
      }
      const fmtBtn = e.target.closest('[data-ocr-fmt]');
      if (fmtBtn) {
        const nextFmt = fmtBtn.dataset.ocrFmt;
        if (!inFlight && nextFmt && nextFmt !== activeFmt) {
          if (Object.prototype.hasOwnProperty.call(cache, cacheKey())) cache[cacheKey()] = ta.value;
          await loadFmt(nextFmt, activeZone);
        }
        return;
      }
      const act = e.target.closest('[data-ocr-act]')?.dataset.ocrAct;
      if (!act) return;
      if (act === 'rectify' && typeof onRectify === 'function') {
        closeOcrCard();
        await onRectify(activeFmt);
        return;
      }
      const val = (ta?.value || '').trim();
      if (act === 'close') {
        closeOcrCard();
      } else if (act === 'translate') {
        if (!val) return;
        openTranslateModal({
          sourceText: val,
          hasSelection: true,
          onReplaceSelection: (trVal) => {
            ta.value = trVal;
            if (Object.prototype.hasOwnProperty.call(cache, cacheKey())) cache[cacheKey()] = trVal;
          },
          onInsertBelow: (trVal) => {
            if (targetFigure && editable.contains(targetFigure)) {
              insertPlainTextParagraphsAfter(targetFigure, trVal);
            } else {
              insertPlainTextAtCursor(trVal);
            }
            closeOcrCard();
            ctx.onNotify?.('已插入译文', 'info');
          },
          onNotify: ctx.onNotify,
        });
      } else if (act === 'copy') {
        if (!val) return;
        try {
          await navigator.clipboard.writeText(val);
          ctx.onNotify?.('已复制', 'info');
        } catch {
          ctx.onNotify?.('复制失败', 'warn');
        }
      } else if (act === 'insert') {
        if (!val) return;
        if (activeFmt === 'markdown') {
          if (targetFigure && editable.contains(targetFigure)) {
            insertMarkdownAfter(targetFigure, val);
          } else {
            insertMarkdownAtCursor(val);
          }
        } else if (targetFigure && editable.contains(targetFigure)) {
          insertPlainTextParagraphsAfter(targetFigure, val);
        } else {
          insertPlainTextAtCursor(val);
        }
        closeOcrCard();
        ctx.onNotify?.('已插入', 'info');
      }
    });

    loadFmt(activeFmt, activeZone);
    return card;
  }

  async function resolveFigureDataUrl(fig) {
    const imgEl = fig?.querySelector('img');
    const src = imgEl?.getAttribute('src') || '';
    if (src.startsWith('data:')) return src;
    const aid = fig?.dataset.assetId || imgEl?.dataset.assetId || '';
    if (aid && ctx.getAssetUrl) {
      return await ctx.getAssetUrl(aid);
    }
    return src;
  }

  async function runCropOnFigure(fig, preferredFmt = 'text') {
    if (!fig) return;
    const origDataUrl = await resolveFigureDataUrl(fig);
    if (!origDataUrl) {
      ctx.onNotify?.('图片读取失败', 'error');
      return;
    }
    const oldAssetId = fig.dataset.assetId || fig.querySelector('img')?.dataset.assetId || '';
    await openPerspectiveCropModal({
      dataUrl: origDataUrl,
      canReplaceAsset: Boolean(oldAssetId && ctx.api?.replace_note_asset),
      onNotify: ctx.onNotify,
      onConfirm: async ({ dataUrl: warpedUrl, replaceOriginal }) => {
        if (replaceOriginal && oldAssetId && ctx.api?.replace_note_asset) {
          commitHistoryNow();
          ctx.onChange(getContent());
          await ctx.onFlushSave?.();
          const rep = await ctx.api.replace_note_asset(note.id, oldAssetId, warpedUrl, 'image/png');
          if (rep?.ok && rep.newAssetId) {
            fig.dataset.assetId = rep.newAssetId;
            const imgEl = fig.querySelector('img');
            if (imgEl) {
              imgEl.dataset.assetId = rep.newAssetId;
              imgEl.setAttribute('src', warpedUrl);
            }
            emitChange({ immediateHistory: true });
          } else {
            ctx.onNotify?.(rep?.error || '替换失败', 'error');
          }
        }
        let indexedOnce = false;
        const rect = fig.getBoundingClientRect();
        showOcrResultCard(rect, {
          defaultFmt: preferredFmt,
          targetFigure: fig,
          onRectify: (curFmt) => runCropOnFigure(fig, curFmt),
          runFormat: async (fmt) => {
            if (!ctx.api?.ocr_recognize_data_url) return { ok: false, error: '识别失败' };
            const shouldIdx = !indexedOnce || fmt === 'text';
            const res = await ctx.api.ocr_recognize_data_url(warpedUrl, note.id, shouldIdx, fmt);
            if (res?.ok && shouldIdx) indexedOnce = true;
            return res;
          },
        });
      },
    });
  }

  async function runStructuredTableOcrOnFigure(fig) {
    if (!fig) return;
    const fn = ctx.api?.ocrRecognizeStructured || ctx.api?.ocr_recognize_structured;
    if (!fn) {
      ctx.onNotify?.('当前环境不支持识表', 'error');
      return;
    }
    const assetId = fig.dataset.assetId || fig.querySelector('img')?.dataset.assetId || '';
    const dataUrl = assetId ? '' : await resolveFigureDataUrl(fig);
    ctx.onNotify?.('识表中…', 'info');
    const res = await fn(assetId, dataUrl);
    if (destroyed) return;
    if (!res?.ok) {
      ctx.onNotify?.(res?.error || '识表失败', 'error');
      return;
    }
    const htmlChunk = sanitizeHtml(res.tableHtml || res.richHtml || '');
    if (htmlChunk) {
      const tpl = document.createElement('template');
      tpl.innerHTML = htmlChunk;
      let cursor = fig;
      for (const nd of [...tpl.content.childNodes]) {
        if (nd.nodeType === Node.ELEMENT_NODE) {
          cursor.after(nd);
          cursor = nd;
        }
      }
      emitChange();
      ctx.onNotify?.(res.hasTable ? '已插入表格' : '已插入识别内容', 'info');
    } else if (res.text) {
      insertPlainTextParagraphsAfter(fig, res.text);
      ctx.onNotify?.('已插入识别内容', 'info');
    } else {
      ctx.onNotify?.('未识别到表格或文字', 'warn');
    }
  }

  function isGifFigure(fig) {
    const imgEl = fig?.querySelector('img');
    const src = String(imgEl?.getAttribute('src') || '');
    if (src.startsWith('data:image/gif') || /\.gif(?:$|\?)/i.test(src)) return true;
    const altBase = String(imgEl?.getAttribute('alt') || '').split('|')[0].trim();
    return altBase === '动图';
  }

  async function runOcrOnFigure(fig, customAnchorRect = null) {
    if (!fig) return;
    const assetId = fig.dataset.assetId || fig.querySelector('img')?.dataset.assetId || '';
    const imgSrc = fig.querySelector('img')?.getAttribute('src') || '';
    const isGif = isGifFigure(fig);
    const rect = customAnchorRect || fig.getBoundingClientRect();
    showOcrResultCard(rect, {
      defaultFmt: 'text',
      targetFigure: fig,
      onRectify: isGif ? null : (curFmt) => runCropOnFigure(fig, curFmt),
      runFormat: async (fmt) => {
        if (assetId && ctx.api?.ocr_recognize_asset) {
          return await ctx.api.ocr_recognize_asset(assetId, note.id, fmt === 'text', fmt);
        }
        if (imgSrc && ctx.api?.ocr_recognize_data_url) {
          return await ctx.api.ocr_recognize_data_url(imgSrc, note.id, fmt === 'text', fmt);
        }
        return { ok: false, error: '识别失败' };
      },
    });
  }

  function showImgActionsFor(fig) {
    if (!fig || imageLayoutCtrl?.isInteracting?.()) return;
    if (hideImgPillTimer) {
      clearTimeout(hideImgPillTimer);
      hideImgPillTimer = null;
    }
    hoveredFigure = fig;
    const rect = fig.getBoundingClientRect();
    imgActionsPill.classList.remove('hidden');
    const pw = imgActionsPill.offsetWidth || 188;
    const left = Math.max(12, Math.min(window.innerWidth - pw - 12, rect.right - pw - 10));
    const top = Math.max(54, rect.top + 10);
    imgActionsPill.style.left = `${left}px`;
    imgActionsPill.style.top = `${top}px`;
  }

  function scheduleHideImgActions() {
    if (hideImgPillTimer) clearTimeout(hideImgPillTimer);
    hideImgPillTimer = setTimeout(() => {
      const selectedFig = editable.querySelector('figure.text-image-wrap.is-selected');
      if (selectedFig) {
        hoveredFigure = selectedFig;
        return;
      }
      imgActionsPill.classList.add('hidden');
      hoveredFigure = null;
    }, 180);
  }

  imgActionsPill.addEventListener('mouseenter', () => {
    if (hideImgPillTimer) {
      clearTimeout(hideImgPillTimer);
      hideImgPillTimer = null;
    }
  });
  imgActionsPill.addEventListener('mouseleave', scheduleHideImgActions);
  imgActionsPill.addEventListener('click', (e) => {
    const act = e.target.closest('[data-img-act]')?.dataset.imgAct;
    const targetFig = hoveredFigure || editable.querySelector('figure.text-image-wrap.is-selected');
    if (!act || !targetFig) return;
    if (act === 'preview' || act === 'zoom') {
      const src = targetFig.querySelector('img')?.getAttribute('src');
      if (src) {
        openLightbox(src, { onDownload: () => downloadFigureMedia(targetFig, src) });
      } else {
        resolveFigureDataUrl(targetFig).then((resolved) => {
          if (resolved && !destroyed) {
            openLightbox(resolved, { onDownload: () => downloadFigureMedia(targetFig, resolved) });
          }
        });
      }
    } else if (act === 'download') {
      downloadFigureMedia(targetFig);
    } else if (act === 'crop') {
      runCropOnFigure(targetFig);
    } else if (act === 'ocr-table') {
      runStructuredTableOcrOnFigure(targetFig);
    } else if (act === 'ocr') {
      runOcrOnFigure(targetFig);
    }
  });

  const wordCountEl = toolbar.querySelector('#te-wordcount');

  function extractCleanPlainText(rootEl = editable) {
    const clone = rootEl.cloneNode(true);
    clone
      .querySelectorAll(
        '.rn-doc-block, .rn-voice-block, .rn-video-block, .rn-img-toolbar, .rn-block-handle, .text-img-move-handle, .text-img-resize-handle, .text-img-size-badge, .text-img-drag-ghost, .note-drop-wrap-badge, .rn-wrap-strut'
      )
      .forEach((el) => el.remove());
    return clone.innerText || clone.textContent || '';
  }

  function updateWordCount() {
    const text = extractCleanPlainText(editable).replace(/\s+/g, '');
    wordCountEl.textContent = `${text.length} 字`;
  }

  /** 将 DOM 中本地图片的瞬时 dataURL 替换为仅保留 data-asset-id 的轻量结构以便落盘 */
  function serializeCleanHtml() {
    const clone = editable.cloneNode(true);
    stripTransientMediaDom(clone);
    clone.querySelectorAll('.text-todo-item').forEach((item) => {
      const cb = item.querySelector('.text-todo-checkbox');
      if (cb) {
        if (cb.checked) cb.setAttribute('checked', 'checked');
        else cb.removeAttribute('checked');
      }
      const txt = item.querySelector('.text-todo-text')?.textContent || '';
      const dm = txt.match(/@(\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2})?)/);
      if (dm) item.setAttribute('data-due', dm[1].replace('T', ' '));
    });
    clone.querySelectorAll('img[data-asset-id]').forEach((img) => {
      if (img.dataset.assetId) {
        img.removeAttribute('src');
      }
    });
    return clone.innerHTML;
  }

  function getActiveVoiceClips() {
    const activeIds = new Set(
      [...editable.querySelectorAll('.rn-voice-block[data-voice-id]')].map((el) => el.dataset.voiceId)
    );
    return voiceClips.filter((c) => c && activeIds.has(c.id));
  }

  function getActiveDocAttachments() {
    const activeMap = new Map();
    for (const el of editable.querySelectorAll('.rn-doc-block[data-doc-id]')) {
      activeMap.set(el.dataset.docId, el.getAttribute('data-pdf-annotations') || '');
    }
    return docAttachments
      .filter((d) => d && activeMap.has(d.id))
      .map((d) => {
        if ((d.docKind || d.kind) === 'pdf') {
          const anns = parsePdfAnnotationsAttr(activeMap.get(d.id), d.pdfAnnotations);
          return { ...d, pdfAnnotations: anns };
        }
        return d;
      });
  }

  function getActiveVideoAttachments() {
    const activeIds = new Set(
      [...editable.querySelectorAll('.rn-video-block[data-video-id]')].map((el) => el.dataset.videoId)
    );
    return videoAttachments.filter((v) => v && activeIds.has(v.id));
  }

  function getContent() {
    const html = serializeCleanHtml();
    const markdown = domToMarkdown(editable, []);
    const plainText = extractCleanPlainText(editable).trim();
    const activeVideos = getActiveVideoAttachments();
    const out = {
      html,
      body: plainText,
      markdown,
      embeds: structuredClone(embeds),
      voiceClips: structuredClone(getActiveVoiceClips()),
      docAttachments: structuredClone(getActiveDocAttachments()),
    };
    if (activeVideos.length) {
      out.videoAttachments = structuredClone(activeVideos);
    }
    return out;
  }

  function commitHistoryNow() {
    if (historyDebounceTimer) {
      clearTimeout(historyDebounceTimer);
      historyDebounceTimer = null;
    }
    if (suppressHistory) return;
    const snap = JSON.stringify({
      html: serializeCleanHtml(),
      embeds,
      voiceClips: getActiveVoiceClips(),
      docAttachments: getActiveDocAttachments(),
      videoAttachments: getActiveVideoAttachments(),
    });
    if (history[historyIdx] === snap) return;
    history.splice(historyIdx + 1);
    history.push(snap);
    if (history.length > 50) history.shift();
    historyIdx = history.length - 1;
  }

  function pushHistory(immediate = true) {
    if (suppressHistory) return;
    if (immediate) {
      commitHistoryNow();
      return;
    }
    if (historyDebounceTimer) clearTimeout(historyDebounceTimer);
    historyDebounceTimer = setTimeout(() => {
      historyDebounceTimer = null;
      commitHistoryNow();
    }, 250);
  }

  function emitChange({ immediateHistory = true } = {}) {
    updateWordCount();
    pushHistory(immediateHistory);
    ctx.onChange(getContent());
  }

  /** 恢复 DOM 中带有 data-asset-id 的本地图片 */
  async function hydrateImages() {
    decorateFigureControls(editable);
    hydrateVoiceBlocks();
    hydrateDocBlocks();
    hydrateVideoBlocks();
    for (const blk of inlineBlockRegistry.listAll()) {
      if (!blk.builtin && blk.hydrate) blk.hydrate(editable, ctx);
    }
    const imgs = editable.querySelectorAll('img[data-asset-id]');
    for (const img of imgs) {
      const assetId = img.dataset.assetId;
      if (!assetId || img.getAttribute('src')) continue;
      const url = await ctx.getAssetUrl(assetId);
      if (url) img.src = url;
    }
    imageLayoutCtrl?.refreshWrapLayout?.();
  }

  function hydrateVoiceBlocks(autoRecordClipId = '') {
    const blocks = [...editable.querySelectorAll('.rn-voice-block[data-voice-id]')];
    const seenIds = new Set();
    for (const blk of blocks) {
      const vid = blk.dataset.voiceId;
      if (!vid) continue;
      seenIds.add(vid);
      blk.setAttribute('contenteditable', 'false');
      if (voiceBlockControllers.has(vid) && blk.querySelector('.rn-voice-card-inner')) {
        continue;
      }
      if (voiceBlockControllers.has(vid)) {
        try {
          voiceBlockControllers.get(vid).destroy();
        } catch {}
        voiceBlockControllers.delete(vid);
      }
      let clip = voiceClips.find((c) => c && c.id === vid);
      if (!clip) {
        clip = { id: vid, segments: [], durationMs: 0, annotations: [], transcript: '', transcriptSegments: [], translation: null };
        voiceClips.push(clip);
      }
      const ctrl = mountVoiceClipController({
        hostEl: blk,
        clipData: clip,
        noteId: note.id,
        ctx,
        compact: true,
        readOnly: Boolean(ctx.readOnly),
        autoStartRecord: autoRecordClipId === vid,
        onMutate(nextClip) {
          const idx = voiceClips.findIndex((c) => c && c.id === vid);
          if (idx >= 0) voiceClips[idx] = { ...voiceClips[idx], ...nextClip, id: vid };
          else voiceClips.push({ ...nextClip, id: vid });
          emitChange({ immediateHistory: false });
        },
        onDeleteClip() {
          try {
            ctrl.destroy();
          } catch {}
          voiceBlockControllers.delete(vid);
          voiceClips = voiceClips.filter((c) => c && c.id !== vid);
          blk.remove();
          emitChange();
        },
        onInsertTextToDoc(txt) {
          insertPlainTextParagraphsAfter(blk, txt);
          ctx.onNotify?.('已插入正文', 'info');
        },
      });
      voiceBlockControllers.set(vid, ctrl);
    }
    for (const [vid, ctrl] of [...voiceBlockControllers.entries()]) {
      if (!seenIds.has(vid)) {
        try {
          ctrl.destroy();
        } catch {}
        voiceBlockControllers.delete(vid);
      }
    }
  }

  function hydrateDocBlocks(openEditorDocId = '') {
    const blocks = [...editable.querySelectorAll('.rn-doc-block[data-doc-id]')];
    const seenIds = new Set();
    for (const blk of blocks) {
      const did = blk.dataset.docId;
      if (!did) continue;
      seenIds.add(did);
      blk.setAttribute('contenteditable', 'false');
      if (docBlockControllers.has(did) && blk.querySelector('.rn-doc-card-inner')) {
        if (openEditorDocId === did) docBlockControllers.get(did)?.openEditor?.();
        continue;
      }
      if (docBlockControllers.has(did)) {
        try {
          docBlockControllers.get(did).destroy();
        } catch {}
        docBlockControllers.delete(did);
      }
      const att = docAttachments.find((d) => d && d.id === did);
      if (!att) continue;
      const ctrl = mountDocBlockController({
        hostEl: blk,
        docData: att,
        ctx,
        readOnly: Boolean(ctx.readOnly),
        onMutate(nextDoc) {
          const idx = docAttachments.findIndex((d) => d && d.id === did);
          if (idx >= 0) docAttachments[idx] = { ...docAttachments[idx], ...nextDoc, id: did };
          else docAttachments.push({ ...nextDoc, id: did });
          emitChange();
        },
        onDeleteDoc() {
          try {
            ctrl.destroy();
          } catch {}
          docBlockControllers.delete(did);
          docAttachments = docAttachments.filter((d) => d && d.id !== did);
          blk.remove();
          emitChange();
        },
      });
      docBlockControllers.set(did, ctrl);
      if (openEditorDocId === did) ctrl.openEditor?.();
    }
    for (const [did, ctrl] of [...docBlockControllers.entries()]) {
      if (!seenIds.has(did)) {
        try {
          ctrl.destroy();
        } catch {}
        docBlockControllers.delete(did);
      }
    }
  }

  function hydrateVideoBlocks() {
    const blocks = [...editable.querySelectorAll('.rn-video-block[data-video-id]')];
    const seenIds = new Set();
    for (const blk of blocks) {
      const vid = blk.dataset.videoId;
      if (!vid) continue;
      seenIds.add(vid);
      blk.setAttribute('contenteditable', 'false');
      if (videoBlockControllers.has(vid) && blk.querySelector('.rn-video-card')) {
        continue;
      }
      if (videoBlockControllers.has(vid)) {
        try {
          videoBlockControllers.get(vid).destroy();
        } catch {}
        videoBlockControllers.delete(vid);
      }
      const vAtt = videoAttachments.find((v) => v && v.id === vid);
      if (!vAtt) continue;
      const ctrl = mountVideoBlockController({
        hostEl: blk,
        videoData: vAtt,
        ctx,
        readOnly: Boolean(ctx.readOnly),
        onMutate(nextVid) {
          const idx = videoAttachments.findIndex((v) => v && v.id === vid);
          if (idx >= 0) videoAttachments[idx] = { ...videoAttachments[idx], ...nextVid, id: vid };
          else videoAttachments.push({ ...nextVid, id: vid });
          emitChange({ immediateHistory: false });
        },
        onDeleteVideo() {
          try {
            ctrl.destroy();
          } catch {}
          videoBlockControllers.delete(vid);
          videoAttachments = videoAttachments.filter((v) => v && v.id !== vid);
          blk.remove();
          emitChange();
        },
      });
      videoBlockControllers.set(vid, ctrl);
    }
    for (const [vid, ctrl] of [...videoBlockControllers.entries()]) {
      if (!seenIds.has(vid)) {
        try {
          ctrl.destroy();
        } catch {}
        videoBlockControllers.delete(vid);
      }
    }
  }

  function insertVideoAttachmentBlock(meta) {
    if (!meta?.assetId || destroyed) return;
    restoreEditableRange();
    const vid = meta.id || 'vid-' + Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
    const entry = {
      id: vid,
      assetId: meta.assetId,
      posterAssetId: meta.posterAssetId || '',
      fileName: meta.fileName || '视频.mp4',
      mime: meta.mime || 'video/mp4',
      sizeBytes: Number(meta.sizeBytes) || 0,
      durationMs: Number(meta.durationMs) || 0,
      markers: Array.isArray(meta.markers) ? structuredClone(meta.markers) : [],
      transcript: String(meta.transcript || ''),
      segments: Array.isArray(meta.segments) ? structuredClone(meta.segments) : [],
    };
    videoAttachments.push(entry);
    const html = `<div class="rn-video-block" contenteditable="false" data-video-id="${escapeHtml(vid)}"></div><p><br></p>`;
    editable.focus();
    document.execCommand('insertHTML', false, html);
    hydrateVideoBlocks();
    emitChange();
  }

  function insertDocAttachmentBlock(meta, openEditorNow = false) {
    if (!meta?.assetId || destroyed) return;
    restoreEditableRange();
    const did = meta.id || 'doc-' + Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
    const inferred = inferDocMeta(meta.fileName, meta.mime);
    const resolvedKind = meta.docKind || meta.kind || inferred.docKind;
    const entry = {
      id: did,
      assetId: meta.assetId,
      fileName: meta.fileName || `未命名文档${inferred.ext}`,
      mime: meta.mime || inferred.mime,
      docKind: resolvedKind,
      sizeBytes: Number(meta.sizeBytes || meta.fileSize) || 0,
      pageCount: Number(meta.pageCount) || 0,
      previewText: String(meta.previewText || ''),
      pdfAnnotations: resolvedKind === 'pdf' ? parsePdfAnnotationsAttr('', meta.pdfAnnotations) : undefined,
      updatedAt: new Date().toISOString(),
    };
    docAttachments.push(entry);
    const html = `<div class="rn-doc-block" contenteditable="false" data-doc-id="${escapeHtml(did)}"></div><p><br></p>`;
    editable.focus();
    document.execCommand('insertHTML', false, html);
    hydrateDocBlocks(openEditorNow ? did : '');
    emitChange();
  }

  async function insertDocFromBrowserFile(file) {
    if (!file || destroyed) return;
    const dataUrl = await readFileAsDataUrl(file);
    if (destroyed) return;
    if (ctx.api?.isDesktop?.() && ctx.api?.office_import_attachment) {
      const imp = await ctx.api.office_import_attachment(dataUrl, file.name || '', note.id);
      if (destroyed || !imp?.ok || !imp?.assetId) {
        ctx.onNotify?.(imp?.error || '保存文档失败', 'error');
        return;
      }
      insertDocAttachmentBlock(imp, false);
      ctx.onNotify?.('已插入文档', 'info');
      return;
    }
    const inferred = inferDocMeta(file.name, file.type);
    const assetRes = await ctx.onSaveAsset(dataUrl, inferred.mime);
    if (destroyed || assetRes?.ok === false || !assetRes?.assetId) {
      ctx.onNotify?.(assetRes?.error || '保存文档失败', 'error');
      return;
    }
    insertDocAttachmentBlock(
      {
        assetId: assetRes.assetId,
        fileName: file.name || `文档${inferred.ext}`,
        mime: assetRes.mime || inferred.mime,
        docKind: inferred.docKind,
        sizeBytes: file.size || 0,
      },
      false
    );
    ctx.onNotify?.('已插入文档', 'info');
  }

  function insertVoiceClipBlock(clipPayload, autoRecord = false) {
    restoreEditableRange();
    const vid = clipPayload?.id || 'vc-' + Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
    const entry = {
      id: vid,
      segments: Array.isArray(clipPayload?.segments) ? structuredClone(clipPayload.segments) : [],
      durationMs: Number(clipPayload?.durationMs || 0),
      annotations: Array.isArray(clipPayload?.annotations) ? structuredClone(clipPayload.annotations) : [],
      transcript: String(clipPayload?.transcript || ''),
      transcriptSegments: Array.isArray(clipPayload?.transcriptSegments) ? structuredClone(clipPayload.transcriptSegments) : [],
      translation: clipPayload?.translation ? structuredClone(clipPayload.translation) : null,
    };
    voiceClips.push(entry);
    const html = `<div class="rn-voice-block" contenteditable="false" data-voice-id="${escapeHtml(vid)}"></div><p><br></p>`;
    editable.focus();
    document.execCommand('insertHTML', false, html);
    hydrateVoiceBlocks(autoRecord ? vid : '');
    emitChange();
  }

  let activeVoicePopClose = null;

  function closeVoicePop() {
    if (typeof activeVoicePopClose === 'function') {
      const fn = activeVoicePopClose;
      activeVoicePopClose = null;
      fn();
    } else {
      document.getElementById('te-voice-pop')?.remove();
    }
  }

  function openInsertVoicePopover(anchorBtn) {
    if (document.getElementById('te-voice-pop')) {
      closeVoicePop();
      return;
    }
    const rect = anchorBtn.getBoundingClientRect();
    const pop = document.createElement('div');
    pop.id = 'te-voice-pop';
    pop.className = 'popover-menu';
    pop.style.zIndex = '2200';
    pop.innerHTML = `
      <button type="button" class="menu-item" data-vpop="record">${VOICE_ICON_SVG}<span>立即录音</span></button>
      <button type="button" class="menu-item" data-vpop="pick"><span>插入语音笔记</span></button>
      <button type="button" class="menu-item" data-vpop="file"><span>导入音频</span></button>
    `;
    document.body.appendChild(pop);
    pop.style.left = `${Math.max(12, Math.min(window.innerWidth - 180, rect.left))}px`;
    pop.style.top = `${rect.bottom + 6}px`;
    let popClosed = false;
    const cleanupPop = () => {
      if (popClosed) return;
      popClosed = true;
      activeVoicePopClose = null;
      document.removeEventListener('mousedown', onDocDown, true);
      window.removeEventListener('keydown', onPopKey, true);
      window.removeEventListener('runnote:close-modals', cleanupPop);
      pop.remove();
    };
    activeVoicePopClose = cleanupPop;
    const onDocDown = (ev) => {
      if (!ev || !pop.contains(ev.target)) cleanupPop();
    };
    const onPopKey = (ev) => {
      if (ev.isComposing || ev.keyCode === 229) return;
      if (ev.key === 'Escape') {
        ev.preventDefault();
        ev.stopImmediatePropagation();
        cleanupPop();
      }
    };
    window.addEventListener('runnote:close-modals', cleanupPop);
    window.addEventListener('keydown', onPopKey, true);
    setTimeout(() => {
      if (!popClosed) document.addEventListener('mousedown', onDocDown, true);
    }, 10);
    pop.addEventListener('click', (ev) => {
      const act = ev.target.closest('[data-vpop]')?.dataset.vpop;
      if (!act) return;
      cleanupPop();
      if (act === 'record') {
        insertVoiceClipBlock({}, true);
      } else if (act === 'pick') {
        openVoiceNotePickerModal((pickedNote) => {
          insertVoiceClipBlock(pickedNote.content || {}, false);
          ctx.onNotify?.('已插入语音', 'info');
        });
      } else if (act === 'file') {
        const inp = document.createElement('input');
        inp.type = 'file';
        inp.accept = 'audio/*,.m4a,.mp3,.wav,.ogg,.webm,.aac';
        inp.onchange = async () => {
          const f = inp.files?.[0];
          if (!f || destroyed) return;
          const dataUrl = await readFileAsDataUrl(f);
          if (destroyed) return;
          const durMs = (await probeAudioDurationMs(dataUrl)) || 1000;
          if (destroyed) return;
          const saved = await ctx.onSaveAsset(dataUrl, f.type || 'audio/mp4');
          if (saved?.ok === false || !saved?.assetId) {
            ctx.onNotify?.(saved?.error || '音频导入失败', 'error');
            return;
          }
          insertVoiceClipBlock(
            {
              durationMs: durMs,
              segments: [{ assetId: saved.assetId, mime: saved.mime || f.type || 'audio/mp4', durationMs: durMs }],
            },
            false
          );
          ctx.onNotify?.('已插入音频', 'info');
        };
        inp.click();
      }
    });
  }

  let embedRenderSeq = 0;

  /** 渲染内嵌图示快照卡片区 */
  async function renderEmbeds() {
    const seq = ++embedRenderSeq;
    if (!embeds.length) {
      embedsSection.classList.add('hidden');
      embedsSection.innerHTML = '';
      return;
    }
    const snapEmbeds = [...embeds];
    const frag = document.createDocumentFragment();

    for (let i = 0; i < snapEmbeds.length; i++) {
      const emb = snapEmbeds[i];
      const card = document.createElement('div');
      card.className = 'text-embed-card';

      const typeLabel =
        emb.type === 'topology' ? '网络拓扑' : emb.type === 'mindmap' ? '思维导图' : '涂鸦画板';
      const url = emb.assetId ? await ctx.getAssetUrl(emb.assetId) : '';
      if (destroyed || seq !== embedRenderSeq) return;

      card.innerHTML = `
        <div class="text-embed-preview" title="点击打开原图示编辑">
          ${
            url
              ? `<img src="${url}" alt="${escapeHtml(emb.title || typeLabel)}" />`
              : `<div class="text-embed-placeholder">${icons.modeIcon(emb.type, 26)}<span>点击打开「${escapeHtml(emb.title || typeLabel)}」</span></div>`
          }
        </div>
        <div class="text-embed-footer">
          <div class="text-embed-meta" title="跳转到原图示">
            <span class="note-type-dot type-${emb.type}">${icons.modeIcon(emb.type, 13)}</span>
            <span class="text-embed-meta-title">${escapeHtml(emb.title || typeLabel)}</span>
          </div>
          <div class="text-embed-actions">
            <button class="icon-btn btn-emb-refresh" title="刷新此图示最新快照">${icons.ui('refresh', 14)}</button>
            <button class="icon-btn btn-emb-remove" title="从此笔记移除卡片">${icons.ui('close', 14)}</button>
          </div>
        </div>
      `;

      const openSource = () => {
        if (ctx.onOpenNote) {
          ctx.onOpenNote(emb.sourceNoteId, { fromNoteId: note.id, fromTitle: note.title });
        }
      };
      card.querySelector('.text-embed-preview').addEventListener('click', openSource);
      card.querySelector('.text-embed-meta').addEventListener('click', openSource);

      card.querySelector('.btn-emb-refresh').addEventListener('click', async (e) => {
        e.stopPropagation();
        if (typeof ctx.onRefreshEmbed === 'function') {
          const updated = await ctx.onRefreshEmbed(emb);
          if (updated && !destroyed) {
            embeds[i] = { ...emb, ...updated };
            await renderEmbeds();
            emitChange();
            ctx.onNotify?.('已刷新图示快照', 'info');
          }
        }
      });

      card.querySelector('.btn-emb-remove').addEventListener('click', async (e) => {
        e.stopPropagation();
        embeds.splice(i, 1);
        await renderEmbeds();
        emitChange();
      });

      frag.appendChild(card);
    }

    if (destroyed || seq !== embedRenderSeq) return;
    embedsSection.classList.remove('hidden');
    embedsSection.innerHTML = `
      <div class="text-embeds-title">
        <span>关联图示 (${snapEmbeds.length})</span>
      </div>
      <div class="text-embeds-grid"></div>
    `;
    embedsSection.querySelector('.text-embeds-grid')?.appendChild(frag);
  }

  function insertTodoAtCursor(initialText = '') {
    const item = document.createElement('div');
    item.className = 'text-todo-item';
    item.dataset.todo = '1';
    item.innerHTML = `<input type="checkbox" class="text-todo-checkbox" /><span class="text-todo-text">${escapeHtml(initialText) || '<br>'}</span>`;
    const sel = window.getSelection();
    if (sel && sel.rangeCount > 0 && editable.contains(sel.anchorNode)) {
      let block = sel.anchorNode;
      while (block && block.parentNode !== editable) block = block.parentNode;
      if (block && block.parentNode === editable) {
        block.after(item);
      } else {
        editable.appendChild(item);
      }
    } else {
      editable.appendChild(item);
    }
    const textSpan = item.querySelector('.text-todo-text');
    const range = document.createRange();
    range.selectNodeContents(textSpan);
    range.collapse(false);
    sel?.removeAllRanges();
    sel?.addRange(range);
    emitChange();
  }

  function applyCommand(cmd) {
    editable.focus();
    const sel = window.getSelection();
    switch (cmd) {
      case 'bold':
        document.execCommand('bold');
        break;
      case 'italic':
        document.execCommand('italic');
        break;
      case 'h1':
        document.execCommand('formatBlock', false, 'h1');
        break;
      case 'h2':
        document.execCommand('formatBlock', false, 'h2');
        break;
      case 'ul':
        document.execCommand('insertUnorderedList');
        break;
      case 'quote':
        document.execCommand('formatBlock', false, 'blockquote');
        break;
      case 'highlight': {
        if (sel && !sel.isCollapsed) {
          const text = sel.toString();
          document.execCommand('insertHTML', false, `<mark>${escapeHtml(text)}</mark>`);
        }
        break;
      }
      case 'inlineCode': {
        if (sel && !sel.isCollapsed) {
          const text = sel.toString();
          document.execCommand('insertHTML', false, `<code>${escapeHtml(text)}</code>`);
        } else {
          document.execCommand('insertHTML', false, '<code>代码</code>');
        }
        break;
      }
      case 'codeblock':
        document.execCommand('insertHTML', false, '<pre><code>// 在此输入代码\n</code></pre><p><br></p>');
        break;
      case 'table':
        tableToolsCtrl.insertTableAtCursor(3, 3);
        return;
      case 'insert-image':
        captureEditableRange();
        imgFileInput.value = '';
        imgFileInput.click();
        return;
      case 'insert-video': {
        captureEditableRange();
        if (ctx.api?.isDesktop?.() && ctx.api?.import_video_attachment) {
          ctx.api.import_video_attachment('', '', '').then((res) => {
            if (!res?.ok) {
              if (!res?.cancelled) ctx.onNotify?.(res?.error || '视频导入失败', 'error');
              return;
            }
            insertVideoAttachmentBlock(res);
            ctx.onNotify?.('已插入视频', 'info');
          });
          return;
        }
        videoFileInput.value = '';
        videoFileInput.click();
        return;
      }
      case 'insert-doc': {
        captureEditableRange();
        const dBtn = toolbar.querySelector('[data-cmd="insert-doc"]');
        if (!dBtn) return;
        openInsertDocPopover(dBtn, {
          onImportFile: async () => {
            if (ctx.api?.isDesktop?.() && (ctx.api?.office_import_attachment || ctx.api?.office_pick_file)) {
              const pick = ctx.api.office_import_attachment
                ? await ctx.api.office_import_attachment('', '', note.id)
                : await ctx.api.office_pick_file(note.id);
              if (!pick?.ok) {
                if (!pick?.cancelled) ctx.onNotify?.(pick?.error || '导入失败', 'error');
                return;
              }
              insertDocAttachmentBlock(pick, false);
              ctx.onNotify?.('已插入文档', 'info');
              return;
            }
            docFileInput.value = '';
            docFileInput.click();
          },
          onCreateBlank: async (kind) => {
            if (!ctx.api?.office_create_blank) {
              ctx.onNotify?.('当前环境不支持新建文档', 'error');
              return;
            }
            const res = await ctx.api.office_create_blank(kind);
            if (!res?.ok) {
              ctx.onNotify?.(res?.error || '创建失败', 'error');
              return;
            }
            insertDocAttachmentBlock(res, true);
          },
        });
        return;
      }
      case 'insert-voice': {
        captureEditableRange();
        const vBtn = toolbar.querySelector('[data-cmd="insert-voice"]');
        if (vBtn) openInsertVoicePopover(vBtn);
        return;
      }
      case 'translate': {
        captureEditableRange();
        const curSel = window.getSelection();
        const selText = curSel && !curSel.isCollapsed && editable.contains(curSel.anchorNode) ? curSel.toString().trim() : '';
        const fullText = extractCleanPlainText(editable).trim();
        hideSelectionPill();
        openTranslateModal({
          sourceText: selText || fullText,
          hasSelection: Boolean(selText),
          onReplaceSelection: selText
            ? (trVal) => {
                restoreEditableRange();
                document.execCommand('insertText', false, trVal);
                emitChange();
                ctx.onNotify?.('已替换译文', 'info');
              }
            : null,
          onInsertBelow: (trVal) => {
            restoreEditableRange();
            insertPlainTextAtCursor(trVal);
            ctx.onNotify?.('已插入译文', 'info');
          },
          onNotify: ctx.onNotify,
        });
        return;
      }
      case 'todo':
        insertTodoAtCursor('');
        return;
      case 'ocr-file': {
        captureEditableRange();
        const btnRect = toolbar.querySelector('[data-cmd="ocr-file"]')?.getBoundingClientRect();
        if (ctx.api?.isDesktop?.() && ctx.api?.pdf_pick_and_open) {
          ctx.api.pdf_pick_and_open().then((pick) => {
            if (!pick?.ok) {
              if (!pick?.cancelled) ctx.onNotify?.(pick?.error || '打开失败', 'error');
              return;
            }
            if (pick.kind === 'pdf') {
              openPdfZoneModal({
                sessionInfo: pick,
                api: ctx.api,
                noteId: note.id,
                onNotify: ctx.onNotify,
                onResult: (zRes) => {
                  const initFmt = hasGfmTableSeparator(zRes?.main?.markdown || zRes?.merged?.markdown || '') ? 'markdown' : 'text';
                  showOcrResultCard(btnRect, { defaultFmt: initFmt, zonesData: zRes });
                },
              });
            } else if (pick.dataUrl) {
              runOcrOnImageDataUrl(pick.dataUrl, btnRect, pick.dataUrl);
            }
          });
          return;
        }
        ocrFileInput.value = '';
        ocrFileInput.click();
        return;
      }
      case 'wikilink': {
        const wBtn = toolbar.querySelector('[data-cmd="wikilink"]');
        if (wBtn) wikiLinksCtrl.openFromToolbar(wBtn);
        return;
      }
      case 'embed':
        if (typeof ctx.onRequestInsertEmbed === 'function') {
          ctx.onRequestInsertEmbed(async (embedMeta) => {
            if (!embedMeta) return;
            embeds.push(embedMeta);
            await renderEmbeds();
            emitChange();
            ctx.onNotify?.(`已嵌入「${embedMeta.title}」快照卡片`, 'info');
          });
        }
        return;
      default:
        return;
    }
    hideSelectionPill();
    emitChange();
  }

  toolbar.addEventListener('mousedown', (e) => {
    const btn = e.target.closest('[data-cmd]');
    if (!btn) return;
    e.preventDefault();
    applyCommand(btn.dataset.cmd);
  });

  selPill.addEventListener('mousedown', (e) => {
    const btn = e.target.closest('[data-cmd]');
    if (!btn) return;
    e.preventDefault();
    applyCommand(btn.dataset.cmd);
  });

  /** Markdown 实时快捷转换 + 接管 Ctrl/⌘+Z / Y / B / I */
  function handleMarkdownShortcuts(e) {
    if (e.isComposing || e.keyCode === 229) return;
    const mod = IS_MAC ? (e.metaKey && !e.ctrlKey) : (e.ctrlKey && !e.metaKey);
    if (mod && !e.altKey) {
      const k = e.key.toLowerCase();
      if (k === 'z') {
        e.preventDefault();
        if (e.shiftKey) redo();
        else undo();
        return;
      }
      if (k === 'y') {
        e.preventDefault();
        redo();
        return;
      }
      if (!e.shiftKey && (k === 'b' || k === 'i')) {
        e.preventDefault();
        applyCommand(k === 'b' ? 'bold' : 'italic');
        return;
      }
    }
    if (e.key === 'Enter' && Date.now() - lastImeEndTs < 35) return;
    if (e.key !== ' ' && e.key !== 'Enter') return;
    const sel = window.getSelection();
    if (!sel || !sel.isCollapsed || !sel.anchorNode) return;
    const node = sel.anchorNode;
    if (node.nodeType !== Node.TEXT_NODE) return;

    const textBefore = node.textContent.slice(0, sel.anchorOffset);
    let block = node;
    while (block && block.parentNode !== editable) block = block.parentNode;
    if (!block || block.tagName === 'PRE') return;

    if (e.key === ' ') {
      const rules = [
        { re: /^#$/, tag: 'h1' },
        { re: /^##$/, tag: 'h2' },
        { re: /^###$/, tag: 'h3' },
        { re: /^>$/, tag: 'blockquote' },
      ];
      for (const r of rules) {
        if (r.re.test(textBefore)) {
          e.preventDefault();
          const rest = node.textContent.slice(sel.anchorOffset);
          const el = document.createElement(r.tag);
          el.textContent = rest;
          if (!rest) el.innerHTML = '<br>';
          block.replaceWith(el);
          placeCaretStart(el);
          emitChange();
          return;
        }
      }
      if (/^[-*]$/.test(textBefore)) {
        e.preventDefault();
        const rest = node.textContent.slice(sel.anchorOffset);
        const ul = document.createElement('ul');
        const li = document.createElement('li');
        li.textContent = rest;
        if (!rest) li.innerHTML = '<br>';
        ul.appendChild(li);
        block.replaceWith(ul);
        placeCaretStart(li);
        emitChange();
        return;
      }
      if (/^\d+\.$/.test(textBefore)) {
        e.preventDefault();
        const rest = node.textContent.slice(sel.anchorOffset);
        const ol = document.createElement('ol');
        const li = document.createElement('li');
        li.textContent = rest;
        if (!rest) li.innerHTML = '<br>';
        ol.appendChild(li);
        block.replaceWith(ol);
        placeCaretStart(li);
        emitChange();
        return;
      }
      if (/^(-\s*\[\s?\]|\[\s?\])$/.test(textBefore)) {
        e.preventDefault();
        const rest = node.textContent.slice(sel.anchorOffset);
        const item = document.createElement('div');
        item.className = 'text-todo-item';
        item.dataset.todo = '1';
        item.innerHTML = `<input type="checkbox" class="text-todo-checkbox" /><span class="text-todo-text">${escapeHtml(rest) || '<br>'}</span>`;
        block.replaceWith(item);
        placeCaretStart(item.querySelector('.text-todo-text'));
        emitChange();
        return;
      }
    }

    if (e.key === 'Enter') {
      if (textBefore.trim() === '```') {
        e.preventDefault();
        const pre = document.createElement('pre');
        const code = document.createElement('code');
        code.innerHTML = '<br>';
        pre.appendChild(code);
        block.replaceWith(pre);
        placeCaretStart(code);
        emitChange();
        return;
      }
      if (/^---+$/.test(textBefore.trim())) {
        e.preventDefault();
        const hr = document.createElement('hr');
        const p = document.createElement('p');
        p.innerHTML = '<br>';
        block.replaceWith(hr);
        hr.after(p);
        placeCaretStart(p);
        emitChange();
        return;
      }
      // 在待办项里按回车自动续建下一条待办（若为空则退回普通段落）
      if (block.classList?.contains('text-todo-item')) {
        e.preventDefault();
        const txt = block.querySelector('.text-todo-text')?.textContent?.trim() || '';
        if (!txt) {
          const p = document.createElement('p');
          p.innerHTML = '<br>';
          block.replaceWith(p);
          placeCaretStart(p);
        } else {
          insertTodoAtCursor('');
        }
        emitChange();
      }
    }
  }

  function placeCaretStart(el) {
    const range = document.createRange();
    range.selectNodeContents(el);
    range.collapse(true);
    const sel = window.getSelection();
    sel?.removeAllRanges();
    sel?.addRange(range);
  }

  async function insertImageFile(file) {
    if (!file || destroyed) return;
    if (isVideoFile(file)) {
      ctx.onNotify?.('正在转换动图…', 'info');
      let gifDataUrl = '';
      try {
        gifDataUrl = await convertVideoFileToGifDataUrl(file);
      } catch (err) {
        ctx.onNotify?.(err?.message || '动图转换失败', 'error');
        return;
      }
      if (!gifDataUrl || destroyed) return;
      const assetRes = await ctx.onSaveAsset(gifDataUrl, 'image/gif');
      if (destroyed) return;
      if (assetRes?.ok === false || !assetRes?.assetId) {
        ctx.onNotify?.(assetRes?.error || '动图保存失败', 'error');
        return;
      }
      const assetId = assetRes.assetId;
      const natW = await probeImageNaturalWidth(gifDataUrl);
      if (destroyed) return;
      const initW = computeInitialImageWidthPct(natW, editable.clientWidth || 716);
      const html = `<figure class="text-image-wrap rn-image-block" contenteditable="false" data-asset-id="${escapeHtml(assetId)}" data-width="${initW}" style="width:${initW}%"><img src="${gifDataUrl}" data-asset-id="${escapeHtml(assetId)}" alt="动图" draggable="false" /></figure><p><br></p>`;
      editable.focus();
      document.execCommand('insertHTML', false, html);
      decorateFigureControls(editable);
      emitChange();
      ctx.onNotify?.('已插入动图', 'info');
      return;
    }
    const rawMime = String(file.type || '').toLowerCase();
    const isTiffOrHeic =
      /^image\/(tiff?|heic|heif)$/i.test(rawMime) || /\.(tiff?|heic|heif)$/i.test(file.name || '');
    if (!rawMime.startsWith('image/') && !isTiffOrHeic) return;
    let dataUrl = '';
    let saveMime = file.type || 'image/png';
    if (isTiffOrHeic) {
      dataUrl = await transcodeFileToPngDataUrl(file);
      if (!dataUrl) {
        ctx.onNotify?.('不支持该图片格式', 'error');
        return;
      }
      saveMime = 'image/png';
    } else {
      dataUrl = await readFileAsDataUrl(file);
    }
    if (!dataUrl || destroyed) return;
    const assetRes = await ctx.onSaveAsset(dataUrl, saveMime);
    if (destroyed) return;
    if (assetRes?.ok === false || !assetRes?.assetId) {
      ctx.onNotify?.(assetRes?.error || '图片保存失败', 'error');
      return;
    }
    const assetId = assetRes.assetId;
    const natW = await probeImageNaturalWidth(dataUrl);
    if (destroyed) return;
    const initW = computeInitialImageWidthPct(natW, editable.clientWidth || 716);
    const html = `<figure class="text-image-wrap rn-image-block" contenteditable="false" data-asset-id="${escapeHtml(assetId)}" data-width="${initW}" style="width:${initW}%"><img src="${dataUrl}" data-asset-id="${escapeHtml(assetId)}" alt="图片" draggable="false" /></figure><p><br></p>`;
    editable.focus();
    document.execCommand('insertHTML', false, html);
    decorateFigureControls(editable);
    emitChange();
    ctx.onNotify?.('已插入图片', 'info');
    if (assetId && ctx.ocrAutoIndex?.() && !ctx.api?.ocr_enqueue_auto_index) {
      ctx.api?.ocr_recognize_asset?.(assetId, note.id, true, 'text').catch(() => {});
    }
  }

  imgFileInput.addEventListener('change', async () => {
    const picked = [...(imgFileInput.files || [])].filter((f) => f.type?.startsWith('image/') || isVideoFile(f));
    imgFileInput.value = '';
    if (!picked.length) return;
    restoreEditableRange();
    for (const file of picked) {
      await insertImageFile(file);
    }
    captureEditableRange();
  });

  const tableToolsCtrl = bindTableToolsController({
    wrap,
    editable,
    emitChange,
    restoreEditableRange,
    captureEditableRange,
  });

  const wikiLinksCtrl = bindWikiLinksController({
    editable,
    scrollArea,
    note,
    ctx,
    icons,
    emitChange,
    restoreEditableRange,
    captureEditableRange,
  });

  const imageLayoutCtrl = bindImageLayoutController({
    editable,
    scrollArea,
    imgActionsPill,
    getHoveredFigure: () => hoveredFigure,
    clearHoveredFigure: () => {
      hoveredFigure = null;
    },
    onSelectFigure: (fig) => showImgActionsFor(fig),
    onPreviewFigure: (fig) => {
      const src = fig?.querySelector('img')?.getAttribute('src');
      if (src) {
        openLightbox(src, { onDownload: () => downloadFigureMedia(fig, src) });
      } else {
        resolveFigureDataUrl(fig).then((resolved) => {
          if (resolved && !destroyed) {
            openLightbox(resolved, { onDownload: () => downloadFigureMedia(fig, resolved) });
          }
        });
      }
    },
    onContextOcrFigure: (fig, anchorRect) => runOcrOnFigure(fig, anchorRect),
    emitChange,
  });

  function runOcrOnImageDataUrl(activeDataUrl, anchorRect, origDataUrl = activeDataUrl, preferredFmt = 'text') {
    showOcrResultCard(anchorRect, {
      defaultFmt: preferredFmt,
      onRectify: (curFmt) =>
        openPerspectiveCropModal({
          dataUrl: origDataUrl,
          canReplaceAsset: false,
          onNotify: ctx.onNotify,
          onConfirm: ({ dataUrl: warpedUrl }) => runOcrOnImageDataUrl(warpedUrl, anchorRect, origDataUrl, curFmt),
        }),
      runFormat: async (fmt) => {
        if (!ctx.api?.ocr_recognize_data_url) {
          return { ok: false, error: '识别失败' };
        }
        return await ctx.api.ocr_recognize_data_url(activeDataUrl, note.id, true, fmt);
      },
    });
  }

  async function runOcrOnFile(file, anchorRect) {
    if (!file) return;
    captureEditableRange();
    if (isPdfFile(file)) {
      if (file.size > MAX_DROP_PDF_BYTES) {
        ctx.onNotify?.('请通过工具栏「识图」打开大体积文件', 'warn');
        return;
      }
      if (ctx.api?.pdf_open_data_url) {
        try {
          const dataUrl = await readFileAsDataUrl(file);
          const sess = await ctx.api.pdf_open_data_url(dataUrl, file.name || '文档.pdf');
          if (!sess?.ok) {
            ctx.onNotify?.(sess?.error || '打开 PDF 失败', 'error');
            return;
          }
          openPdfZoneModal({
            sessionInfo: sess,
            api: ctx.api,
            noteId: note.id,
            onNotify: ctx.onNotify,
            onResult: (zRes) => {
              const initFmt = hasGfmTableSeparator(zRes?.main?.markdown || zRes?.merged?.markdown || '') ? 'markdown' : 'text';
              showOcrResultCard(anchorRect, { defaultFmt: initFmt, zonesData: zRes });
            },
          });
        } catch {
          ctx.onNotify?.('打开 PDF 失败', 'error');
        }
        return;
      }
    }
    if (file.size > MAX_OCR_FILE_BYTES) {
      ctx.onNotify?.('文件体积过大', 'error');
      return;
    }
    const dataUrl = await readFileAsDataUrl(file);
    runOcrOnImageDataUrl(dataUrl, anchorRect, dataUrl, 'text');
  }

  ocrFileInput.addEventListener('change', async () => {
    const file = ocrFileInput.files?.[0];
    ocrFileInput.value = '';
    if (!file) return;
    const btnRect = toolbar.querySelector('[data-cmd="ocr-file"]')?.getBoundingClientRect();
    await runOcrOnFile(file, btnRect);
  });

  docFileInput.addEventListener('change', async () => {
    const picked = [...(docFileInput.files || [])].filter((f) => isOfficeAttachmentFile(f, { includePdf: true }));
    docFileInput.value = '';
    if (!picked.length) return;
    restoreEditableRange();
    for (const file of picked) {
      await insertDocFromBrowserFile(file);
    }
    captureEditableRange();
  });

  videoFileInput.addEventListener('change', async () => {
    const f = videoFileInput.files?.[0];
    videoFileInput.value = '';
    if (!f || destroyed) return;
    const res = await importVideoFromBrowserFile(f, ctx);
    if (destroyed) return;
    if (!res?.ok) {
      ctx.onNotify?.(res?.error || '视频导入失败', 'error');
      return;
    }
    insertVideoAttachmentBlock(res);
    ctx.onNotify?.('已插入视频', 'info');
  });

  /** 粘贴图片保存至本地资源；粘贴 PDF 直接识别；粘贴外部网页文本自动去杂乱样式 */
  async function handlePaste(e) {
    const pastedFiles = [];
    const items = e.clipboardData?.items;
    if (items) {
      for (const item of items) {
        if (item.kind === 'file') {
          const f = item.getAsFile();
          if (f) pastedFiles.push(f);
        }
      }
    }
    if (!pastedFiles.length && e.clipboardData?.files?.length) {
      pastedFiles.push(...e.clipboardData.files);
    }
    if (pastedFiles.length) {
      const officeFile = pastedFiles.find((f) => isOfficeAttachmentFile(f));
      if (officeFile) {
        e.preventDefault();
        await insertDocFromBrowserFile(officeFile);
        return;
      }
      const pdfFile = pastedFiles.find((f) => isPdfFile(f));
      if (pdfFile) {
        e.preventDefault();
        const btnRect = toolbar.querySelector('[data-cmd="ocr-file"]')?.getBoundingClientRect();
        await runOcrOnFile(pdfFile, btnRect);
        return;
      }
      const videoFile = pastedFiles.find((f) => isVideoFile(f));
      if (videoFile) {
        e.preventDefault();
        await insertImageFile(videoFile);
        return;
      }
      const imgFile = pastedFiles.find(
        (f) => f.type?.startsWith('image/') || /\.(png|jpe?g|gif|webp|bmp|avif|tiff?|heic|heif)$/i.test(f.name || '')
      );
      if (imgFile) {
        e.preventDefault();
        await insertImageFile(imgFile);
        return;
      }
    }
    const plain = e.clipboardData?.getData('text/plain');
    if (typeof plain === 'string') {
      e.preventDefault();
      document.execCommand('insertText', false, plain);
      emitChange();
    }
  }

  let dragDepth = 0;
  const hasDraggedFiles = (e) => [...(e.dataTransfer?.types || [])].includes('Files');
  const onDragEnter = (e) => {
    if (!hasDraggedFiles(e)) return;
    e.preventDefault();
    dragDepth++;
    wrap.classList.add('is-dragover');
  };
  const onDragOver = (e) => {
    if (!hasDraggedFiles(e)) return;
    e.preventDefault();
  };
  const onDragLeave = (e) => {
    if (!hasDraggedFiles(e)) return;
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) wrap.classList.remove('is-dragover');
  };
  const onDrop = async (e) => {
    dragDepth = 0;
    wrap.classList.remove('is-dragover');
    const allFiles = [...(e.dataTransfer?.files || [])];
    const files = allFiles.filter(
      (f) => f.type?.startsWith('image/') || isVideoFile(f) || isPdfFile(f) || isOfficeAttachmentFile(f)
    );
    if (!files.length) return;
    e.preventDefault();
    const btnRect = toolbar.querySelector('[data-cmd="ocr-file"]')?.getBoundingClientRect();
    for (const file of files) {
      if (isOfficeAttachmentFile(file)) {
        await insertDocFromBrowserFile(file);
      } else if (isPdfFile(file)) {
        await runOcrOnFile(file, btnRect);
      } else {
        await insertImageFile(file);
      }
    }
  };

  function updateSelectionPill() {
    const sel = window.getSelection();
    if (!sel || sel.isCollapsed || !editable.contains(sel.anchorNode)) {
      hideSelectionPill();
      return;
    }
    const text = sel.toString().trim();
    if (!text) {
      hideSelectionPill();
      return;
    }
    const rect = sel.getRangeAt(0).getBoundingClientRect();
    if (!rect || (rect.width === 0 && rect.height === 0)) {
      hideSelectionPill();
      return;
    }
    selPill.classList.remove('hidden');
    const pw = selPill.offsetWidth || 220;
    const left = Math.max(12, Math.min(window.innerWidth - pw - 12, rect.left + rect.width / 2 - pw / 2));
    const top = Math.max(54, rect.top - 44);
    selPill.style.left = `${left}px`;
    selPill.style.top = `${top}px`;
  }

  function hideSelectionPill() {
    selPill.classList.add('hidden');
  }

  const onEditableClick = (e) => {
    const cb = e.target.closest('.text-todo-checkbox');
    if (cb) {
      const item = cb.closest('.text-todo-item');
      item?.classList.toggle('done', cb.checked);
      emitChange();
      return;
    }
    const fig = e.target.closest('.text-image-wrap');
    if (fig) {
      if (!imageLayoutCtrl.shouldSuppressImageClick()) {
        imageLayoutCtrl.selectFigure?.(fig);
        showImgActionsFor(fig);
      }
    } else {
      imageLayoutCtrl.clearSelectedFigures?.(null);
      imgActionsPill.classList.add('hidden');
      hoveredFigure = null;
    }
    tableToolsCtrl.updateTableBar();
  };

  const onEditableDblClick = (e) => {
    const fig = e.target.closest('.text-image-wrap');
    const img = fig?.querySelector('img');
    if (img && !imageLayoutCtrl.shouldSuppressImageClick()) {
      const src = img.getAttribute('src');
      if (src) {
        openLightbox(src, { onDownload: () => downloadFigureMedia(fig, src) });
      } else {
        resolveFigureDataUrl(fig).then((resolved) => {
          if (resolved && !destroyed) {
            openLightbox(resolved, { onDownload: () => downloadFigureMedia(fig, resolved) });
          }
        });
      }
    }
  };

  const onEditableMouseOver = (e) => {
    const fig = e.target.closest('.text-image-wrap');
    if (fig) showImgActionsFor(fig);
  };
  const onEditableMouseOut = (e) => {
    const fig = e.target.closest('.text-image-wrap');
    if (fig && !fig.contains(e.relatedTarget)) scheduleHideImgActions();
  };
  const onDocKeyDown = (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === 'Escape' && (activeOcrCard || activeLightbox)) {
      e.preventDefault();
      e.stopImmediatePropagation();
      if (activeLightbox) closeLightbox();
      else closeOcrCard();
    }
  };

  const onBeforeInput = (e) => {
    if (e.inputType === 'historyUndo') {
      e.preventDefault();
      undo();
    } else if (e.inputType === 'historyRedo') {
      e.preventDefault();
      redo();
    }
  };

  const onInput = () => {
    imageLayoutCtrl.clearSelectedFigures?.(null);
    imgActionsPill.classList.add('hidden');
    hoveredFigure = null;
    emitChange({ immediateHistory: false });
  };
  const onSelectionChange = () => {
    captureEditableRange();
    updateSelectionPill();
    tableToolsCtrl.updateTableBar();
  };
  const onForceCloseOverlays = () => {
    closeVoicePop();
    closeOcrCard();
    closeLightbox();
  };

  editable.addEventListener('beforeinput', onBeforeInput);
  editable.addEventListener('keydown', handleMarkdownShortcuts);
  editable.addEventListener('paste', handlePaste);
  editable.addEventListener('click', onEditableClick);
  editable.addEventListener('dblclick', onEditableDblClick);
  editable.addEventListener('mouseover', onEditableMouseOver);
  editable.addEventListener('mouseout', onEditableMouseOut);
  editable.addEventListener('input', onInput);
  wrap.addEventListener('dragenter', onDragEnter);
  wrap.addEventListener('dragover', onDragOver);
  wrap.addEventListener('dragleave', onDragLeave);
  wrap.addEventListener('drop', onDrop);
  document.addEventListener('selectionchange', onSelectionChange);
  window.addEventListener('keydown', onDocKeyDown, true);
  window.addEventListener('runnote:close-modals', onForceCloseOverlays);
  scrollArea.addEventListener('scroll', () => {
    hideSelectionPill();
    imgActionsPill.classList.add('hidden');
    tableToolsCtrl.hideTableBar();
  });

  function restoreSnapshot(snapStr) {
    if (!snapStr) return;
    if (historyDebounceTimer) {
      clearTimeout(historyDebounceTimer);
      historyDebounceTimer = null;
    }
    suppressHistory = true;
    const parsed = JSON.parse(snapStr);
    editable.innerHTML = sanitizeHtml(parsed.html || '<p><br></p>');
    embeds = parsed.embeds || [];
    if (Array.isArray(parsed.voiceClips)) {
      voiceClips = parsed.voiceClips;
    }
    if (Array.isArray(parsed.docAttachments)) {
      docAttachments = parsed.docAttachments;
    }
    if (Array.isArray(parsed.videoAttachments)) {
      videoAttachments = parsed.videoAttachments;
    }
    hydrateImages();
    renderEmbeds();
    updateWordCount();
    ctx.onChange(getContent());
    suppressHistory = false;
  }

  function undo() {
    if (historyDebounceTimer) commitHistoryNow();
    if (historyIdx > 0) {
      historyIdx--;
      restoreSnapshot(history[historyIdx]);
    }
  }

  function redo() {
    if (historyDebounceTimer) commitHistoryNow();
    if (historyIdx < history.length - 1) {
      historyIdx++;
      restoreSnapshot(history[historyIdx]);
    }
  }

  async function exportMarkdown() {
    const title = note.title ? `# ${note.title}\n\n` : '';
    const bodyMd = domToMarkdown(editable, embeds);
    return bodyMd.startsWith('# ') ? bodyMd : `${title}${bodyMd}`;
  }

  async function renderNoteCardCanvas() {
    const w = 900;
    const lines = (extractCleanPlainText(editable).trim() || '（空白图文笔记）').split('\n').slice(0, 26);
    const h = Math.max(460, 140 + lines.length * 28);
    const canvas = document.createElement('canvas');
    canvas.width = w * 2;
    canvas.height = h * 2;
    const g = canvas.getContext('2d');
    g.scale(2, 2);

    const isDark = theme === 'dark';
    g.fillStyle = isDark ? '#0F1A1D' : '#DCE5E6';
    g.fillRect(0, 0, w, h);

    // 圆角冰玉纸面
    g.fillStyle = isDark ? '#18292E' : '#E8EFEF';
    g.beginPath();
    if (typeof g.roundRect === 'function') {
      g.roundRect(28, 28, w - 56, h - 56, 22);
    } else {
      const rx = 28, ry = 28, rw = w - 56, rh = h - 56, r = 22;
      g.moveTo(rx + r, ry);
      g.arcTo(rx + rw, ry, rx + rw, ry + rh, r);
      g.arcTo(rx + rw, ry + rh, rx, ry + rh, r);
      g.arcTo(rx, ry + rh, rx, ry, r);
      g.arcTo(rx, ry, rx + rw, ry, r);
      g.closePath();
    }
    g.fill();
    g.strokeStyle = isDark ? 'rgba(176,232,236,0.14)' : 'rgba(24,72,78,0.10)';
    g.lineWidth = 1;
    g.stroke();

    g.fillStyle = isDark ? '#5CC6C4' : '#2E8B8A';
    g.font = `600 22px ${CANVAS_FONT_SANS}`;
    g.fillText(note.title || '润记图文笔记', 58, 82);

    g.fillStyle = isDark ? '#E6F4F5' : '#162A2E';
    g.font = `15px ${CANVAS_FONT_SANS}`;
    let y = 122;
    for (const line of lines) {
      g.fillText(line.slice(0, 56), 58, y);
      y += 28;
    }
    return canvas.toDataURL('image/png');
  }

  async function exportSVG() {
    const isDark = theme === 'dark';
    const bg = isDark ? '#0F1A1D' : '#DCE5E6';
    const card = isDark ? '#18292E' : '#E8EFEF';
    const fg = isDark ? '#E6F4F5' : '#162A2E';
    const accent = isDark ? '#5CC6C4' : '#2E8B8A';
    const lines = (extractCleanPlainText(editable).trim() || '（空白图文笔记）').split('\n').slice(0, 26);
    const h = Math.max(460, 140 + lines.length * 28);
    const tspans = lines
      .map((l, idx) => `<text x="58" y="${122 + idx * 28}" fill="${fg}" font-size="15" font-family="${SVG_FONT_SANS}">${escapeHtml(l.slice(0, 58))}</text>`)
      .join('');
    return `<?xml version="1.0" encoding="UTF-8"?>\n<svg xmlns="http://www.w3.org/2000/svg" width="900" height="${h}" viewBox="0 0 900 ${h}"><rect width="900" height="${h}" fill="${bg}"/><rect x="28" y="28" width="844" height="${h - 56}" rx="22" fill="${card}" stroke="${accent}" stroke-opacity="0.22"/><text x="58" y="82" fill="${accent}" font-size="22" font-weight="600" font-family="${SVG_FONT_SANS}">${escapeHtml(note.title || '润记图文笔记')}</text>${tspans}</svg>`;
  }

  // 初始化
  updateWordCount();
  pushHistory();
  hydrateImages();
  renderEmbeds();

  return {
    getContent,
    async flushBeforeSave() {
      for (const ctrl of voiceBlockControllers.values()) {
        await ctrl.flushBeforeSave?.();
      }
    },
    setTheme(nextTheme) {
      theme = nextTheme;
    },
    exportPNG: renderNoteCardCanvas,
    exportLongPNG: () => renderTextNoteLongCanvas({ editable, embeds, note, theme, getAssetUrl: ctx.getAssetUrl }),
    exportSVG,
    exportMarkdown,
    captureSnapshot: renderNoteCardCanvas,
    undo,
    redo,
    destroy() {
      destroyed = true;
      if (hideImgPillTimer) {
        clearTimeout(hideImgPillTimer);
        hideImgPillTimer = null;
      }
      if (historyDebounceTimer) {
        clearTimeout(historyDebounceTimer);
        historyDebounceTimer = null;
      }
      closeVoicePop();
      closeOcrCard();
      closeLightbox();
      for (const ctrl of voiceBlockControllers.values()) {
        try {
          ctrl.destroy();
        } catch {}
      }
      voiceBlockControllers.clear();
      for (const ctrl of docBlockControllers.values()) {
        try {
          ctrl.destroy();
        } catch {}
      }
      docBlockControllers.clear();
      for (const ctrl of videoBlockControllers.values()) {
        try {
          ctrl.destroy();
        } catch {}
      }
      videoBlockControllers.clear();
      wikiLinksCtrl.destroy();
      tableToolsCtrl.destroy();
      imageLayoutCtrl.destroy();
      document.removeEventListener('selectionchange', onSelectionChange);
      window.removeEventListener('keydown', onDocKeyDown, true);
      window.removeEventListener('runnote:close-modals', onForceCloseOverlays);
      editable.removeEventListener('beforeinput', onBeforeInput);
      editable.removeEventListener('keydown', handleMarkdownShortcuts);
      editable.removeEventListener('paste', handlePaste);
      editable.removeEventListener('click', onEditableClick);
      editable.removeEventListener('dblclick', onEditableDblClick);
      editable.removeEventListener('mouseover', onEditableMouseOver);
      editable.removeEventListener('mouseout', onEditableMouseOut);
      editable.removeEventListener('input', onInput);
      wrap.removeEventListener('dragenter', onDragEnter);
      wrap.removeEventListener('dragover', onDragOver);
      wrap.removeEventListener('dragleave', onDragLeave);
      wrap.removeEventListener('drop', onDrop);
      container.innerHTML = '';
    },
  };
}
