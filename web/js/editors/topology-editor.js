// 润记 (RunNote) — Network & Device Topology Canvas Editor
// Pure Vanilla ES2022, zero external dependencies, "润" ceramic jade aesthetic.

const GRID_SIZE = 16;
const NODE_W = 156;
const NODE_H = 64;
const CORNER_RADIUS = 12;
const MIN_ZOOM = 0.25;
const MAX_ZOOM = 2.5;
const MAX_HISTORY = 60;
const IS_MAC = /Mac|iPhone|iPad|iPod/i.test(navigator.platform || navigator.userAgent || '');
const SVG_FONT_SANS = "-apple-system, BlinkMacSystemFont, 'PingFang SC', 'Microsoft YaHei UI', 'Segoe UI', sans-serif";
const SVG_FONT_MONO = "'SF Mono', Menlo, 'Cascadia Mono', 'Consolas', monospace";

// 8-color Morandi Jade Canvas Palette (#10)
const PALETTE = [
  { hex: '#4B8B78', name: '青瓷' },
  { hex: '#4E7FA8', name: '远山蓝' },
  { hex: '#C88A52', name: '琥珀' },
  { hex: '#C4686D', name: '胭脂' },
  { hex: '#8772A8', name: '藕荷' },
  { hex: '#6C9A5E', name: '竹青' },
  { hex: '#2B3530', name: '墨玉' },
  { hex: '#8F9994', name: '浅石' },
];

const DEVICE_TYPES = [
  { type: 'router',   label: '路由器',   short: '路由',   defaultColor: '#4B8B78', defaultRole: '核心路由' },
  { type: 'switch',   label: '交换机',   short: '交换机', defaultColor: '#4E7FA8', defaultRole: '汇聚交换' },
  { type: 'firewall', label: '防火墙',   short: '防火墙', defaultColor: '#C4686D', defaultRole: '安全网关' },
  { type: 'server',   label: '服务器',   short: '服务器', defaultColor: '#8772A8', defaultRole: '应用主机' },
  { type: 'nas',      label: 'NAS 存储', short: 'NAS',    defaultColor: '#C88A52', defaultRole: '存储阵列' },
  { type: 'pc',       label: '电脑终端', short: 'PC',     defaultColor: '#2B3530', defaultRole: '工作站' },
  { type: 'ap',       label: '无线 AP',  short: 'AP',     defaultColor: '#4B8B78', defaultRole: 'Wi-Fi 覆盖' },
  { type: 'modem',    label: '光猫',     short: '光猫',   defaultColor: '#6C9A5E', defaultRole: '宽带接入' },
  { type: 'cloud',    label: '互联网/云', short: '云端',   defaultColor: '#4E7FA8', defaultRole: '外网 / ISP' },
  { type: 'iot',      label: '智能设备', short: 'IoT',    defaultColor: '#C88A52', defaultRole: '物联网终端' },
  { type: 'printer',  label: '打印机',   short: '打印机', defaultColor: '#8F9994', defaultRole: '网络打印' },
];

const DEVICE_MAP = Object.fromEntries(DEVICE_TYPES.map((d) => [d.type, d]));

const STATUS_OPTIONS = [
  { value: 'online',  label: '在线', light: '#4B8B78', dark: '#6BB39B' },
  { value: 'warn',    label: '告警', light: '#C88A52', dark: '#DFA26A' },
  { value: 'offline', label: '离线', light: '#C75D57', dark: '#E07872' },
  { value: 'none',    label: '无',   light: 'transparent', dark: 'transparent' },
];

// Rounded-stroke inline SVG fallbacks for all 11 device types
const FALLBACK_DEVICE_SVGS = {
  router: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="13" width="18" height="7" rx="3"/><path d="M7 16.5h.01M10.5 16.5h.01M14 16.5h3"/><path d="M7.5 13V8.5M16.5 13V8.5"/><path d="M5 7a4 4 0 0 1 5 0M14 7a4 4 0 0 1 5 0"/></svg>`,
  switch: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="6" width="18" height="12" rx="3"/><path d="M7 10h6m-2-2 2 2-2 2"/><path d="M17 14h-6m2-2-2 2 2 2"/></svg>`,
  firewall: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3.5 5 6.5v5c0 4.4 3 7.6 7 9 4-1.4 7-4.6 7-9v-5l-7-3Z"/><path d="M6.5 11.5h11M9.5 11.5v4.8M14.5 11.5v4.8M12 7.5v4"/></svg>`,
  server: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="4" y="4" width="16" height="6.5" rx="2.2"/><rect x="4" y="13.5" width="16" height="6.5" rx="2.2"/><path d="M7.5 7.25h.01M7.5 16.75h.01M11 7.25h5.5M11 16.75h5.5"/></svg>`,
  nas: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="4" y="4" width="16" height="16" rx="3"/><path d="M9.5 4v16M14.5 4v16"/><path d="M6.75 8.5v3M12 8.5v3M17.25 8.5v3"/><circle cx="6.75" cy="15.5" r=".7" fill="currentColor"/><circle cx="12" cy="15.5" r=".7" fill="currentColor"/><circle cx="17.25" cy="15.5" r=".7" fill="currentColor"/></svg>`,
  pc: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3.5" y="4.5" width="17" height="11.5" rx="2.5"/><path d="M9 19.5h6M12 16v3.5"/></svg>`,
  ap: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="15" r="2.2"/><path d="M8.5 11.8a5 5 0 0 1 7 0"/><path d="M5.5 8.8a9.2 9.2 0 0 1 13 0"/><path d="M12 17.2V20"/></svg>`,
  modem: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="4" y="11" width="16" height="8" rx="3"/><path d="M8 15h.01M11.5 15h.01M15 15h1.5"/><path d="M16.5 11V5.5"/><circle cx="16.5" cy="5" r="1" fill="currentColor"/></svg>`,
  cloud: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M7.5 18.5h9.2a4.3 4.3 0 0 0 .8-8.53A5.8 5.8 0 0 0 6.3 8.8a4.2 4.2 0 0 0 1.2 9.7Z"/></svg>`,
  iot: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="7" y="7" width="10" height="10" rx="2.5"/><circle cx="12" cy="12" r="2"/><path d="M12 4v3M12 17v3M4 12h3M17 12h3M6.5 6.5l1.6 1.6M15.9 15.9l1.6 1.6M17.5 6.5l-1.6 1.6M8.1 15.9l-1.6 1.6"/></svg>`,
  printer: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M7 9V5.5A1.5 1.5 0 0 1 8.5 4h7A1.5 1.5 0 0 1 17 5.5V9"/><rect x="4" y="9" width="16" height="8" rx="2.5"/><path d="M7 14h10v4.5a1.5 1.5 0 0 1-1.5 1.5h-7A1.5 1.5 0 0 1 7 18.5V14Z"/><path d="M16 11.5h.01"/></svg>`,
};

