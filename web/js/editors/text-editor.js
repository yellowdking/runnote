/**
 * 润记 (RunNote) — 图文笔记编辑器 (Text Editor)
 * 特性：富文本 / Markdown 快捷混合编辑、选中悬浮格式胶囊、Ctrl+V 加密贴图、
 *       内嵌涂鸦/导图/拓扑圆角快照卡片（直达原图 + 刷新快照）、Markdown/PNG/SVG 导出。
 */

function escapeHtml(str = '') {
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

/** 轻量 Markdown -> 安全 HTML（兼容后端模板纯 Markdown 或已有 HTML） */
function markdownToHtml(md = '') {
  if (!md || typeof md !== 'string') return '';
  const lines = md.replace(/\r\n/g, '\n').split('\n');
  const out = [];
  let inCode = false;
  let codeLines = [];
  let inUl = false;

  const flushUl = () => {
    if (inUl) {
      out.push('</ul>');
      inUl = false;
    }
  };

  const inlineFormat = (text) => {
    let s = escapeHtml(text);
    s = s.replace(/`([^`]+)`/g, '<code>$1</code>');
    s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
    s = s.replace(/\*([^*]+)\*/g, '<em>$1</em>');
    s = s.replace(/==([^=]+)==/g, '<mark>$1</mark>');
    return s;
  };

  for (const raw of lines) {
    if (raw.trim().startsWith('```')) {
      flushUl();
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
    const todoMatch = line.match(/^\s*-\s+\[([ xX])\]\s+(.*)$/);
    if (todoMatch) {
      flushUl();
      const checked = todoMatch[1].toLowerCase() === 'x';
      out.push(
        `<div class="text-todo-item${checked ? ' done' : ''}" data-todo="1">` +
          `<input type="checkbox" class="text-todo-checkbox"${checked ? ' checked' : ''} />` +
          `<span class="text-todo-text">${inlineFormat(todoMatch[2])}</span>` +
          `</div>`
      );
      continue;
    }

    const ulMatch = line.match(/^\s*[-*]\s+(.*)$/);
    if (ulMatch) {
      if (!inUl) {
        out.push('<ul>');
        inUl = true;
      }
      out.push(`<li>${inlineFormat(ulMatch[1])}</li>`);
      continue;
    }
    flushUl();

    if (/^###\s+/.test(line)) {
      out.push(`<h3>${inlineFormat(line.replace(/^###\s+/, ''))}</h3>`);
    } else if (/^##\s+/.test(line)) {
      out.push(`<h2>${inlineFormat(line.replace(/^##\s+/, ''))}</h2>`);
    } else if (/^#\s+/.test(line)) {
      out.push(`<h1>${inlineFormat(line.replace(/^#\s+/, ''))}</h1>`);
    } else if (/^>\s?/.test(line)) {
      out.push(`<blockquote>${inlineFormat(line.replace(/^>\s?/, ''))}</blockquote>`);
    } else if (/^---+$/.test(line.trim())) {
      out.push('<hr />');
    } else if (line.trim() === '') {
      out.push('<p><br></p>');
    } else {
      out.push(`<p>${inlineFormat(line)}</p>`);
    }
  }
  flushUl();
  if (inCode) {
    out.push(`<pre><code>${escapeHtml(codeLines.join('\n'))}</code></pre>`);
  }
  return out.join('');
}

/** 安全清洗 HTML（移除脚本与危险事件属性，并升级 checklist 模板为交互式圆角待办） */
function sanitizeHtml(html = '') {
  const tpl = document.createElement('template');
  tpl.innerHTML = html;
  tpl.content.querySelectorAll('script, iframe, object, embed, style').forEach((el) => el.remove());
  tpl.content.querySelectorAll('*').forEach((el) => {
    for (const attr of [...el.attributes]) {
      const name = attr.name.toLowerCase();
      if (name.startsWith('on') || (name === 'href' && attr.value.trim().toLowerCase().startsWith('javascript:'))) {
        el.removeAttribute(attr.name);
      }
    }
  });
  // 将后端模板的 <ul class="checklist"><li data-checked="..."> 转为交互式圆角待办项
  tpl.content.querySelectorAll('ul.checklist').forEach((ul) => {
    const frag = document.createDocumentFragment();
    ul.querySelectorAll(':scope > li').forEach((li) => {
      const checked = li.getAttribute('data-checked') === 'true';
      const item = document.createElement('div');
      item.className = `text-todo-item${checked ? ' done' : ''}`;
      item.dataset.todo = '1';
      item.innerHTML = `<input type="checkbox" class="text-todo-checkbox"${checked ? ' checked' : ''} /><span class="text-todo-text">${li.innerHTML}</span>`;
      frag.appendChild(item);
    });
    ul.replaceWith(frag);
  });
  return tpl.innerHTML;
}

