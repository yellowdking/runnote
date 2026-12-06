/**
 * 润记 (RunNote) — 全局待办聚合看板与日历视图 (`web/js/todo_board.js`)
 */

function pad2(n) {
  return String(n).padStart(2, '0');
}

function todayStr() {
  const d = new Date();
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
}

function toDatetimeLocalValue(dueAt = '') {
  const s = String(dueAt || '').trim();
  if (!s) return '';
  if (/^\d{4}-\d{2}-\d{2}$/.test(s)) return `${s}T09:00`;
  if (/^\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}/.test(s)) return s.slice(0, 16).replace(/\s+/, 'T');
  return '';
}

function fromDatetimeLocalValue(val = '') {
  const s = String(val || '').trim();
  if (!s) return '';
  return s.replace('T', ' ').slice(0, 16);
}

function formatDueChip(dueAt = '') {
  const s = String(dueAt || '').trim();
  if (!s) return '设提醒';
  const today = todayStr();
  if (s.startsWith(today)) {
    const tPart = s.slice(10).trim();
    return tPart ? `今日 ${tPart}` : '今日';
  }
  const curYear = `${new Date().getFullYear()}-`;
  return s.startsWith(curYear) ? s.slice(5) : s;
}

function buildMonthCells(year, month1Based) {
  const first = new Date(year, month1Based - 1, 1);
  const startDow = (first.getDay() + 6) % 7; // Monday = 0 .. Sunday = 6
  const startDate = new Date(year, month1Based - 1, 1 - startDow);
  const cells = [];
  for (let i = 0; i < 42; i++) {
    const cur = new Date(startDate.getFullYear(), startDate.getMonth(), startDate.getDate() + i);
    const y = cur.getFullYear();
    const m = cur.getMonth() + 1;
    const d = cur.getDate();
    cells.push({
      dateStr: `${y}-${pad2(m)}-${pad2(d)}`,
      day: d,
      inMonth: m === month1Based && y === year,
    });
  }
  return cells;
}

