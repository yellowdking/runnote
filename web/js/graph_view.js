/**
 * 润记 (RunNote) — 交互式关系图谱 (`web/js/graph_view.js`)
 * HTML5 Canvas 力导向知识图谱：类型着色、平移缩放、悬停邻接高亮、点击直达笔记。
 */

const GRAPH_FONT = '-apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei UI", "Segoe UI", sans-serif';

const TYPE_COLORS = {
  light: {
    text: '#4B8B78',
    mindmap: '#8772A8',
    topology: '#4E7FA8',
    sketch: '#C88A52',
    voice: '#6C9A5E',
  },
  dark: {
    text: '#6BB39B',
    mindmap: '#A893C7',
    topology: '#6FA2CC',
    sketch: '#DFA26A',
    voice: '#86B778',
  },
};

function clamp(v, lo, hi) {
  return Math.max(lo, Math.min(hi, v));
}

export function mountGraphView(container, ctx) {
  const { api, escapeHtml, onOpenNote } = ctx;
  let theme = ctx.theme === 'dark' ? 'dark' : 'light';
  let destroyed = false;
  let rafId = 0;
  let filterType = 'all';

  let rawNodes = [];
  let rawEdges = [];
  let simNodes = [];
  let simEdges = [];
  let simById = new Map();
  let neighborMap = new Map();

  let viewport = { x: 0, y: 0, zoom: 1 };
  let simAlpha = 1;
  let hoveredNode = null;
  let dragState = null; // { kind: 'node'|'pan', node?, startX, startY, origX, origY, moved }

  container.innerHTML = `
    <section class="rn-graph-root" aria-label="图谱">
      <header class="rn-graph-topbar">
        <div class="rn-graph-filters" role="tablist">
          <button type="button" class="todo-view-pill active" data-gf="all">全部</button>
          <button type="button" class="todo-view-pill" data-gf="text">图文</button>
          <button type="button" class="todo-view-pill" data-gf="mindmap">导图</button>
          <button type="button" class="todo-view-pill" data-gf="topology">拓扑</button>
          <button type="button" class="todo-view-pill" data-gf="sketch">涂鸦</button>
          <button type="button" class="todo-view-pill" data-gf="voice">语音</button>
        </div>
        <div class="rn-graph-meta">
          <span class="rn-graph-stats" data-graph-stats>0 · 0</span>
          <button type="button" class="btn btn-soft btn-sm" data-graph-fit="1">适应</button>
        </div>
      </header>
      <div class="rn-graph-stage">
        <canvas class="rn-graph-canvas"></canvas>
        <div class="rn-graph-empty hidden" data-graph-empty>暂无关联笔记</div>
      </div>
    </section>
  `;

  const rootEl = container.querySelector('.rn-graph-root');
  const stageEl = container.querySelector('.rn-graph-stage');
  const canvas = container.querySelector('.rn-graph-canvas');
  const statsEl = container.querySelector('[data-graph-stats]');
  const emptyEl = container.querySelector('[data-graph-empty]');
  const g2d = canvas.getContext('2d');

  function nodeRadius(n) {
    return clamp(7 + Math.sqrt(Number(n.linkCount || 0)) * 2.6, 7, 19);
  }

  function resolveTypeColor(type) {
    const pal = TYPE_COLORS[theme] || TYPE_COLORS.light;
    return pal[type] || pal.text;
  }

  function rebuildFilteredSimulation() {
    let visibleIds;
    if (filterType === 'all') {
      visibleIds = new Set(rawNodes.map((n) => n.id));
    } else {
      visibleIds = new Set(rawNodes.filter((n) => n.type === filterType).map((n) => n.id));
      // Include direct 1-hop neighbors of filtered nodes so cross-type mounts/links stay visible!
      for (const e of rawEdges) {
        if (visibleIds.has(e.source) || visibleIds.has(e.target)) {
          visibleIds.add(e.source);
          visibleIds.add(e.target);
        }
      }
    }

    const prevPos = new Map(simNodes.map((sn) => [sn.id, { x: sn.x, y: sn.y }]));
    const filteredNodes = rawNodes.filter((n) => visibleIds.has(n.id));
    const count = filteredNodes.length;
    const spread = Math.max(90, Math.sqrt(count) * 58);

    simNodes = filteredNodes.map((n, idx) => {
      const prev = prevPos.get(n.id);
      const angle = idx * 2.39996323; // Golden angle spiral
      const dist = count <= 1 ? 0 : (spread * Math.sqrt(idx + 0.6)) / Math.sqrt(count);
      return {
        id: n.id,
        title: n.title || '无标题笔记',
        type: n.type || 'text',
        linkCount: Number(n.linkCount || 0),
        r: nodeRadius(n),
        x: prev ? prev.x : Math.cos(angle) * dist,
        y: prev ? prev.y : Math.sin(angle) * dist,
        vx: 0,
        vy: 0,
        pinned: false,
      };
    });

    simById = new Map(simNodes.map((sn) => [sn.id, sn]));
    neighborMap = new Map(simNodes.map((sn) => [sn.id, new Set([sn.id])]));
    simEdges = [];
    for (const e of rawEdges) {
      const s = simById.get(e.source);
      const t = simById.get(e.target);
      if (!s || !t || s === t) continue;
      simEdges.push({ source: s, target: t, kind: e.kind || 'wikilink', label: e.label || '' });
      neighborMap.get(s.id)?.add(t.id);
      neighborMap.get(t.id)?.add(s.id);
    }

    if (statsEl) {
      statsEl.textContent = `${simNodes.length} 篇 · ${simEdges.length} 关联`;
    }
    emptyEl?.classList.toggle('hidden', simNodes.length > 0);
    hoveredNode = null;
    simAlpha = 1;
    fitViewport();
    kickLoop();
  }

  function resizeCanvas() {
    if (destroyed) return;
    const rect = stageEl.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    const w = Math.max(1, Math.floor(rect.width));
    const h = Math.max(1, Math.floor(rect.height));
    if (canvas.width !== Math.floor(w * dpr) || canvas.height !== Math.floor(h * dpr)) {
      canvas.width = Math.floor(w * dpr);
      canvas.height = Math.floor(h * dpr);
      canvas.style.width = `${w}px`;
      canvas.style.height = `${h}px`;
    }
  }

  function fitViewport() {
    resizeCanvas();
    const rect = stageEl.getBoundingClientRect();
    const w = rect.width || 640;
    const h = rect.height || 420;
    if (!simNodes.length) {
      viewport = { x: w / 2, y: h / 2, zoom: 1 };
      return;
    }
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    for (const n of simNodes) {
      minX = Math.min(minX, n.x - 40);
      maxX = Math.max(maxX, n.x + 40);
      minY = Math.min(minY, n.y - 32);
      maxY = Math.max(maxY, n.y + 32);
    }
    const spanW = Math.max(160, maxX - minX);
    const spanH = Math.max(140, maxY - minY);
    const zoom = clamp(Math.min((w - 80) / spanW, (h - 80) / spanH), 0.35, 1.45);
    const cx = (minX + maxX) / 2;
    const cy = (minY + maxY) / 2;
    viewport = {
      x: w / 2 - cx * zoom,
      y: h / 2 - cy * zoom,
      zoom,
    };
  }

  function stepPhysics() {
    if (simNodes.length <= 1 || simAlpha < 0.004) return false;
    const n = simNodes.length;
    const repulsion = 2200;
    const springLen = 118;
    const springK = 0.042;
    const centerK = 0.012;

    for (let i = 0; i < n; i++) {
      const a = simNodes[i];
      for (let j = i + 1; j < n; j++) {
        const b = simNodes[j];
        let dx = b.x - a.x;
        let dy = b.y - a.y;
        let distSq = dx * dx + dy * dy;
        if (distSq < 4) {
          dx = (i % 2 === 0 ? 1 : -1) * 2;
          dy = (j % 2 === 0 ? 1 : -1) * 2;
          distSq = dx * dx + dy * dy;
        }
        if (distSq > 180000) continue;
        const dist = Math.sqrt(distSq);
        const force = (repulsion * simAlpha) / distSq;
        const fx = (dx / dist) * force;
        const fy = (dy / dist) * force;
        if (!a.pinned) {
          a.vx -= fx;
          a.vy -= fy;
        }
        if (!b.pinned) {
          b.vx += fx;
          b.vy += fy;
        }
      }
    }

    for (const e of simEdges) {
      const a = e.source;
      const b = e.target;
      const dx = b.x - a.x;
      const dy = b.y - a.y;
      const dist = Math.hypot(dx, dy) || 1;
      const delta = (dist - springLen) * springK * simAlpha;
      const fx = (dx / dist) * delta;
      const fy = (dy / dist) * delta;
      if (!a.pinned) {
        a.vx += fx;
        a.vy += fy;
      }
      if (!b.pinned) {
        b.vx -= fx;
        b.vy -= fy;
      }
    }

    let maxMove = 0;
    for (const nd of simNodes) {
      if (nd.pinned) {
        nd.vx = 0;
        nd.vy = 0;
        continue;
      }
      nd.vx -= nd.x * centerK * simAlpha;
      nd.vy -= nd.y * centerK * simAlpha;
      nd.vx *= 0.82;
      nd.vy *= 0.82;
      const stepX = clamp(nd.vx, -18, 18);
      const stepY = clamp(nd.vy, -18, 18);
      nd.x += stepX;
      nd.y += stepY;
      maxMove = Math.max(maxMove, Math.abs(stepX), Math.abs(stepY));
    }

    simAlpha *= 0.975;
    return maxMove > 0.04 && simAlpha >= 0.004;
  }

  function drawFrame() {
    if (destroyed) return;
    resizeCanvas();
    const dpr = window.devicePixelRatio || 1;
    const w = canvas.width / dpr;
    const h = canvas.height / dpr;
    const isDark = theme === 'dark';

    g2d.save();
    g2d.scale(dpr, dpr);
    g2d.clearRect(0, 0, w, h);

    if (!simNodes.length) {
      g2d.restore();
      return;
    }

    g2d.translate(viewport.x, viewport.y);
    g2d.scale(viewport.zoom, viewport.zoom);

    const activeSet = hoveredNode ? neighborMap.get(hoveredNode.id) : null;

    // 1. Draw Edges
    for (const e of simEdges) {
      const isHighlighted =
        hoveredNode && (e.source.id === hoveredNode.id || e.target.id === hoveredNode.id);
      const isDimmed = hoveredNode && !isHighlighted;
      g2d.save();
      g2d.beginPath();
      if (e.kind === 'embed') {
        g2d.setLineDash([4, 4]);
      }
      g2d.strokeStyle = isHighlighted
        ? isDark
          ? '#6BB39B'
          : '#4B8B78'
        : isDark
        ? `rgba(210, 228, 220, ${isDimmed ? 0.08 : 0.24})`
        : `rgba(45, 58, 52, ${isDimmed ? 0.08 : 0.20})`;
      g2d.lineWidth = (isHighlighted ? 2.1 : 1.3) / Math.sqrt(viewport.zoom);
      g2d.moveTo(e.source.x, e.source.y);
      g2d.lineTo(e.target.x, e.target.y);
      g2d.stroke();

      // Subtle directional arrow near target
      const dx = e.target.x - e.source.x;
      const dy = e.target.y - e.source.y;
      const len = Math.hypot(dx, dy);
      if (len > e.source.r + e.target.r + 12) {
        const ux = dx / len;
        const uy = dy / len;
        const tipX = e.target.x - ux * (e.target.r + 3);
        const tipY = e.target.y - uy * (e.target.r + 3);
        const aLen = 5.5 / Math.sqrt(viewport.zoom);
        g2d.setLineDash([]);
        g2d.beginPath();
        g2d.moveTo(tipX, tipY);
        g2d.lineTo(tipX - ux * aLen - uy * aLen * 0.55, tipY - uy * aLen + ux * aLen * 0.55);
        g2d.lineTo(tipX - ux * aLen + uy * aLen * 0.55, tipY - uy * aLen - ux * aLen * 0.55);
        g2d.closePath();
        g2d.fillStyle = g2d.strokeStyle;
        g2d.fill();
      }

      if (e.label && (isHighlighted || viewport.zoom >= 0.85) && !isDimmed) {
        const mx = (e.source.x + e.target.x) / 2;
        const my = (e.source.y + e.target.y) / 2;
        g2d.font = `500 ${10 / Math.sqrt(viewport.zoom)}px ${GRAPH_FONT}`;
        g2d.textAlign = 'center';
        g2d.textBaseline = 'middle';
        const dispLbl = e.label.length > 14 ? `${e.label.slice(0, 13)}…` : e.label;
        g2d.fillStyle = isDark ? 'rgba(159, 176, 167, 0.92)' : 'rgba(91, 104, 98, 0.92)';
        g2d.fillText(dispLbl, mx, my - 7 / Math.sqrt(viewport.zoom));
      }
      g2d.restore();
    }

    // 2. Draw Nodes & Titles
    for (const nd of simNodes) {
      const isHovered = hoveredNode?.id === nd.id;
      const isNeighbor = activeSet ? activeSet.has(nd.id) : true;
      const alpha = isNeighbor ? 1 : 0.22;
      const col = resolveTypeColor(nd.type);

      g2d.save();
      g2d.globalAlpha = alpha;

      if (isHovered) {
        g2d.beginPath();
        g2d.arc(nd.x, nd.y, nd.r + 5, 0, Math.PI * 2);
        g2d.fillStyle = isDark ? 'rgba(107, 179, 155, 0.24)' : 'rgba(75, 139, 120, 0.20)';
        g2d.fill();
      }

      g2d.beginPath();
      g2d.arc(nd.x, nd.y, nd.r, 0, Math.PI * 2);
      g2d.fillStyle = col;
      g2d.fill();
      g2d.lineWidth = (isHovered ? 2.4 : 1.6) / Math.sqrt(viewport.zoom);
      g2d.strokeStyle = isDark ? '#212A26' : '#FCFBF8';
      g2d.stroke();

      if (viewport.zoom >= 0.52 || isHovered || (hoveredNode && isNeighbor)) {
        const fontSize = (isHovered ? 12.5 : 11.5) / Math.pow(viewport.zoom, 0.35);
        g2d.font = `${isHovered ? 600 : 500} ${fontSize.toFixed(1)}px ${GRAPH_FONT}`;
        g2d.textAlign = 'center';
        g2d.textBaseline = 'top';
        const titleStr = nd.title.length > 18 ? `${nd.title.slice(0, 17)}…` : nd.title;
        g2d.fillStyle = isDark ? '#E7EFEA' : '#232B27';
        g2d.fillText(titleStr, nd.x, nd.y + nd.r + 5);
      }

      g2d.restore();
    }

    g2d.restore();
  }

  function kickLoop() {
    if (destroyed || rafId) return;
    const tick = () => {
      rafId = 0;
      if (destroyed) return;
      const moving = stepPhysics();
      drawFrame();
      if (moving || dragState) {
        rafId = requestAnimationFrame(tick);
      }
    };
    rafId = requestAnimationFrame(tick);
  }

  function screenToWorld(clientX, clientY) {
    const rect = canvas.getBoundingClientRect();
    const sx = clientX - rect.left;
    const sy = clientY - rect.top;
    return {
      x: (sx - viewport.x) / viewport.zoom,
      y: (sy - viewport.y) / viewport.zoom,
      sx,
      sy,
    };
  }

  function hitTestNode(wx, wy) {
    const pad = 4 / viewport.zoom;
    for (let i = simNodes.length - 1; i >= 0; i--) {
      const nd = simNodes[i];
      const dx = wx - nd.x;
      const dy = wy - nd.y;
      if (dx * dx + dy * dy <= (nd.r + pad) * (nd.r + pad)) {
        return nd;
      }
    }
    return null;
  }

  const onPointerDown = (e) => {
    if (e.button !== 0) return;
    const pt = screenToWorld(e.clientX, e.clientY);
    const hit = hitTestNode(pt.x, pt.y);
    if (hit) {
      hit.pinned = true;
      dragState = {
        kind: 'node',
        node: hit,
        startX: e.clientX,
        startY: e.clientY,
        origX: hit.x,
        origY: hit.y,
        moved: false,
      };
    } else {
      dragState = {
        kind: 'pan',
        startX: e.clientX,
        startY: e.clientY,
        origX: viewport.x,
        origY: viewport.y,
        moved: false,
      };
    }
    canvas.style.cursor = 'grabbing';
  };

  const onWindowPointerMove = (e) => {
    if (destroyed) return;
    if (dragState) {
      const dx = e.clientX - dragState.startX;
      const dy = e.clientY - dragState.startY;
      if (Math.hypot(dx, dy) > 4) dragState.moved = true;
      if (dragState.kind === 'node' && dragState.node) {
        dragState.node.x = dragState.origX + dx / viewport.zoom;
        dragState.node.y = dragState.origY + dy / viewport.zoom;
        simAlpha = Math.max(simAlpha, 0.28);
        kickLoop();
      } else if (dragState.kind === 'pan') {
        viewport.x = dragState.origX + dx;
        viewport.y = dragState.origY + dy;
        drawFrame();
      }
      return;
    }

    const rect = canvas.getBoundingClientRect();
    if (
      e.clientX < rect.left ||
      e.clientX > rect.right ||
      e.clientY < rect.top ||
      e.clientY > rect.bottom
    ) {
      if (hoveredNode) {
        hoveredNode = null;
        canvas.style.cursor = 'grab';
        drawFrame();
      }
      return;
    }
    const pt = screenToWorld(e.clientX, e.clientY);
    const nextHover = hitTestNode(pt.x, pt.y);
    if (nextHover !== hoveredNode) {
      hoveredNode = nextHover;
      canvas.style.cursor = hoveredNode ? 'pointer' : 'grab';
      drawFrame();
    }
  };

  const onWindowPointerUp = () => {
    if (!dragState) return;
    const finished = dragState;
    dragState = null;
    if (finished.kind === 'node' && finished.node) {
      finished.node.pinned = false;
      if (!finished.moved) {
        onOpenNote?.(finished.node.id);
        return;
      }
      simAlpha = Math.max(simAlpha, 0.16);
      kickLoop();
    }
    canvas.style.cursor = hoveredNode ? 'pointer' : 'grab';
  };

  const onWheel = (e) => {
    e.preventDefault();
    const pt = screenToWorld(e.clientX, e.clientY);
    const factor = e.deltaY < 0 ? 1.12 : 1 / 1.12;
    const nextZoom = clamp(viewport.zoom * factor, 0.25, 3.0);
    viewport.x = pt.sx - pt.x * nextZoom;
    viewport.y = pt.sy - pt.y * nextZoom;
    viewport.zoom = nextZoom;
    drawFrame();
  };

  rootEl.addEventListener('click', (e) => {
    const fBtn = e.target.closest('[data-gf]');
    if (fBtn) {
      filterType = fBtn.dataset.gf;
      rootEl.querySelectorAll('[data-gf]').forEach((b) => {
        b.classList.toggle('active', b.dataset.gf === filterType);
      });
      rebuildFilteredSimulation();
      return;
    }
    if (e.target.closest('[data-graph-fit]')) {
      fitViewport();
      drawFrame();
    }
  });

  canvas.addEventListener('pointerdown', onPointerDown);
  canvas.addEventListener('wheel', onWheel, { passive: false });
  window.addEventListener('pointermove', onWindowPointerMove);
  window.addEventListener('pointerup', onWindowPointerUp);

  const resizeObserver = new ResizeObserver(() => {
    if (!destroyed) drawFrame();
  });
  resizeObserver.observe(stageEl);

  async function refresh() {
    if (destroyed) return;
    const graphFn = api.linksGetGraph || api.links_get_graph;
    const res = await graphFn();
    if (destroyed) return;
    if (!res?.ok) {
      if (emptyEl) {
        emptyEl.textContent = escapeHtml(res?.error || '加载失败');
        emptyEl.classList.remove('hidden');
      }
      return;
    }
    rawNodes = Array.isArray(res.nodes) ? res.nodes : [];
    rawEdges = Array.isArray(res.edges) ? res.edges : [];
    if (emptyEl) emptyEl.textContent = '暂无关联笔记';
    rebuildFilteredSimulation();
  }

  refresh();

  return {
    refresh,
    setTheme(nextTheme) {
      theme = nextTheme === 'dark' ? 'dark' : 'light';
      drawFrame();
    },
    destroy() {
      if (destroyed) return;
      destroyed = true;
      if (rafId) {
        cancelAnimationFrame(rafId);
        rafId = 0;
      }
      resizeObserver.disconnect();
      canvas.removeEventListener('pointerdown', onPointerDown);
      canvas.removeEventListener('wheel', onWheel);
      window.removeEventListener('pointermove', onWindowPointerMove);
      window.removeEventListener('pointerup', onWindowPointerUp);
      if (container.querySelector('.rn-graph-root') === rootEl) {
        container.innerHTML = '';
      }
    },
  };
}