/** 将编辑器 DOM 转换为干净的 Markdown */
function domToMarkdown(rootEl, embeds = []) {
  const lines = [];

  const serializeInline = (node) => {
    if (node.nodeType === Node.TEXT_NODE) return node.textContent || '';
    if (node.nodeType !== Node.ELEMENT_NODE) return '';
    const tag = node.tagName.toLowerCase();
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
      const text = child.querySelector('.text-todo-text')?.textContent || child.textContent || '';
      lines.push(`- [${checked ? 'x' : ' '}] ${text.trim()}`);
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
    } else if (child.classList.contains('text-image-wrap')) {
      const assetId = child.dataset.assetId || child.querySelector('img')?.dataset.assetId || '';
      lines.push(`![加密图片](asset://${assetId})`);
    } else {
      const text = serializeInline(child).trim();
      if (text) lines.push(text);
    }
  }

  if (embeds && embeds.length) {
    lines.push('', '---', '## 关联图示快照');
    for (const emb of embeds) {
      lines.push(`- [${emb.title || '未命名图示'}](runnote://note/${emb.sourceNoteId}) (${emb.type})`);
    }
  }
  return lines.join('\n\n').replace(/\n{3,}/g, '\n\n').trim() + '\n';
}

export function createEditor(container, note, ctx) {
  let theme = ctx.theme || 'light';
  const icons = ctx.icons;
  const rawContent = note.content || {};
  let embeds = Array.isArray(rawContent.embeds) ? structuredClone(rawContent.embeds) : [];

  // 撤销栈
  const history = [];
  let historyIdx = -1;
  let suppressHistory = false;

  const initialHtml = sanitizeHtml(
    rawContent.html ||
      rawContent.bodyHtml ||
      (rawContent.markdown ? markdownToHtml(rawContent.markdown) : '') ||
      (typeof rawContent.body === 'string' && rawContent.body.includes('<')
        ? rawContent.body
        : markdownToHtml(rawContent.body || ''))
  );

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
        <button class="text-tool-btn" data-cmd="bold" title="粗体 (Ctrl+B)"><b>B</b></button>
        <button class="text-tool-btn" data-cmd="italic" title="斜体 (Ctrl+I)"><i>I</i></button>
        <button class="text-tool-btn" data-cmd="highlight" title="琥珀高亮">高亮</button>
        <button class="text-tool-btn" data-cmd="inlineCode" title="行内代码">${icons.ui('code', 14)}</button>
      </div>
      <div class="text-toolbar-group">
        <button class="text-tool-btn" data-cmd="ul" title="无序列表 (- )">• 列表</button>
        <button class="text-tool-btn" data-cmd="todo" title="待办清单 (- [ ] )">${icons.ui('checklist', 14)}<span>待办</span></button>
        <button class="text-tool-btn" data-cmd="quote" title="引用块 (> )">${icons.ui('quote', 14)}</button>
        <button class="text-tool-btn" data-cmd="codeblock" title="代码块 (\`\`\`)">代码块</button>
      </div>
      <div class="text-toolbar-group">
        <button class="text-tool-btn accent" data-cmd="embed" title="插入图示">${icons.ui('link', 14)}<span>插入图示</span></button>
      </div>
    </div>
    <span class="text-wordcount" id="te-wordcount">0 字</span>
  `;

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
  `;
  wrap.appendChild(selPill);
  container.appendChild(wrap);

  const wordCountEl = toolbar.querySelector('#te-wordcount');

  function updateWordCount() {
    const text = (editable.innerText || '').replace(/\s+/g, '');
    wordCountEl.textContent = `${text.length} 字`;
  }

  /** 将 DOM 中加密图片的瞬时 dataURL 替换为仅保留 data-asset-id 的轻量结构以便落盘 */
  function serializeCleanHtml() {
    const clone = editable.cloneNode(true);
    clone.querySelectorAll('.text-todo-item').forEach((item) => {
      const cb = item.querySelector('.text-todo-checkbox');
      if (cb) {
        if (cb.checked) cb.setAttribute('checked', 'checked');
        else cb.removeAttribute('checked');
      }
    });
    clone.querySelectorAll('img[data-asset-id]').forEach((img) => {
      if (img.dataset.assetId) {
        img.removeAttribute('src');
      }
    });
    return clone.innerHTML;
  }

  function getContent() {
    const html = serializeCleanHtml();
    const markdown = domToMarkdown(editable, embeds);
    const plainText = (editable.innerText || '').trim();
    return {
      html,
      body: plainText,
      markdown,
      embeds: structuredClone(embeds),
    };
  }

  function pushHistory() {
    if (suppressHistory) return;
    const snap = JSON.stringify({ html: editable.innerHTML, embeds });
    if (history[historyIdx] === snap) return;
    history.splice(historyIdx + 1);
    history.push(snap);
    if (history.length > 50) history.shift();
    historyIdx = history.length - 1;
  }

  function emitChange() {
    updateWordCount();
    pushHistory();
    ctx.onChange(getContent());
  }

  /** 恢复 DOM 中带有 data-asset-id 的本地加密图片 */
  async function hydrateImages() {
    const imgs = editable.querySelectorAll('img[data-asset-id]');
    for (const img of imgs) {
      const assetId = img.dataset.assetId;
      if (!assetId || img.getAttribute('src')) continue;
      const url = await ctx.getAssetUrl(assetId);
      if (url) img.src = url;
    }
  }

  /** 渲染内嵌图示快照卡片区 */
  async function renderEmbeds() {
    if (!embeds.length) {
      embedsSection.classList.add('hidden');
      embedsSection.innerHTML = '';
      return;
    }
    embedsSection.classList.remove('hidden');
    embedsSection.innerHTML = `
      <div class="text-embeds-title">
        <span>关联图示 (${embeds.length})</span>
      </div>
      <div class="text-embeds-grid"></div>
    `;
    const grid = embedsSection.querySelector('.text-embeds-grid');

    for (let i = 0; i < embeds.length; i++) {
      const emb = embeds[i];
      const card = document.createElement('div');
      card.className = 'text-embed-card';

      const typeLabel =
        emb.type === 'topology' ? '网络拓扑' : emb.type === 'mindmap' ? '思维导图' : '涂鸦画板';
      const url = emb.assetId ? await ctx.getAssetUrl(emb.assetId) : '';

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
          if (updated) {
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

      grid.appendChild(card);
    }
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
      case 'todo':
        insertTodoAtCursor('');
        return;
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

  /** Markdown 实时快捷转换 */
  function handleMarkdownShortcuts(e) {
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

  /** 粘贴图片加密保存至 assets/*.rna */
  async function handlePaste(e) {
    const items = e.clipboardData?.items;
    if (!items) return;
    for (const item of items) {
      if (item.type && item.type.startsWith('image/')) {
        e.preventDefault();
        const file = item.getAsFile();
        if (!file) return;
        const dataUrl = await new Promise((resolve, reject) => {
          const reader = new FileReader();
          reader.onload = () => resolve(reader.result);
          reader.onerror = reject;
          reader.readAsDataURL(file);
        });
        const assetRes = await ctx.onSaveAsset(dataUrl, item.type || 'image/png');
        const assetId = assetRes?.assetId || '';
        const html = `<figure class="text-image-wrap" contenteditable="false" data-asset-id="${escapeHtml(assetId)}"><img src="${dataUrl}" data-asset-id="${escapeHtml(assetId)}" alt="粘贴图片" /></figure><p><br></p>`;
        document.execCommand('insertHTML', false, html);
        emitChange();
        ctx.onNotify?.('已插入图片', 'info');
        return;
      }
    }
  }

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
    }
  };

  const onInput = () => emitChange();
  const onSelectionChange = () => updateSelectionPill();

  editable.addEventListener('keydown', handleMarkdownShortcuts);
  editable.addEventListener('paste', handlePaste);
  editable.addEventListener('click', onEditableClick);
  editable.addEventListener('input', onInput);
  document.addEventListener('selectionchange', onSelectionChange);
  scrollArea.addEventListener('scroll', hideSelectionPill);

  function restoreSnapshot(snapStr) {
    if (!snapStr) return;
    suppressHistory = true;
    const parsed = JSON.parse(snapStr);
    editable.innerHTML = parsed.html;
    embeds = parsed.embeds || [];
    renderEmbeds();
    updateWordCount();
    ctx.onChange(getContent());
    suppressHistory = false;
  }

  function undo() {
    if (historyIdx > 0) {
      historyIdx--;
      restoreSnapshot(history[historyIdx]);
    }
  }

  function redo() {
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
    const lines = (editable.innerText || '（空白图文笔记）').split('\n').slice(0, 26);
    const h = Math.max(460, 140 + lines.length * 28);
    const canvas = document.createElement('canvas');
    canvas.width = w * 2;
    canvas.height = h * 2;
    const g = canvas.getContext('2d');
    g.scale(2, 2);

    const isDark = theme === 'dark';
    g.fillStyle = isDark ? '#161B19' : '#F4F2EC';
    g.fillRect(0, 0, w, h);

    // 圆角羊脂/墨玉纸面
    g.fillStyle = isDark ? '#212A26' : '#FCFBF8';
    g.beginPath();
    g.roundRect(28, 28, w - 56, h - 56, 22);
    g.fill();
    g.strokeStyle = isDark ? 'rgba(220,236,228,0.12)' : 'rgba(45,58,52,0.1)';
    g.lineWidth = 1;
    g.stroke();

    g.fillStyle = isDark ? '#6BB39B' : '#4B8B78';
    g.font = '600 22px "Microsoft YaHei UI", "Segoe UI", sans-serif';
    g.fillText(note.title || '润记图文笔记', 58, 82);

    g.fillStyle = isDark ? '#E7EFEA' : '#232B27';
    g.font = '15px "Microsoft YaHei UI", "Segoe UI", sans-serif';
    let y = 122;
    for (const line of lines) {
      g.fillText(line.slice(0, 56), 58, y);
      y += 28;
    }
    return canvas.toDataURL('image/png');
  }

  async function exportSVG() {
    const isDark = theme === 'dark';
    const bg = isDark ? '#161B19' : '#F4F2EC';
    const card = isDark ? '#212A26' : '#FCFBF8';
    const fg = isDark ? '#E7EFEA' : '#232B27';
    const accent = isDark ? '#6BB39B' : '#4B8B78';
    const lines = (editable.innerText || '（空白图文笔记）').split('\n').slice(0, 26);
    const h = Math.max(460, 140 + lines.length * 28);
    const tspans = lines
      .map((l, idx) => `<text x="58" y="${122 + idx * 28}" fill="${fg}" font-size="15" font-family="Microsoft YaHei UI, Segoe UI, sans-serif">${escapeHtml(l.slice(0, 58))}</text>`)
      .join('');
    return `<?xml version="1.0" encoding="UTF-8"?>\n<svg xmlns="http://www.w3.org/2000/svg" width="900" height="${h}" viewBox="0 0 900 ${h}"><rect width="900" height="${h}" fill="${bg}"/><rect x="28" y="28" width="844" height="${h - 56}" rx="22" fill="${card}" stroke="${accent}" stroke-opacity="0.22"/><text x="58" y="82" fill="${accent}" font-size="22" font-weight="600" font-family="Microsoft YaHei UI, Segoe UI, sans-serif">${escapeHtml(note.title || '润记图文笔记')}</text>${tspans}</svg>`;
  }

  // 初始化
  updateWordCount();
  pushHistory();
  hydrateImages();
  renderEmbeds();

  return {
    getContent,
    setTheme(nextTheme) {
      theme = nextTheme;
    },
    exportPNG: renderNoteCardCanvas,
    exportSVG,
    exportMarkdown,
    captureSnapshot: renderNoteCardCanvas,
    undo,
    redo,
    destroy() {
      document.removeEventListener('selectionchange', onSelectionChange);
      editable.removeEventListener('keydown', handleMarkdownShortcuts);
      editable.removeEventListener('paste', handlePaste);
      editable.removeEventListener('click', onEditableClick);
      editable.removeEventListener('input', onInput);
      container.innerHTML = '';
    },
  };
}