export function mountTodoBoard(container, ctx) {
  const { api, icons, escapeHtml, notify, onOpenNote, onTodoMutated } = ctx;
  const initNow = new Date();
  let destroyed = false;
  let loadSeq = 0;
  let activeView = 'pending'; // 'pending' | 'today' | 'overdue' | 'completed' | 'board' | 'calendar'
  let allItems = [];
  let counts = { pending: 0, today: 0, overdue: 0, completed: 0 };
  let editingDueId = '';
  let calYear = initNow.getFullYear();
  let calMonth = initNow.getMonth() + 1;
  let selectedDate = todayStr();
  let lastImeEndTs = 0;

  container.innerHTML = `
    <section class="todo-board-root" aria-label="待办">
      <header class="todo-board-topbar">
        <div class="todo-topbar-head">
          <div class="todo-view-pills" role="tablist">
            <button type="button" class="todo-view-pill active" data-todo-view="pending"><span>待完成</span><em data-cnt="pending">0</em></button>
            <button type="button" class="todo-view-pill" data-todo-view="today"><span>今日</span><em data-cnt="today">0</em></button>
            <button type="button" class="todo-view-pill" data-todo-view="overdue"><span>逾期</span><em data-cnt="overdue">0</em></button>
            <button type="button" class="todo-view-pill" data-todo-view="completed"><span>已完成</span><em data-cnt="completed">0</em></button>
            <button type="button" class="todo-view-pill" data-todo-view="board"><span>看板</span></button>
            <button type="button" class="todo-view-pill" data-todo-view="calendar"><span>日历</span></button>
          </div>
        </div>
        <div class="todo-quick-bar">
          <input type="text" class="run-input todo-quick-input" placeholder="新增待办…" autocomplete="off" />
          <input type="datetime-local" class="todo-quick-dt" title="设提醒" aria-label="设提醒" />
          <button type="button" class="btn btn-primary btn-sm todo-quick-submit">添加</button>
        </div>
      </header>
      <div class="todo-board-body" data-todo-stage></div>
    </section>
  `;

  const rootEl = container.querySelector('.todo-board-root');
  const stageEl = container.querySelector('[data-todo-stage]');
  const quickInput = container.querySelector('.todo-quick-input');
  const quickDt = container.querySelector('.todo-quick-dt');
  const quickBtn = container.querySelector('.todo-quick-submit');

  const onCompEnd = () => {
    lastImeEndTs = Date.now();
  };
  window.addEventListener('compositionend', onCompEnd, true);

  function syncTopPills() {
    rootEl.querySelectorAll('[data-todo-view]').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.todoView === activeView);
    });
    for (const k of ['pending', 'today', 'overdue', 'completed']) {
      const el = rootEl.querySelector(`[data-cnt="${k}"]`);
      if (el) el.textContent = String(counts[k] || 0);
    }
  }

  function renderTodoCard(item) {
    const isEditing = editingDueId === item.id;
    const dueCls = item.isOverdue ? ' overdue' : item.isToday ? ' today' : item.dueAt ? ' scheduled' : '';
    const editorHtml = isEditing
      ? `<div class="todo-due-editor">
           <input type="datetime-local" class="todo-inline-dt" value="${escapeHtml(toDatetimeLocalValue(item.dueAt))}" />
           <button type="button" class="btn btn-primary btn-sm" data-todo-act="save-due">确定</button>
           ${item.dueAt ? '<button type="button" class="btn btn-ghost btn-sm" data-todo-act="clear-due">清除</button>' : ''}
           <button type="button" class="btn btn-ghost btn-sm" data-todo-act="cancel-due">取消</button>
         </div>`
      : '';
    return `
      <div class="todo-item-card${item.checked ? ' is-done' : ''}" data-todo-id="${escapeHtml(item.id)}" data-note-id="${escapeHtml(item.noteId)}" data-item-index="${item.itemIndex}">
        <div class="todo-card-main">
          <input type="checkbox" class="todo-card-cb"${item.checked ? ' checked' : ''} />
          <span class="todo-card-text">${escapeHtml(item.text)}</span>
          <div class="todo-card-meta">
            <button type="button" class="todo-due-chip${dueCls}" data-todo-act="edit-due" title="设提醒">${escapeHtml(formatDueChip(item.dueAt))}</button>
            <button type="button" class="todo-note-pill" data-todo-act="open-note" title="${escapeHtml(item.noteTitle)}">${icons.ui('text', 11)}<span>${escapeHtml(item.noteTitle)}</span></button>
          </div>
        </div>
        ${editorHtml}
      </div>
    `;
  }

  function filterItemsForView(mode) {
    if (mode === 'pending') return allItems.filter((it) => !it.checked);
    if (mode === 'today') return allItems.filter((it) => !it.checked && it.isToday);
    if (mode === 'overdue') return allItems.filter((it) => !it.checked && it.isOverdue);
    if (mode === 'completed') return allItems.filter((it) => it.checked);
    return allItems;
  }

  function renderBoardColumns() {
    const overdueList = allItems.filter((it) => !it.checked && it.isOverdue);
    const todayList = allItems.filter((it) => !it.checked && !it.isOverdue && it.isToday);
    const pendingRest = allItems.filter((it) => !it.checked && !it.isOverdue && !it.isToday);
    const doneList = allItems.filter((it) => it.checked);
    const cols = [
      { key: 'overdue', label: '逾期', list: overdueList },
      { key: 'today', label: '今日', list: todayList },
      { key: 'pending', label: '待完成', list: pendingRest },
      { key: 'completed', label: '已完成', list: doneList },
    ];
    stageEl.innerHTML = `
      <div class="todo-kanban-grid">
        ${cols
          .map(
            (col) => `
          <div class="todo-kanban-col col-${col.key}">
            <div class="todo-kanban-head">
              <span>${col.label}</span>
              <span class="todo-col-count">${col.list.length}</span>
            </div>
            <div class="todo-kanban-list">
              ${col.list.length ? col.list.map(renderTodoCard).join('') : '<div class="todo-empty-mini">暂无待办</div>'}
            </div>
          </div>`
          )
          .join('')}
      </div>
    `;
  }

  function renderCalendarView() {
    const cells = buildMonthCells(calYear, calMonth);
    const today = todayStr();
    const byDate = new Map();
    for (const it of allItems) {
      if (!it.dueAt) continue;
      const ds = it.dueAt.slice(0, 10);
      if (!byDate.has(ds)) byDate.set(ds, []);
      byDate.get(ds).push(it);
    }
    const dayItems = byDate.get(selectedDate) || [];
    const weekdays = ['一', '二', '三', '四', '五', '六', '日'];

    stageEl.innerHTML = `
      <div class="todo-cal-wrap">
        <div class="todo-cal-card">
          <div class="todo-cal-head">
            <button type="button" class="btn btn-soft btn-sm" data-cal-nav="prev">上月</button>
            <div class="todo-cal-title-wrap">
              <span class="todo-cal-title">${calYear}年${pad2(calMonth)}月</span>
              ${selectedDate !== today ? '<button type="button" class="todo-cal-today-btn" data-cal-nav="today">今日</button>' : ''}
            </div>
            <button type="button" class="btn btn-soft btn-sm" data-cal-nav="next">下月</button>
          </div>
          <div class="todo-cal-weekdays">
            ${weekdays.map((w) => `<span>${w}</span>`).join('')}
          </div>
          <div class="todo-cal-grid">
            ${cells
              .map((c) => {
                const list = byDate.get(c.dateStr) || [];
                const pendingCnt = list.filter((x) => !x.checked).length;
                const overdueCnt = list.filter((x) => !x.checked && x.isOverdue).length;
                const doneCnt = list.length - pendingCnt;
                const cls = [
                  'todo-cal-cell',
                  c.inMonth ? '' : 'is-outside',
                  c.dateStr === today ? 'is-today' : '',
                  c.dateStr === selectedDate ? 'is-selected' : '',
                ]
                  .filter(Boolean)
                  .join(' ');
                const badgeHtml = list.length
                  ? `<span class="todo-cal-chip${overdueCnt ? ' overdue' : pendingCnt ? ' pending' : ' done'}">${pendingCnt || doneCnt}</span>`
                  : '';
                return `<button type="button" class="${cls}" data-cal-date="${c.dateStr}">
                  <span class="todo-cal-day">${c.day}</span>
                  ${badgeHtml}
                </button>`;
              })
              .join('')}
          </div>
        </div>
        <div class="todo-cal-agenda">
          <div class="todo-cal-agenda-head">
            <span class="todo-cal-agenda-date">${escapeHtml(selectedDate)}</span>
            <div class="todo-cal-day-add">
              <input type="text" class="run-input todo-cal-add-input" placeholder="新增待办…" autocomplete="off" />
              <input type="time" class="todo-cal-add-time" value="09:00" aria-label="设提醒" />
              <button type="button" class="btn btn-primary btn-sm" data-cal-act="add-day-todo">添加</button>
            </div>
          </div>
          <div class="todo-list-stack">
            ${dayItems.length ? dayItems.map(renderTodoCard).join('') : '<div class="todo-empty">暂无待办</div>'}
          </div>
        </div>
      </div>
    `;
  }

  function renderStage() {
    if (destroyed) return;
    syncTopPills();
    if (activeView === 'calendar') {
      renderCalendarView();
      return;
    }
    if (activeView === 'board') {
      renderBoardColumns();
      return;
    }
    const items = filterItemsForView(activeView);
    if (!items.length) {
      stageEl.innerHTML = `<div class="todo-empty">暂无待办</div>`;
      return;
    }
    stageEl.innerHTML = `<div class="todo-list-stack">${items.map(renderTodoCard).join('')}</div>`;
  }

  async function refresh() {
    if (destroyed) return;
    const seq = ++loadSeq;
    const res = await api.listGlobalTodos('all');
    if (destroyed || seq !== loadSeq) return;
    if (!res?.ok) {
      stageEl.innerHTML = `<div class="todo-empty">${escapeHtml(res?.error || '加载失败')}</div>`;
      return;
    }
    allItems = Array.isArray(res.items) ? res.items : [];
    counts = res.counts || { pending: 0, today: 0, overdue: 0, completed: 0 };
    onTodoMutated?.({ counts, refreshNotes: false });
    renderStage();
  }

  async function submitQuickAdd(rawText, rawDueAt) {
    const clean = String(rawText || '').trim();
    if (!clean) return false;
    const res = await api.todoQuickAdd(clean, rawDueAt || '');
    if (destroyed) return false;
    if (!res?.ok) {
      notify?.(res?.error || '添加失败', 'error');
      return false;
    }
    await refresh();
    onTodoMutated?.({ counts, refreshNotes: true });
    return true;
  }

  const handleTopAdd = async () => {
    const txt = quickInput.value.trim();
    if (!txt) {
      quickInput.focus();
      return;
    }
    const due = fromDatetimeLocalValue(quickDt.value);
    quickBtn.disabled = true;
    try {
      const ok = await submitQuickAdd(txt, due);
      if (ok) {
        quickInput.value = '';
        quickDt.value = '';
      }
    } finally {
      if (!destroyed) quickBtn.disabled = false;
    }
  };

  quickBtn.addEventListener('click', handleTopAdd);
  quickInput.addEventListener('keydown', (e) => {
    if (e.isComposing || e.keyCode === 229 || Date.now() - lastImeEndTs < 35) return;
    if (e.key === 'Enter') {
      e.preventDefault();
      handleTopAdd();
    }
  });

  rootEl.addEventListener('click', async (e) => {
    const viewBtn = e.target.closest('[data-todo-view]');
    if (viewBtn) {
      activeView = viewBtn.dataset.todoView;
      editingDueId = '';
      renderStage();
      return;
    }

    const calNav = e.target.closest('[data-cal-nav]');
    if (calNav) {
      const dir = calNav.dataset.calNav;
      if (dir === 'prev') {
        calMonth--;
        if (calMonth < 1) {
          calMonth = 12;
          calYear--;
        }
      } else if (dir === 'next') {
        calMonth++;
        if (calMonth > 12) {
          calMonth = 1;
          calYear++;
        }
      } else if (dir === 'today') {
        const now = new Date();
        calYear = now.getFullYear();
        calMonth = now.getMonth() + 1;
        selectedDate = todayStr();
      }
      renderStage();
      return;
    }

    const dayCell = e.target.closest('[data-cal-date]');
    if (dayCell) {
      selectedDate = dayCell.dataset.calDate;
      const [yStr, mStr] = selectedDate.split('-');
      calYear = Number(yStr) || calYear;
      calMonth = Number(mStr) || calMonth;
      editingDueId = '';
      renderStage();
      return;
    }

    const dayAddBtn = e.target.closest('[data-cal-act="add-day-todo"]');
    if (dayAddBtn) {
      const inp = stageEl.querySelector('.todo-cal-add-input');
      const tInp = stageEl.querySelector('.todo-cal-add-time');
      const txt = inp?.value?.trim() || '';
      if (!txt) {
        inp?.focus();
        return;
      }
      const dueStr = tInp?.value ? `${selectedDate} ${tInp.value.slice(0, 5)}` : selectedDate;
      dayAddBtn.disabled = true;
      try {
        await submitQuickAdd(txt, dueStr);
      } finally {
        if (!destroyed && dayAddBtn) dayAddBtn.disabled = false;
      }
      return;
    }

    const card = e.target.closest('.todo-item-card');
    if (!card) return;
    const noteId = card.dataset.noteId;
    const itemIndex = Number(card.dataset.itemIndex);
    const todoId = card.dataset.todoId;

    const actBtn = e.target.closest('[data-todo-act]');
    if (actBtn) {
      const act = actBtn.dataset.todoAct;
      if (act === 'open-note') {
        onOpenNote?.(noteId);
        return;
      }
      if (act === 'edit-due') {
        editingDueId = editingDueId === todoId ? '' : todoId;
        renderStage();
        stageEl.querySelector('.todo-inline-dt')?.focus();
        return;
      }
      if (act === 'cancel-due') {
        editingDueId = '';
        renderStage();
        return;
      }
      if (act === 'save-due' || act === 'clear-due') {
        const dtInp = card.querySelector('.todo-inline-dt');
        const nextDue = act === 'clear-due' ? '' : fromDatetimeLocalValue(dtInp?.value || '');
        const res = await api.todoSetDue(noteId, itemIndex, nextDue);
        if (destroyed) return;
        if (!res?.ok) {
          notify?.(res?.error || '设置失败', 'error');
          return;
        }
        editingDueId = '';
        await refresh();
        onTodoMutated?.({ counts, refreshNotes: true, noteId });
        return;
      }
    }
  });

  stageEl.addEventListener('change', async (e) => {
    const cb = e.target.closest('.todo-card-cb');
    if (!cb) return;
    const card = cb.closest('.todo-item-card');
    if (!card) return;
    const noteId = card.dataset.noteId;
    const itemIndex = Number(card.dataset.itemIndex);
    const nextChecked = Boolean(cb.checked);
    card.classList.toggle('is-done', nextChecked);
    const res = await api.todoToggleItem(noteId, itemIndex, nextChecked);
    if (destroyed) return;
    if (!res?.ok) {
      cb.checked = !nextChecked;
      card.classList.toggle('is-done', !nextChecked);
      notify?.(res?.error || '更新失败', 'error');
      return;
    }
    await refresh();
    onTodoMutated?.({ counts, refreshNotes: true, noteId });
  });

  stageEl.addEventListener('keydown', (e) => {
    if (e.isComposing || e.keyCode === 229 || Date.now() - lastImeEndTs < 35) return;
    if (e.key === 'Enter' && e.target.classList?.contains('todo-cal-add-input')) {
      e.preventDefault();
      stageEl.querySelector('[data-cal-act="add-day-todo"]')?.click();
    }
  });

  refresh();

  return {
    refresh,
    destroy() {
      if (destroyed) return;
      destroyed = true;
      window.removeEventListener('compositionend', onCompEnd, true);
      if (container.querySelector('.todo-board-root') === rootEl) {
        container.innerHTML = '';
      }
    },
  };
}
