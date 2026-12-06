/**
 * 润记 (RunNote) — 图文表格工具模块 (GFM 表格解析/序列化、增删行列、列对齐与悬浮操作条)
 */

export function splitGfmRow(rawLine = '') {
  let s = String(rawLine || '').trim();
  if (!s.includes('|')) return null;
  if (s.startsWith('|')) s = s.slice(1);
  if (s.endsWith('|')) {
    let bs = 0;
    for (let k = s.length - 2; k >= 0 && s[k] === '\\'; k--) bs++;
    if (bs % 2 === 0) s = s.slice(0, -1);
  }
  const cells = [];
  let buf = '';
  let inWiki = 0;
  for (let i = 0; i < s.length; i++) {
    const ch = s[i];
    if (ch === '\\' && i + 1 < s.length && s[i + 1] === '|') {
      buf += '|';
      i++;
      continue;
    }
    if (ch === '[' && i + 1 < s.length && s[i + 1] === '[') {
      inWiki++;
      buf += '[[';
      i++;
      continue;
    }
    if (ch === ']' && i + 1 < s.length && s[i + 1] === ']' && inWiki > 0) {
      inWiki--;
      buf += ']]';
      i++;
      continue;
    }
    if (ch === '|' && inWiki === 0) {
      cells.push(buf.trim());
      buf = '';
      continue;
    }
    buf += ch;
  }
  cells.push(buf.trim());
  return cells;
}

export function parseGfmDelimiter(rawLine = '') {
  const s = String(rawLine || '').trim();
  if (!s.includes('|') || !s.includes('-') || s.includes('\\|')) return null;
  const parts = splitGfmRow(s);
  if (!parts || !parts.length) return null;
  const aligns = [];
  for (const part of parts) {
    const c = part.trim();
    if (!/^:?-+:?$/.test(c)) return null;
    const left = c.startsWith(':');
    const right = c.endsWith(':');
    aligns.push(left && right ? 'center' : left ? 'left' : right ? 'right' : null);
  }
  return aligns;
}

export function tryParseGfmTableAt(lines, startIdx, inlineFormat) {
  const raw = lines[startIdx] || '';
  const stripped = raw.trim();
  if (!stripped.includes('|') || startIdx + 1 >= lines.length) return null;
  const aligns = parseGfmDelimiter(lines[startIdx + 1]);
  const hdrCells = aligns ? splitGfmRow(raw) : null;
  if (!aligns || !hdrCells || hdrCells.length !== aligns.length || hdrCells.length < 1) return null;

  const colCount = hdrCells.length;
  let idx = startIdx + 2;
  const bodyRows = [];
  while (idx < lines.length) {
    const bRaw = lines[idx];
    const bStrip = bRaw.trim();
    if (!bStrip || bStrip.startsWith('```') || !bStrip.includes('|')) break;
    if (!bStrip.startsWith('|') && /^(#{1,3}\s+|>\s*|[-*+]\s+|\d+\.\s+)/.test(bStrip)) break;
    const rCells = splitGfmRow(bRaw);
    if (!rCells) break;
    const norm =
      rCells.length < colCount
        ? [...rCells, ...Array(colCount - rCells.length).fill('')]
        : rCells.slice(0, colCount);
    bodyRows.push(norm);
    idx++;
  }
  const thHtml = hdrCells
    .map((val, cIdx) => {
      const al = aligns[cIdx];
      return `<th${al ? ` align="${al}"` : ''}>${inlineFormat(val)}</th>`;
    })
    .join('');
  const tbHtml = bodyRows
    .map((row) => {
      const tds = row
        .map((val, cIdx) => {
          const al = aligns[cIdx];
          return `<td${al ? ` align="${al}"` : ''}>${inlineFormat(val)}</td>`;
        })
        .join('');
      return `<tr>${tds}</tr>`;
    })
    .join('');
  return {
    html: `<table><thead><tr>${thHtml}</tr></thead><tbody>${tbHtml}</tbody></table>`,
    nextIdx: idx - 1,
  };
}

export function serializeTableToMarkdown(tableEl, serializeInline) {
  const trs = [...tableEl.querySelectorAll('tr')];
  const rows = [];
  const aligns = [];
  for (const tr of trs) {
    const cells = [...tr.querySelectorAll(':scope > th, :scope > td')];
    if (!cells.length) continue;
    rows.push(
      cells.map((cell) =>
        serializeInline(cell)
          .replace(/\r?\n+/g, ' ')
          .replace(/\s+/g, ' ')
          .trim()
          .replace(/\|/g, '\\|')
      )
    );
    aligns.push(cells.map((cell) => (cell.getAttribute('align') || '').trim().toLowerCase() || null));
  }
  if (!rows.length) return '';
  const colCount = Math.max(...rows.map((r) => r.length));
  if (colCount <= 0) return '';
  const pad = (arr, fill = '') =>
    arr.length < colCount ? [...arr, ...Array(colCount - arr.length).fill(fill)] : arr.slice(0, colCount);
  const hdr = pad(rows[0], '');
  const hdrAl = pad(aligns[0] || [], null);
  const delims = hdrAl.map((al) =>
    al === 'left' ? ':---' : al === 'center' ? ':---:' : al === 'right' ? '---:' : '---'
  );
  const tblLines = [`| ${hdr.join(' | ')} |`, `| ${delims.join(' | ')} |`];
  for (let r = 1; r < rows.length; r++) {
    tblLines.push(`| ${pad(rows[r], '').join(' | ')} |`);
  }
  return tblLines.join('\n');
}

export function bindTableToolsController({
  wrap,
  editable,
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
      if (tr.parentElement?.tagName === 'THEAD') tbody.prepend(newTr);
      else tr.after(newTr);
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
      if (!editable.children.length) editable.innerHTML = '<p><br></p>';
      activeTableCell = null;
      tableBar.classList.add('hidden');
      emitChange();
      if (nextP) focusCell(nextP);
    }
  });

  const onTableKeyDown = (e) => {
    if (e.isComposing || e.keyCode === 229 || e.key !== 'Tab') return;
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

  return {
    insertTableAtCursor,
    updateTableBar,
    hideTableBar: () => tableBar.classList.add('hidden'),
    destroy() {
      editable.removeEventListener('keydown', onTableKeyDown);
      tableBar.remove();
    },
  };
}