// Rounded UI icons for floating toolbars
const UI_SVGS = {
  select: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M5 3.5 15.5 10l-4.7 1.1-2.2 4.4L5 3.5Z"/></svg>`,
  connect: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><circle cx="4.5" cy="14.5" r="2"/><circle cx="15.5" cy="5.5" r="2"/><path d="M6.5 14.5H9a2 2 0 0 0 2-2v-5a2 2 0 0 1 2-2h.5"/></svg>`,
  subnet: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="14" height="12" rx="3.5" stroke-dasharray="3 2.5"/><path d="M6.5 8h4"/></svg>`,
  ortho: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M3.5 14.5H8a2 2 0 0 0 2-2v-5a2 2 0 0 1 2-2h4.5"/></svg>`,
  curved: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M3.5 14.5C9.5 14.5 10.5 5.5 16.5 5.5"/></svg>`,
  snap: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M6 4v5a4 4 0 0 0 8 0V4"/><path d="M6 7h2.5M11.5 7H14"/></svg>`,
  tidy: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3.5" width="5.5" height="5" rx="1.5"/><rect x="11.5" y="3.5" width="5.5" height="5" rx="1.5"/><rect x="7.25" y="11.5" width="5.5" height="5" rx="1.5"/><path d="M5.75 8.5v1.5h8.5V8.5M10 10v1.5"/></svg>`,
  undo: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M6.5 6.5 3.5 9.5l3 3"/><path d="M4 9.5h8a4 4 0 1 1 0 8H9.5"/></svg>`,
  redo: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M13.5 6.5 16.5 9.5l-3 3"/><path d="M16 9.5H8a4 4 0 1 0 0 8h2.5"/></svg>`,
  trash: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M4.5 6h11M8 6V4.5A1 1 0 0 1 9 3.5h2a1 1 0 0 1 1 1V6"/><path d="M6 6l.8 9.2a1.5 1.5 0 0 0 1.5 1.3h3.4a1.5 1.5 0 0 0 1.5-1.3L14 6"/></svg>`,
  fit: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M3.5 7V4.5a1 1 0 0 1 1-1H7M13 3.5h2.5a1 1 0 0 1 1 1V7M16.5 13v2.5a1 1 0 0 1-1 1H13M7 16.5H4.5a1 1 0 0 1-1-1V13"/></svg>`,
  grid: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><circle cx="5" cy="5" r="1" fill="currentColor" stroke="none"/><circle cx="10" cy="5" r="1" fill="currentColor" stroke="none"/><circle cx="15" cy="5" r="1" fill="currentColor" stroke="none"/><circle cx="5" cy="10" r="1" fill="currentColor" stroke="none"/><circle cx="10" cy="10" r="1" fill="currentColor" stroke="none"/><circle cx="15" cy="10" r="1" fill="currentColor" stroke="none"/><circle cx="5" cy="15" r="1" fill="currentColor" stroke="none"/><circle cx="10" cy="15" r="1" fill="currentColor" stroke="none"/><circle cx="15" cy="15" r="1" fill="currentColor" stroke="none"/></svg>`,
  chevronLeft: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12.5 5 7.5 10l5 5"/></svg>`,
  chevronRight: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M7.5 5 12.5 10l-5 5"/></svg>`,
  close: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M5.5 5.5 14.5 14.5M14.5 5.5l-9 9"/></svg>`,
  swap: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M4.5 7.5h11m-2.5-2.5 2.5 2.5-2.5 2.5M15.5 12.5h-11m2.5-2.5-2.5 2.5 2.5 2.5"/></svg>`,
  radar: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><circle cx="10" cy="10" r="7"/><path d="M10 10 14.6 5.4"/><path d="M10 6a4 4 0 1 0 4 4"/><circle cx="10" cy="10" r="1.2" fill="currentColor" stroke="none"/></svg>`,
};

function injectStyles() {
  if (document.getElementById('rn-topo-styles')) return;
  const style = document.createElement('style');
  style.id = 'rn-topo-styles';
  style.textContent = `
.rn-topo-root {
  --topo-bg: var(--bg-window, #F4F2EC);
  --topo-surface: var(--bg-surface, #FCFBF8);
  --topo-pill: var(--bg-pill, rgba(252, 251, 248, 0.88));
  --topo-inset: var(--bg-inset, #F0EFE9);
  --topo-border: var(--border-soft, rgba(45, 58, 52, 0.09));
  --topo-border-strong: rgba(45, 58, 52, 0.16);
  --topo-text: var(--text-primary, #232B27);
  --topo-text-2: var(--text-secondary, #5B6862);
  --topo-text-3: var(--text-muted, #8B9791);
  --topo-accent: var(--accent, #4B8B78);
  --topo-accent-soft: var(--accent-soft, #E5F1EC);
  --topo-amber: var(--amber, #C88A52);
  --topo-danger: var(--danger, #C75D57);
  --topo-dot: rgba(45, 58, 52, 0.14);
  --topo-shadow: 0 6px 20px rgba(35, 43, 39, 0.07), 0 1px 3px rgba(35, 43, 39, 0.04);
  --topo-shadow-card: 0 4px 14px rgba(35, 43, 39, 0.06), 0 1px 2px rgba(35, 43, 39, 0.04);
  --topo-glaze: inset 0 1px 0 rgba(255, 255, 255, 0.78);
  --topo-ease: var(--ease-run, cubic-bezier(0.22, 1, 0.36, 1));
  --topo-sans: var(--font-sans, -apple-system, BlinkMacSystemFont, 'PingFang SC', 'Microsoft YaHei UI', 'Segoe UI Variable', 'Segoe UI', sans-serif);
  --topo-mono: var(--font-mono, 'SF Mono', Menlo, 'Cascadia Mono', 'Consolas', monospace);

  position: relative;
  width: 100%;
  height: 100%;
  overflow: hidden;
  background-color: var(--topo-bg);
  font-family: var(--topo-sans);
  color: var(--topo-text);
  user-select: none;
  -webkit-user-select: none;
  outline: none;
}

.rn-topo-root[data-theme="dark"] {
  --topo-bg: var(--bg-window, #161B19);
  --topo-surface: var(--bg-surface, #212A26);
  --topo-pill: var(--bg-pill, rgba(33, 42, 38, 0.88));
  --topo-inset: var(--bg-inset, #181F1C);
  --topo-border: var(--border-soft, rgba(220, 236, 228, 0.10));
  --topo-border-strong: rgba(220, 236, 228, 0.18);
  --topo-text: var(--text-primary, #E7EFEA);
  --topo-text-2: var(--text-secondary, #9FB0A7);
  --topo-text-3: var(--text-muted, #6E8077);
  --topo-accent: var(--accent, #6BB39B);
  --topo-accent-soft: var(--accent-soft, rgba(107, 179, 155, 0.16));
  --topo-amber: var(--amber, #DFA26A);
  --topo-danger: var(--danger, #E07872);
  --topo-dot: rgba(220, 236, 228, 0.11);
  --topo-shadow: 0 10px 28px rgba(0, 0, 0, 0.34), 0 1px 3px rgba(0, 0, 0, 0.24);
  --topo-shadow-card: 0 6px 18px rgba(0, 0, 0, 0.28), 0 1px 2px rgba(0, 0, 0, 0.22);
  --topo-glaze: inset 0 1px 0 rgba(255, 255, 255, 0.06);
}

.rn-topo-stage {
  position: absolute;
  inset: 0;
  overflow: hidden;
  cursor: grab;
  touch-action: none;
}
.rn-topo-stage.is-grid {
  background-image: radial-gradient(circle, var(--topo-dot) 1.15px, transparent 1.15px);
}
.rn-topo-stage.is-panning {
  cursor: grabbing;
}
.rn-topo-stage.is-connect-mode {
  cursor: crosshair;
}

.rn-topo-world {
  position: absolute;
  left: 0;
  top: 0;
  transform-origin: 0 0;
  will-change: transform;
}

/* Subnet / VLAN Group Containers */
.rn-topo-groups-layer {
  position: absolute;
  left: 0;
  top: 0;
}

.rn-topo-group {
  position: absolute;
  border-radius: 18px;
  border: 1.5px dashed var(--group-border, rgba(75, 139, 120, 0.45));
  background: var(--group-bg, rgba(75, 139, 120, 0.06));
  box-sizing: border-box;
  transition: box-shadow 180ms var(--topo-ease), border-color 180ms var(--topo-ease);
  cursor: move;
}
.rn-topo-group:hover {
  border-color: var(--group-color, #4B8B78);
}
.rn-topo-group.is-selected {
  border-style: solid;
  border-color: var(--group-color, var(--topo-accent));
  box-shadow: 0 0 0 3px var(--group-ring, rgba(75, 139, 120, 0.16));
}

.rn-topo-group-header {
  position: absolute;
  top: 9px;
  left: 12px;
  right: 12px;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 8px;
  pointer-events: auto;
}
.rn-topo-group-title {
  font-size: 12px;
  font-weight: 600;
  color: var(--group-color, var(--topo-accent));
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.rn-topo-group-cidr {
  font-family: var(--topo-mono);
  font-variant-numeric: tabular-nums;
  font-size: 10px;
  line-height: 1;
  padding: 3px 7px;
  border-radius: 999px;
  background: var(--topo-surface);
  border: 1px solid var(--topo-border);
  color: var(--topo-text-2);
  white-space: nowrap;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
}
.rn-topo-group-resize {
  position: absolute;
  right: 4px;
  bottom: 4px;
  width: 18px;
  height: 18px;
  border-radius: 6px;
  cursor: nwse-resize;
  display: flex;
  align-items: center;
  justify-content: center;
  opacity: 0.45;
  transition: opacity 160ms var(--topo-ease), background 160ms var(--topo-ease);
}
.rn-topo-group:hover .rn-topo-group-resize,
.rn-topo-group.is-selected .rn-topo-group-resize {
  opacity: 0.9;
}
.rn-topo-group-resize::after {
  content: '';
  width: 8px;
  height: 8px;
  border-right: 2px solid var(--group-color, var(--topo-accent));
  border-bottom: 2px solid var(--group-color, var(--topo-accent));
  border-bottom-right-radius: 3px;
}

/* SVG Links Layer */
.rn-topo-links-svg {
  position: absolute;
  left: 0;
  top: 0;
  width: 1px;
  height: 1px;
  overflow: visible;
  pointer-events: none;
}
.rn-topo-link-hit {
  fill: none;
  stroke: transparent;
  stroke-width: 16;
  cursor: pointer;
  pointer-events: stroke;
}
.rn-topo-link-path {
  fill: none;
  stroke-width: 2.2;
  stroke-linecap: round;
  stroke-linejoin: round;
  pointer-events: none;
  transition: stroke-width 150ms var(--topo-ease);
}
.rn-topo-link-group:hover .rn-topo-link-path {
  stroke-width: 3;
}
.rn-topo-link-group.is-selected .rn-topo-link-path {
  stroke-width: 3.2;
}
.rn-topo-link-glow {
  fill: none;
  stroke-width: 8;
  stroke-linecap: round;
  stroke-linejoin: round;
  opacity: 0;
  pointer-events: none;
  transition: opacity 160ms var(--topo-ease);
}
.rn-topo-link-group.is-selected .rn-topo-link-glow {
  opacity: 0.22;
}
.rn-topo-link-preview {
  fill: none;
  stroke: var(--topo-accent);
  stroke-width: 2.2;
  stroke-dasharray: 6 5;
  stroke-linecap: round;
  pointer-events: none;
}
.rn-topo-guide-line {
  stroke: var(--topo-accent);
  stroke-width: 1;
  stroke-dasharray: 4 4;
  opacity: 0.72;
  pointer-events: none;
}

/* Solid-pill Link Label Badges */
.rn-topo-labels-layer {
  position: absolute;
  left: 0;
  top: 0;
  z-index: 12;
  pointer-events: none;
}
.rn-topo-link-badge {
  position: absolute;
  transform: translate(-50%, -50%);
  padding: 2px 7px;
  max-width: 168px;
  overflow: hidden;
  text-overflow: ellipsis;
  border-radius: 999px;
  background: var(--topo-surface);
  border: 1px solid var(--topo-border-strong);
  box-shadow: 0 2px 8px rgba(35, 43, 39, 0.06);
  font-family: var(--topo-mono);
  font-variant-numeric: tabular-nums;
  font-size: 10px;
  line-height: 1.35;
  color: var(--topo-text-2);
  white-space: nowrap;
  pointer-events: auto;
  cursor: pointer;
  transition: border-color 160ms var(--topo-ease), color 160ms var(--topo-ease), box-shadow 160ms var(--topo-ease);
}
.rn-topo-link-badge:hover {
  border-color: var(--topo-accent);
  color: var(--topo-text);
}
.rn-topo-link-badge.is-selected {
  border-color: var(--topo-accent);
  color: var(--topo-accent);
  box-shadow: 0 0 0 3px rgba(75, 139, 120, 0.16);
}

/* Device Cards */
.rn-topo-nodes-layer {
  position: absolute;
  left: 0;
  top: 0;
}
.rn-topo-node {
  position: absolute;
  width: ${NODE_W}px;
  height: ${NODE_H}px;
  border-radius: 14px;
  background: var(--topo-surface);
  border: 1px solid var(--topo-border);
  box-shadow: var(--topo-shadow-card), var(--topo-glaze);
  box-sizing: border-box;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 0 9px;
  cursor: grab;
  transition: box-shadow 180ms var(--topo-ease), border-color 180ms var(--topo-ease);
}
.rn-topo-node:hover {
  border-color: var(--topo-border-strong);
  box-shadow: var(--topo-shadow), var(--topo-glaze);
}
.rn-topo-node.is-dragging {
  cursor: grabbing;
  box-shadow: 0 12px 28px rgba(35, 43, 39, 0.14), var(--topo-glaze);
  z-index: 30;
}
.rn-topo-node.is-selected {
  border-color: var(--topo-accent);
  box-shadow: 0 0 0 3px rgba(75, 139, 120, 0.20), var(--topo-shadow-card), var(--topo-glaze);
}
.rn-topo-node.is-connect-source {
  border-color: var(--topo-accent);
  box-shadow: 0 0 0 3px rgba(75, 139, 120, 0.28), var(--topo-shadow-card);
}
.rn-topo-node.is-connect-target {
  border-color: var(--topo-accent);
  box-shadow: 0 0 0 4px rgba(75, 139, 120, 0.24), var(--topo-shadow-card);
}

.rn-topo-node-icon {
  width: 32px;
  height: 32px;
  border-radius: 9px;
  flex-shrink: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  background: var(--node-tint, rgba(75, 139, 120, 0.12));
  color: var(--node-color, var(--topo-accent));
}
.rn-topo-node-icon svg {
  width: 19px;
  height: 19px;
  display: block;
}

.rn-topo-node-info {
  min-width: 0;
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.rn-topo-node-name {
  font-size: 12.5px;
  font-weight: 600;
  line-height: 1.25;
  color: var(--topo-text);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  padding-right: 9px;
}
.rn-topo-node-sub {
  font-family: var(--topo-mono);
  font-variant-numeric: tabular-nums;
  font-size: 10.5px;
  line-height: 1.25;
  color: var(--topo-text-2);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.rn-topo-node-sub.is-role {
  font-family: var(--topo-sans);
  color: var(--topo-text-3);
}

.rn-topo-node-status {
  position: absolute;
  top: 9px;
  right: 9px;
  width: 7px;
  height: 7px;
  border-radius: 999px;
  box-shadow: 0 0 0 2.5px var(--topo-surface);
}

/* Magnetic Port Anchors */
.rn-topo-port {
  position: absolute;
  width: 12px;
  height: 12px;
  border-radius: 999px;
  background: var(--topo-surface);
  border: 2px solid var(--topo-accent);
  box-shadow: 0 0 0 0 rgba(75, 139, 120, 0.24);
  opacity: 0;
  transform: scale(0.75);
  cursor: crosshair;
  z-index: 10;
  transition: opacity 150ms var(--topo-ease), transform 150ms var(--topo-ease), box-shadow 150ms var(--topo-ease), background 150ms var(--topo-ease);
}
.rn-topo-port[data-port="top"]    { left: 50%; top: -6px; margin-left: -6px; }
.rn-topo-port[data-port="right"]  { right: -6px; top: 50%; margin-top: -6px; }
.rn-topo-port[data-port="bottom"] { left: 50%; bottom: -6px; margin-left: -6px; }
.rn-topo-port[data-port="left"]   { left: -6px; top: 50%; margin-top: -6px; }

.rn-topo-node:hover .rn-topo-port,
.rn-topo-node.is-selected .rn-topo-port,
.rn-topo-root.is-connecting .rn-topo-port,
.rn-topo-stage.is-connect-mode .rn-topo-port {
  opacity: 1;
  transform: scale(1);
}
.rn-topo-port:hover,
.rn-topo-port.is-snap-target {
  background: var(--topo-accent);
  transform: scale(1.28);
  box-shadow: 0 0 0 5px rgba(75, 139, 120, 0.24);
}

/* Left Collapsible 56px Compact Vertical Device Dock Pill */
.rn-topo-dock {
  position: absolute;
  left: 16px;
  top: 50%;
  transform: translateY(-50%);
  width: 56px;
  max-height: calc(100% - 96px);
  border-radius: 28px;
  background: var(--topo-pill);
  backdrop-filter: blur(14px);
  -webkit-backdrop-filter: blur(14px);
  border: 1px solid var(--topo-border);
  box-shadow: var(--topo-shadow), var(--topo-glaze);
  display: flex;
  flex-direction: column;
  align-items: center;
  padding: 6px 0;
  gap: 3px;
  z-index: 40;
  transition: width 220ms var(--topo-ease), padding 220ms var(--topo-ease), max-height 220ms var(--topo-ease), border-radius 220ms var(--topo-ease);
}
.rn-topo-dock.is-collapsed {
  width: 42px;
  max-height: 42px;
  padding: 0;
  justify-content: center;
}
.rn-topo-dock-list {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 3px;
  width: 100%;
  overflow-y: auto;
  overflow-x: hidden;
  scrollbar-width: none;
  padding: 2px 0;
}
.rn-topo-dock-list::-webkit-scrollbar { display: none; }
.rn-topo-dock.is-collapsed .rn-topo-dock-list,
.rn-topo-dock.is-collapsed .rn-topo-dock-sep {
  display: none;
}

.rn-topo-dock-toggle {
  width: 34px;
  height: 28px;
  border-radius: 999px;
  border: none;
  background: transparent;
  color: var(--topo-text-2);
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  flex-shrink: 0;
  transition: background 150ms var(--topo-ease), color 150ms var(--topo-ease);
}
.rn-topo-dock.is-collapsed .rn-topo-dock-toggle {
  width: 40px;
  height: 40px;
}
.rn-topo-dock-toggle:hover {
  background: var(--topo-accent-soft);
  color: var(--topo-accent);
}
.rn-topo-dock-toggle svg { width: 16px; height: 16px; }

.rn-topo-dock-sep {
  width: 24px;
  height: 1px;
  background: var(--topo-border);
  margin: 2px 0;
  flex-shrink: 0;
}

.rn-topo-dock-item {
  width: 40px;
  height: 36px;
  border-radius: 12px;
  border: none;
  background: transparent;
  color: var(--topo-text-2);
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: grab;
  flex-shrink: 0;
  position: relative;
  transition: background 150ms var(--topo-ease), color 150ms var(--topo-ease), transform 150ms var(--topo-ease);
}
.rn-topo-dock-item:hover {
  background: var(--topo-accent-soft);
  color: var(--topo-accent);
  transform: scale(1.06);
}
.rn-topo-dock-item:active {
  cursor: grabbing;
  transform: scale(0.96);
}
.rn-topo-dock-item svg {
  width: 19px;
  height: 19px;
  pointer-events: none;
}

/* Floating Ghost while Dragging from Dock */
.rn-topo-drag-ghost {
  position: fixed;
  pointer-events: none;
  z-index: 9999;
  transform: translate(-50%, -50%);
  padding: 8px 14px;
  border-radius: 14px;
  background: var(--topo-surface);
  border: 1.5px solid var(--topo-accent);
  box-shadow: 0 12px 28px rgba(35, 43, 39, 0.16);
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--topo-text);
  opacity: 0.94;
}
.rn-topo-drag-ghost svg { width: 18px; height: 18px; color: var(--topo-accent); }

/* Bottom-Center 46px Floating Pill Toolbar */
.rn-topo-toolbar {
  position: absolute;
  left: 50%;
  bottom: 16px;
  transform: translateX(-50%);
  height: 46px;
  padding: 0 8px;
  border-radius: 999px;
  background: var(--topo-pill);
  backdrop-filter: blur(14px);
  -webkit-backdrop-filter: blur(14px);
  border: 1px solid var(--topo-border);
  box-shadow: var(--topo-shadow), var(--topo-glaze);
  display: flex;
  align-items: center;
  gap: 3px;
  z-index: 40;
}
.rn-topo-tool-btn {
  height: 34px;
  min-width: 34px;
  padding: 0 9px;
  border-radius: 999px;
  border: none;
  background: transparent;
  color: var(--topo-text-2);
  font-family: var(--topo-sans);
  font-size: 12px;
  font-weight: 500;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  cursor: pointer;
  white-space: nowrap;
  transition: background 150ms var(--topo-ease), color 150ms var(--topo-ease);
}
.rn-topo-tool-btn svg { width: 16px; height: 16px; flex-shrink: 0; }
.rn-topo-tool-btn:hover:not(:disabled) {
  background: var(--topo-inset);
  color: var(--topo-text);
}
.rn-topo-tool-btn.is-active {
  background: var(--topo-accent-soft);
  color: var(--topo-accent);
  font-weight: 600;
}
.rn-topo-tool-btn.is-danger:hover:not(:disabled) {
  background: rgba(199, 93, 87, 0.14);
  color: var(--topo-danger);
}
.rn-topo-tool-btn:disabled {
  opacity: 0.36;
  cursor: default;
}
.rn-topo-tool-sep {
  width: 1px;
  height: 20px;
  background: var(--topo-border);
  margin: 0 3px;
  flex-shrink: 0;
}

/* Bottom-Right Viewport Pill */
.rn-topo-viewport-pill {
  position: absolute;
  right: 16px;
  bottom: 20px;
  height: 38px;
  padding: 0 6px;
  border-radius: 999px;
  background: var(--topo-pill);
  backdrop-filter: blur(14px);
  -webkit-backdrop-filter: blur(14px);
  border: 1px solid var(--topo-border);
  box-shadow: var(--topo-shadow), var(--topo-glaze);
  display: flex;
  align-items: center;
  gap: 2px;
  z-index: 40;
}
.rn-topo-root.is-compact .rn-topo-viewport-pill {
  bottom: 72px;
  right: 16px;
}
.rn-topo-vp-btn {
  height: 28px;
  min-width: 28px;
  padding: 0 6px;
  border-radius: 999px;
  border: none;
  background: transparent;
  color: var(--topo-text-2);
  font-family: var(--topo-mono);
  font-variant-numeric: tabular-nums;
  font-size: 11.5px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  transition: background 150ms var(--topo-ease), color 150ms var(--topo-ease);
}
.rn-topo-vp-btn svg { width: 15px; height: 15px; }
.rn-topo-vp-btn:hover {
  background: var(--topo-inset);
  color: var(--topo-text);
}
.rn-topo-vp-btn.is-active {
  background: var(--topo-accent-soft);
  color: var(--topo-accent);
}
.rn-topo-vp-zoom {
  min-width: 46px;
  font-weight: 500;
}

/* Right 260px Slide-Out Property Card */
.rn-topo-inspector {
  position: absolute;
  top: 16px;
  right: 16px;
  width: 260px;
  max-height: calc(100% - 86px);
  border-radius: 18px;
  background: var(--topo-pill);
  backdrop-filter: blur(16px);
  -webkit-backdrop-filter: blur(16px);
  border: 1px solid var(--topo-border);
  box-shadow: var(--topo-shadow), var(--topo-glaze);
  z-index: 45;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  opacity: 0;
  pointer-events: none;
  transform: translateX(18px) scale(0.98);
  transition: opacity 200ms var(--topo-ease), transform 220ms var(--topo-ease);
}
.rn-topo-inspector.is-open {
  opacity: 1;
  pointer-events: auto;
  transform: translateX(0) scale(1);
}

.rn-topo-insp-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 14px 10px;
  border-bottom: 1px solid var(--topo-border);
  flex-shrink: 0;
}
.rn-topo-insp-title {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: 13px;
  font-weight: 600;
  color: var(--topo-text);
}
.rn-topo-insp-title svg { width: 16px; height: 16px; color: var(--topo-accent); }
.rn-topo-insp-close {
  width: 26px;
  height: 26px;
  border-radius: 999px;
  border: none;
  background: transparent;
  color: var(--topo-text-2);
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  transition: background 150ms var(--topo-ease), color 150ms var(--topo-ease);
}
.rn-topo-insp-close:hover {
  background: var(--topo-inset);
  color: var(--topo-text);
}
.rn-topo-insp-close svg { width: 14px; height: 14px; }

.rn-topo-insp-body {
  padding: 12px 14px 14px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 10px;
  scrollbar-width: thin;
}

.rn-topo-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.rn-topo-field-row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
}
.rn-topo-label {
  font-size: 11.5px;
  font-weight: 500;
  color: var(--topo-text-2);
}
.rn-topo-input,
.rn-topo-select,
.rn-topo-textarea {
  width: 100%;
  box-sizing: border-box;
  border-radius: 10px;
  border: 1px solid var(--topo-border);
  background: var(--topo-surface);
  color: var(--topo-text);
  font-family: var(--topo-sans);
  font-size: 12.5px;
  padding: 6.5px 9px;
  outline: none;
  transition: border-color 150ms var(--topo-ease), box-shadow 150ms var(--topo-ease);
}
.rn-topo-input.is-mono {
  font-family: var(--topo-mono);
  font-variant-numeric: tabular-nums;
  font-size: 12px;
}
.rn-topo-select {
  -webkit-appearance: none;
  appearance: none;
  padding-right: 28px;
  cursor: pointer;
  background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='12' viewBox='0 0 12 12' fill='none' stroke='%235B6862' stroke-width='1.6' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='M3 4.5L6 7.5L9 4.5'/%3E%3C/svg%3E");
  background-repeat: no-repeat;
  background-position: right 9px center;
}
.rn-topo-root[data-theme="dark"] .rn-topo-select {
  background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='12' viewBox='0 0 12 12' fill='none' stroke='%239FB0A7' stroke-width='1.6' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='M3 4.5L6 7.5L9 4.5'/%3E%3C/svg%3E");
}
.rn-topo-textarea {
  resize: vertical;
  min-height: 58px;
  line-height: 1.45;
}
.rn-topo-input:focus,
.rn-topo-select:focus,
.rn-topo-textarea:focus {
  border-color: var(--topo-accent);
  box-shadow: 0 0 0 3px rgba(75, 139, 120, 0.14);
}

.rn-topo-seg {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 4px;
  background: var(--topo-inset);
  padding: 3px;
  border-radius: 11px;
}
.rn-topo-seg.is-two {
  grid-template-columns: 1fr 1fr;
}
.rn-topo-seg-btn {
  border: none;
  border-radius: 8px;
  background: transparent;
  color: var(--topo-text-2);
  font-family: var(--topo-sans);
  font-size: 11.5px;
  padding: 5px 4px;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  transition: background 150ms var(--topo-ease), color 150ms var(--topo-ease), box-shadow 150ms var(--topo-ease);
}
.rn-topo-seg-btn.is-active {
  background: var(--topo-surface);
  color: var(--topo-text);
  font-weight: 600;
  box-shadow: 0 1px 4px rgba(35, 43, 39, 0.08);
}
.rn-topo-status-dot-sm {
  width: 6px;
  height: 6px;
  border-radius: 999px;
  flex-shrink: 0;
}

.rn-topo-swatches {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}
.rn-topo-swatch {
  width: 22px;
  height: 22px;
  border-radius: 999px;
  border: 2px solid transparent;
  padding: 0;
  cursor: pointer;
  position: relative;
  transition: transform 140ms var(--topo-ease), box-shadow 140ms var(--topo-ease);
}
.rn-topo-swatch:hover {
  transform: scale(1.12);
}
.rn-topo-swatch.is-active {
  box-shadow: 0 0 0 2px var(--topo-surface), 0 0 0 4px var(--topo-accent);
}
.rn-topo-swatch.is-default {
  background: var(--topo-inset);
  border: 1.5px dashed var(--topo-border-strong);
}

.rn-topo-toggle-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 4px 2px;
}
.rn-topo-switch {
  width: 36px;
  height: 20px;
  border-radius: 999px;
  background: var(--topo-inset);
  border: 1px solid var(--topo-border-strong);
  position: relative;
  cursor: pointer;
  transition: background 160ms var(--topo-ease), border-color 160ms var(--topo-ease);
}
.rn-topo-switch::after {
  content: '';
  position: absolute;
  top: 2px;
  left: 2px;
  width: 14px;
  height: 14px;
  border-radius: 999px;
  background: var(--topo-surface);
  box-shadow: 0 1px 3px rgba(0,0,0,0.18);
  transition: transform 160ms var(--topo-ease);
}
.rn-topo-switch.is-on {
  background: var(--topo-accent);
  border-color: var(--topo-accent);
}
.rn-topo-switch.is-on::after {
  transform: translateX(16px);
}

.rn-topo-endpoints {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  padding: 7px 10px;
  border-radius: 11px;
  background: var(--topo-inset);
  font-size: 12px;
  color: var(--topo-text-2);
}
.rn-topo-endpoints-text {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  flex: 1;
}
.rn-topo-swap-btn {
  width: 26px;
  height: 26px;
  border-radius: 8px;
  border: none;
  background: var(--topo-surface);
  color: var(--topo-text-2);
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  flex-shrink: 0;
}
.rn-topo-swap-btn:hover { color: var(--topo-accent); }
.rn-topo-swap-btn svg { width: 14px; height: 14px; }

.rn-topo-del-btn {
  margin-top: 4px;
  width: 100%;
  height: 34px;
  border-radius: 11px;
  border: 1px solid rgba(199, 93, 87, 0.25);
  background: rgba(199, 93, 87, 0.08);
  color: var(--topo-danger);
  font-family: var(--topo-sans);
  font-size: 12.5px;
  font-weight: 500;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  cursor: pointer;
  transition: background 150ms var(--topo-ease), border-color 150ms var(--topo-ease);
}
.rn-topo-del-btn:hover {
  background: rgba(199, 93, 87, 0.16);
  border-color: rgba(199, 93, 87, 0.45);
}
.rn-topo-del-btn svg { width: 15px; height: 15px; }

/* Subtle Empty State Hint */
.rn-topo-empty {
  position: absolute;
  left: 50%;
  top: 48%;
  transform: translate(-50%, -50%);
  text-align: center;
  pointer-events: none;
  color: var(--topo-text-3);
  max-width: 340px;
}
.rn-topo-empty-title {
  font-size: 15px;
  font-weight: 600;
  color: var(--topo-text-2);
  margin-bottom: 6px;
}
.rn-topo-empty-sub {
  font-size: 12.5px;
  line-height: 1.65;
}

/* LAN Discovery Scan Popover */
@keyframes rn-topo-pulse {
  0%   { transform: scale(0.92); box-shadow: 0 0 0 0 rgba(75, 139, 120, 0.45); }
  70%  { transform: scale(1.05); box-shadow: 0 0 0 7px rgba(75, 139, 120, 0); }
  100% { transform: scale(0.92); box-shadow: 0 0 0 0 rgba(75, 139, 120, 0); }
}

.rn-topo-pulse-dot {
  width: 8px;
  height: 8px;
  border-radius: 999px;
  background: var(--topo-accent);
  display: inline-block;
  flex-shrink: 0;
  animation: rn-topo-pulse 1.4s ease-out infinite;
}

.rn-topo-scan-popover {
  position: absolute;
  left: 50%;
  bottom: 72px;
  transform: translateX(-50%) translateY(8px) scale(0.98);
  width: 296px;
  border-radius: 18px;
  background: var(--topo-pill);
  backdrop-filter: blur(16px);
  -webkit-backdrop-filter: blur(16px);
  border: 1px solid var(--topo-border);
  box-shadow: var(--topo-shadow), var(--topo-glaze);
  z-index: 46;
  overflow: hidden;
  opacity: 0;
  pointer-events: none;
  transition: opacity 180ms var(--topo-ease), transform 200ms var(--topo-ease);
}
.rn-topo-scan-popover.is-open {
  opacity: 1;
  pointer-events: auto;
  transform: translateX(-50%) translateY(0) scale(1);
}
.rn-topo-scan-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 11px 14px 9px;
  border-bottom: 1px solid var(--topo-border);
}
.rn-topo-scan-title {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: 13px;
  font-weight: 600;
  color: var(--topo-text);
}
.rn-topo-scan-title svg {
  width: 16px;
  height: 16px;
  color: var(--topo-accent);
}
.rn-topo-scan-body {
  padding: 12px 14px 14px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.rn-topo-scan-status {
  display: flex;
  align-items: center;
  gap: 9px;
  padding: 9px 11px;
  border-radius: 12px;
  background: var(--topo-accent-soft);
  color: var(--topo-accent);
  font-size: 12.5px;
  font-weight: 500;
}
.rn-topo-scan-result {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 11px;
  border-radius: 12px;
  background: var(--topo-inset);
  font-size: 12.5px;
  font-weight: 600;
  color: var(--topo-text);
}
.rn-topo-scan-cidr-chip {
  font-family: var(--topo-mono);
  font-variant-numeric: tabular-nums;
  font-size: 10.5px;
  font-weight: 500;
  padding: 2px 7px;
  border-radius: 999px;
  background: var(--topo-surface);
  border: 1px solid var(--topo-border);
  color: var(--topo-text-2);
}
.rn-topo-scan-error {
  padding: 7px 10px;
  border-radius: 10px;
  background: rgba(199, 93, 87, 0.10);
  color: var(--topo-danger);
  font-size: 12px;
  line-height: 1.4;
}
.rn-topo-scan-actions {
  display: flex;
  gap: 8px;
}
.rn-topo-btn-primary,
.rn-topo-btn-soft {
  flex: 1;
  height: 34px;
  border-radius: 11px;
  font-family: var(--topo-sans);
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  transition: opacity 150ms var(--topo-ease), background 150ms var(--topo-ease), border-color 150ms var(--topo-ease);
}
.rn-topo-btn-primary {
  border: none;
  background: var(--topo-accent);
  color: #FCFBF8;
}
.rn-topo-root[data-theme="dark"] .rn-topo-btn-primary {
  color: #131917;
  font-weight: 600;
}
.rn-topo-btn-primary:hover:not(:disabled) {
  opacity: 0.92;
}
.rn-topo-btn-primary:disabled {
  opacity: 0.5;
  cursor: default;
}
.rn-topo-btn-soft {
  border: 1px solid var(--topo-border-strong);
  background: var(--topo-surface);
  color: var(--topo-text);
}
.rn-topo-btn-soft:hover:not(:disabled) {
  border-color: var(--topo-accent);
  color: var(--topo-accent);
}
`;
  document.head.appendChild(style);
}

// Utilities
function uid(prefix) {
  return `${prefix}_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 7)}`;
}

function clamp(v, min, max) {
  return Math.max(min, Math.min(max, v));
}

function snapVal(v, enabled) {
  return enabled ? Math.round(v / GRID_SIZE) * GRID_SIZE : Math.round(v);
}

function escapeHtml(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function escapeXml(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&apos;');
}

function hexToRgba(hex, alpha) {
  if (!hex || typeof hex !== 'string') return `rgba(75, 139, 120, ${alpha})`;
  const clean = hex.replace('#', '').trim();
  if (clean.length === 3) {
    const r = parseInt(clean[0] + clean[0], 16);
    const g = parseInt(clean[1] + clean[1], 16);
    const b = parseInt(clean[2] + clean[2], 16);
    return `rgba(${r}, ${g}, ${b}, ${alpha})`;
  }
  if (clean.length === 6) {
    const r = parseInt(clean.slice(0, 2), 16);
    const g = parseInt(clean.slice(2, 4), 16);
    const b = parseInt(clean.slice(4, 6), 16);
    if (!Number.isNaN(r) && !Number.isNaN(g) && !Number.isNaN(b)) {
      return `rgba(${r}, ${g}, ${b}, ${alpha})`;
    }
  }
  return `rgba(75, 139, 120, ${alpha})`;
}

function adaptColor(hex, isDark) {
  if (!hex) return isDark ? '#6BB39B' : '#4B8B78';
  if (isDark && hex.toUpperCase() === '#2B3530') return '#D4E2DA';
  if (isDark && hex.toUpperCase() === '#4B8B78') return '#6BB39B';
  return hex;
}

function getStatusColor(status, isDark) {
  const opt = STATUS_OPTIONS.find((s) => s.value === status);
  if (!opt || opt.value === 'none') return null;
  return isDark ? opt.dark : opt.light;
}

function estimateTextWidth(text, fontSize = 10) {
  let width = 0;
  for (const ch of String(text || '')) {
    width += ch.charCodeAt(0) > 255 ? fontSize * 1.02 : fontSize * 0.62;
  }
  return width;
}

function truncateToWidth(text, maxWidth, fontSize = 12.5) {
  const s = String(text || '');
  if (estimateTextWidth(s, fontSize) <= maxWidth) return s;
  let acc = '';
  const ellW = estimateTextWidth('…', fontSize);
  for (const ch of s) {
    const next = acc + ch;
    if (estimateTextWidth(next, fontSize) + ellW > maxWidth) break;
    acc = next;
  }
  return acc ? `${acc}…` : s.slice(0, 1);
}

function resolveBadgePlacements(badgeItems, nodes) {
  // Smart non-overlapping badge placement: avoid colliding with device cards and other badges
  const placed = [];
  const bh = 20;

  function overlapsNode(cx, cy, bw) {
    const x1 = cx - bw / 2 - 3;
    const x2 = cx + bw / 2 + 3;
    const y1 = cy - bh / 2 - 3;
    const y2 = cy + bh / 2 + 3;
    for (const n of nodes) {
      if (x1 < n.x + NODE_W && x2 > n.x && y1 < n.y + NODE_H && y2 > n.y) {
        return true;
      }
    }
    return false;
  }

  function overlapsPlaced(cx, cy, bw) {
    const x1 = cx - bw / 2 - 4;
    const x2 = cx + bw / 2 + 4;
    const y1 = cy - bh / 2 - 4;
    const y2 = cy + bh / 2 + 4;
    for (const p of placed) {
      if (x1 < p.x + p.w / 2 && x2 > p.x - p.w / 2 && y1 < p.y + bh / 2 && y2 > p.y - bh / 2) {
        return true;
      }
    }
    return false;
  }

  for (const item of badgeItems) {
    const bw = Math.min(168, Math.ceil(estimateTextWidth(item.text, 9.8) + 16));
    const candidates = [
      { x: item.mid.x, y: item.mid.y },
      { x: item.mid.x, y: item.mid.y - 18 },
      { x: item.mid.x, y: item.mid.y + 18 },
      { x: item.mid.x, y: item.mid.y - 34 },
      { x: item.mid.x, y: item.mid.y + 34 },
      { x: item.mid.x, y: item.mid.y + 48 },
      { x: item.mid.x, y: item.mid.y - 48 },
      { x: item.mid.x + 28, y: item.mid.y - 18 },
      { x: item.mid.x - 28, y: item.mid.y + 18 },
    ];
    let chosen = candidates[0];
    for (const cand of candidates) {
      if (!overlapsNode(cand.x, cand.y, bw) && !overlapsPlaced(cand.x, cand.y, bw)) {
        chosen = cand;
        break;
      }
    }
    // Fallback if all touch a node: prefer one that at least doesn't collide with another badge
    if (overlapsPlaced(chosen.x, chosen.y, bw)) {
      for (const cand of candidates) {
        if (!overlapsPlaced(cand.x, cand.y, bw)) {
          chosen = cand;
          break;
        }
      }
    }
    const finalItem = { ...item, x: chosen.x, y: chosen.y, w: bw, h: bh };
    placed.push(finalItem);
  }
  return placed;
}

function formatLinkLabel(link) {
  const parts = [];
  if (link.bandwidth && link.bandwidth.trim()) parts.push(link.bandwidth.trim());
  if (link.vlan && link.vlan.trim()) {
    const v = link.vlan.trim();
    parts.push(/^vlan/i.test(v) ? v : `VLAN ${v}`);
  }
  if (link.label && link.label.trim()) parts.push(link.label.trim());
  return parts.join(' · ');
}

function deepClone(obj) {
  return JSON.parse(JSON.stringify(obj));
}

function normalizeContent(raw) {
  const src = raw && typeof raw === 'object' ? raw : {};
  const vp = src.viewport && typeof src.viewport === 'object' ? src.viewport : {};
  const groups = Array.isArray(src.groups)
    ? src.groups.map((g) => ({
        id: g.id || uid('grp'),
        title: typeof g.title === 'string' ? g.title : '新网段分组',
        subnet: typeof g.subnet === 'string' ? g.subnet : '',
        x: Number.isFinite(Number(g.x)) ? Number(g.x) : 80,
        y: Number.isFinite(Number(g.y)) ? Number(g.y) : 80,
        w: Math.max(180, Number.isFinite(Number(g.w)) ? Number(g.w) : 320),
        h: Math.max(120, Number.isFinite(Number(g.h)) ? Number(g.h) : 200),
        color: g.color || '#4B8B78',
      }))
    : [];

  const nodes = Array.isArray(src.nodes)
    ? src.nodes.map((n) => {
        const dt = DEVICE_MAP[n.deviceType] ? n.deviceType : 'router';
        return {
          id: n.id || uid('dev'),
          deviceType: dt,
          name: typeof n.name === 'string' ? n.name : DEVICE_MAP[dt].label,
          ip: typeof n.ip === 'string' ? n.ip : '',
          mac: typeof n.mac === 'string' ? n.mac : '',
          role: typeof n.role === 'string' ? n.role : '',
          status: ['online', 'warn', 'offline', 'none'].includes(n.status) ? n.status : 'online',
          notes: typeof n.notes === 'string' ? n.notes : '',
          x: Number.isFinite(Number(n.x)) ? Number(n.x) : 160,
          y: Number.isFinite(Number(n.y)) ? Number(n.y) : 160,
          color: n.color || DEVICE_MAP[dt].defaultColor,
        };
      })
    : [];

  const nodeIds = new Set(nodes.map((n) => n.id));
  const links = Array.isArray(src.links)
    ? src.links
        .filter((l) => l && nodeIds.has(l.from) && nodeIds.has(l.to) && l.from !== l.to)
        .map((l) => ({
          id: l.id || uid('lnk'),
          from: l.from,
          fromPort: ['top', 'right', 'bottom', 'left', 'auto'].includes(l.fromPort) ? l.fromPort : 'auto',
          to: l.to,
          toPort: ['top', 'right', 'bottom', 'left', 'auto'].includes(l.toPort) ? l.toPort : 'auto',
          style: l.style === 'curved' ? 'curved' : 'orthogonal',
          label: typeof l.label === 'string' ? l.label : '',
          vlan: typeof l.vlan === 'string' ? l.vlan : '',
          bandwidth: typeof l.bandwidth === 'string' ? l.bandwidth : '',
          dashed: Boolean(l.dashed),
          color: typeof l.color === 'string' ? l.color : '',
        }))
    : [];

  return {
    gridSnap: src.gridSnap !== undefined ? Boolean(src.gridSnap) : true,
    showGrid: src.showGrid !== undefined ? Boolean(src.showGrid) : true,
    viewport: {
      x: Number.isFinite(Number(vp.x)) ? Number(vp.x) : 0,
      y: Number.isFinite(Number(vp.y)) ? Number(vp.y) : 0,
      zoom: clamp(Number.isFinite(Number(vp.zoom)) ? Number(vp.zoom) : 1, MIN_ZOOM, MAX_ZOOM),
    },
    groups,
    nodes,
    links,
  };
}

// Port geometry helpers
function getPortNormal(port) {
  switch (port) {
    case 'top':    return { x: 0, y: -1 };
    case 'right':  return { x: 1, y: 0 };
    case 'bottom': return { x: 0, y: 1 };
    case 'left':   return { x: -1, y: 0 };
    default:       return { x: 1, y: 0 };
  }
}

function getPortPoint(node, port) {
  switch (port) {
    case 'top':    return { x: node.x + NODE_W / 2, y: node.y };
    case 'right':  return { x: node.x + NODE_W, y: node.y + NODE_H / 2 };
    case 'bottom': return { x: node.x + NODE_W / 2, y: node.y + NODE_H };
    case 'left':   return { x: node.x, y: node.y + NODE_H / 2 };
    default:       return { x: node.x + NODE_W / 2, y: node.y + NODE_H / 2 };
  }
}

function resolveAutoPorts(fromNode, fromPort, toNode, toPort) {
  const cx1 = fromNode.x + NODE_W / 2;
  const cy1 = fromNode.y + NODE_H / 2;
  const cx2 = toNode.x + NODE_W / 2;
  const cy2 = toNode.y + NODE_H / 2;
  const dx = cx2 - cx1;
  const dy = cy2 - cy1;

  let fp = fromPort;
  let tp = toPort;
  const horizontal = Math.abs(dx) * 0.72 >= Math.abs(dy);

  if (!fp || fp === 'auto') {
    fp = horizontal ? (dx >= 0 ? 'right' : 'left') : (dy >= 0 ? 'bottom' : 'top');
  }
  if (!tp || tp === 'auto') {
    tp = horizontal ? (dx >= 0 ? 'left' : 'right') : (dy >= 0 ? 'top' : 'bottom');
  }
  return { fp, tp };
}

function cleanOrthogonalPoints(rawPts) {
  const pts = [];
  for (const p of rawPts) {
    if (!pts.length || Math.hypot(p.x - pts[pts.length - 1].x, p.y - pts[pts.length - 1].y) > 0.5) {
      pts.push({ x: p.x, y: p.y });
    }
  }
  // Remove collinear intermediate points
  let changed = true;
  while (changed && pts.length > 2) {
    changed = false;
    for (let i = 1; i < pts.length - 1; i++) {
      const a = pts[i - 1];
      const b = pts[i];
      const c = pts[i + 1];
      const sameX = Math.abs(a.x - b.x) < 0.5 && Math.abs(b.x - c.x) < 0.5;
      const sameY = Math.abs(a.y - b.y) < 0.5 && Math.abs(b.y - c.y) < 0.5;
      if (sameX || sameY) {
        pts.splice(i, 1);
        changed = true;
        break;
      }
    }
  }
  return pts;
}

function buildOrthogonalWaypoints(p1, fp, p2, tp) {
  const n1 = getPortNormal(fp);
  const n2 = getPortNormal(tp);
  const pad = 26;
  const s1 = { x: p1.x + n1.x * pad, y: p1.y + n1.y * pad };
  const s2 = { x: p2.x + n2.x * pad, y: p2.y + n2.y * pad };

  const h1 = fp === 'left' || fp === 'right';
  const h2 = tp === 'left' || tp === 'right';

  let pts = [p1];

  if (h1 && h2) {
    // Both horizontal ports
    const facing = (fp === 'right' && tp === 'left' && p2.x - p1.x >= pad * 1.4) ||
                   (fp === 'left' && tp === 'right' && p1.x - p2.x >= pad * 1.4);
    if (facing) {
      const midX = (p1.x + p2.x) / 2;
      pts.push({ x: midX, y: p1.y }, { x: midX, y: p2.y });
    } else if (fp === tp) {
      const outerX = fp === 'right' ? Math.max(s1.x, s2.x) : Math.min(s1.x, s2.x);
      pts.push({ x: outerX, y: p1.y }, { x: outerX, y: p2.y });
    } else {
      const midY = Math.abs(p1.y - p2.y) < NODE_H + 16
        ? Math.min(p1.y, p2.y) - NODE_H * 0.75
        : (p1.y + p2.y) / 2;
      pts.push(s1, { x: s1.x, y: midY }, { x: s2.x, y: midY }, s2);
    }
  } else if (!h1 && !h2) {
    // Both vertical ports
    const facing = (fp === 'bottom' && tp === 'top' && p2.y - p1.y >= pad * 1.4) ||
                   (fp === 'top' && tp === 'bottom' && p1.y - p2.y >= pad * 1.4);
    if (facing) {
      const midY = (p1.y + p2.y) / 2;
      pts.push({ x: p1.x, y: midY }, { x: p2.x, y: midY });
    } else if (fp === tp) {
      const outerY = fp === 'bottom' ? Math.max(s1.y, s2.y) : Math.min(s1.y, s2.y);
      pts.push({ x: p1.x, y: outerY }, { x: p2.x, y: outerY });
    } else {
      const midX = Math.abs(p1.x - p2.x) < NODE_W + 16
        ? Math.max(p1.x, p2.x) + NODE_W * 0.65
        : (p1.x + p2.x) / 2;
      pts.push(s1, { x: midX, y: s1.y }, { x: midX, y: s2.y }, s2);
    }
  } else if (h1 && !h2) {
    // Horizontal start -> vertical end
    const canSimpleL = (p2.x - p1.x) * n1.x >= 18 && (p1.y - p2.y) * n2.y >= 18;
    if (canSimpleL) {
      pts.push({ x: p2.x, y: p1.y });
    } else {
      const midX = (s1.x + s2.x) / 2;
      const canTwoBend = (s2.y - p1.y) * n2.y <= 0;
      if ((s2.x - p1.x) * n1.x >= pad && canTwoBend) {
        pts.push({ x: s2.x, y: p1.y }, s2);
      } else {
        pts.push(s1, { x: s1.x, y: s2.y }, s2);
      }
      void midX;
    }
  } else {
    // Vertical start -> horizontal end
    const canSimpleL = (p2.y - p1.y) * n1.y >= 18 && (p1.x - p2.x) * n2.x >= 18;
    if (canSimpleL) {
      pts.push({ x: p1.x, y: p2.y });
    } else {
      if ((s2.y - p1.y) * n1.y >= pad && (s2.x - p1.x) * n2.x <= 0) {
        pts.push({ x: p1.x, y: s2.y }, s2);
      } else {
        pts.push(s1, { x: s2.x, y: s1.y }, s2);
      }
    }
  }

  pts.push(p2);
  return cleanOrthogonalPoints(pts);
}

function polylineToRoundedPath(pts, radius = CORNER_RADIUS) {
  if (!pts.length) return '';
  if (pts.length === 1) return `M ${pts[0].x} ${pts[0].y}`;
  if (pts.length === 2) return `M ${pts[0].x} ${pts[0].y} L ${pts[1].x} ${pts[1].y}`;

  let d = `M ${pts[0].x.toFixed(1)} ${pts[0].y.toFixed(1)}`;
  for (let i = 1; i < pts.length - 1; i++) {
    const prev = pts[i - 1];
    const curr = pts[i];
    const next = pts[i + 1];
    const v1x = curr.x - prev.x;
    const v1y = curr.y - prev.y;
    const v2x = next.x - curr.x;
    const v2y = next.y - curr.y;
    const len1 = Math.hypot(v1x, v1y);
    const len2 = Math.hypot(v2x, v2y);
    if (len1 < 0.1 || len2 < 0.1) continue;
    const r = Math.min(radius, len1 / 2, len2 / 2);
    const beforeX = curr.x - (v1x / len1) * r;
    const beforeY = curr.y - (v1y / len1) * r;
    const afterX = curr.x + (v2x / len2) * r;
    const afterY = curr.y + (v2y / len2) * r;
    d += ` L ${beforeX.toFixed(1)} ${beforeY.toFixed(1)} Q ${curr.x.toFixed(1)} ${curr.y.toFixed(1)} ${afterX.toFixed(1)} ${afterY.toFixed(1)}`;
  }
  const last = pts[pts.length - 1];
  d += ` L ${last.x.toFixed(1)} ${last.y.toFixed(1)}`;
  return d;
}

function polylineMidpoint(pts) {
  if (!pts.length) return { x: 0, y: 0 };
  if (pts.length === 1) return pts[0];
  let total = 0;
  const segs = [];
  for (let i = 0; i < pts.length - 1; i++) {
    const len = Math.hypot(pts[i + 1].x - pts[i].x, pts[i + 1].y - pts[i].y);
    segs.push({ a: pts[i], b: pts[i + 1], len });
    total += len;
  }
  if (total < 0.01) return pts[0];
  let half = total / 2;
  for (const s of segs) {
    if (half <= s.len || s === segs[segs.length - 1]) {
      const t = s.len > 0 ? clamp(half / s.len, 0, 1) : 0;
      return {
        x: s.a.x + (s.b.x - s.a.x) * t,
        y: s.a.y + (s.b.y - s.a.y) * t,
      };
    }
    half -= s.len;
  }
  return pts[Math.floor(pts.length / 2)];
}

function computeLinkGeometry(p1, fp, p2, tp, style) {
  if (style === 'curved') {
    const n1 = getPortNormal(fp);
    const n2 = getPortNormal(tp);
    const dist = Math.hypot(p2.x - p1.x, p2.y - p1.y);
    const ctrl = clamp(dist * 0.42, 42, 160);
    const c1 = { x: p1.x + n1.x * ctrl, y: p1.y + n1.y * ctrl };
    const c2 = { x: p2.x + n2.x * ctrl, y: p2.y + n2.y * ctrl };
    const d = `M ${p1.x.toFixed(1)} ${p1.y.toFixed(1)} C ${c1.x.toFixed(1)} ${c1.y.toFixed(1)} ${c2.x.toFixed(1)} ${c2.y.toFixed(1)} ${p2.x.toFixed(1)} ${p2.y.toFixed(1)}`;
    // Cubic Bezier midpoint at t = 0.5
    const mid = {
      x: 0.125 * p1.x + 0.375 * c1.x + 0.375 * c2.x + 0.125 * p2.x,
      y: 0.125 * p1.y + 0.375 * c1.y + 0.375 * c2.y + 0.125 * p2.y,
    };
    return { d, mid, p1, p2 };
  }
  const pts = buildOrthogonalWaypoints(p1, fp, p2, tp);
  const d = polylineToRoundedPath(pts, CORNER_RADIUS);
  const mid = polylineMidpoint(pts);
  return { d, mid, p1, p2 };
}

function extractSvgInner(svgMarkup) {
  const str = String(svgMarkup || '');
  const vbMatch = str.match(/viewBox\s*=\s*["']([^"']+)["']/i);
  const viewBox = vbMatch ? vbMatch[1] : '0 0 24 24';
  const openEnd = str.indexOf('>');
  const closeStart = str.lastIndexOf('</svg>');
  const inner = openEnd >= 0 && closeStart > openEnd ? str.slice(openEnd + 1, closeStart) : '';
  return { viewBox, inner };
}

// Main Editor Factory
export function createEditor(container, note, ctx = {}) {
  injectStyles();

  let theme = ctx.theme === 'dark' ? 'dark' : 'light';
  const state = normalizeContent(note?.content);
  const initialVpWasDefault =
    (!note?.content?.viewport ||
      (state.viewport.x === 0 && state.viewport.y === 0 && state.viewport.zoom === 1)) &&
    (state.nodes.length > 0 || state.groups.length > 0);

  let tool = 'select'; // 'select' | 'connect'
  let defaultLinkStyle = 'orthogonal'; // 'orthogonal' | 'curved'
  let dockCollapsed = false;
  let selection = null; // null | { kind: 'node'|'link'|'group', id: string }
  let pendingConnectFrom = null; // nodeId when clicking in Connect mode
  let spacePressed = false;
  let hasAutoFitted = false;
  let placeCascade = 0;
  let destroyed = false;

  // LAN Discovery Popover State
  const scanState = {
    open: false,
    scanning: false,
    cidrInput: '',
    error: '',
    pendingResult: null, // { cidr, gateway, deviceCount, topology }
  };

  function getRadarSvg() {
    try {
      const fromCtx = ctx?.icons?.ui?.('radar', 16);
      if (typeof fromCtx === 'string' && fromCtx.includes('<svg')) return fromCtx;
    } catch (_) {
      // fallback
    }
    return UI_SVGS.radar;
  }

  // Undo / Redo stacks storing serialized snapshots of { groups, nodes, links }
  const undoStack = [];
  const redoStack = [];
  let inspectorDirtyTimer = null;

  function getDeviceSvg(deviceType) {
    try {
      const fromCtx = ctx?.icons?.device?.(deviceType);
      if (typeof fromCtx === 'string' && fromCtx.includes('<svg')) return fromCtx;
    } catch (_) {
      // Fall back safely
    }
    return FALLBACK_DEVICE_SVGS[deviceType] || FALLBACK_DEVICE_SVGS.router;
  }

  function snapshotModel() {
    return JSON.stringify({
      groups: state.groups,
      nodes: state.nodes,
      links: state.links,
    });
  }

  function pushUndo(prevSnapshot) {
    const snap = prevSnapshot !== undefined ? prevSnapshot : snapshotModel();
    if (undoStack.length && undoStack[undoStack.length - 1] === snap) return;
    undoStack.push(snap);
    if (undoStack.length > MAX_HISTORY) undoStack.shift();
    redoStack.length = 0;
    updateToolbarUI();
  }

  function emitChange() {
    if (typeof ctx.onChange === 'function') {
      ctx.onChange(getContent());
    }
  }

  function getContent() {
    return deepClone({
      gridSnap: state.gridSnap,
      showGrid: state.showGrid,
      viewport: {
        x: Math.round(state.viewport.x * 100) / 100,
        y: Math.round(state.viewport.y * 100) / 100,
        zoom: Math.round(state.viewport.zoom * 1000) / 1000,
      },
      groups: state.groups,
      nodes: state.nodes,
      links: state.links,
    });
  }

  // Build Root DOM
  container.innerHTML = '';
  const root = document.createElement('div');
  root.className = 'rn-topo-root';
  root.dataset.theme = theme;
  root.tabIndex = 0;

  root.innerHTML = `
    <div class="rn-topo-stage ${state.showGrid ? 'is-grid' : ''}">
      <div class="rn-topo-world">
        <div class="rn-topo-groups-layer"></div>
        <svg class="rn-topo-links-svg" xmlns="http://www.w3.org/2000/svg">
          <g class="rn-topo-links-group"></g>
          <g class="rn-topo-guides-group"></g>
          <path class="rn-topo-link-preview" d="" style="display:none"></path>
        </svg>
        <div class="rn-topo-labels-layer"></div>
        <div class="rn-topo-nodes-layer"></div>
      </div>
      <div class="rn-topo-empty" style="display:none">
        <div class="rn-topo-empty-title">开始绘制设备与网络拓扑</div>
      </div>
    </div>

    <aside class="rn-topo-dock" aria-label="设备与子网工具坞">
      <button type="button" class="rn-topo-dock-toggle" title="收折/展开设备坞">${UI_SVGS.chevronLeft}</button>
      <div class="rn-topo-dock-sep"></div>
      <div class="rn-topo-dock-list"></div>
    </aside>

    <div class="rn-topo-toolbar" role="toolbar" aria-label="拓扑画布工具栏">
      <button type="button" class="rn-topo-tool-btn" data-tool="select" title="选择与移动 (V)">${UI_SVGS.select}</button>
      <button type="button" class="rn-topo-tool-btn" data-tool="connect" title="连线模式 (C)">${UI_SVGS.connect}</button>
      <button type="button" class="rn-topo-tool-btn" data-action="add-group" title="添加子网分组框 (G)">${UI_SVGS.subnet}</button>
      <div class="rn-topo-tool-sep"></div>
      <button type="button" class="rn-topo-tool-btn" data-action="toggle-style" title="切换连线样式：折线 / 曲线">${UI_SVGS.ortho}<span>折线</span></button>
      <button type="button" class="rn-topo-tool-btn" data-action="toggle-snap" title="网格吸附">${UI_SVGS.snap}</button>
      <button type="button" class="rn-topo-tool-btn" data-action="auto-tidy" title="自动整理对齐并居中">${UI_SVGS.tidy}</button>
      <button type="button" class="rn-topo-tool-btn" data-action="lan-scan" title="局域网扫描">${getRadarSvg()}<span>局域网扫描</span></button>
      <div class="rn-topo-tool-sep"></div>
      <button type="button" class="rn-topo-tool-btn" data-action="undo" title="${IS_MAC ? '撤销 (⌘Z)' : '撤销 (Ctrl+Z)'}">${UI_SVGS.undo}</button>
      <button type="button" class="rn-topo-tool-btn" data-action="redo" title="${IS_MAC ? '重做 (⇧⌘Z)' : '重做 (Ctrl+Y)'}">${UI_SVGS.redo}</button>
      <button type="button" class="rn-topo-tool-btn is-danger" data-action="delete" title="${IS_MAC ? '删除选中项 (⌫)' : '删除选中项 (Delete)'}">${UI_SVGS.trash}</button>
    </div>

    <div class="rn-topo-viewport-pill" aria-label="画布视图控制">
      <button type="button" class="rn-topo-vp-btn" data-vp="zoom-out" title="缩小">−</button>
      <button type="button" class="rn-topo-vp-btn rn-topo-vp-zoom" data-vp="zoom-reset" title="重置为 100%">100%</button>
      <button type="button" class="rn-topo-vp-btn" data-vp="zoom-in" title="放大">+</button>
      <button type="button" class="rn-topo-vp-btn" data-vp="fit" title="居中适配画布">${UI_SVGS.fit}</button>
      <button type="button" class="rn-topo-vp-btn" data-vp="grid" title="显示/隐藏点阵网格">${UI_SVGS.grid}</button>
    </div>

    <div class="rn-topo-scan-popover" aria-label="局域网扫描"></div>

    <aside class="rn-topo-inspector" aria-label="属性检查器"></aside>
  `;
  container.appendChild(root);

  const stageEl = root.querySelector('.rn-topo-stage');
  const worldEl = root.querySelector('.rn-topo-world');
  const groupsLayerEl = root.querySelector('.rn-topo-groups-layer');
  const linksGroupEl = root.querySelector('.rn-topo-links-group');
  const guidesGroupEl = root.querySelector('.rn-topo-guides-group');
  const previewPathEl = root.querySelector('.rn-topo-link-preview');
  const labelsLayerEl = root.querySelector('.rn-topo-labels-layer');
  const nodesLayerEl = root.querySelector('.rn-topo-nodes-layer');
  const emptyEl = root.querySelector('.rn-topo-empty');
  const dockEl = root.querySelector('.rn-topo-dock');
  const dockToggleEl = root.querySelector('.rn-topo-dock-toggle');
  const dockListEl = root.querySelector('.rn-topo-dock-list');
  const toolbarEl = root.querySelector('.rn-topo-toolbar');
  const vpPillEl = root.querySelector('.rn-topo-viewport-pill');
  const scanPopoverEl = root.querySelector('.rn-topo-scan-popover');
  const inspectorEl = root.querySelector('.rn-topo-inspector');

  // Populate left device dock
  function buildDock() {
    dockListEl.innerHTML = '';
    for (const dev of DEVICE_TYPES) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'rn-topo-dock-item';
      btn.dataset.kind = 'device';
      btn.dataset.deviceType = dev.type;
      btn.title = `${dev.label} · 点击或拖拽添加`;
      btn.innerHTML = getDeviceSvg(dev.type);
      dockListEl.appendChild(btn);
    }
    const sep = document.createElement('div');
    sep.className = 'rn-topo-dock-sep';
    dockListEl.appendChild(sep);

    const grpBtn = document.createElement('button');
    grpBtn.type = 'button';
    grpBtn.className = 'rn-topo-dock-item';
    grpBtn.dataset.kind = 'group';
    grpBtn.title = '子网分组框 · 点击或拖拽添加';
    grpBtn.innerHTML = UI_SVGS.subnet;
    dockListEl.appendChild(grpBtn);
  }
  buildDock();

  // Viewport transform
  function applyViewport() {
    const { x, y, zoom } = state.viewport;
    worldEl.style.transform = `translate3d(${x}px, ${y}px, 0) scale(${zoom})`;
    stageEl.classList.toggle('is-grid', state.showGrid);
    if (state.showGrid) {
      const step = GRID_SIZE * zoom;
      const visualStep = step < 8 ? step * 2 : step;
      stageEl.style.backgroundSize = `${visualStep}px ${visualStep}px`;
      stageEl.style.backgroundPosition = `${x}px ${y}px`;
    }
    const zoomBtn = vpPillEl.querySelector('[data-vp="zoom-reset"]');
    if (zoomBtn) zoomBtn.textContent = `${Math.round(zoom * 100)}%`;
    const gridBtn = vpPillEl.querySelector('[data-vp="grid"]');
    if (gridBtn) gridBtn.classList.toggle('is-active', state.showGrid);
  }

  function screenToWorld(clientX, clientY) {
    const rect = stageEl.getBoundingClientRect();
    return {
      x: (clientX - rect.left - state.viewport.x) / state.viewport.zoom,
      y: (clientY - rect.top - state.viewport.y) / state.viewport.zoom,
    };
  }

  function getViewportCenterWorld() {
    const rect = stageEl.getBoundingClientRect();
    const cx = (rect.width / 2 - state.viewport.x) / state.viewport.zoom;
    const cy = (rect.height / 2 - state.viewport.y) / state.viewport.zoom;
    return { x: cx, y: cy };
  }

  // Rendering helpers
  function getNodeById(id) {
    return state.nodes.find((n) => n.id === id) || null;
  }
  function getGroupById(id) {
    return state.groups.find((g) => g.id === id) || null;
  }
  function getLinkById(id) {
    return state.links.find((l) => l.id === id) || null;
  }

  function renderGroups() {
    const isDark = theme === 'dark';
    groupsLayerEl.innerHTML = '';
    for (const g of state.groups) {
      const el = document.createElement('div');
      el.className = 'rn-topo-group';
      if (selection?.kind === 'group' && selection.id === g.id) {
        el.classList.add('is-selected');
      }
      el.dataset.groupId = g.id;
      const col = adaptColor(g.color || '#4B8B78', isDark);
      el.style.left = `${g.x}px`;
      el.style.top = `${g.y}px`;
      el.style.width = `${g.w}px`;
      el.style.height = `${g.h}px`;
      el.style.setProperty('--group-color', col);
      el.style.setProperty('--group-border', hexToRgba(col, isDark ? 0.52 : 0.45));
      el.style.setProperty('--group-bg', hexToRgba(col, isDark ? 0.11 : 0.065));
      el.style.setProperty('--group-ring', hexToRgba(col, 0.18));

      el.innerHTML = `
        <div class="rn-topo-group-header">
          <span class="rn-topo-group-title">${escapeHtml(g.title || '子网分组')}</span>
          ${g.subnet ? `<span class="rn-topo-group-cidr">${escapeHtml(g.subnet)}</span>` : ''}
        </div>
        <div class="rn-topo-group-resize" title="拖拽调整大小"></div>
      `;
      groupsLayerEl.appendChild(el);
    }
  }

  function renderNodes() {
    const isDark = theme === 'dark';
    nodesLayerEl.innerHTML = '';
    for (const n of state.nodes) {
      const el = document.createElement('div');
      el.className = 'rn-topo-node';
      if (selection?.kind === 'node' && selection.id === n.id) el.classList.add('is-selected');
      if (pendingConnectFrom === n.id) el.classList.add('is-connect-source');
      el.dataset.nodeId = n.id;
      el.style.left = `${n.x}px`;
      el.style.top = `${n.y}px`;

      const col = adaptColor(n.color || DEVICE_MAP[n.deviceType]?.defaultColor || '#4B8B78', isDark);
      el.style.setProperty('--node-color', col);
      el.style.setProperty('--node-tint', hexToRgba(col, isDark ? 0.18 : 0.12));

      const statusCol = getStatusColor(n.status, isDark);
      const subtitle = n.ip?.trim() ? n.ip.trim() : (n.role?.trim() || DEVICE_MAP[n.deviceType]?.label || '');
      const isRoleSub = !n.ip?.trim();

      el.innerHTML = `
        <div class="rn-topo-node-icon">${getDeviceSvg(n.deviceType)}</div>
        <div class="rn-topo-node-info">
          <div class="rn-topo-node-name" title="${escapeHtml(n.name)}">${escapeHtml(n.name || '未命名设备')}</div>
          <div class="rn-topo-node-sub ${isRoleSub ? 'is-role' : ''}" title="${escapeHtml(subtitle)}">${escapeHtml(subtitle)}</div>
        </div>
        ${statusCol ? `<span class="rn-topo-node-status" style="background:${statusCol}" title="${STATUS_OPTIONS.find((s) => s.value === n.status)?.label || ''}"></span>` : ''}
        <div class="rn-topo-port" data-port="top" data-node-id="${n.id}" title="拖拽连线"></div>
        <div class="rn-topo-port" data-port="right" data-node-id="${n.id}" title="拖拽连线"></div>
        <div class="rn-topo-port" data-port="bottom" data-node-id="${n.id}" title="拖拽连线"></div>
        <div class="rn-topo-port" data-port="left" data-node-id="${n.id}" title="拖拽连线"></div>
      `;
      nodesLayerEl.appendChild(el);
    }
  }

  function renderLinks() {
    const isDark = theme === 'dark';
    const svgNS = 'http://www.w3.org/2000/svg';
    linksGroupEl.innerHTML = '';
    labelsLayerEl.innerHTML = '';

    const defaultStroke = isDark ? '#7B9489' : '#7B8F86';
    const accentStroke = isDark ? '#6BB39B' : '#4B8B78';
    const rawBadges = [];

    for (const l of state.links) {
      const fromNode = getNodeById(l.from);
      const toNode = getNodeById(l.to);
      if (!fromNode || !toNode) continue;

      const { fp, tp } = resolveAutoPorts(fromNode, l.fromPort, toNode, l.toPort);
      const p1 = getPortPoint(fromNode, fp);
      const p2 = getPortPoint(toNode, tp);
      const geom = computeLinkGeometry(p1, fp, p2, tp, l.style);

      const isSelected = selection?.kind === 'link' && selection.id === l.id;
      const strokeColor = l.color
        ? adaptColor(l.color, isDark)
        : (isSelected ? accentStroke : defaultStroke);

      const g = document.createElementNS(svgNS, 'g');
      g.setAttribute('class', `rn-topo-link-group${isSelected ? ' is-selected' : ''}`);
      g.dataset.linkId = l.id;

      const glow = document.createElementNS(svgNS, 'path');
      glow.setAttribute('class', 'rn-topo-link-glow');
      glow.setAttribute('d', geom.d);
      glow.setAttribute('stroke', strokeColor);

      const hit = document.createElementNS(svgNS, 'path');
      hit.setAttribute('class', 'rn-topo-link-hit');
      hit.setAttribute('d', geom.d);
      hit.dataset.linkId = l.id;

      const path = document.createElementNS(svgNS, 'path');
      path.setAttribute('class', 'rn-topo-link-path');
      path.setAttribute('d', geom.d);
      path.setAttribute('stroke', strokeColor);
      if (l.dashed) {
        path.setAttribute('stroke-dasharray', '6 5');
      }

      const c1 = document.createElementNS(svgNS, 'circle');
      c1.setAttribute('cx', p1.x.toFixed(1));
      c1.setAttribute('cy', p1.y.toFixed(1));
      c1.setAttribute('r', '3.2');
      c1.setAttribute('fill', strokeColor);

      const c2 = document.createElementNS(svgNS, 'circle');
      c2.setAttribute('cx', p2.x.toFixed(1));
      c2.setAttribute('cy', p2.y.toFixed(1));
      c2.setAttribute('r', '3.2');
      c2.setAttribute('fill', strokeColor);

      g.appendChild(glow);
      g.appendChild(hit);
      g.appendChild(path);
      g.appendChild(c1);
      g.appendChild(c2);
      linksGroupEl.appendChild(g);

      const labelText = formatLinkLabel(l);
      if (labelText) {
        rawBadges.push({ id: l.id, text: labelText, mid: geom.mid, isSelected });
      }
    }

    const placedBadges = resolveBadgePlacements(rawBadges, state.nodes);
    for (const b of placedBadges) {
      const badge = document.createElement('div');
      badge.className = `rn-topo-link-badge${b.isSelected ? ' is-selected' : ''}`;
      badge.dataset.linkId = b.id;
      badge.style.left = `${b.x}px`;
      badge.style.top = `${b.y}px`;
      badge.textContent = b.text;
      badge.title = b.text;
      labelsLayerEl.appendChild(badge);
    }
  }

  function renderEmptyState() {
    emptyEl.style.display = state.nodes.length === 0 && state.groups.length === 0 ? 'block' : 'none';
  }

  function updateToolbarUI() {
    toolbarEl.querySelectorAll('[data-tool]').forEach((btn) => {
      btn.classList.toggle('is-active', btn.dataset.tool === tool);
    });
    stageEl.classList.toggle('is-connect-mode', tool === 'connect');

    const styleBtn = toolbarEl.querySelector('[data-action="toggle-style"]');
    if (styleBtn) {
      const selLink = selection?.kind === 'link' ? getLinkById(selection.id) : null;
      const activeStyle = selLink ? selLink.style : defaultLinkStyle;
      styleBtn.innerHTML = activeStyle === 'curved'
        ? `${UI_SVGS.curved}<span>曲线</span>`
        : `${UI_SVGS.ortho}<span>折线</span>`;
      styleBtn.classList.toggle('is-active', activeStyle === 'curved');
    }

    const snapBtn = toolbarEl.querySelector('[data-action="toggle-snap"]');
    if (snapBtn) snapBtn.classList.toggle('is-active', state.gridSnap);

    const undoBtn = toolbarEl.querySelector('[data-action="undo"]');
    if (undoBtn) undoBtn.disabled = undoStack.length === 0;

    const redoBtn = toolbarEl.querySelector('[data-action="redo"]');
    if (redoBtn) redoBtn.disabled = redoStack.length === 0;

    const delBtn = toolbarEl.querySelector('[data-action="delete"]');
    if (delBtn) delBtn.disabled = !selection;

    const scanBtn = toolbarEl.querySelector('[data-action="lan-scan"]');
    if (scanBtn) {
      scanBtn.classList.toggle('is-active', scanState.open || scanState.scanning);
      scanBtn.innerHTML = scanState.scanning
        ? `<span class="rn-topo-pulse-dot"></span><span>扫描中…</span>`
        : `${getRadarSvg()}<span>局域网扫描</span>`;
    }
  }

  function renderAll() {
    renderGroups();
    renderLinks();
    renderNodes();
    renderEmptyState();
    applyViewport();
    updateToolbarUI();
  }

  // Alignment Guides
  function clearGuides() {
    guidesGroupEl.innerHTML = '';
  }

  function computeSnapAndGuides(draggedNode, rawX, rawY) {
    let x = snapVal(rawX, state.gridSnap);
    let y = snapVal(rawY, state.gridSnap);
    const guides = [];
    const threshold = 7;

    const cx = x + NODE_W / 2;
    const cy = y + NODE_H / 2;
    let bestDx = threshold + 1;
    let bestDy = threshold + 1;
    let snapTargetX = null;
    let snapTargetY = null;

    for (const other of state.nodes) {
      if (other.id === draggedNode.id) continue;
      const ocx = other.x + NODE_W / 2;
      const ocy = other.y + NODE_H / 2;

      const dcx = Math.abs(cx - ocx);
      if (dcx <= threshold && dcx < bestDx) {
        bestDx = dcx;
        snapTargetX = { target: ocx, other };
      }
      const dcy = Math.abs(cy - ocy);
      if (dcy <= threshold && dcy < bestDy) {
        bestDy = dcy;
        snapTargetY = { target: ocy, other };
      }
    }

    if (snapTargetX) {
      x = snapTargetX.target - NODE_W / 2;
      const minY = Math.min(y, snapTargetX.other.y) - 24;
      const maxY = Math.max(y + NODE_H, snapTargetX.other.y + NODE_H) + 24;
      guides.push({ x1: snapTargetX.target, y1: minY, x2: snapTargetX.target, y2: maxY });
    }
    if (snapTargetY) {
      y = snapTargetY.target - NODE_H / 2;
      const minX = Math.min(x, snapTargetY.other.x) - 24;
      const maxX = Math.max(x + NODE_W, snapTargetY.other.x + NODE_W) + 24;
      guides.push({ x1: minX, y1: snapTargetY.target, x2: maxX, y2: snapTargetY.target });
    }

    const svgNS = 'http://www.w3.org/2000/svg';
    guidesGroupEl.innerHTML = '';
    for (const gd of guides) {
      const line = document.createElementNS(svgNS, 'line');
      line.setAttribute('class', 'rn-topo-guide-line');
      line.setAttribute('x1', gd.x1);
      line.setAttribute('y1', gd.y1);
      line.setAttribute('x2', gd.x2);
      line.setAttribute('y2', gd.y2);
      guidesGroupEl.appendChild(line);
    }

    return { x, y };
  }

  // Right Slide-Out Property Inspector
  function setSelection(nextSel, focusFirstInput = false) {
    selection = nextSel;
    if (!nextSel) pendingConnectFrom = null;
    renderGroups();
    renderLinks();
    renderNodes();
    updateToolbarUI();
    renderInspector(focusFirstInput);
  }

  function renderInspector(focusFirstInput = false) {
    if (!selection) {
      inspectorEl.classList.remove('is-open');
      return;
    }

    const isDark = theme === 'dark';

    if (selection.kind === 'node') {
      const node = getNodeById(selection.id);
      if (!node) {
        selection = null;
        inspectorEl.classList.remove('is-open');
        return;
      }

      const typeOptionsHtml = DEVICE_TYPES.map(
        (d) => `<option value="${d.type}" ${d.type === node.deviceType ? 'selected' : ''}>${escapeHtml(d.label)}</option>`
      ).join('');

      const statusBtnsHtml = STATUS_OPTIONS.map((s) => {
        const dot = s.value !== 'none'
          ? `<span class="rn-topo-status-dot-sm" style="background:${isDark ? s.dark : s.light}"></span>`
          : '';
        return `<button type="button" class="rn-topo-seg-btn ${node.status === s.value ? 'is-active' : ''}" data-status="${s.value}">${dot}${s.label}</button>`;
      }).join('');

      const swatchesHtml = PALETTE.map(
        (c) => `<button type="button" class="rn-topo-swatch ${(node.color || '').toUpperCase() === c.hex.toUpperCase() ? 'is-active' : ''}" data-color="${c.hex}" title="${c.name}" style="background:${adaptColor(c.hex, isDark)}"></button>`
      ).join('');

      inspectorEl.innerHTML = `
        <div class="rn-topo-insp-head">
          <div class="rn-topo-insp-title">${getDeviceSvg(node.deviceType)}<span>设备属性</span></div>
          <button type="button" class="rn-topo-insp-close" title="关闭面板">${UI_SVGS.close}</button>
        </div>
        <div class="rn-topo-insp-body">
          <div class="rn-topo-field">
            <label class="rn-topo-label">设备名称</label>
            <input type="text" class="rn-topo-input" data-field="name" value="${escapeHtml(node.name)}" placeholder="例如：主路由 / NAS" />
          </div>
          <div class="rn-topo-field">
            <label class="rn-topo-label">设备类型</label>
            <select class="rn-topo-select" data-field="deviceType">${typeOptionsHtml}</select>
          </div>
          <div class="rn-topo-field-row">
            <div class="rn-topo-field">
              <label class="rn-topo-label">IP 地址</label>
              <input type="text" class="rn-topo-input is-mono" data-field="ip" value="${escapeHtml(node.ip)}" placeholder="192.168.1.1" />
            </div>
            <div class="rn-topo-field">
              <label class="rn-topo-label">角色 / 用途</label>
              <input type="text" class="rn-topo-input" data-field="role" value="${escapeHtml(node.role)}" placeholder="网关 / DHCP" />
            </div>
          </div>
          <div class="rn-topo-field">
            <label class="rn-topo-label">MAC 地址</label>
            <input type="text" class="rn-topo-input is-mono" data-field="mac" value="${escapeHtml(node.mac)}" placeholder="AA:BB:CC:DD:EE:FF" />
          </div>
          <div class="rn-topo-field">
            <label class="rn-topo-label">运行状态</label>
            <div class="rn-topo-seg">${statusBtnsHtml}</div>
          </div>
          <div class="rn-topo-field">
            <label class="rn-topo-label">标识色</label>
            <div class="rn-topo-swatches">${swatchesHtml}</div>
          </div>
          <div class="rn-topo-field">
            <label class="rn-topo-label">备注</label>
            <textarea class="rn-topo-textarea" data-field="notes" placeholder="端口分配、登录说明、配置备注...">${escapeHtml(node.notes)}</textarea>
          </div>
          <button type="button" class="rn-topo-del-btn" data-insp-delete>${UI_SVGS.trash}<span>删除此设备</span></button>
        </div>
      `;
      inspectorEl.classList.add('is-open');
      bindNodeInspectorEvents(node);
    } else if (selection.kind === 'link') {
      const link = getLinkById(selection.id);
      if (!link) {
        selection = null;
        inspectorEl.classList.remove('is-open');
        return;
      }
      const fromNode = getNodeById(link.from);
      const toNode = getNodeById(link.to);

      const swatchesHtml =
        `<button type="button" class="rn-topo-swatch is-default ${!link.color ? 'is-active' : ''}" data-color="" title="默认柔灰"></button>` +
        PALETTE.map(
          (c) => `<button type="button" class="rn-topo-swatch ${(link.color || '').toUpperCase() === c.hex.toUpperCase() ? 'is-active' : ''}" data-color="${c.hex}" title="${c.name}" style="background:${adaptColor(c.hex, isDark)}"></button>`
        ).join('');

      inspectorEl.innerHTML = `
        <div class="rn-topo-insp-head">
          <div class="rn-topo-insp-title">${UI_SVGS.connect}<span>连线属性</span></div>
          <button type="button" class="rn-topo-insp-close" title="关闭面板">${UI_SVGS.close}</button>
        </div>
        <div class="rn-topo-insp-body">
          <div class="rn-topo-endpoints">
            <span class="rn-topo-endpoints-text" title="${escapeHtml(`${fromNode?.name || '?'} → ${toNode?.name || '?'}`)}">${escapeHtml(fromNode?.name || '?')} → ${escapeHtml(toNode?.name || '?')}</span>
            <button type="button" class="rn-topo-swap-btn" data-swap-link title="反转连线方向">${UI_SVGS.swap}</button>
          </div>
          <div class="rn-topo-field">
            <label class="rn-topo-label">标签说明</label>
            <input type="text" class="rn-topo-input" data-field="label" value="${escapeHtml(link.label)}" placeholder="例如：Trunk / 光纤上联" />
          </div>
          <div class="rn-topo-field-row">
            <div class="rn-topo-field">
              <label class="rn-topo-label">带宽速率</label>
              <input type="text" class="rn-topo-input is-mono" data-field="bandwidth" value="${escapeHtml(link.bandwidth)}" placeholder="2.5G / 10G" />
            </div>
            <div class="rn-topo-field">
              <label class="rn-topo-label">VLAN</label>
              <input type="text" class="rn-topo-input is-mono" data-field="vlan" value="${escapeHtml(link.vlan)}" placeholder="VLAN 10" />
            </div>
          </div>
          <div class="rn-topo-field">
            <label class="rn-topo-label">路由线型</label>
            <div class="rn-topo-seg is-two">
              <button type="button" class="rn-topo-seg-btn ${link.style === 'orthogonal' ? 'is-active' : ''}" data-link-style="orthogonal">折线</button>
              <button type="button" class="rn-topo-seg-btn ${link.style === 'curved' ? 'is-active' : ''}" data-link-style="curved">曲线</button>
            </div>
          </div>
          <div class="rn-topo-toggle-row">
            <span class="rn-topo-label">虚线连接</span>
            <button type="button" class="rn-topo-switch ${link.dashed ? 'is-on' : ''}" data-toggle-dashed role="switch" aria-checked="${link.dashed}"></button>
          </div>
          <div class="rn-topo-field">
            <label class="rn-topo-label">连线颜色</label>
            <div class="rn-topo-swatches">${swatchesHtml}</div>
          </div>
          <button type="button" class="rn-topo-del-btn" data-insp-delete>${UI_SVGS.trash}<span>删除此连线</span></button>
        </div>
      `;
      inspectorEl.classList.add('is-open');
      bindLinkInspectorEvents(link);
    } else if (selection.kind === 'group') {
      const grp = getGroupById(selection.id);
      if (!grp) {
        selection = null;
        inspectorEl.classList.remove('is-open');
        return;
      }

      const swatchesHtml = PALETTE.map(
        (c) => `<button type="button" class="rn-topo-swatch ${(grp.color || '').toUpperCase() === c.hex.toUpperCase() ? 'is-active' : ''}" data-color="${c.hex}" title="${c.name}" style="background:${adaptColor(c.hex, isDark)}"></button>`
      ).join('');

      inspectorEl.innerHTML = `
        <div class="rn-topo-insp-head">
          <div class="rn-topo-insp-title">${UI_SVGS.subnet}<span>子网 / VLAN 分组</span></div>
          <button type="button" class="rn-topo-insp-close" title="关闭面板">${UI_SVGS.close}</button>
        </div>
        <div class="rn-topo-insp-body">
          <div class="rn-topo-field">
            <label class="rn-topo-label">分组名称</label>
            <input type="text" class="rn-topo-input" data-field="title" value="${escapeHtml(grp.title)}" placeholder="例如：核心管理网段" />
          </div>
          <div class="rn-topo-field">
            <label class="rn-topo-label">子网网段</label>
            <input type="text" class="rn-topo-input is-mono" data-field="subnet" value="${escapeHtml(grp.subnet)}" placeholder="192.168.10.0/24" />
          </div>
          <div class="rn-topo-field">
            <label class="rn-topo-label">容器色系</label>
            <div class="rn-topo-swatches">${swatchesHtml}</div>
          </div>
          <button type="button" class="rn-topo-del-btn" data-insp-delete>${UI_SVGS.trash}<span>删除分组框</span></button>
        </div>
      `;
      inspectorEl.classList.add('is-open');
      bindGroupInspectorEvents(grp);
    }

    if (focusFirstInput) {
      const firstInput = inspectorEl.querySelector('input[type="text"]');
      if (firstInput) {
        requestAnimationFrame(() => {
          if (destroyed) return;
          firstInput.focus();
          firstInput.select();
        });
      }
    }
  }

  function scheduleInspectorUndoSnapshot(beforeSnap) {
    if (!inspectorDirtyTimer) {
      pushUndo(beforeSnap);
    }
    clearTimeout(inspectorDirtyTimer);
    inspectorDirtyTimer = setTimeout(() => {
      inspectorDirtyTimer = null;
    }, 600);
  }

  function bindCommonInspectorEvents() {
    inspectorEl.querySelector('.rn-topo-insp-close')?.addEventListener('click', () => {
      setSelection(null);
    });
    inspectorEl.querySelector('[data-insp-delete]')?.addEventListener('click', () => {
      deleteSelected();
    });
  }

  function bindNodeInspectorEvents(node) {
    bindCommonInspectorEvents();
    inspectorEl.querySelectorAll('[data-field]').forEach((input) => {
      const field = input.dataset.field;
      const evt = input.tagName === 'SELECT' ? 'change' : 'input';
      input.addEventListener(evt, () => {
        const before = snapshotModel();
        node[field] = input.value;
        scheduleInspectorUndoSnapshot(before);
        renderNodes();
        if (field === 'deviceType') {
          const headTitle = inspectorEl.querySelector('.rn-topo-insp-title');
          if (headTitle) headTitle.innerHTML = `${getDeviceSvg(node.deviceType)}<span>设备属性</span>`;
        }
        emitChange();
      });
    });

    inspectorEl.querySelectorAll('[data-status]').forEach((btn) => {
      btn.addEventListener('click', () => {
        pushUndo();
        node.status = btn.dataset.status;
        renderNodes();
        renderInspector();
        emitChange();
      });
    });

    inspectorEl.querySelectorAll('[data-color]').forEach((btn) => {
      btn.addEventListener('click', () => {
        pushUndo();
        node.color = btn.dataset.color;
        renderNodes();
        renderInspector();
        emitChange();
      });
    });
  }

  function bindLinkInspectorEvents(link) {
    bindCommonInspectorEvents();
    inspectorEl.querySelectorAll('[data-field]').forEach((input) => {
      const field = input.dataset.field;
      input.addEventListener('input', () => {
        const before = snapshotModel();
        link[field] = input.value;
        scheduleInspectorUndoSnapshot(before);
        renderLinks();
        emitChange();
      });
    });

    inspectorEl.querySelectorAll('[data-link-style]').forEach((btn) => {
      btn.addEventListener('click', () => {
        pushUndo();
        link.style = btn.dataset.linkStyle;
        defaultLinkStyle = link.style;
        renderLinks();
        updateToolbarUI();
        renderInspector();
        emitChange();
      });
    });

    inspectorEl.querySelector('[data-toggle-dashed]')?.addEventListener('click', () => {
      pushUndo();
      link.dashed = !link.dashed;
      renderLinks();
      renderInspector();
      emitChange();
    });

    inspectorEl.querySelector('[data-swap-link]')?.addEventListener('click', () => {
      pushUndo();
      [link.from, link.to] = [link.to, link.from];
      [link.fromPort, link.toPort] = [link.toPort, link.fromPort];
      renderLinks();
      renderInspector();
      emitChange();
    });

    inspectorEl.querySelectorAll('[data-color]').forEach((btn) => {
      btn.addEventListener('click', () => {
        pushUndo();
        link.color = btn.dataset.color;
        renderLinks();
        renderInspector();
        emitChange();
      });
    });
  }

  function bindGroupInspectorEvents(grp) {
    bindCommonInspectorEvents();
    inspectorEl.querySelectorAll('[data-field]').forEach((input) => {
      const field = input.dataset.field;
      input.addEventListener('input', () => {
        const before = snapshotModel();
        grp[field] = input.value;
        scheduleInspectorUndoSnapshot(before);
        renderGroups();
        emitChange();
      });
    });

    inspectorEl.querySelectorAll('[data-color]').forEach((btn) => {
      btn.addEventListener('click', () => {
        pushUndo();
        grp.color = btn.dataset.color;
        renderGroups();
        renderInspector();
        emitChange();
      });
    });
  }

  // Model Mutations
  function addDeviceAt(deviceType, wx, wy) {
    const meta = DEVICE_MAP[deviceType] || DEVICE_TYPES[0];
    pushUndo();
    const count = state.nodes.filter((n) => n.deviceType === meta.type).length + 1;
    const node = {
      id: uid('dev'),
      deviceType: meta.type,
      name: count === 1 ? meta.label : `${meta.label} ${count}`,
      ip: '',
      mac: '',
      role: meta.defaultRole,
      status: 'online',
      notes: '',
      x: snapVal(wx - NODE_W / 2, state.gridSnap),
      y: snapVal(wy - NODE_H / 2, state.gridSnap),
      color: meta.defaultColor,
    };
    state.nodes.push(node);
    renderEmptyState();
    setSelection({ kind: 'node', id: node.id }, false);
    emitChange();
    return node;
  }

  function addGroupAt(wx, wy) {
    pushUndo();
    const count = state.groups.length + 1;
    const w = 352;
    const h = 224;
    const grp = {
      id: uid('grp'),
      title: `网段分组 ${count}`,
      subnet: `192.168.${10 * count}.0/24`,
      x: snapVal(wx - w / 2, state.gridSnap),
      y: snapVal(wy - h / 2, state.gridSnap),
      w,
      h,
      color: PALETTE[(count - 1) % 6].hex,
    };
    state.groups.push(grp);
    renderEmptyState();
    setSelection({ kind: 'group', id: grp.id }, false);
    emitChange();
    return grp;
  }

  function addLink(fromId, fromPort, toId, toPort) {
    if (!fromId || !toId || fromId === toId) return null;
    pushUndo();
    const link = {
      id: uid('lnk'),
      from: fromId,
      fromPort: fromPort || 'auto',
      to: toId,
      toPort: toPort || 'auto',
      style: defaultLinkStyle,
      label: '',
      vlan: '',
      bandwidth: '',
      dashed: false,
      color: '',
    };
    state.links.push(link);
    setSelection({ kind: 'link', id: link.id }, false);
    emitChange();
    return link;
  }

  function deleteSelected() {
    if (!selection) return;
    pushUndo();
    if (selection.kind === 'node') {
      const id = selection.id;
      state.nodes = state.nodes.filter((n) => n.id !== id);
      state.links = state.links.filter((l) => l.from !== id && l.to !== id);
    } else if (selection.kind === 'link') {
      state.links = state.links.filter((l) => l.id !== selection.id);
    } else if (selection.kind === 'group') {
      state.groups = state.groups.filter((g) => g.id !== selection.id);
    }
    selection = null;
    renderAll();
    renderInspector();
    emitChange();
  }

  function undo() {
    if (!undoStack.length) return;
    redoStack.push(snapshotModel());
    const prev = JSON.parse(undoStack.pop());
    state.groups = prev.groups;
    state.nodes = prev.nodes;
    state.links = prev.links;
    if (selection) {
      const exists =
        (selection.kind === 'node' && getNodeById(selection.id)) ||
        (selection.kind === 'link' && getLinkById(selection.id)) ||
        (selection.kind === 'group' && getGroupById(selection.id));
      if (!exists) selection = null;
    }
    renderAll();
    renderInspector();
    emitChange();
  }

  function redo() {
    if (!redoStack.length) return;
    undoStack.push(snapshotModel());
    const next = JSON.parse(redoStack.pop());
    state.groups = next.groups;
    state.nodes = next.nodes;
    state.links = next.links;
    if (selection) {
      const exists =
        (selection.kind === 'node' && getNodeById(selection.id)) ||
        (selection.kind === 'link' && getLinkById(selection.id)) ||
        (selection.kind === 'group' && getGroupById(selection.id));
      if (!exists) selection = null;
    }
    renderAll();
    renderInspector();
    emitChange();
  }

  // Fit-to-View & Auto-Tidy
  function getContentBounds() {
    let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
    for (const g of state.groups) {
      minX = Math.min(minX, g.x);
      minY = Math.min(minY, g.y);
      maxX = Math.max(maxX, g.x + g.w);
      maxY = Math.max(maxY, g.y + g.h);
    }
    for (const n of state.nodes) {
      minX = Math.min(minX, n.x);
      minY = Math.min(minY, n.y);
      maxX = Math.max(maxX, n.x + NODE_W);
      maxY = Math.max(maxY, n.y + NODE_H);
    }
    if (!Number.isFinite(minX)) {
      return { minX: 0, minY: 0, maxX: 640, maxY: 400, empty: true };
    }
    return { minX, minY, maxX, maxY, empty: false };
  }

  function fitToView(shouldEmit = false) {
    const rect = stageEl.getBoundingClientRect();
    if (rect.width < 40 || rect.height < 40) return;
    const b = getContentBounds();
    if (b.empty) {
      state.viewport = { x: 0, y: 0, zoom: 1 };
      applyViewport();
      return;
    }
    const padLeft = dockCollapsed ? 76 : 100;
    const padRight = selection ? 300 : 72;
    const padTop = 56;
    const padBottom = 96;
    const availW = Math.max(180, rect.width - padLeft - padRight);
    const availH = Math.max(160, rect.height - padTop - padBottom);
    const bw = Math.max(120, b.maxX - b.minX);
    const bh = Math.max(80, b.maxY - b.minY);
    const zoom = clamp(Math.min(availW / bw, availH / bh, 1.15), MIN_ZOOM, 1.4);
    const cx = (b.minX + b.maxX) / 2;
    const cy = (b.minY + b.maxY) / 2;
    const targetCx = padLeft + availW / 2;
    const targetCy = padTop + availH / 2;
    state.viewport.zoom = zoom;
    state.viewport.x = targetCx - cx * zoom;
    state.viewport.y = targetCy - cy * zoom;
    applyViewport();
    if (shouldEmit) emitChange();
  }

  function zoomAt(factor, clientX, clientY) {
    const rect = stageEl.getBoundingClientRect();
    const sx = clientX !== undefined ? clientX - rect.left : rect.width / 2;
    const sy = clientY !== undefined ? clientY - rect.top : rect.height / 2;
    const oldZoom = state.viewport.zoom;
    const newZoom = clamp(oldZoom * factor, MIN_ZOOM, MAX_ZOOM);
    if (Math.abs(newZoom - oldZoom) < 0.0001) return;
    const wx = (sx - state.viewport.x) / oldZoom;
    const wy = (sy - state.viewport.y) / oldZoom;
    state.viewport.zoom = newZoom;
    state.viewport.x = sx - wx * newZoom;
    state.viewport.y = sy - wy * newZoom;
    applyViewport();
  }

  function autoTidy() {
    if (!state.nodes.length && !state.groups.length) {
      fitToView(false);
      return;
    }
    pushUndo();
    // 1. Snap groups and nodes to 16px grid
    for (const g of state.groups) {
      g.x = snapVal(g.x, true);
      g.y = snapVal(g.y, true);
      g.w = Math.max(192, snapVal(g.w, true));
      g.h = Math.max(128, snapVal(g.h, true));
    }
    for (const n of state.nodes) {
      n.x = snapVal(n.x, true);
      n.y = snapVal(n.y, true);
    }

    // 2. Check for overlaps and gently separate them
    let overlapCount = 0;
    for (let i = 0; i < state.nodes.length; i++) {
      for (let j = i + 1; j < state.nodes.length; j++) {
        const a = state.nodes[i];
        const b = state.nodes[j];
        if (Math.abs(a.x - b.x) < NODE_W + 16 && Math.abs(a.y - b.y) < NODE_H + 16) {
          overlapCount++;
        }
      }
    }

    if (overlapCount > 0) {
      // If many nodes overlap and there are no subnet groups, do clean tier auto-layout
      if (overlapCount >= Math.max(2, Math.floor(state.nodes.length / 2)) && state.groups.length === 0) {
        const tierOrder = {
          cloud: 0, modem: 0,
          firewall: 1, router: 1,
          switch: 2,
          server: 3, nas: 3, ap: 3,
          pc: 4, iot: 4, printer: 4,
        };
        const tiers = new Map();
        for (const n of state.nodes) {
          const t = tierOrder[n.deviceType] ?? 3;
          if (!tiers.has(t)) tiers.set(t, []);
          tiers.get(t).push(n);
        }
        const sortedKeys = [...tiers.keys()].sort((a, b) => a - b);
        const colGap = NODE_W + 64;
        const rowGap = NODE_H + 64;
        let rowY = 80;
        for (const k of sortedKeys) {
          const arr = tiers.get(k);
          const totalW = arr.length * NODE_W + (arr.length - 1) * 64;
          let startX = snapVal(400 - totalW / 2, true);
          for (const n of arr) {
            n.x = startX;
            n.y = snapVal(rowY, true);
            startX += colGap;
          }
          rowY += rowGap;
        }
      } else {
        // Gentle overlap nudge preserving layout structure
        for (let iter = 0; iter < 8; iter++) {
          let moved = false;
          for (let i = 0; i < state.nodes.length; i++) {
            for (let j = i + 1; j < state.nodes.length; j++) {
              const a = state.nodes[i];
              const b = state.nodes[j];
              const dx = b.x - a.x;
              const dy = b.y - a.y;
              if (Math.abs(dx) < NODE_W + 16 && Math.abs(dy) < NODE_H + 16) {
                if (Math.abs(dx) >= Math.abs(dy)) {
                  const dir = dx >= 0 ? 1 : -1;
                  b.x = snapVal(a.x + dir * (NODE_W + 32), true);
                } else {
                  const dir = dy >= 0 ? 1 : -1;
                  b.y = snapVal(a.y + dir * (NODE_H + 32), true);
                }
                moved = true;
              }
            }
          }
          if (!moved) break;
        }
      }
    }

    renderAll();
    fitToView(false);
    emitChange();
    ctx.onNotify?.('已对齐网格并居中适配', 'info');
  }

  // Active Interaction State Machine
  let interaction = null;
  let dragGhostEl = null;

  function findSnapPort(worldPt, excludeNodeId) {
    let best = null;
    let bestDist = 36;
    const ports = ['top', 'right', 'bottom', 'left'];
    for (const n of state.nodes) {
      if (n.id === excludeNodeId) continue;
      // Check if cursor is inside or near node card
      const nearCard =
        worldPt.x >= n.x - 22 &&
        worldPt.x <= n.x + NODE_W + 22 &&
        worldPt.y >= n.y - 22 &&
        worldPt.y <= n.y + NODE_H + 22;
      if (!nearCard) continue;
      for (const p of ports) {
        const pt = getPortPoint(n, p);
        const d = Math.hypot(worldPt.x - pt.x, worldPt.y - pt.y);
        if (d < bestDist || (nearCard && !best)) {
          bestDist = d;
          best = { node: n, port: p, pt };
        }
      }
    }
    return best;
  }

  function clearSnapHighlight() {
    nodesLayerEl.querySelectorAll('.is-snap-target').forEach((el) => el.classList.remove('is-snap-target'));
    nodesLayerEl.querySelectorAll('.is-connect-target').forEach((el) => el.classList.remove('is-connect-target'));
  }

  function updateNodeDOMPosition(node) {
    const el = nodesLayerEl.querySelector(`.rn-topo-node[data-node-id="${CSS.escape(node.id)}"]`);
    if (el) {
      el.style.left = `${node.x}px`;
      el.style.top = `${node.y}px`;
    }
  }

  function updateGroupDOMRect(grp) {
    const el = groupsLayerEl.querySelector(`.rn-topo-group[data-group-id="${CSS.escape(grp.id)}"]`);
    if (el) {
      el.style.left = `${grp.x}px`;
      el.style.top = `${grp.y}px`;
      el.style.width = `${grp.w}px`;
      el.style.height = `${grp.h}px`;
    }
  }

  // Pointer Down on Stage
  function onStagePointerDown(e) {
    if (e.button === 1 || (e.button === 0 && spacePressed)) {
      e.preventDefault();
      interaction = {
        kind: 'pan',
        startClientX: e.clientX,
        startClientY: e.clientY,
        startVx: state.viewport.x,
        startVy: state.viewport.y,
      };
      stageEl.classList.add('is-panning');
      return;
    }
    if (e.button !== 0) return;

    root.focus({ preventScroll: true });

    // 1. Port handle -> drag to connect
    const portEl = e.target.closest('.rn-topo-port');
    if (portEl) {
      e.stopPropagation();
      e.preventDefault();
      const fromId = portEl.dataset.nodeId;
      const fromPort = portEl.dataset.port;
      const fromNode = getNodeById(fromId);
      if (!fromNode) return;
      root.classList.add('is-connecting');
      previewPathEl.style.display = '';
      interaction = {
        kind: 'connect',
        fromId,
        fromPort,
        fromPt: getPortPoint(fromNode, fromPort),
        snapTarget: null,
      };
      return;
    }

    // 2. Link hit path or badge
    const linkTarget = e.target.closest('[data-link-id]');
    if (linkTarget) {
      e.stopPropagation();
      const linkId = linkTarget.dataset.linkId;
      setSelection({ kind: 'link', id: linkId }, false);
      return;
    }

    // 3. Device node card
    const nodeEl = e.target.closest('.rn-topo-node');
    if (nodeEl) {
      e.stopPropagation();
      const nodeId = nodeEl.dataset.nodeId;
      const node = getNodeById(nodeId);
      if (!node) return;

      if (tool === 'connect') {
        if (!pendingConnectFrom) {
          pendingConnectFrom = nodeId;
          renderNodes();
          // Also allow dragging directly in connect mode
          const wp = screenToWorld(e.clientX, e.clientY);
          const ports = ['top', 'right', 'bottom', 'left'];
          let bestP = 'right';
          let bestD = Infinity;
          for (const p of ports) {
            const pt = getPortPoint(node, p);
            const d = Math.hypot(wp.x - pt.x, wp.y - pt.y);
            if (d < bestD) { bestD = d; bestP = p; }
          }
          interaction = {
            kind: 'connect-maybe-drag',
            fromId: nodeId,
            fromPort: bestP,
            fromPt: getPortPoint(node, bestP),
            startClientX: e.clientX,
            startClientY: e.clientY,
            snapTarget: null,
          };
        } else if (pendingConnectFrom === nodeId) {
          pendingConnectFrom = null;
          renderNodes();
        } else {
          addLink(pendingConnectFrom, 'auto', nodeId, 'auto');
          pendingConnectFrom = null;
          renderNodes();
        }
        return;
      }

      if (selection?.kind !== 'node' || selection.id !== nodeId) {
        setSelection({ kind: 'node', id: nodeId }, false);
      }
      const wp = screenToWorld(e.clientX, e.clientY);
      interaction = {
        kind: 'drag-node',
        node,
        nodeEl: nodesLayerEl.querySelector(`.rn-topo-node[data-node-id="${CSS.escape(node.id)}"]`),
        offsetX: wp.x - node.x,
        offsetY: wp.y - node.y,
        origX: node.x,
        origY: node.y,
        beforeSnap: snapshotModel(),
        moved: false,
      };
      return;
    }

    // 4. Subnet Group resize handle or drag
    const resizeEl = e.target.closest('.rn-topo-group-resize');
    if (resizeEl) {
      e.stopPropagation();
      const grpEl = resizeEl.closest('.rn-topo-group');
      const grp = grpEl ? getGroupById(grpEl.dataset.groupId) : null;
      if (!grp) return;
      if (selection?.kind !== 'group' || selection.id !== grp.id) {
        setSelection({ kind: 'group', id: grp.id }, false);
      }
      const wp = screenToWorld(e.clientX, e.clientY);
      interaction = {
        kind: 'resize-group',
        grp,
        startWpX: wp.x,
        startWpY: wp.y,
        origW: grp.w,
        origH: grp.h,
        beforeSnap: snapshotModel(),
        moved: false,
      };
      return;
    }

    const grpEl = e.target.closest('.rn-topo-group');
    if (grpEl) {
      e.stopPropagation();
      const grp = getGroupById(grpEl.dataset.groupId);
      if (!grp) return;
      if (selection?.kind !== 'group' || selection.id !== grp.id) {
        setSelection({ kind: 'group', id: grp.id }, false);
      }
      const wp = screenToWorld(e.clientX, e.clientY);
      // Collect nodes whose center lies inside this subnet group (unless Alt held)
      const contained = e.altKey
        ? []
        : state.nodes
            .filter((n) => {
              const cx = n.x + NODE_W / 2;
              const cy = n.y + NODE_H / 2;
              return cx >= grp.x && cx <= grp.x + grp.w && cy >= grp.y && cy <= grp.y + grp.h;
            })
            .map((n) => ({ node: n, origX: n.x, origY: n.y }));

      interaction = {
        kind: 'drag-group',
        grp,
        contained,
        startWpX: wp.x,
        startWpY: wp.y,
        origX: grp.x,
        origY: grp.y,
        beforeSnap: snapshotModel(),
        moved: false,
      };
      return;
    }

    // 5. Empty canvas background -> clear selection & start pan
    if (selection || pendingConnectFrom) {
      pendingConnectFrom = null;
      setSelection(null);
    }
    interaction = {
      kind: 'pan',
      startClientX: e.clientX,
      startClientY: e.clientY,
      startVx: state.viewport.x,
      startVy: state.viewport.y,
    };
    stageEl.classList.add('is-panning');
  }

  // Double-click to focus inspector edit
  function onStageDblClick(e) {
    const nodeEl = e.target.closest('.rn-topo-node');
    if (nodeEl) {
      e.stopPropagation();
      setSelection({ kind: 'node', id: nodeEl.dataset.nodeId }, true);
      return;
    }
    const linkTarget = e.target.closest('[data-link-id]');
    if (linkTarget) {
      e.stopPropagation();
      setSelection({ kind: 'link', id: linkTarget.dataset.linkId }, true);
      return;
    }
    const grpEl = e.target.closest('.rn-topo-group');
    if (grpEl) {
      e.stopPropagation();
      setSelection({ kind: 'group', id: grpEl.dataset.groupId }, true);
    }
  }

  // Dock Pointer Down (Click OR Drag-and-Drop onto canvas!)
  function onDockPointerDown(e) {
    if (e.button !== 0) return;
    const item = e.target.closest('.rn-topo-dock-item');
    if (!item) return;
    e.preventDefault();
    interaction = {
      kind: 'dock-drag',
      itemKind: item.dataset.kind,
      deviceType: item.dataset.deviceType || null,
      startClientX: e.clientX,
      startClientY: e.clientY,
      dragging: false,
    };
  }

  function onWindowPointerMove(e) {
    if (!interaction) return;

    if (interaction.kind === 'pan') {
      state.viewport.x = interaction.startVx + (e.clientX - interaction.startClientX);
      state.viewport.y = interaction.startVy + (e.clientY - interaction.startClientY);
      applyViewport();
      return;
    }

    if (interaction.kind === 'drag-node') {
      const wp = screenToWorld(e.clientX, e.clientY);
      const rawX = wp.x - interaction.offsetX;
      const rawY = wp.y - interaction.offsetY;
      const { x, y } = computeSnapAndGuides(interaction.node, rawX, rawY);
      if (x !== interaction.node.x || y !== interaction.node.y) {
        interaction.moved = true;
        interaction.node.x = x;
        interaction.node.y = y;
        interaction.nodeEl?.classList.add('is-dragging');
        updateNodeDOMPosition(interaction.node);
        renderLinks();
      }
      return;
    }

    if (interaction.kind === 'drag-group') {
      const wp = screenToWorld(e.clientX, e.clientY);
      const nx = snapVal(interaction.origX + (wp.x - interaction.startWpX), state.gridSnap);
      const ny = snapVal(interaction.origY + (wp.y - interaction.startWpY), state.gridSnap);
      const dx = nx - interaction.origX;
      const dy = ny - interaction.origY;
      if (nx !== interaction.grp.x || ny !== interaction.grp.y) {
        interaction.moved = true;
        interaction.grp.x = nx;
        interaction.grp.y = ny;
        updateGroupDOMRect(interaction.grp);
        for (const item of interaction.contained) {
          item.node.x = item.origX + dx;
          item.node.y = item.origY + dy;
          updateNodeDOMPosition(item.node);
        }
        if (interaction.contained.length) renderLinks();
      }
      return;
    }

    if (interaction.kind === 'resize-group') {
      const wp = screenToWorld(e.clientX, e.clientY);
      const nw = Math.max(192, snapVal(interaction.origW + (wp.x - interaction.startWpX), state.gridSnap));
      const nh = Math.max(128, snapVal(interaction.origH + (wp.y - interaction.startWpY), state.gridSnap));
      if (nw !== interaction.grp.w || nh !== interaction.grp.h) {
        interaction.moved = true;
        interaction.grp.w = nw;
        interaction.grp.h = nh;
        updateGroupDOMRect(interaction.grp);
      }
      return;
    }

    if (interaction.kind === 'connect-maybe-drag') {
      const dist = Math.hypot(e.clientX - interaction.startClientX, e.clientY - interaction.startClientY);
      if (dist > 8) {
        interaction.kind = 'connect';
        pendingConnectFrom = null;
        root.classList.add('is-connecting');
        previewPathEl.style.display = '';
      } else {
        return;
      }
    }

    if (interaction.kind === 'connect') {
      const wp = screenToWorld(e.clientX, e.clientY);
      const snap = findSnapPort(wp, interaction.fromId);
      interaction.snapTarget = snap;
      clearSnapHighlight();
      let endPt = wp;
      let toPort = 'left';
      if (snap) {
        endPt = snap.pt;
        toPort = snap.port;
        const targetNodeEl = nodesLayerEl.querySelector(`.rn-topo-node[data-node-id="${CSS.escape(snap.node.id)}"]`);
        targetNodeEl?.classList.add('is-connect-target');
        const targetPortEl = targetNodeEl?.querySelector(`.rn-topo-port[data-port="${snap.port}"]`);
        targetPortEl?.classList.add('is-snap-target');
      } else {
        const dx = wp.x - interaction.fromPt.x;
        const dy = wp.y - interaction.fromPt.y;
        toPort = Math.abs(dx) >= Math.abs(dy) ? (dx >= 0 ? 'left' : 'right') : (dy >= 0 ? 'top' : 'bottom');
      }
      const geom = computeLinkGeometry(interaction.fromPt, interaction.fromPort, endPt, toPort, defaultLinkStyle);
      previewPathEl.setAttribute('d', geom.d);
      return;
    }

    if (interaction.kind === 'dock-drag') {
      const dist = Math.hypot(e.clientX - interaction.startClientX, e.clientY - interaction.startClientY);
      if (!interaction.dragging && dist > 6) {
        interaction.dragging = true;
        dragGhostEl = document.createElement('div');
        dragGhostEl.className = 'rn-topo-drag-ghost';
        if (interaction.itemKind === 'group') {
          dragGhostEl.innerHTML = `${UI_SVGS.subnet}<span>子网分组框</span>`;
        } else {
          const meta = DEVICE_MAP[interaction.deviceType] || DEVICE_TYPES[0];
          dragGhostEl.innerHTML = `${getDeviceSvg(meta.type)}<span>${escapeHtml(meta.label)}</span>`;
        }
        document.body.appendChild(dragGhostEl);
      }
      if (interaction.dragging && dragGhostEl) {
        dragGhostEl.style.left = `${e.clientX}px`;
        dragGhostEl.style.top = `${e.clientY}px`;
      }
    }
  }

  function onWindowPointerUp(e) {
    if (!interaction) return;
    const act = interaction;
    interaction = null;

    if (act.kind === 'pan') {
      stageEl.classList.remove('is-panning');
      return;
    }

    if (act.kind === 'drag-node') {
      act.nodeEl?.classList.remove('is-dragging');
      clearGuides();
      if (act.moved) {
        pushUndo(act.beforeSnap);
        emitChange();
      }
      return;
    }

    if (act.kind === 'drag-group' || act.kind === 'resize-group') {
      if (act.moved) {
        pushUndo(act.beforeSnap);
        emitChange();
      }
      return;
    }

    if (act.kind === 'connect') {
      root.classList.remove('is-connecting');
      previewPathEl.style.display = 'none';
      previewPathEl.setAttribute('d', '');
      clearSnapHighlight();
      if (act.snapTarget) {
        addLink(act.fromId, act.fromPort, act.snapTarget.node.id, act.snapTarget.port);
      }
      return;
    }

    if (act.kind === 'dock-drag') {
      if (dragGhostEl) {
        dragGhostEl.remove();
        dragGhostEl = null;
      }
      if (act.dragging) {
        const rect = stageEl.getBoundingClientRect();
        const inside =
          e.clientX >= rect.left &&
          e.clientX <= rect.right &&
          e.clientY >= rect.top &&
          e.clientY <= rect.bottom;
        if (inside) {
          const wp = screenToWorld(e.clientX, e.clientY);
          if (act.itemKind === 'group') addGroupAt(wp.x, wp.y);
          else addDeviceAt(act.deviceType, wp.x, wp.y);
        }
      } else {
        // Click -> place at viewport center with gentle cascade offset
        const center = getViewportCenterWorld();
        const offset = (placeCascade % 6) * 24;
        placeCascade++;
        if (act.itemKind === 'group') addGroupAt(center.x + offset, center.y + offset);
        else addDeviceAt(act.deviceType, center.x + offset, center.y + offset);
      }
    }
  }

  // Wheel Zoom (Ctrl+Wheel) & Smooth Pan (Wheel)
  function onStageWheel(e) {
    e.preventDefault();
    if (e.ctrlKey || e.metaKey) {
      const factor = e.deltaY < 0 ? 1.1 : 1 / 1.1;
      zoomAt(factor, e.clientX, e.clientY);
    } else {
      const dx = e.shiftKey ? e.deltaY : e.deltaX;
      const dy = e.shiftKey ? 0 : e.deltaY;
      state.viewport.x -= dx;
      state.viewport.y -= dy;
      applyViewport();
    }
  }

  // Toolbar & Controls Click Handlers
  dockToggleEl.addEventListener('click', () => {
    dockCollapsed = !dockCollapsed;
    dockEl.classList.toggle('is-collapsed', dockCollapsed);
    dockToggleEl.innerHTML = dockCollapsed ? UI_SVGS.chevronRight : UI_SVGS.chevronLeft;
  });

  toolbarEl.addEventListener('click', (e) => {
    const btn = e.target.closest('button');
    if (!btn || btn.disabled) return;
    const t = btn.dataset.tool;
    if (t) {
      tool = t;
      pendingConnectFrom = null;
      renderNodes();
      updateToolbarUI();
      return;
    }
    const action = btn.dataset.action;
    if (action === 'add-group') {
      const c = getViewportCenterWorld();
      const offset = (placeCascade % 5) * 24;
      placeCascade++;
      addGroupAt(c.x + offset, c.y + offset);
    } else if (action === 'toggle-style') {
      if (selection?.kind === 'link') {
        const link = getLinkById(selection.id);
        if (link) {
          pushUndo();
          link.style = link.style === 'orthogonal' ? 'curved' : 'orthogonal';
          defaultLinkStyle = link.style;
          renderLinks();
          renderInspector();
          updateToolbarUI();
          emitChange();
        }
      } else {
        defaultLinkStyle = defaultLinkStyle === 'orthogonal' ? 'curved' : 'orthogonal';
        updateToolbarUI();
      }
    } else if (action === 'toggle-snap') {
      state.gridSnap = !state.gridSnap;
      updateToolbarUI();
      emitChange();
    } else if (action === 'auto-tidy') {
      autoTidy();
    } else if (action === 'lan-scan') {
      toggleScanPopover();
    } else if (action === 'undo') {
      undo();
    } else if (action === 'redo') {
      redo();
    } else if (action === 'delete') {
      deleteSelected();
    }
  });

  // LAN Discovery Popover & Topology Merge/Replace
  function computeRawBounds(groups, nodes) {
    let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
    for (const g of groups) {
      minX = Math.min(minX, g.x);
      minY = Math.min(minY, g.y);
      maxX = Math.max(maxX, g.x + g.w);
      maxY = Math.max(maxY, g.y + g.h);
    }
    for (const n of nodes) {
      minX = Math.min(minX, n.x);
      minY = Math.min(minY, n.y);
      maxX = Math.max(maxX, n.x + NODE_W);
      maxY = Math.max(maxY, n.y + NODE_H);
    }
    if (!Number.isFinite(minX)) return { minX: 0, minY: 0, maxX: 0, maxY: 0, empty: true };
    return { minX, minY, maxX, maxY, empty: false };
  }

  function applyScannedTopology(res, mode) {
    const incoming = normalizeContent(res?.topology || {});
    if (!incoming.nodes.length && !incoming.groups.length) {
      ctx.onNotify?.('未发现设备', 'info');
      return;
    }
    pushUndo();

    if (mode === 'merge' && (state.nodes.length > 0 || state.groups.length > 0)) {
      const existingB = getContentBounds();
      const incomingB = computeRawBounds(incoming.groups, incoming.nodes);
      const dx = snapVal(existingB.minX - incomingB.minX, true);
      const dy = snapVal((existingB.maxY + 64) - incomingB.minY, true);

      const nodeIdMap = new Map();
      const mergedGroups = incoming.groups.map((g) => ({
        ...g,
        id: uid('grp'),
        x: g.x + dx,
        y: g.y + dy,
      }));
      const mergedNodes = incoming.nodes.map((n) => {
        const newId = uid('dev');
        nodeIdMap.set(n.id, newId);
        return {
          ...n,
          id: newId,
          x: n.x + dx,
          y: n.y + dy,
        };
      });
      const mergedLinks = incoming.links
        .filter((l) => nodeIdMap.has(l.from) && nodeIdMap.has(l.to))
        .map((l) => ({
          ...l,
          id: uid('lnk'),
          from: nodeIdMap.get(l.from),
          to: nodeIdMap.get(l.to),
        }));

      state.groups.push(...mergedGroups);
      state.nodes.push(...mergedNodes);
      state.links.push(...mergedLinks);
    } else {
      state.groups = incoming.groups;
      state.nodes = incoming.nodes;
      state.links = incoming.links;
    }

    selection = null;
    pendingConnectFrom = null;
    scanState.pendingResult = null;
    scanState.open = false;
    scanState.error = '';
    renderScanPopover();
    renderAll();
    renderInspector(false);
    fitToView(false);
    emitChange();
    const count = res?.deviceCount ?? incoming.nodes.length;
    ctx.onNotify?.(`发现 ${count} 台设备`, 'info');
  }

  async function runLanScan() {
    if (scanState.scanning) return;
    const scanFn =
      (typeof ctx.api?.scan_lan_topology === 'function' && ctx.api.scan_lan_topology.bind(ctx.api)) ||
      (typeof window.pywebview?.api?.scan_lan_topology === 'function' &&
        window.pywebview.api.scan_lan_topology.bind(window.pywebview.api)) ||
      null;

    if (!scanFn) {
      scanState.error = '当前环境不支持局域网扫描';
      renderScanPopover();
      return;
    }

    scanState.scanning = true;
    scanState.error = '';
    scanState.pendingResult = null;
    renderScanPopover();
    updateToolbarUI();

    try {
      const cidrArg = scanState.cidrInput.trim() || null;
      const res = await scanFn(cidrArg);
      if (destroyed) return;
      scanState.scanning = false;

      if (!res || !res.ok) {
        scanState.error = res?.error || '扫描失败';
        renderScanPopover();
        updateToolbarUI();
        return;
      }

      const incoming = normalizeContent(res.topology || {});
      const count = res.deviceCount ?? incoming.nodes.length;
      if (count === 0) {
        scanState.error = '未发现设备';
        renderScanPopover();
        updateToolbarUI();
        return;
      }

      if (state.nodes.length === 0 && state.groups.length === 0) {
        applyScannedTopology(res, 'replace');
      } else {
        scanState.pendingResult = res;
        scanState.open = true;
        renderScanPopover();
        updateToolbarUI();
      }
    } catch (err) {
      if (destroyed) return;
      scanState.scanning = false;
      scanState.error = err?.message || '扫描失败';
      renderScanPopover();
      updateToolbarUI();
    }
  }

  function toggleScanPopover(forceState) {
    scanState.open = forceState !== undefined ? Boolean(forceState) : !scanState.open;
    if (scanState.open) {
      scanState.error = '';
    }
    renderScanPopover();
    updateToolbarUI();
    if (scanState.open && !scanState.scanning && !scanState.pendingResult) {
      const inp = scanPopoverEl.querySelector('[data-scan-cidr]');
      if (inp) {
        requestAnimationFrame(() => {
          if (!destroyed) inp.focus();
        });
      }
    }
  }

  function renderScanPopover() {
    scanPopoverEl.classList.toggle('is-open', scanState.open);
    if (!scanState.open) return;

    const res = scanState.pendingResult;
    const count = res ? (res.deviceCount ?? res.topology?.nodes?.length ?? 0) : 0;

    let bodyHtml = '';
    if (scanState.scanning) {
      bodyHtml = `
        <input type="text" class="rn-topo-input is-mono" data-scan-cidr value="${escapeHtml(scanState.cidrInput)}" placeholder="自动识别当前网段，如 192.168.1.0/24" disabled />
        <div class="rn-topo-scan-status">
          <span class="rn-topo-pulse-dot"></span>
          <span>扫描中…</span>
        </div>
      `;
    } else if (res) {
      bodyHtml = `
        <div class="rn-topo-scan-result">
          <span>发现 ${count} 台设备</span>
          ${res.cidr ? `<span class="rn-topo-scan-cidr-chip">${escapeHtml(res.cidr)}</span>` : ''}
        </div>
        <div class="rn-topo-scan-actions">
          <button type="button" class="rn-topo-btn-primary" data-scan-merge>合并到画布</button>
          <button type="button" class="rn-topo-btn-soft" data-scan-replace>替换画布</button>
        </div>
      `;
    } else {
      bodyHtml = `
        <input type="text" class="rn-topo-input is-mono" data-scan-cidr value="${escapeHtml(scanState.cidrInput)}" placeholder="自动识别当前网段，如 192.168.1.0/24" />
        ${scanState.error ? `<div class="rn-topo-scan-error">${escapeHtml(scanState.error)}</div>` : ''}
        <div class="rn-topo-scan-actions">
          <button type="button" class="rn-topo-btn-primary" data-scan-start>开始扫描</button>
        </div>
      `;
    }

    scanPopoverEl.innerHTML = `
      <div class="rn-topo-scan-head">
        <div class="rn-topo-scan-title">${getRadarSvg()}<span>局域网扫描</span></div>
        <button type="button" class="rn-topo-insp-close" data-scan-close title="关闭">${UI_SVGS.close}</button>
      </div>
      <div class="rn-topo-scan-body">${bodyHtml}</div>
    `;

    scanPopoverEl.querySelector('[data-scan-close]')?.addEventListener('click', () => {
      scanState.pendingResult = null;
      toggleScanPopover(false);
    });

    const cidrInputEl = scanPopoverEl.querySelector('[data-scan-cidr]');
    cidrInputEl?.addEventListener('input', () => {
      scanState.cidrInput = cidrInputEl.value;
    });
    cidrInputEl?.addEventListener('keydown', (e) => {
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === 'Enter') {
        e.preventDefault();
        runLanScan();
      } else if (e.key === 'Escape') {
        e.preventDefault();
        toggleScanPopover(false);
      }
    });

    scanPopoverEl.querySelector('[data-scan-start]')?.addEventListener('click', () => {
      runLanScan();
    });
    scanPopoverEl.querySelector('[data-scan-merge]')?.addEventListener('click', () => {
      if (scanState.pendingResult) applyScannedTopology(scanState.pendingResult, 'merge');
    });
    scanPopoverEl.querySelector('[data-scan-replace]')?.addEventListener('click', () => {
      if (scanState.pendingResult) applyScannedTopology(scanState.pendingResult, 'replace');
    });
  }

  function onRootPointerDownCloseScan(e) {
    if (!scanState.open) return;
    if (e.target.closest('.rn-topo-scan-popover')) return;
    if (e.target.closest('[data-action="lan-scan"]')) return;
    toggleScanPopover(false);
  }
  root.addEventListener('pointerdown', onRootPointerDownCloseScan);

  vpPillEl.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-vp]');
    if (!btn) return;
    const cmd = btn.dataset.vp;
    if (cmd === 'zoom-in') zoomAt(1.18);
    else if (cmd === 'zoom-out') zoomAt(1 / 1.18);
    else if (cmd === 'zoom-reset') {
      const rect = stageEl.getBoundingClientRect();
      const cx = (rect.width / 2 - state.viewport.x) / state.viewport.zoom;
      const cy = (rect.height / 2 - state.viewport.y) / state.viewport.zoom;
      state.viewport.zoom = 1;
      state.viewport.x = rect.width / 2 - cx;
      state.viewport.y = rect.height / 2 - cy;
      applyViewport();
    } else if (cmd === 'fit') {
      fitToView(false);
    } else if (cmd === 'grid') {
      state.showGrid = !state.showGrid;
      applyViewport();
      emitChange();
    }
  });

  // Keyboard Shortcuts
  function isEditingField(target) {
    if (!target) return false;
    const tag = target.tagName;
    return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || target.isContentEditable;
  }

  function onKeyDown(e) {
    if (destroyed || !document.body.contains(root)) return;
    if (e.isComposing || e.keyCode === 229) return;
    if (document.querySelector('#modal-root .modal-backdrop, .lightbox-backdrop')) return;
    if (isEditingField(e.target)) return;

    const mod = e.ctrlKey || e.metaKey;
    if (mod && e.key.toLowerCase() === 'z' && !e.shiftKey) {
      e.preventDefault();
      undo();
      return;
    }
    if ((mod && e.key.toLowerCase() === 'y') || (mod && e.shiftKey && e.key.toLowerCase() === 'z')) {
      e.preventDefault();
      redo();
      return;
    }
    if (e.key === 'Delete' || e.key === 'Backspace') {
      if (selection) {
        e.preventDefault();
        deleteSelected();
      }
      return;
    }
    if (e.key === 'Escape') {
      if (scanState.open) {
        toggleScanPopover(false);
        return;
      }
      pendingConnectFrom = null;
      if (tool !== 'select') tool = 'select';
      setSelection(null);
      return;
    }
    if (e.code === 'Space') {
      if (!spacePressed) {
        spacePressed = true;
        stageEl.classList.add('is-panning');
      }
      return;
    }
    if (!mod && e.key.toLowerCase() === 'v') {
      tool = 'select';
      pendingConnectFrom = null;
      renderNodes();
      updateToolbarUI();
    } else if (!mod && e.key.toLowerCase() === 'c') {
      tool = 'connect';
      updateToolbarUI();
    } else if (!mod && e.key.toLowerCase() === 'g') {
      const c = getViewportCenterWorld();
      addGroupAt(c.x, c.y);
    }
  }

  function onKeyUp(e) {
    if (e.code === 'Space') {
      spacePressed = false;
      if (!interaction || interaction.kind !== 'pan') {
        stageEl.classList.remove('is-panning');
      }
    }
  }

  function onWindowPointerCancel() {
    spacePressed = false;
    stageEl.classList.remove('is-panning');
    if (!interaction) return;
    const act = interaction;
    interaction = null;

    if (act.kind === 'drag-node') {
      act.nodeEl?.classList.remove('is-dragging');
      clearGuides();
      if (act.moved) {
        pushUndo(act.beforeSnap);
        emitChange();
      }
    } else if (act.kind === 'drag-group' || act.kind === 'resize-group') {
      if (act.moved) {
        pushUndo(act.beforeSnap);
        emitChange();
      }
    } else if (act.kind === 'connect' || act.kind === 'connect-maybe-drag') {
      root.classList.remove('is-connecting');
      previewPathEl.style.display = 'none';
      previewPathEl.setAttribute('d', '');
      clearSnapHighlight();
    } else if (act.kind === 'dock-drag') {
      if (dragGhostEl) {
        dragGhostEl.remove();
        dragGhostEl = null;
      }
    }
  }

  stageEl.addEventListener('pointerdown', onStagePointerDown);
  stageEl.addEventListener('dblclick', onStageDblClick);
  stageEl.addEventListener('wheel', onStageWheel, { passive: false });
  dockListEl.addEventListener('pointerdown', onDockPointerDown);
  window.addEventListener('pointermove', onWindowPointerMove);
  window.addEventListener('pointerup', onWindowPointerUp);
  window.addEventListener('pointercancel', onWindowPointerCancel);
  window.addEventListener('blur', onWindowPointerCancel);
  window.addEventListener('keydown', onKeyDown);
  window.addEventListener('keyup', onKeyUp);

  // Initial render & ResizeObserver smart initial framing
  function maybeInitialFit() {
    if (hasAutoFitted) return;
    const rect = stageEl.getBoundingClientRect();
    if (rect.width <= 80 || rect.height <= 80) return;
    hasAutoFitted = true;
    if (state.nodes.length === 0 && state.groups.length === 0) return;
    const b = getContentBounds();
    const { x: vx, y: vy, zoom } = state.viewport;
    const screenLeft = b.minX * zoom + vx;
    const screenRight = b.maxX * zoom + vx;
    const screenTop = b.minY * zoom + vy;
    const screenBottom = b.maxY * zoom + vy;
    const obscuredByDock = screenLeft < 86;
    const clippedOut = screenRight > rect.width - 16 || screenTop < 12 || screenBottom > rect.height - 68;
    if (initialVpWasDefault || obscuredByDock || clippedOut) {
      fitToView(false);
    }
  }

  renderAll();
  const updateCompactLayout = () => {
    const w = stageEl.clientWidth || root.clientWidth || 0;
    if (w > 0) root.classList.toggle('is-compact', w < 900);
  };

  const resizeObserver = new ResizeObserver(() => {
    updateCompactLayout();
    maybeInitialFit();
  });
  resizeObserver.observe(stageEl);

  updateCompactLayout();
  requestAnimationFrame(() => {
    if (destroyed) return;
    updateCompactLayout();
    maybeInitialFit();
  });

  // Standalone Export SVG
  function exportSVG() {
    const isDark = theme === 'dark';
    const b = getContentBounds();
    const pad = 56;
    const minX = b.empty ? 0 : b.minX - pad;
    const minY = b.empty ? 0 : b.minY - pad;
    const width = Math.max(480, Math.ceil((b.empty ? 640 : b.maxX - b.minX) + pad * 2));
    const height = Math.max(300, Math.ceil((b.empty ? 360 : b.maxY - b.minY) + pad * 2));

    const bgColor = isDark ? '#161B19' : '#F4F2EC';
    const surfaceColor = isDark ? '#212A26' : '#FCFBF8';
    const borderColor = isDark ? 'rgba(220,236,228,0.12)' : 'rgba(45,58,52,0.10)';
    const badgeBorder = isDark ? 'rgba(220,236,228,0.18)' : 'rgba(45,58,52,0.15)';
    const textPrimary = isDark ? '#E7EFEA' : '#232B27';
    const textSecondary = isDark ? '#9FB0A7' : '#5B6862';
    const textMuted = isDark ? '#6E8077' : '#8B9791';
    const dotColor = isDark ? 'rgba(220,236,228,0.11)' : 'rgba(45,58,52,0.14)';
    const defaultLinkStroke = isDark ? '#7B9489' : '#7B8F86';
    const fontSans = SVG_FONT_SANS;
    const fontMono = SVG_FONT_MONO;

    const parts = [];
    parts.push(
      `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" viewBox="${minX.toFixed(1)} ${minY.toFixed(1)} ${width} ${height}">`
    );
    parts.push(`<defs>`);
    parts.push(`
      <pattern id="rn-dot-grid" width="${GRID_SIZE}" height="${GRID_SIZE}" patternUnits="userSpaceOnUse">
        <circle cx="1.2" cy="1.2" r="1.1" fill="${dotColor}"/>
      </pattern>
      <filter id="rn-card-shadow" x="-12%" y="-16%" width="124%" height="145%">
        <feDropShadow dx="0" dy="3" stdDeviation="5" flood-color="${isDark ? '#000000' : '#232B27'}" flood-opacity="${isDark ? '0.32' : '0.08'}"/>
      </filter>
    `);
    parts.push(`</defs>`);

    // Background + Grid
    parts.push(`<rect x="${minX.toFixed(1)}" y="${minY.toFixed(1)}" width="${width}" height="${height}" rx="18" fill="${bgColor}"/>`);
    if (state.showGrid) {
      parts.push(`<rect x="${minX.toFixed(1)}" y="${minY.toFixed(1)}" width="${width}" height="${height}" rx="18" fill="url(#rn-dot-grid)"/>`);
    }

    // 1. Subnet / VLAN Groups
    for (const g of state.groups) {
      const col = adaptColor(g.color || '#4B8B78', isDark);
      const fill = hexToRgba(col, isDark ? 0.11 : 0.065);
      const stroke = hexToRgba(col, isDark ? 0.52 : 0.45);
      parts.push(`<g>`);
      parts.push(
        `<rect x="${g.x}" y="${g.y}" width="${g.w}" height="${g.h}" rx="18" fill="${fill}" stroke="${stroke}" stroke-width="1.5" stroke-dasharray="6 5"/>`
      );
      const titleText = g.title || '子网分组';
      parts.push(
        `<text x="${g.x + 14}" y="${g.y + 23}" font-family="${fontSans}" font-size="12" font-weight="600" fill="${col}">${escapeXml(titleText)}</text>`
      );
      if (g.subnet) {
        const titleW = estimateTextWidth(titleText, 12);
        const cidrW = Math.min(g.w - 28, Math.ceil(estimateTextWidth(g.subnet, 10) + 16));
        const cidrText = truncateToWidth(g.subnet, cidrW - 14, 10);
        const fitsInline = titleW + cidrW + 36 <= g.w;
        const cx = fitsInline ? g.x + 14 + titleW + 10 : g.x + 14;
        const cy = fitsInline ? g.y + 10 : g.y + 30;
        parts.push(
          `<rect x="${cx.toFixed(1)}" y="${cy}" width="${cidrW}" height="19" rx="9.5" fill="${surfaceColor}" stroke="${borderColor}" stroke-width="1"/>`
        );
        parts.push(
          `<text x="${(cx + cidrW / 2).toFixed(1)}" y="${cy + 13}" text-anchor="middle" font-family="${fontMono}" font-size="10" fill="${textSecondary}">${escapeXml(cidrText)}</text>`
        );
      }
      parts.push(`</g>`);
    }

    // 2. Link Paths (badges rendered after cards so they never get sliced by lines or cards)
    const svgRawBadges = [];
    for (const l of state.links) {
      const fromNode = getNodeById(l.from);
      const toNode = getNodeById(l.to);
      if (!fromNode || !toNode) continue;
      const { fp, tp } = resolveAutoPorts(fromNode, l.fromPort, toNode, l.toPort);
      const p1 = getPortPoint(fromNode, fp);
      const p2 = getPortPoint(toNode, tp);
      const geom = computeLinkGeometry(p1, fp, p2, tp, l.style);
      const strokeColor = l.color ? adaptColor(l.color, isDark) : defaultLinkStroke;

      parts.push(`<g>`);
      parts.push(
        `<path d="${geom.d}" fill="none" stroke="${strokeColor}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"${l.dashed ? ' stroke-dasharray="6 5"' : ''}/>`
      );
      parts.push(`<circle cx="${p1.x.toFixed(1)}" cy="${p1.y.toFixed(1)}" r="3.2" fill="${strokeColor}"/>`);
      parts.push(`<circle cx="${p2.x.toFixed(1)}" cy="${p2.y.toFixed(1)}" r="3.2" fill="${strokeColor}"/>`);
      parts.push(`</g>`);

      const labelText = formatLinkLabel(l);
      if (labelText) {
        svgRawBadges.push({ id: l.id, text: labelText, mid: geom.mid });
      }
    }

    // 3. Device Cards
    for (const n of state.nodes) {
      const col = adaptColor(n.color || DEVICE_MAP[n.deviceType]?.defaultColor || '#4B8B78', isDark);
      const tint = hexToRgba(col, isDark ? 0.18 : 0.12);
      const statusCol = getStatusColor(n.status, isDark);
      const subtitle = n.ip?.trim() ? n.ip.trim() : (n.role?.trim() || DEVICE_MAP[n.deviceType]?.label || '');
      const isRoleSub = !n.ip?.trim();

      const iconExtracted = extractSvgInner(getDeviceSvg(n.deviceType));
      const textMaxW = NODE_W - 64;
      const nameDisp = truncateToWidth(n.name || '未命名设备', textMaxW - 6, 12.2);
      const subDisp = truncateToWidth(subtitle, textMaxW, 10.2);

      parts.push(`<g transform="translate(${n.x}, ${n.y})">`);
      parts.push(
        `<rect width="${NODE_W}" height="${NODE_H}" rx="14" fill="${surfaceColor}" stroke="${borderColor}" stroke-width="1" filter="url(#rn-card-shadow)"/>`
      );
      parts.push(`<rect x="9" y="16" width="32" height="32" rx="9" fill="${tint}"/>`);
      // Inline nested SVG icon (resolve CSS vars and currentColor for standalone SVG)
      const resolvedInner = iconExtracted.inner
        .replace(/currentColor/g, col)
        .replace(/var\(--bg-surface[^)]*\)/g, surfaceColor);
      parts.push(
        `<svg x="15.5" y="22.5" width="19" height="19" viewBox="${escapeXml(iconExtracted.viewBox)}" color="${col}" fill="none" stroke="${col}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${resolvedInner}</svg>`
      );
      parts.push(
        `<text x="49" y="29" font-family="${fontSans}" font-size="12.2" font-weight="600" fill="${textPrimary}">${escapeXml(nameDisp)}</text>`
      );
      parts.push(
        `<text x="49" y="45.5" font-family="${isRoleSub ? fontSans : fontMono}" font-size="10.2" fill="${isRoleSub ? textMuted : textSecondary}">${escapeXml(subDisp)}</text>`
      );
      if (statusCol) {
        parts.push(
          `<circle cx="${NODE_W - 11.5}" cy="11.5" r="3.5" fill="${statusCol}" stroke="${surfaceColor}" stroke-width="2"/>`
        );
      }
      parts.push(`</g>`);
    }

    // 4. Non-overlapping Solid-Pill Link Badges (cleanly on top)
    const placedSvgBadges = resolveBadgePlacements(svgRawBadges, state.nodes);
    for (const b of placedSvgBadges) {
      const disp = truncateToWidth(b.text, b.w - 14, 9.8);
      const bx = b.x - b.w / 2;
      const by = b.y - b.h / 2;
      parts.push(`<g>`);
      parts.push(
        `<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${b.w}" height="${b.h}" rx="10" fill="${surfaceColor}" stroke="${badgeBorder}" stroke-width="1"/>`
      );
      parts.push(
        `<text x="${b.x.toFixed(1)}" y="${(b.y + 3.4).toFixed(1)}" text-anchor="middle" font-family="${fontMono}" font-size="9.8" fill="${textSecondary}">${escapeXml(disp)}</text>`
      );
      parts.push(`</g>`);
    }

    parts.push(`</svg>`);
    return parts.join('\n');
  }

  // Rasterize SVG -> PNG Data URL
  function rasterizeSvgToPng(maxDim = 3200, scale = 2) {
    return new Promise((resolve, reject) => {
      const svgStr = exportSVG();
      const wMatch = svgStr.match(/width="(\d+(?:\.\d+)?)"/);
      const hMatch = svgStr.match(/height="(\d+(?:\.\d+)?)"/);
      const baseW = wMatch ? Number(wMatch[1]) : 800;
      const baseH = hMatch ? Number(hMatch[1]) : 500;
      const effScale = Math.min(scale, maxDim / Math.max(baseW, baseH, 1));
      const outW = Math.max(1, Math.round(baseW * effScale));
      const outH = Math.max(1, Math.round(baseH * effScale));

      const img = new Image();
      img.onload = () => {
        try {
          const canvas = document.createElement('canvas');
          canvas.width = outW;
          canvas.height = outH;
          const c2d = canvas.getContext('2d');
          c2d.fillStyle = theme === 'dark' ? '#161B19' : '#F4F2EC';
          c2d.fillRect(0, 0, outW, outH);
          c2d.drawImage(img, 0, 0, outW, outH);
          resolve(canvas.toDataURL('image/png'));
        } catch (err) {
          reject(err);
        }
      };
      img.onerror = (err) => reject(err);
      img.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svgStr)}`;
    });
  }

  async function exportPNG() {
    return rasterizeSvgToPng(3600, 2);
  }

  async function captureSnapshot() {
    return rasterizeSvgToPng(1200, 2);
  }

  function escMd(s) {
    return String(s ?? '').replace(/\|/g, '\\|').replace(/\r?\n/g, ' ').trim() || '-';
  }

  function exportMarkdown() {
    const lines = [];
    lines.push(`# ${note?.title || '网络与设备拓扑'}`);
    lines.push('');

    if (state.groups.length) {
      lines.push('## 子网 / VLAN 分组');
      lines.push('');
      lines.push('| 分组名称 | 网段 (CIDR) | 包含设备数 |');
      lines.push('| --- | --- | --- |');
      for (const g of state.groups) {
        const inside = state.nodes.filter((n) => {
          const cx = n.x + NODE_W / 2;
          const cy = n.y + NODE_H / 2;
          return cx >= g.x && cx <= g.x + g.w && cy >= g.y && cy <= g.y + g.h;
        }).length;
        lines.push(`| ${escMd(g.title)} | \`${escMd(g.subnet)}\` | ${inside} |`);
      }
      lines.push('');
    }

    lines.push('## 设备清单');
    lines.push('');
    if (state.nodes.length) {
      lines.push('| 设备名称 | 类型 | IP 地址 | MAC 地址 | 角色 | 状态 | 备注 |');
      lines.push('| --- | --- | --- | --- | --- | --- | --- |');
      const statusLabel = Object.fromEntries(STATUS_OPTIONS.map((s) => [s.value, s.label]));
      for (const n of state.nodes) {
        const typeName = DEVICE_MAP[n.deviceType]?.label || n.deviceType;
        const ipCell = n.ip?.trim() ? `\`${escMd(n.ip)}\`` : '-';
        const macCell = n.mac?.trim() ? `\`${escMd(n.mac)}\`` : '-';
        lines.push(
          `| ${escMd(n.name)} | ${escMd(typeName)} | ${ipCell} | ${macCell} | ${escMd(n.role)} | ${escMd(statusLabel[n.status] || n.status)} | ${escMd(n.notes)} |`
        );
      }
    } else {
      lines.push('_暂无设备_');
    }
    lines.push('');

    lines.push('## 网络连接关系');
    lines.push('');
    if (state.links.length) {
      lines.push('| 源设备 | 目标设备 | 带宽 | VLAN | 标签 | 线型 |');
      lines.push('| --- | --- | --- | --- | --- | --- |');
      for (const l of state.links) {
        const fromName = getNodeById(l.from)?.name || l.from;
        const toName = getNodeById(l.to)?.name || l.to;
        const styleName = `${l.style === 'curved' ? '曲线' : '折线'}${l.dashed ? '（虚线）' : ''}`;
        lines.push(
          `| ${escMd(fromName)} | ${escMd(toName)} | ${escMd(l.bandwidth)} | ${escMd(l.vlan)} | ${escMd(l.label)} | ${styleName} |`
        );
      }
    } else {
      lines.push('_暂无连线_');
    }
    lines.push('');
    return lines.join('\n');
  }

  function setTheme(nextTheme) {
    theme = nextTheme === 'dark' ? 'dark' : 'light';
    root.dataset.theme = theme;
    renderAll();
    if (selection) renderInspector(false);
  }

  function destroy() {
    destroyed = true;
    clearTimeout(inspectorDirtyTimer);
    resizeObserver.disconnect();
    root.removeEventListener('pointerdown', onRootPointerDownCloseScan);
    stageEl.removeEventListener('pointerdown', onStagePointerDown);
    stageEl.removeEventListener('dblclick', onStageDblClick);
    stageEl.removeEventListener('wheel', onStageWheel);
    dockListEl.removeEventListener('pointerdown', onDockPointerDown);
    window.removeEventListener('pointermove', onWindowPointerMove);
    window.removeEventListener('pointerup', onWindowPointerUp);
    window.removeEventListener('pointercancel', onWindowPointerCancel);
    window.removeEventListener('blur', onWindowPointerCancel);
    window.removeEventListener('keydown', onKeyDown);
    window.removeEventListener('keyup', onKeyUp);
    if (dragGhostEl) {
      dragGhostEl.remove();
      dragGhostEl = null;
    }
    container.innerHTML = '';
  }

  return {
    getContent,
    setTheme,
    exportPNG,
    exportSVG,
    exportMarkdown,
    captureSnapshot,
    undo,
    redo,
    destroy,
  };
}
