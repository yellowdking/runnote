/**
 * 润记 (RunNote) — 反向链接底栏 & 拓扑/导图节点挂载伴生组件 (`web/js/editors/node-links-companion.js`)
 * 零侵入伴生挂载：不修改任何 iOS 共享画布文件 (`mindmap-editor.js` / `topology-editor.js` / `sketch-editor.js`)。
 */

import { mountSemanticRelatedBar } from '../semantic_related.js';
import { mountSketchSmartCompanion } from './sketch-smart-companion.js';

export function extractCompanionNodes(noteType, content, icons) {
  if (!content || typeof content !== 'object') return [];

  if (noteType === 'topology') {
    const rawNodes = Array.isArray(content.nodes) ? content.nodes : [];
    return rawNodes
      .filter((n) => n && n.id)
      .map((n) => {
        const devType = String(n.deviceType || 'server');
        const kindLabel = icons?.DEVICE_LABELS?.[devType] || '设备';
        const label = String(n.name || n.ip || kindLabel).trim() || kindLabel;
        const sub = n.ip && n.name ? String(n.ip).trim() : '';
        return {
          id: String(n.id),
          label,
          sub,
          kindLabel,
          depth: 0,
          iconHtml: icons?.device ? icons.device(devType, 14) : icons?.ui?.('topology', 13) || '',
        };
      });
  }

  if (noteType === 'mindmap') {
    const out = [];
    const seen = new Set();
    const rawNodes = content.nodes;

    if (rawNodes && typeof rawNodes === 'object' && !Array.isArray(rawNodes)) {
      const entries = Object.entries(rawNodes)
        .filter(([, v]) => v && typeof v === 'object')
        .map(([k, v]) => ({
          id: String(v.id || k),
          parentId: v.parentId == null ? null : String(v.parentId),
          text: String(v.text || v.title || '节点').trim() || '节点',
          order: Number.isFinite(Number(v.order)) ? Number(v.order) : 0,
        }));
      const byParent = new Map();
      let rootId = typeof content.rootId === 'string' && rawNodes[content.rootId] ? content.rootId : null;
      for (const item of entries) {
        if (!rootId && item.parentId === null) rootId = item.id;
        const pKey = item.parentId ?? '__root__';
        if (!byParent.has(pKey)) byParent.set(pKey, []);
        byParent.get(pKey).push(item);
      }
      for (const arr of byParent.values()) {
        arr.sort((a, b) => a.order - b.order);
      }
      const visit = (id, depth) => {
        const found = entries.find((x) => x.id === id);
        if (!found || seen.has(id)) return;
        seen.add(id);
        out.push({
          id: found.id,
          label: found.text,
          sub: '',
          kindLabel: depth === 0 ? '中心主题' : '分支节点',
          depth: Math.min(depth, 4),
          iconHtml: icons?.ui?.('mindmap', 13) || '',
        });
        for (const ch of byParent.get(id) || []) {
          visit(ch.id, depth + 1);
        }
      };
      if (rootId) visit(rootId, 0);
      for (const item of entries) {
        if (!seen.has(item.id)) visit(item.id, item.parentId ? 1 : 0);
      }
      return out;
    }

    if (Array.isArray(rawNodes)) {
      for (const v of rawNodes) {
        if (!v || !v.id || seen.has(String(v.id))) continue;
        seen.add(String(v.id));
        out.push({
          id: String(v.id),
          label: String(v.text || v.title || '节点').trim() || '节点',
          sub: '',
          kindLabel: '分支节点',
          depth: 0,
          iconHtml: icons?.ui?.('mindmap', 13) || '',
        });
      }
    }

    if (content.root && typeof content.root === 'object') {
      const walkTree = (nodeObj, depth) => {
        if (!nodeObj || typeof nodeObj !== 'object') return;
        const nid = String(nodeObj.id || '').trim();
        if (nid && !seen.has(nid)) {
          seen.add(nid);
          out.push({
            id: nid,
            label: String(nodeObj.text || nodeObj.title || '节点').trim() || '节点',
            sub: '',
            kindLabel: depth === 0 ? '中心主题' : '分支节点',
            depth: Math.min(depth, 4),
            iconHtml: icons?.ui?.('mindmap', 13) || '',
          });
        }
        if (Array.isArray(nodeObj.children)) {
          for (const ch of nodeObj.children) walkTree(ch, depth + 1);
        }
      };
      walkTree(content.root, 0);
    }

    return out;
  }

  return [];
}

export function mountNodeLinksCompanion(stageEl, opts) {
  const {
    api,
    icons,
    escapeHtml,
    notify,
    getNote,
    getLiveContent,
    onFlushSave,
    onNodeLinksUpdated,
    onNotesChanged,
    onOpenNote,
    onReloadSketch,
  } = opts;

  let destroyed = false;
  let reqSeq = 0;
  let backlinksCollapsed = false;
  let backlinks = [];
  let nodeLinks = {};
  let mountPanelOpen = false;
  let pickingForNodeId = '';
  let pickerQuery = '';
  let vaultNotesCache = [];
  let lastImeEndTs = 0;

  stageEl.querySelectorAll('.rn-backlinks-bar, .rn-nodemount-companion').forEach((el) => el.remove());

  const backlinksBar = document.createElement('section');
  backlinksBar.className = 'rn-backlinks-bar hidden';
  backlinksBar.setAttribute('aria-label', '反向链接');
  stageEl.appendChild(backlinksBar);

  const curNote = getNote?.();
  const isDiagramMountable =
    curNote && !curNote.trashed && (curNote.type === 'topology' || curNote.type === 'mindmap');

  let mountRoot = null;
  if (isDiagramMountable) {
    mountRoot = document.createElement('div');
    mountRoot.className = 'rn-nodemount-companion';
    stageEl.appendChild(mountRoot);
  }

  const onCompEnd = () => {
    lastImeEndTs = Date.now();
  };
  window.addEventListener('compositionend', onCompEnd, true);

  function countTotalMounts(linksMap = nodeLinks) {
    let total = 0;
    for (const arr of Object.values(linksMap || {})) {
      if (Array.isArray(arr)) total += arr.length;
    }
    return total;
  }

  function renderBacklinksBar() {
    if (destroyed) return;
    const note = getNote?.();
    if (!note || note.trashed || !backlinks.length) {
      backlinksBar.classList.add('hidden');
      backlinksBar.innerHTML = '';
      return;
    }
    backlinksBar.classList.remove('hidden');
    backlinksBar.classList.toggle('is-collapsed', backlinksCollapsed);

    const chipsHtml = backlinksCollapsed
      ? ''
      : `<div class="rn-backlinks-chips">
          ${backlinks
            .map((item) => {
              const sType = item.sourceType || 'text';
              const iconHtml = icons.modeIcon ? icons.modeIcon(sType, 12) : icons.ui('text', 12);
              const viaBadge = item.viaNodeLabel
                ? `<span class="rn-backlink-via">节点 · ${escapeHtml(item.viaNodeLabel)}</span>`
                : '';
              const tip = item.contextSnippet || item.sourceTitle || '';
              return `<button type="button" class="rn-backlink-chip" data-bl-open="${escapeHtml(item.sourceNoteId)}" title="${escapeHtml(tip)}">
                <span class="note-type-dot type-${escapeHtml(sType)}">${iconHtml}</span>
                <span class="rn-backlink-title">${escapeHtml(item.sourceTitle || '无标题笔记')}</span>
                ${viaBadge}
              </button>`;
            })
            .join('')}
        </div>`;

    backlinksBar.innerHTML = `
      <div class="rn-backlinks-head">
        <button type="button" class="rn-backlinks-toggle" data-bl-toggle="1">
          ${icons.ui('link', 12)}
          <span>反向链接</span>
          <span class="rn-backlinks-count">${backlinks.length}</span>
        </button>
      </div>
      ${chipsHtml}
    `;
  }

  function renderPickerDrawer(nodeId) {
    const curNoteObj = getNote?.();
    const mountedIds = new Set((nodeLinks[nodeId] || []).map((m) => m.noteId));
    const q = pickerQuery.trim();
    const qLc = q.toLowerCase();
    const candidates = vaultNotesCache
      .filter((n) => n && n.id && n.id !== curNoteObj?.id && !n.trashed && !mountedIds.has(n.id))
      .filter((n) => !qLc || String(n.title || '').toLowerCase().includes(qLc))
      .slice(0, 7);
    const hasExact =
      Boolean(qLc) &&
      vaultNotesCache.some((n) => String(n.title || '').trim().toLowerCase() === qLc);

    return `
      <div class="rn-nm-picker" data-nm-picker="${escapeHtml(nodeId)}">
        <div class="rn-nm-picker-row">
          <input type="text" class="run-input rn-nm-picker-input" value="${escapeHtml(pickerQuery)}" placeholder="搜索或新建…" autocomplete="off" />
          ${
            q && !hasExact
              ? `<button type="button" class="btn btn-primary btn-sm" data-nm-create="${escapeHtml(nodeId)}">新建并关联</button>`
              : ''
          }
        </div>
        <div class="rn-nm-picker-list">
          ${
            candidates.length
              ? candidates
                  .map(
                    (c) => `<button type="button" class="rn-nm-cand" data-nm-mount-node="${escapeHtml(nodeId)}" data-nm-target="${escapeHtml(c.id)}">
                      <span class="note-type-dot type-${escapeHtml(c.type || 'text')}">${icons.modeIcon ? icons.modeIcon(c.type, 12) : icons.ui('text', 12)}</span>
                      <span class="rn-nm-cand-title">${escapeHtml(c.title || '无标题笔记')}</span>
                    </button>`
                  )
                  .join('')
              : q && !hasExact
              ? `<button type="button" class="rn-nm-cand is-create" data-nm-create="${escapeHtml(nodeId)}">
                  <span class="rn-wikilink-opt-icon">${icons.ui('plus', 12)}</span>
                  <span class="rn-nm-cand-title">新建并关联「${escapeHtml(q)}」</span>
                </button>`
              : `<div class="rn-nm-empty-mini">暂无可挂载笔记</div>`
          }
        </div>
      </div>
    `;
  }

  function renderMountCompanion({ preserveInputFocus = false } = {}) {
    if (destroyed || !mountRoot) return;
    const cur = getNote?.();
    if (!cur || cur.trashed) {
      mountRoot.innerHTML = '';
      return;
    }

    const totalCnt = countTotalMounts(nodeLinks);
    if (!mountPanelOpen) {
      mountRoot.innerHTML = `
        <button type="button" class="rn-nodemount-pill${totalCnt > 0 ? ' has-mounts' : ''}" data-nm-toggle="1">
          ${icons.ui('link', 14)}
          <span>挂载笔记</span>
          ${totalCnt > 0 ? `<em class="rn-nodemount-badge">${totalCnt}</em>` : ''}
        </button>
      `;
      return;
    }

    const liveContent = getLiveContent?.() || cur.content || {};
    const nodes = extractCompanionNodes(cur.type, liveContent, icons);

    const rowsHtml = nodes.length
      ? nodes
          .map((nd) => {
            const mounts = Array.isArray(nodeLinks[nd.id]) ? nodeLinks[nd.id] : [];
            const isPicking = pickingForNodeId === nd.id;
            const indentPx = nd.depth ? nd.depth * 10 : 0;
            const badgesHtml = mounts
              .map(
                (m) => `<span class="rn-nm-mounted-chip">
                  <button type="button" class="rn-nm-mounted-open" data-nm-open="${escapeHtml(m.noteId)}" title="${escapeHtml(m.noteTitle)}">${escapeHtml(m.noteTitle || '未命名笔记')}</button>
                  <button type="button" class="rn-nm-mounted-del" data-nm-unmount-node="${escapeHtml(nd.id)}" data-nm-target="${escapeHtml(m.noteId)}" title="取消关联">×</button>
                </span>`
              )
              .join('');

            return `
              <div class="rn-nm-node-card${isPicking ? ' is-picking' : ''}" style="${indentPx ? `margin-left:${indentPx}px;` : ''}">
                <div class="rn-nm-node-head">
                  <div class="rn-nm-node-meta">
                    <span class="rn-nm-node-icon">${nd.iconHtml}</span>
                    <span class="rn-nm-node-name" title="${escapeHtml(nd.label)}">${escapeHtml(nd.label)}</span>
                    <span class="rn-nm-node-kind">${escapeHtml(nd.kindLabel)}</span>
                  </div>
                  <button type="button" class="rn-nm-add-btn${isPicking ? ' active' : ''}" data-nm-pick="${escapeHtml(nd.id)}">关联</button>
                </div>
                ${mounts.length ? `<div class="rn-nm-mounted-list">${badgesHtml}</div>` : ''}
                ${isPicking ? renderPickerDrawer(nd.id) : ''}
              </div>
            `;
          })
          .join('')
      : `<div class="rn-nm-empty">暂无节点</div>`;

    mountRoot.innerHTML = `
      <div class="rn-nodemount-panel">
        <div class="rn-nodemount-panel-head">
          <span class="rn-nodemount-panel-title">${icons.ui('link', 14)}<span>挂载笔记</span></span>
          <button type="button" class="icon-btn" data-nm-close="1" title="收起">${icons.ui('close', 14)}</button>
        </div>
        <div class="rn-nodemount-panel-body">
          ${rowsHtml}
        </div>
      </div>
      <button type="button" class="rn-nodemount-pill is-open${totalCnt > 0 ? ' has-mounts' : ''}" data-nm-toggle="1">
        ${icons.ui('link', 14)}
        <span>挂载笔记</span>
        ${totalCnt > 0 ? `<em class="rn-nodemount-badge">${totalCnt}</em>` : ''}
      </button>
    `;

    if (preserveInputFocus && pickingForNodeId) {
      const inp = mountRoot.querySelector('.rn-nm-picker-input');
      if (inp) {
        inp.focus();
        const len = inp.value.length;
        inp.setSelectionRange(len, len);
      }
    }
  }

  async function refreshVaultNotesCache() {
    const res = await api.list_notes({ trashed: false });
    if (destroyed) return;
    vaultNotesCache = Array.isArray(res?.notes) ? res.notes : [];
  }

  async function refresh() {
    if (destroyed) return;
    const note = getNote?.();
    if (!note || !note.id || note.trashed) {
      backlinks = [];
      nodeLinks = {};
      renderBacklinksBar();
      renderMountCompanion();
      return;
    }
    const seq = ++reqSeq;
    const relFn = api.linksGetNoteRelations || api.links_get_note_relations;
    if (!relFn) return;
    const res = await relFn(note.id);
    if (destroyed || seq !== reqSeq) return;
    if (res?.ok) {
      backlinks = Array.isArray(res.backlinks) ? res.backlinks : [];
      nodeLinks = res.nodeLinks && typeof res.nodeLinks === 'object' ? res.nodeLinks : {};
    }
    renderBacklinksBar();
    renderMountCompanion();
  }

  async function handleMount(nodeId, targetNoteId = '', createTitle = '') {
    const cur = getNote?.();
    if (!cur || !nodeId) return;
    await onFlushSave?.();
    if (destroyed) return;
    const mountFn = api.linksMountNodeNote || api.links_mount_node_note;
    const res = await mountFn(cur.id, nodeId, targetNoteId, createTitle, 'text');
    if (destroyed) return;
    if (!res?.ok) {
      notify?.(res?.error || '关联失败', 'error');
      return;
    }
    nodeLinks = res.nodeLinks || {};
    onNodeLinksUpdated?.(nodeLinks, res.updatedAt, res.syncMeta, res.summary);
    if (res.created) {
      await onNotesChanged?.();
    }
    await refreshVaultNotesCache();
    pickingForNodeId = '';
    pickerQuery = '';
    renderMountCompanion();
  }

  async function handleUnmount(nodeId, targetNoteId) {
    const cur = getNote?.();
    if (!cur || !nodeId || !targetNoteId) return;
    await onFlushSave?.();
    if (destroyed) return;
    const unmountFn = api.linksUnmountNodeNote || api.links_unmount_node_note;
    const res = await unmountFn(cur.id, nodeId, targetNoteId);
    if (destroyed) return;
    if (!res?.ok) {
      notify?.(res?.error || '取消关联失败', 'error');
      return;
    }
    nodeLinks = res.nodeLinks || {};
    onNodeLinksUpdated?.(nodeLinks, res.updatedAt, res.syncMeta, res.summary);
    renderMountCompanion();
  }

  backlinksBar.addEventListener('click', async (e) => {
    if (e.target.closest('[data-bl-toggle]')) {
      backlinksCollapsed = !backlinksCollapsed;
      renderBacklinksBar();
      return;
    }
    const chip = e.target.closest('[data-bl-open]');
    if (chip) {
      const targetId = chip.dataset.blOpen;
      const cur = getNote?.();
      if (targetId && cur) {
        await onFlushSave?.();
        if (!destroyed) {
          onOpenNote?.(targetId, { fromNoteId: cur.id, fromTitle: cur.title });
        }
      }
    }
  });

  if (mountRoot) {
    mountRoot.addEventListener('click', async (e) => {
      e.stopPropagation();
      if (e.target.closest('[data-nm-toggle]')) {
        mountPanelOpen = !mountPanelOpen;
        if (mountPanelOpen) {
          await refreshVaultNotesCache();
        } else {
          pickingForNodeId = '';
          pickerQuery = '';
        }
        renderMountCompanion();
        return;
      }
      if (e.target.closest('[data-nm-close]')) {
        mountPanelOpen = false;
        pickingForNodeId = '';
        pickerQuery = '';
        renderMountCompanion();
        return;
      }
      const pickBtn = e.target.closest('[data-nm-pick]');
      if (pickBtn) {
        const nid = pickBtn.dataset.nmPick;
        if (pickingForNodeId === nid) {
          pickingForNodeId = '';
          pickerQuery = '';
          renderMountCompanion();
        } else {
          pickingForNodeId = nid;
          pickerQuery = '';
          await refreshVaultNotesCache();
          renderMountCompanion({ preserveInputFocus: true });
        }
        return;
      }
      const candBtn = e.target.closest('[data-nm-mount-node]');
      if (candBtn) {
        await handleMount(candBtn.dataset.nmMountNode, candBtn.dataset.nmTarget, '');
        return;
      }
      const createBtn = e.target.closest('[data-nm-create]');
      if (createBtn) {
        const title = pickerQuery.trim();
        if (title) {
          await handleMount(createBtn.dataset.nmCreate, '', title);
        }
        return;
      }
      const delBtn = e.target.closest('[data-nm-unmount-node]');
      if (delBtn) {
        await handleUnmount(delBtn.dataset.nmUnmountNode, delBtn.dataset.nmTarget);
        return;
      }
      const openBtn = e.target.closest('[data-nm-open]');
      if (openBtn) {
        const targetId = openBtn.dataset.nmOpen;
        const cur = getNote?.();
        if (targetId && cur) {
          await onFlushSave?.();
          if (!destroyed) {
            onOpenNote?.(targetId, { fromNoteId: cur.id, fromTitle: cur.title });
          }
        }
      }
    });

    mountRoot.addEventListener('input', (e) => {
      if (e.target.classList?.contains('rn-nm-picker-input')) {
        pickerQuery = e.target.value;
        const drawer = e.target.closest('[data-nm-picker]');
        if (drawer && pickingForNodeId) {
          const listHost = drawer.querySelector('.rn-nm-picker-list');
          const rowHost = drawer.querySelector('.rn-nm-picker-row');
          const tmp = document.createElement('div');
          tmp.innerHTML = renderPickerDrawer(pickingForNodeId);
          const nextList = tmp.querySelector('.rn-nm-picker-list');
          const nextBtn = tmp.querySelector('[data-nm-create]');
          const curBtn = rowHost?.querySelector('[data-nm-create]');
          if (listHost && nextList) listHost.innerHTML = nextList.innerHTML;
          if (nextBtn && !curBtn && rowHost) {
            rowHost.appendChild(nextBtn);
          } else if (!nextBtn && curBtn) {
            curBtn.remove();
          }
        }
      }
    });

    mountRoot.addEventListener('keydown', (e) => {
      e.stopPropagation();
      if (e.isComposing || e.keyCode === 229 || Date.now() - lastImeEndTs < 35) return;
      if (e.key === 'Escape') {
        if (pickingForNodeId) {
          pickingForNodeId = '';
          pickerQuery = '';
          renderMountCompanion();
        } else if (mountPanelOpen) {
          mountPanelOpen = false;
          renderMountCompanion();
        }
        return;
      }
      if (e.key === 'Enter' && e.target.classList?.contains('rn-nm-picker-input') && pickingForNodeId) {
        e.preventDefault();
        const firstCand = mountRoot.querySelector('.rn-nm-picker-list [data-nm-mount-node]');
        if (firstCand) {
          firstCand.click();
        } else if (pickerQuery.trim()) {
          handleMount(pickingForNodeId, '', pickerQuery.trim());
        }
      }
    });
  }

  const onCanvasActivity = (e) => {
    if (!mountPanelOpen || !mountRoot || mountRoot.contains(e.target)) return;
    if (document.activeElement && mountRoot.contains(document.activeElement)) return;
    renderMountCompanion();
  };
  stageEl.addEventListener('pointerup', onCanvasActivity);

  renderMountCompanion();
  refresh();

  const relatedCtrl = mountSemanticRelatedBar(stageEl, {
    api,
    icons,
    escapeHtml,
    notify,
    getNote,
    onFlushSave,
    onOpenNote,
    onLinkInserted: () => refresh(),
  });

  const sketchSmartCtrl = mountSketchSmartCompanion(stageEl, {
    api,
    icons,
    escapeHtml,
    notify,
    getNote,
    getLiveContent,
    onApplySketchContent: async (nextContent) => {
      const cur = getNote?.();
      if (!cur) return;
      await onReloadSketch?.(cur.id, nextContent);
    },
    onCreateTextFromHandwriting: async (title, text) => {
      const cur = getNote?.();
      const paras = String(text || '')
        .split(/\r?\n/)
        .map((l) => `<p>${escapeHtml(l) || '<br>'}</p>`)
        .join('');
      const res = await api.create_note({
        type: 'text',
        title: title || '手写笔记',
        notebookId: cur?.notebookId || 'nb-default',
        content: { html: paras || '<p><br></p>', markdown: String(text || ''), embeds: [] },
      });
      if (res?.ok && res.note) {
        await onNotesChanged?.();
        onOpenNote?.(res.note.id, cur ? { fromNoteId: cur.id, fromTitle: cur.title } : null);
        notify?.('已转为图文', 'info');
      }
    },
  });

  return {
    refresh() {
      refresh();
      relatedCtrl?.refresh?.();
    },
    syncCanvasNodes() {
      if (mountPanelOpen && !pickingForNodeId) renderMountCompanion();
    },
    destroy() {
      if (destroyed) return;
      destroyed = true;
      window.removeEventListener('compositionend', onCompEnd, true);
      stageEl.removeEventListener('pointerup', onCanvasActivity);
      relatedCtrl?.destroy?.();
      sketchSmartCtrl?.destroy?.();
      backlinksBar.remove();
      mountRoot?.remove();
    },
  };
}
