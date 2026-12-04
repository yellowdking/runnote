/**
 * RunNote (润记) — Mind Map Editor (思维导图)
 * Infinite pan/zoom SVG + HTML mind map with organic tapered curved cubic Bezier branches,
 * rounded pill nodes ("润" design), keyboard-first flow (Tab/Enter/Space/Arrows/Del),
 * drag-to-reparent with cycle prevention & jade Bezier preview arc, collapse count pills,
 * Morandi jade branch color inheritance, balanced/right deterministic auto-layout,
 * full Undo/Redo, and crisp PNG / SVG / Markdown / Snapshot exports.
 *
 * Shared Editor Contract:
 * export function createEditor(container, note, ctx) ->
 *   { getContent(), setTheme(theme), exportPNG(), exportSVG(), exportMarkdown(), captureSnapshot(), undo(), redo(), destroy() }
 */

const STYLE_ID = 'runnote-mindmap-editor-styles';
const MAX_HISTORY = 60;
const MIN_ZOOM = 0.25;
const MAX_ZOOM = 3.0;
const IS_MAC = /Mac|iPhone|iPad|iPod/i.test(navigator.platform || navigator.userAgent || '');
const CANVAS_FONT_SANS = '-apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei UI", "Segoe UI Variable", "Segoe UI", sans-serif';
const SVG_FONT_SANS = '-apple-system, BlinkMacSystemFont, PingFang SC, Microsoft YaHei UI, Segoe UI Variable, Segoe UI, sans-serif';

const MORANDI_BRANCH_COLORS = [
  { id: '#4B8B78', name: '青瓷', light: '#4B8B78', dark: '#6BB39B' },
  { id: '#4E7FA8', name: '远山蓝', light: '#4E7FA8', dark: '#6BA0CC' },
  { id: '#C88A52', name: '琥珀', light: '#C88A52', dark: '#DFA26A' },
  { id: '#C4686D', name: '胭脂', light: '#C4686D', dark: '#DC8287' },
  { id: '#8772A8', name: '藕荷', light: '#8772A8', dark: '#A692C9' },
  { id: '#6C9A5E', name: '竹青', light: '#6C9A5E', dark: '#88BA79' },
  { id: '#8F9994', name: '浅石', light: '#8F9994', dark: '#A4B0AA' },
  { id: 'ink', name: '墨玉', light: '#2B3530', dark: '#C8D6CF' },
];

// Default auto-assigned branch cycle (skip ink/stone for richer first impression)
const AUTO_BRANCH_CYCLE = ['#4B8B78', '#4E7FA8', '#C88A52', '#C4686D', '#8772A8', '#6C9A5E'];

const ICONS = {
  addChild: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><rect x="2.8" y="7" width="5.2" height="6" rx="1.8"/><path d="M8 10h3.5"/><rect x="11.5" y="4.5" width="5.7" height="4.4" rx="1.6"/><rect x="11.5" y="11.1" width="5.7" height="4.4" rx="1.6"/><path d="M11.5 6.7c-1.4 0-1.6 3.3-3.5 3.3M11.5 13.3c-1.4 0-1.6-3.3-3.5-3.3"/></svg>`,
  addSibling: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><rect x="4" y="3.8" width="12" height="4.8" rx="2"/><rect x="4" y="11.4" width="12" height="4.8" rx="2" stroke-dasharray="2.4 2"/></svg>`,
  palette: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M10 3.2a6.8 6.8 0 1 0 0 13.6h1a1.8 1.8 0 0 0 1.4-2.9 1.6 1.6 0 0 1 1.2-2.6h1a2.2 2.2 0 0 0 2.2-2.2A6.5 6.5 0 0 0 10 3.2Z"/><circle cx="7.1" cy="8.2" r="1" fill="currentColor" stroke="none"/><circle cx="10.2" cy="6.6" r="1" fill="currentColor" stroke="none"/><circle cx="13.2" cy="8.1" r="1" fill="currentColor" stroke="none"/></svg>`,
  layoutBalanced: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><rect x="7.4" y="7.4" width="5.2" height="5.2" rx="1.7"/><path d="M7.4 10H3.5M12.6 10h3.9M5 6.2H3.2M5 13.8H3.2M15 6.2h1.8M15 13.8h1.8"/></svg>`,
  layoutRight: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="7.4" width="5" height="5.2" rx="1.6"/><path d="M8 10h3M11 10c1 0 1.4-4 3-4h2.8M11 10h5.8M11 10c1 0 1.4 4 3 4h2.8"/></svg>`,
  fit: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7.5V5.2A1.2 1.2 0 0 1 5.2 4H7.5"/><path d="M12.5 4h2.3A1.2 1.2 0 0 1 16 5.2v2.3"/><path d="M16 12.5v2.3a1.2 1.2 0 0 1-1.2 1.2h-2.3"/><path d="M7.5 16H5.2A1.2 1.2 0 0 1 4 14.8v-2.3"/><circle cx="10" cy="10" r="1.4" fill="currentColor" stroke="none"/></svg>`,
  undo: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><path d="M7.5 6.2L3.8 9.8l3.7 3.6"/><path d="M4.3 9.8h7.5a4.2 4.2 0 1 1 0 8.4H10"/></svg>`,
  redo: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><path d="M12.5 6.2l3.7 3.6-3.7 3.6"/><path d="M15.7 9.8H8.2a4.2 4.2 0 1 0 0 8.4H10"/></svg>`,
  trash: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M4.5 6h11"/><path d="M8 6V4.4c0-.5.4-.9.9-.9h2.2c.5 0 .9.4.9.9V6"/><path d="M6 6l.8 9.6c.1.8.7 1.4 1.5 1.4h3.4c.8 0 1.4-.6 1.5-1.4L14 6"/></svg>`,
  minus: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M5.5 10h9"/></svg>`,
  plus: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M10 5.5v9M5.5 10h9"/></svg>`,
  help: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><circle cx="10" cy="10" r="6.8"/><path d="M8.1 7.9a2 2 0 1 1 2.7 1.9c-.6.2-.8.6-.8 1.2v.4"/><circle cx="10" cy="13.8" r="0.7" fill="currentColor" stroke="none"/></svg>`,
};

function injectStyles() {
  if (document.getElementById(STYLE_ID)) return;
  const style = document.createElement('style');
  style.id = STYLE_ID;
  style.textContent = `
.rn-mm-root {
  position: relative;
  width: 100%;
  height: 100%;
  overflow: hidden;
  user-select: none;
  -webkit-user-select: none;
  background-color: var(--bg-surface, #FCFBF8);
  background-image: radial-gradient(rgba(45, 58, 52, 0.09) 1px, transparent 1px);
  background-size: 24px 24px;
  border-radius: var(--radius-canvas, 18px);
  font-family: var(--font-sans, -apple-system, BlinkMacSystemFont, 'PingFang SC', 'Microsoft YaHei UI', 'Segoe UI Variable', 'Segoe UI', sans-serif);
  color: var(--text-primary, #232B27);
  outline: none;
}
.rn-mm-root[data-theme="dark"] {
  background-color: var(--bg-surface, #212A26);
  background-image: radial-gradient(rgba(220, 236, 228, 0.085) 1px, transparent 1px);
  color: var(--text-primary, #E7EFEA);
}
.rn-mm-stage {
  position: absolute;
  inset: 0;
  cursor: grab;
  overflow: hidden;
  outline: none;
}
.rn-mm-stage.is-panning {
  cursor: grabbing;
}

.rn-mm-svg {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  pointer-events: none;
  overflow: visible;
}

.rn-mm-world {
  position: absolute;
  left: 0;
  top: 0;
  transform-origin: 0 0;
  pointer-events: none;
}

/* Mind Map Nodes */
.rn-mm-node {
  position: absolute;
  box-sizing: border-box;
  pointer-events: auto;
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  transition:
    box-shadow 180ms cubic-bezier(0.22, 1, 0.36, 1),
    border-color 180ms ease,
    transform 180ms cubic-bezier(0.22, 1, 0.36, 1),
    opacity 160ms ease;
}

.rn-mm-node.is-root {
  border-radius: 16px;
  padding: 13px 22px;
  font-size: 16.5px;
  font-weight: 600;
  line-height: 1.42;
  color: var(--on-accent, #FFFFFF);
  background: var(--accent, #4B8B78);
  border: 1.5px solid rgba(255, 255, 255, 0.22);
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.3),
    0 4px 12px rgba(75, 139, 120, 0.24),
    0 12px 28px rgba(35, 43, 39, 0.10);
}
.rn-mm-root[data-theme="dark"] .rn-mm-node.is-root {
  color: var(--on-accent, #0F1715);
  background: var(--accent, #6BB39B);
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.2),
    0 6px 18px rgba(0, 0, 0, 0.35),
    0 14px 32px rgba(0, 0, 0, 0.3);
}

.rn-mm-node.is-depth-1 {
  border-radius: 13px;
  padding: 9px 16px;
  font-size: 14.5px;
  font-weight: 500;
  line-height: 1.45;
  background: var(--bg-surface, #FCFBF8);
  color: var(--text-primary, #232B27);
  border: 1.5px solid var(--node-border, rgba(75, 139, 120, 0.34));
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.78),
    0 2px 6px rgba(35, 43, 39, 0.05),
    0 6px 18px rgba(35, 43, 39, 0.06);
}
.rn-mm-root[data-theme="dark"] .rn-mm-node.is-depth-1 {
  background: #27322D;
  color: var(--text-primary, #E7EFEA);
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.06),
    0 4px 12px rgba(0, 0, 0, 0.26);
}

.rn-mm-node.is-depth-2 {
  border-radius: 12px;
  padding: 6px 13px;
  font-size: 13.5px;
  font-weight: 400;
  line-height: 1.45;
  background: rgba(252, 251, 248, 0.92);
  color: var(--text-primary, #232B27);
  border: 1px solid var(--node-border, rgba(45, 58, 52, 0.14));
  box-shadow: 0 2px 8px rgba(35, 43, 39, 0.045);
}
.rn-mm-root[data-theme="dark"] .rn-mm-node.is-depth-2 {
  background: rgba(38, 48, 44, 0.94);
  color: var(--text-primary, #E7EFEA);
  box-shadow: 0 2px 10px rgba(0, 0, 0, 0.24);
}

.rn-mm-node:hover {
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.65),
    0 4px 14px rgba(35, 43, 39, 0.10);
}

.rn-mm-node.is-selected {
  box-shadow:
    0 0 0 2px var(--bg-surface, #FCFBF8),
    0 0 0 4.5px var(--accent, #4B8B78),
    0 8px 22px rgba(75, 139, 120, 0.20) !important;
}
.rn-mm-root[data-theme="dark"] .rn-mm-node.is-selected {
  box-shadow:
    0 0 0 2px #212A26,
    0 0 0 4.5px var(--accent, #6BB39B),
    0 8px 24px rgba(0, 0, 0, 0.36) !important;
}

.rn-mm-node.is-drop-target {
  box-shadow:
    0 0 0 2.5px var(--accent, #4B8B78),
    0 0 0 7px rgba(75, 139, 120, 0.22) !important;
  transform: scale(1.03);
}

.rn-mm-node.is-dragging-src {
  opacity: 0.38;
}

/* Color accent dot on depth 1+ nodes */
.rn-mm-accent-dot {
  width: 7px;
  height: 7px;
  border-radius: 999px;
  flex-shrink: 0;
  margin-right: 7px;
}

.rn-mm-label {
  white-space: pre-wrap;
  word-break: break-word;
  text-align: left;
  min-width: 16px;
}
.rn-mm-node.is-root .rn-mm-label {
  text-align: center;
}

.rn-mm-edit-input {
  width: 100%;
  min-width: 68px;
  margin: 0;
  padding: 0;
  border: none;
  outline: none;
  resize: none;
  overflow: hidden;
  background: transparent;
  color: inherit;
  font: inherit;
  line-height: inherit;
  text-align: inherit;
  user-select: text;
  -webkit-user-select: text;
}

/* Collapse / Expand pill badge */
.rn-mm-collapse-btn {
  position: absolute;
  top: 50%;
  transform: translateY(-50%);
  min-width: 20px;
  height: 20px;
  padding: 0 6px;
  border-radius: 999px;
  border: 1.5px solid var(--node-color, #4B8B78);
  background: var(--bg-surface, #FCFBF8);
  color: var(--node-color, #4B8B78);
  font-size: 11px;
  font-weight: 600;
  line-height: 1;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  z-index: 4;
  box-shadow: 0 2px 6px rgba(35, 43, 39, 0.10);
  opacity: 0;
  transition: opacity 150ms ease, transform 150ms ease, background 150ms ease;
}
.rn-mm-root[data-theme="dark"] .rn-mm-collapse-btn {
  background: #212A26;
}
.rn-mm-collapse-btn.is-right { right: -12px; }
.rn-mm-collapse-btn.is-left { left: -12px; }
.rn-mm-node:hover .rn-mm-collapse-btn,
.rn-mm-node.is-selected .rn-mm-collapse-btn,
.rn-mm-collapse-btn.is-collapsed {
  opacity: 1;
}
.rn-mm-collapse-btn.is-collapsed {
  background: var(--node-color, #4B8B78);
  color: #FCFBF8;
  min-width: 24px;
}
.rn-mm-collapse-btn:hover {
  transform: translateY(-50%) scale(1.1);
}

/* Drag ghost pill */
.rn-mm-drag-ghost {
  position: absolute;
  z-index: 30;
  pointer-events: none;
  padding: 7px 14px;
  border-radius: 12px;
  font-size: 13.5px;
  font-weight: 500;
  background: var(--bg-pill, rgba(252, 251, 248, 0.94));
  color: var(--text-primary, #232B27);
  border: 1.5px solid var(--accent, #4B8B78);
  box-shadow: 0 10px 26px rgba(35, 43, 39, 0.16);
  transform: translate(-50%, -50%);
  max-width: 200px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.rn-mm-root[data-theme="dark"] .rn-mm-drag-ghost {
  background: rgba(33, 42, 38, 0.94);
  color: #E7EFEA;
}

/* Unified Floating Pill Toolbars (matching Sketch & #10) */
.rn-mm-pill {
  position: absolute;
  z-index: 20;
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 5px 8px;
  height: 46px;
  box-sizing: border-box;
  border-radius: 999px;
  background: var(--bg-pill, rgba(252, 251, 248, 0.88));
  backdrop-filter: blur(14px);
  -webkit-backdrop-filter: blur(14px);
  border: 1px solid var(--border-soft, rgba(45, 58, 52, 0.09));
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.72),
    0 2px 6px rgba(35, 43, 39, 0.06),
    0 10px 28px rgba(35, 43, 39, 0.09);
}
.rn-mm-root[data-theme="dark"] .rn-mm-pill {
  background: var(--bg-pill, rgba(33, 42, 38, 0.88));
  border-color: var(--border-soft, rgba(220, 236, 228, 0.09));
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.06),
    0 4px 12px rgba(0, 0, 0, 0.28),
    0 12px 30px rgba(0, 0, 0, 0.32);
}

.rn-mm-toolbar {
  left: 50%;
  bottom: 18px;
  transform: translateX(-50%);
}
.rn-mm-viewport-pill {
  right: 18px;
  bottom: 18px;
  height: 38px;
  padding: 4px 6px;
  gap: 2px;
}

.rn-mm-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  height: 34px;
  min-width: 34px;
  padding: 0 8px;
  border: none;
  border-radius: 999px;
  background: transparent;
  color: var(--text-secondary, #5B6862);
  font-size: 12.5px;
  font-family: inherit;
  cursor: pointer;
  white-space: nowrap;
  transition: background 150ms cubic-bezier(0.22, 1, 0.36, 1), color 150ms ease, transform 120ms ease;
}
.rn-mm-btn.is-icon-only {
  width: 34px;
  padding: 0;
}
.rn-mm-root[data-theme="dark"] .rn-mm-btn {
  color: var(--text-secondary, #9FB0A7);
}
.rn-mm-btn svg {
  width: 17px;
  height: 17px;
  flex-shrink: 0;
}
.rn-mm-btn:hover:not(:disabled) {
  background: rgba(75, 139, 120, 0.1);
  color: var(--text-primary, #232B27);
}
.rn-mm-root[data-theme="dark"] .rn-mm-btn:hover:not(:disabled) {
  background: rgba(107, 179, 155, 0.14);
  color: var(--text-primary, #E7EFEA);
}
.rn-mm-btn:active:not(:disabled) {
  transform: scale(0.95);
}
.rn-mm-btn.is-active {
  background: var(--accent-soft, #E5F1EC);
  color: var(--accent, #4B8B78);
}
.rn-mm-root[data-theme="dark"] .rn-mm-btn.is-active {
  background: var(--accent-soft, rgba(107, 179, 155, 0.18));
  color: var(--accent, #6BB39B);
}
.rn-mm-btn:disabled {
  opacity: 0.34;
  cursor: default;
}
.rn-mm-btn.is-danger:hover:not(:disabled) {
  background: rgba(199, 93, 87, 0.12);
  color: var(--danger, #C75D57);
}

.rn-mm-viewport-pill .rn-mm-btn {
  width: 28px;
  min-width: 28px;
  height: 28px;
  padding: 0;
}
.rn-mm-viewport-pill .rn-mm-btn svg {
  width: 15px;
  height: 15px;
}
.rn-mm-zoom-label {
  min-width: 44px;
  height: 28px;
  padding: 0 6px;
  border: none;
  border-radius: 999px;
  background: transparent;
  color: var(--text-secondary, #5B6862);
  font-size: 12px;
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  cursor: pointer;
}
.rn-mm-root[data-theme="dark"] .rn-mm-zoom-label {
  color: var(--text-secondary, #9FB0A7);
}
.rn-mm-zoom-label:hover {
  background: rgba(75, 139, 120, 0.1);
}

.rn-mm-sep {
  width: 1px;
  height: 20px;
  margin: 0 2px;
  background: var(--border-soft, rgba(45, 58, 52, 0.11));
  flex-shrink: 0;
}
.rn-mm-root[data-theme="dark"] .rn-mm-sep {
  background: var(--border-soft, rgba(220, 236, 228, 0.11));
}

.rn-mm-popover {
  position: absolute;
  bottom: 72px;
  left: 50%;
  transform: translateX(-50%) translateY(6px);
  z-index: 25;
  display: none;
  align-items: center;
  gap: 7px;
  padding: 10px 14px;
  border-radius: 18px;
  background: var(--bg-pill, rgba(252, 251, 248, 0.95));
  backdrop-filter: blur(16px);
  -webkit-backdrop-filter: blur(16px);
  border: 1px solid var(--border-soft, rgba(45, 58, 52, 0.1));
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.75),
    0 8px 28px rgba(35, 43, 39, 0.12);
  opacity: 0;
  transition: opacity 150ms ease, transform 180ms cubic-bezier(0.22, 1, 0.36, 1);
}
.rn-mm-root[data-theme="dark"] .rn-mm-popover {
  background: rgba(33, 42, 38, 0.95);
  border-color: rgba(220, 236, 228, 0.11);
  box-shadow: 0 12px 34px rgba(0, 0, 0, 0.42);
}
.rn-mm-popover.is-open {
  display: flex;
  opacity: 1;
  transform: translateX(-50%) translateY(0);
}
.rn-mm-popover.is-right {
  left: auto;
  right: 18px;
  bottom: 64px;
  transform: translateY(0);
  flex-direction: column;
  align-items: flex-start;
  gap: 5px;
  font-size: 12px;
  color: var(--text-secondary, #5B6862);
}
.rn-mm-root[data-theme="dark"] .rn-mm-popover.is-right {
  color: var(--text-secondary, #9FB0A7);
}
.rn-mm-kbd {
  display: inline-block;
  padding: 1px 6px;
  border-radius: 6px;
  font-size: 11px;
  font-family: var(--font-mono, 'SF Mono', Menlo, 'Cascadia Mono', Consolas, monospace);
  background: var(--bg-inset, #F0EFE9);
  color: var(--text-primary, #232B27);
  margin-right: 4px;
}
.rn-mm-root[data-theme="dark"] .rn-mm-kbd {
  background: #181F1C;
  color: #E7EFEA;
}

.rn-mm-color-chip {
  width: 23px;
  height: 23px;
  border-radius: 999px;
  border: none;
  padding: 0;
  cursor: pointer;
  transition: transform 140ms cubic-bezier(0.22, 1, 0.36, 1);
  box-shadow: inset 0 0 0 1px rgba(0, 0, 0, 0.1);
}
.rn-mm-color-chip:hover {
  transform: scale(1.15);
}
.rn-mm-color-chip.is-active {
  box-shadow: 0 0 0 2px var(--bg-surface, #FCFBF8), 0 0 0 4px var(--accent, #4B8B78);
}
.rn-mm-color-reset {
  height: 24px;
  padding: 0 9px;
  border-radius: 999px;
  border: 1px solid var(--border-soft, rgba(45, 58, 52, 0.14));
  background: transparent;
  color: var(--text-secondary, #5B6862);
  font-size: 11.5px;
  cursor: pointer;
}
.rn-mm-root[data-theme="dark"] .rn-mm-color-reset {
  border-color: rgba(220, 236, 228, 0.16);
  color: #9FB0A7;
}
.rn-mm-color-reset:hover {
  background: rgba(75, 139, 120, 0.1);
}

.rn-mm-root.is-compact .rn-mm-viewport-pill {
  bottom: 72px;
  right: 16px;
}
.rn-mm-root.is-compact .rn-mm-btn .rn-mm-btn-text {
  display: none;
}

@media (max-width: 760px) {
  .rn-mm-btn .rn-mm-btn-text { display: none; }
}
`;
  document.head.appendChild(style);
}

function uid(prefix = 'n') {
  return `${prefix}_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 6)}`;
}

function clamp(v, lo, hi) {
  return Math.max(lo, Math.min(hi, v));
}

function round1(n) {
  return Math.round(n * 10) / 10;
}

function round2(n) {
  return Math.round(n * 100) / 100;
}

function deepClone(obj) {
  return JSON.parse(JSON.stringify(obj));
}

function resolveBranchColor(color, theme) {
  const isDark = theme === 'dark';
  if (!color || color === 'ink') {
    return isDark ? '#C8D6CF' : '#2B3530';
  }
  const lower = String(color).toLowerCase();
  const found = MORANDI_BRANCH_COLORS.find((c) => c.id.toLowerCase() === lower);
  if (found) return isDark ? found.dark : found.light;
  return color;
}

function hexToRgba(hex, alpha) {
  const clean = String(hex || '#4B8B78').replace('#', '');
  if (clean.length !== 6) return `rgba(75, 139, 120, ${alpha})`;
  const r = parseInt(clean.slice(0, 2), 16);
  const g = parseInt(clean.slice(2, 4), 16);
  const b = parseInt(clean.slice(4, 6), 16);
  return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}

function escapeXml(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function normalizeContent(raw, fallbackTitle = '中心主题') {
  const src = raw && typeof raw === 'object' ? raw : {};
  const layout = src.layout === 'right' ? 'right' : 'balanced';
  const vp = src.viewport && typeof src.viewport === 'object' ? src.viewport : {};
  const viewport = {
    x: Number.isFinite(Number(vp.x)) ? Number(vp.x) : 0,
    y: Number.isFinite(Number(vp.y)) ? Number(vp.y) : 0,
    zoom: Number.isFinite(Number(vp.zoom)) ? clamp(Number(vp.zoom), MIN_ZOOM, MAX_ZOOM) : 1,
  };

  const nodes = {};
  const rawNodes = src.nodes && typeof src.nodes === 'object' ? src.nodes : {};
  let rootId = typeof src.rootId === 'string' && rawNodes[src.rootId] ? src.rootId : null;

  for (const [key, item] of Object.entries(rawNodes)) {
    if (!item || typeof item !== 'object') continue;
    const id = String(item.id || key);
    nodes[id] = {
      id,
      parentId: item.parentId == null ? null : String(item.parentId),
      text: String(item.text ?? '新节点'),
      color: item.color ? String(item.color) : null,
      collapsed: Boolean(item.collapsed),
      order: Number.isFinite(Number(item.order)) ? Number(item.order) : 0,
    };
    if (!rootId && nodes[id].parentId === null) {
      rootId = id;
    }
  }

  if (!rootId || !nodes[rootId]) {
    rootId = 'root';
    nodes[rootId] = {
      id: rootId,
      parentId: null,
      text: fallbackTitle || '中心主题',
      color: null,
      collapsed: false,
      order: 0,
    };
  }
  nodes[rootId].parentId = null;

  // Break any broken parent links or cycles
  for (const node of Object.values(nodes)) {
    if (node.id === rootId) continue;
    if (!node.parentId || !nodes[node.parentId] || node.parentId === node.id) {
      node.parentId = rootId;
    }
    // Cycle check
    const seen = new Set([node.id]);
    let cur = node.parentId;
    while (cur && nodes[cur]) {
      if (seen.has(cur)) {
        node.parentId = rootId;
        break;
      }
      seen.add(cur);
      cur = nodes[cur].parentId;
    }
  }

  return { layout, viewport, rootId, nodes };
}

/* ---------- Text Measurement & Deterministic Tree Layout ---------- */

let _measureCtx = null;
function getMeasureCtx() {
  if (!_measureCtx) {
    const c = document.createElement('canvas');
    _measureCtx = c.getContext('2d');
  }
  return _measureCtx;
}

function wrapText(text, font, maxTextWidth) {
  const mctx = getMeasureCtx();
  mctx.font = font;
  const paragraphs = String(text || ' ').split('\n');
  const lines = [];
  let longest = 0;

  for (const para of paragraphs) {
    if (!para) {
      lines.push('');
      continue;
    }
    let cur = '';
    for (const ch of para) {
      const next = cur + ch;
      const w = mctx.measureText(next).width;
      if (w > maxTextWidth && cur.length > 0) {
        lines.push(cur);
        longest = Math.max(longest, mctx.measureText(cur).width);
        cur = ch;
      } else {
        cur = next;
      }
    }
    lines.push(cur);
    longest = Math.max(longest, mctx.measureText(cur).width);
  }
  return { lines, maxLineWidth: longest };
}

function measureNodeBox(text, depth) {
  const cfg =
    depth === 0
      ? { font: `600 16.5px ${CANVAS_FONT_SANS}`, fontSize: 16.5, lh: 23.5, padX: 46, padY: 26, minW: 126, maxTextW: 214, extraDot: 0, radius: 16 }
      : depth === 1
      ? { font: `500 14.5px ${CANVAS_FONT_SANS}`, fontSize: 14.5, lh: 21, padX: 34, padY: 18, minW: 92, maxTextW: 184, extraDot: 15, radius: 13 }
      : { font: `400 13.5px ${CANVAS_FONT_SANS}`, fontSize: 13.5, lh: 19.6, padX: 28, padY: 13, minW: 72, maxTextW: 176, extraDot: 14, radius: 12 };

  const { lines, maxLineWidth } = wrapText(text || '新主题', cfg.font, cfg.maxTextW);
  const w = Math.ceil(Math.max(cfg.minW, maxLineWidth + cfg.padX + cfg.extraDot));
  const h = Math.ceil(Math.max(cfg.lh + cfg.padY, lines.length * cfg.lh + cfg.padY));
  return { w, h, lines, ...cfg };
}

/**
 * Build organic tapered curved cubic Bezier polygon path from (x0, y0) to (x3, y3).
 */
function buildTaperedBezierPath(x0, y0, cx1, cy1, cx2, cy2, x3, y3, rStart, rEnd) {
  const steps = 20;
  const pts = [];
  const tangents = [];
  for (let i = 0; i <= steps; i++) {
    const t = i / steps;
    const u = 1 - t;
    const x = u * u * u * x0 + 3 * u * u * t * cx1 + 3 * u * t * t * cx2 + t * t * t * x3;
    const y = u * u * u * y0 + 3 * u * u * t * cy1 + 3 * u * t * t * cy2 + t * t * t * y3;
    const dx = 3 * u * u * (cx1 - x0) + 6 * u * t * (cx2 - cx1) + 3 * t * t * (x3 - cx2);
    const dy = 3 * u * u * (cy1 - y0) + 6 * u * t * (cy2 - cy1) + 3 * t * t * (y3 - cy2);
    const len = Math.hypot(dx, dy) || 1;
    pts.push([x, y]);
    tangents.push([dx / len, dy / len]);
  }

  const upper = [];
  const lower = [];
  for (let i = 0; i <= steps; i++) {
    const t = i / steps;
    const r = rStart + (rEnd - rStart) * t;
    const nx = -tangents[i][1];
    const ny = tangents[i][0];
    upper.push([pts[i][0] + nx * r, pts[i][1] + ny * r]);
    lower.push([pts[i][0] - nx * r, pts[i][1] - ny * r]);
  }

  const poly = [...upper, ...lower.reverse()];
  const d =
    'M ' +
    poly.map((p) => `${round1(p[0])} ${round1(p[1])}`).join(' L ') +
    ' Z';
  return { d, poly };
}

function drawRoundedRectCanvas(c, x, y, w, h, r) {
  const rad = Math.max(0, Math.min(r, w / 2, h / 2));
  c.beginPath();
  c.moveTo(x + rad, y);
  c.lineTo(x + w - rad, y);
  c.quadraticCurveTo(x + w, y, x + w, y + rad);
  c.lineTo(x + w, y + h - rad);
  c.quadraticCurveTo(x + w, y + h, x + w - rad, y + h);
  c.lineTo(x + rad, y + h);
  c.quadraticCurveTo(x, y + h, x, y + h - rad);
  c.lineTo(x, y + rad);
  c.quadraticCurveTo(x, y, x + rad, y);
  c.closePath();
}

/* ---------- Main Editor Factory ---------- */

export function createEditor(container, note, ctx = {}) {
  injectStyles();

  let theme = ctx.theme === 'dark' ? 'dark' : 'light';
  const state = normalizeContent(note?.content, note?.title || '中心主题');

  let selectedId = state.rootId;
  let editingId = null;
  let editingPrevText = '';
  let editingInputEl = null;
  let editingDirty = false;
  let openPopover = null; // null | 'color' | 'help'
  let destroyed = false;

  // Layout cache
  let layoutMap = new Map(); // id -> { id, node, x, y, w, h, cx, cy, depth, side, colorId, visibleChildren, totalChildren, hiddenDescendantCount, metrics }
  let edgesList = []; // { parentId, childId, d, poly, colorId, depth }

  // Drag-to-reparent & panning state
  let isPanning = false;
  let panStart = null;
  let dragNode = null; // { id, startX, startY, active, ghostEl, dropTargetId, pointerWorld }

  // Undo / Redo history
  const history = [];
  let historyIndex = -1;

  function snapshotPayload() {
    return {
      layout: state.layout,
      rootId: state.rootId,
      nodes: deepClone(state.nodes),
    };
  }

  function pushHistory(emitChange = true) {
    if (historyIndex < history.length - 1) {
      history.splice(historyIndex + 1);
    }
    history.push(snapshotPayload());
    if (history.length > MAX_HISTORY) history.shift();
    historyIndex = history.length - 1;
    updateToolbarUI();
    if (emitChange && typeof ctx.onChange === 'function') {
      ctx.onChange(getContent());
    }
  }

  function restoreHistory(idx) {
    if (idx < 0 || idx >= history.length) return;
    historyIndex = idx;
    const snap = deepClone(history[idx]);
    state.layout = snap.layout;
    state.rootId = snap.rootId;
    state.nodes = snap.nodes;
    if (!state.nodes[selectedId]) selectedId = state.rootId;
    editingId = null;
    rebuildAndRender();
    if (typeof ctx.onChange === 'function') {
      ctx.onChange(getContent());
    }
  }

  /* ---------- Build DOM ---------- */

  container.innerHTML = '';
  const root = document.createElement('div');
  root.className = 'rn-mm-root';
  root.dataset.theme = theme;

  const stage = document.createElement('div');
  stage.className = 'rn-mm-stage';
  stage.tabIndex = 0;

  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('class', 'rn-mm-svg');
  const svgTransformG = document.createElementNS('http://www.w3.org/2000/svg', 'g');
  const svgBranchesG = document.createElementNS('http://www.w3.org/2000/svg', 'g');
  const svgPreviewG = document.createElementNS('http://www.w3.org/2000/svg', 'g');
  svgTransformG.appendChild(svgBranchesG);
  svgTransformG.appendChild(svgPreviewG);
  svg.appendChild(svgTransformG);

  const worldLayer = document.createElement('div');
  worldLayer.className = 'rn-mm-world';

  stage.appendChild(svg);
  stage.appendChild(worldLayer);
  root.appendChild(stage);

  // Bottom-center unified floating pill toolbar
  const toolbar = document.createElement('div');
  toolbar.className = 'rn-mm-pill rn-mm-toolbar';
  root.appendChild(toolbar);

  // Color popover
  const colorPopover = document.createElement('div');
  colorPopover.className = 'rn-mm-popover';
  root.appendChild(colorPopover);

  // Help popover
  const helpPopover = document.createElement('div');
  helpPopover.className = 'rn-mm-popover is-right';
  helpPopover.innerHTML = `
    <div><span class="rn-mm-kbd">Tab</span>添加子节点</div>
    <div><span class="rn-mm-kbd">Enter</span>添加同级节点</div>
    <div><span class="rn-mm-kbd">Space</span>或双击编辑文字</div>
    <div><span class="rn-mm-kbd">方向键</span>在节点间导航</div>
    <div><span class="rn-mm-kbd">${IS_MAC ? '⌫' : 'Del'}</span>删除选中分支</div>
    <div><span class="rn-mm-kbd">拖拽节点</span>重挂父节点</div>
  `;
  root.appendChild(helpPopover);

  // Bottom-right viewport pill
  const vpPill = document.createElement('div');
  vpPill.className = 'rn-mm-pill rn-mm-viewport-pill';
  root.appendChild(vpPill);

  container.appendChild(root);

  /* ---------- Build Toolbar Controls ---------- */

  const btns = {};
  function makeBtn(key, icon, text, title, extraClass = '') {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = `rn-mm-btn ${text ? '' : 'is-icon-only'} ${extraClass}`.trim();
    btn.title = title;
    btn.innerHTML = text ? `${icon}<span class="rn-mm-btn-text">${text}</span>` : icon;
    btns[key] = btn;
    return btn;
  }
  const sep = () => {
    const s = document.createElement('span');
    s.className = 'rn-mm-sep';
    return s;
  };

  toolbar.appendChild(makeBtn('addChild', ICONS.addChild, '子节点', '添加子节点 (Tab)'));
  toolbar.appendChild(makeBtn('addSibling', ICONS.addSibling, '同级', '添加同级节点 (Enter)'));
  toolbar.appendChild(sep());
  toolbar.appendChild(makeBtn('color', ICONS.palette, '配色', '分支配色'));
  toolbar.appendChild(makeBtn('layout', ICONS.layoutBalanced, '左右均衡', '切换排版：左右均衡 / 向右树'));
  toolbar.appendChild(makeBtn('fit', ICONS.fit, '', IS_MAC ? '居中适配视图 (⌘0)' : '居中适配视图 (Ctrl+0)'));
  toolbar.appendChild(sep());
  toolbar.appendChild(makeBtn('undo', ICONS.undo, '', IS_MAC ? '撤销 (⌘Z)' : '撤销 (Ctrl+Z)'));
  toolbar.appendChild(makeBtn('redo', ICONS.redo, '', IS_MAC ? '重做 (⇧⌘Z)' : '重做 (Ctrl+Y)'));
  toolbar.appendChild(makeBtn('delete', ICONS.trash, '', IS_MAC ? '删除选中分支 (⌫)' : '删除选中分支 (Del)', 'is-danger'));

  // Color popover chips
  const colorChips = [];
  for (const c of MORANDI_BRANCH_COLORS) {
    const chip = document.createElement('button');
    chip.type = 'button';
    chip.className = 'rn-mm-color-chip';
    chip.title = c.name;
    chip.dataset.colorId = c.id;
    chip.addEventListener('click', (e) => {
      e.stopPropagation();
      const node = state.nodes[selectedId];
      if (!node) return;
      node.color = c.id;
      pushHistory(true);
      rebuildAndRender();
      setPopover(null);
    });
    colorPopover.appendChild(chip);
    colorChips.push(chip);
  }
  const resetColorBtn = document.createElement('button');
  resetColorBtn.type = 'button';
  resetColorBtn.className = 'rn-mm-color-reset';
  resetColorBtn.textContent = '默认';
  resetColorBtn.title = '继承上级分支颜色';
  resetColorBtn.addEventListener('click', (e) => {
    e.stopPropagation();
    const node = state.nodes[selectedId];
    if (!node) return;
    node.color = null;
    pushHistory(true);
    rebuildAndRender();
    setPopover(null);
  });
  colorPopover.appendChild(resetColorBtn);

  // Viewport pill
  const zoomOutBtn = makeBtn('zoomOut', ICONS.minus, '', '缩小');
  const zoomLabelBtn = document.createElement('button');
  zoomLabelBtn.type = 'button';
  zoomLabelBtn.className = 'rn-mm-zoom-label';
  zoomLabelBtn.title = '重置为 100%';
  zoomLabelBtn.textContent = '100%';
  const zoomInBtn = makeBtn('zoomIn', ICONS.plus, '', '放大');
  const vpFitBtn = makeBtn('vpFit', ICONS.fit, '', '居中适配');
  const helpBtn = makeBtn('help', ICONS.help, '', '快捷键提示');

  vpPill.appendChild(zoomOutBtn);
  vpPill.appendChild(zoomLabelBtn);
  vpPill.appendChild(zoomInBtn);
  vpPill.appendChild(sep());
  vpPill.appendChild(vpFitBtn);
  vpPill.appendChild(helpBtn);

  function setPopover(name) {
    openPopover = openPopover === name ? null : name;
    colorPopover.classList.toggle('is-open', openPopover === 'color');
    helpPopover.classList.toggle('is-open', openPopover === 'help');
    btns.color.classList.toggle('is-active', openPopover === 'color');
    btns.help.classList.toggle('is-active', openPopover === 'help');
  }

  function updateToolbarUI() {
    const isRootSelected = selectedId === state.rootId;
    btns.addSibling.disabled = isRootSelected;
    btns.delete.disabled = isRootSelected;
    btns.undo.disabled = historyIndex <= 0;
    btns.redo.disabled = historyIndex >= history.length - 1;

    const isBalanced = state.layout === 'balanced';
    btns.layout.innerHTML = `${isBalanced ? ICONS.layoutBalanced : ICONS.layoutRight}<span class="rn-mm-btn-text">${isBalanced ? '左右均衡' : '向右树'}</span>`;

    const selNode = state.nodes[selectedId];
    for (const chip of colorChips) {
      const id = chip.dataset.colorId;
      chip.style.background = resolveBranchColor(id, theme);
      chip.classList.toggle('is-active', selNode?.color === id);
    }

    zoomLabelBtn.textContent = `${Math.round(state.viewport.zoom * 100)}%`;
  }

  // Toolbar click handlers
  btns.addChild.addEventListener('click', () => { setPopover(null); addChildNode(selectedId); });
  btns.addSibling.addEventListener('click', () => { setPopover(null); addSiblingNode(selectedId); });
  btns.color.addEventListener('click', (e) => { e.stopPropagation(); setPopover('color'); });
  btns.layout.addEventListener('click', () => {
    setPopover(null);
    state.layout = state.layout === 'balanced' ? 'right' : 'balanced';
    pushHistory(true);
    rebuildAndRender();
    fitToView();
  });
  btns.fit.addEventListener('click', () => { setPopover(null); fitToView(); });
  btns.undo.addEventListener('click', () => { setPopover(null); undo(); });
  btns.redo.addEventListener('click', () => { setPopover(null); redo(); });
  btns.delete.addEventListener('click', () => { setPopover(null); deleteSelectedSubtree(); });

  zoomOutBtn.addEventListener('click', () => zoomBy(1 / 1.2));
  zoomInBtn.addEventListener('click', () => zoomBy(1.2));
  zoomLabelBtn.addEventListener('click', () => {
    state.viewport.zoom = 1;
    centerOnRoot();
  });
  vpFitBtn.addEventListener('click', () => fitToView());
  helpBtn.addEventListener('click', (e) => { e.stopPropagation(); setPopover('help'); });

  /* ---------- Tree Helpers ---------- */

  function getChildren(parentId) {
    return Object.values(state.nodes)
      .filter((n) => n.parentId === parentId)
      .sort((a, b) => (a.order - b.order) || a.id.localeCompare(b.id));
  }

  function countDescendants(nodeId) {
    const kids = getChildren(nodeId);
    let count = kids.length;
    for (const k of kids) count += countDescendants(k.id);
    return count;
  }

  function isDescendant(candidateId, ancestorId) {
    let cur = state.nodes[candidateId];
    const guard = new Set();
    while (cur && cur.parentId && !guard.has(cur.id)) {
      if (cur.parentId === ancestorId) return true;
      guard.add(cur.id);
      cur = state.nodes[cur.parentId];
    }
    return false;
  }

  function reindexChildren(parentId) {
    const kids = getChildren(parentId);
    kids.forEach((k, idx) => {
      k.order = idx;
    });
  }

  /* ---------- Deterministic Auto-Layout ---------- */

  function computeLayout() {
    layoutMap = new Map();
    edgesList = [];

    const rootNode = state.nodes[state.rootId];
    if (!rootNode) return;

    const H_GAP_ROOT = 74;
    const H_GAP_DEEP = 54;
    const V_GAP_TOP = 24;
    const V_GAP_DEEP = 15;

    // Build layout info recursively and compute subtree heights
    function buildSubtree(node, depth, side, inheritedColor) {
      const allChildren = getChildren(node.id);
      const visibleChildren = node.collapsed ? [] : allChildren;
      const metrics = measureNodeBox(node.text, depth);
      const colorId = node.color || inheritedColor;

      const info = {
        id: node.id,
        node,
        depth,
        side,
        colorId,
        w: metrics.w,
        h: metrics.h,
        metrics,
        totalChildren: allChildren.length,
        hiddenDescendantCount: node.collapsed ? countDescendants(node.id) : 0,
        visibleChildren: [],
        subtreeH: metrics.h,
        x: 0,
        y: 0,
        cx: 0,
        cy: 0,
      };

      const vGap = depth === 0 ? V_GAP_TOP : V_GAP_DEEP;
      if (visibleChildren.length > 0) {
        let sumH = 0;
        for (const ch of visibleChildren) {
          const chInfo = buildSubtree(ch, depth + 1, side, colorId);
          info.visibleChildren.push(chInfo);
          sumH += chInfo.subtreeH;
        }
        sumH += (visibleChildren.length - 1) * vGap;
        info.subtreeH = Math.max(info.h, sumH);
      }

      layoutMap.set(node.id, info);
      return info;
    }

    const rootMetrics = measureNodeBox(rootNode.text, 0);
    const rootChildrenAll = getChildren(rootNode.id);
    const rootVisible = rootNode.collapsed ? [] : rootChildrenAll;

    const rootInfo = {
      id: rootNode.id,
      node: rootNode,
      depth: 0,
      side: 'center',
      colorId: rootNode.color || '#4B8B78',
      w: rootMetrics.w,
      h: rootMetrics.h,
      metrics: rootMetrics,
      totalChildren: rootChildrenAll.length,
      hiddenDescendantCount: rootNode.collapsed ? countDescendants(rootNode.id) : 0,
      visibleChildren: [],
      subtreeH: rootMetrics.h,
      x: round1(-rootMetrics.w / 2),
      y: round1(-rootMetrics.h / 2),
      cx: 0,
      cy: 0,
    };
    layoutMap.set(rootNode.id, rootInfo);

    // Split level-1 branches by layout mode
    const rightGroup = [];
    const leftGroup = [];
    const splitIdx = state.layout === 'balanced' ? Math.ceil(rootVisible.length / 2) : rootVisible.length;

    rootVisible.forEach((child, idx) => {
      const side = idx < splitIdx ? 'right' : 'left';
      const defaultColor = child.color || AUTO_BRANCH_CYCLE[idx % AUTO_BRANCH_CYCLE.length];
      const info = buildSubtree(child, 1, side, defaultColor);
      rootInfo.visibleChildren.push(info);
      if (side === 'right') rightGroup.push(info);
      else leftGroup.push(info);
    });

    function placeChildrenOf(parentInfo, group, side) {
      if (group.length === 0) return;
      const isRoot = parentInfo.depth === 0;
      const hGap = isRoot ? H_GAP_ROOT : H_GAP_DEEP;
      const vGap = isRoot ? V_GAP_TOP : V_GAP_DEEP;
      const totalH = group.reduce((acc, g) => acc + g.subtreeH, 0) + (group.length - 1) * vGap;
      let cursorY = parentInfo.cy - totalH / 2;

      for (const ch of group) {
        const cy = cursorY + ch.subtreeH / 2;
        const x =
          side === 'right'
            ? parentInfo.x + parentInfo.w + hGap
            : parentInfo.x - hGap - ch.w;
        ch.x = round1(x);
        ch.y = round1(cy - ch.h / 2);
        ch.cx = round1(ch.x + ch.w / 2);
        ch.cy = round1(cy);

        // Edge geometry (organic tapered curved cubic Bezier)
        const dir = side === 'right' ? 1 : -1;
        const x0 = isRoot ? (side === 'right' ? parentInfo.x + parentInfo.w - 4 : parentInfo.x + 4) : (side === 'right' ? parentInfo.x + parentInfo.w : parentInfo.x);
        const y0 = parentInfo.cy;
        const x3 = side === 'right' ? ch.x : ch.x + ch.w;
        const y3 = ch.cy;
        const dx = Math.abs(x3 - x0);
        const cx1 = x0 + dir * dx * 0.46;
        const cy1 = y0;
        const cx2 = x3 - dir * dx * 0.46;
        const cy2 = y3;
        const rStart = isRoot ? 2.6 : 1.65;
        const rEnd = isRoot ? 1.15 : 0.85;
        const tapered = buildTaperedBezierPath(x0, y0, cx1, cy1, cx2, cy2, x3, y3, rStart, rEnd);

        edgesList.push({
          parentId: parentInfo.id,
          childId: ch.id,
          d: tapered.d,
          poly: tapered.poly,
          colorId: ch.colorId,
          depth: parentInfo.depth,
        });

        placeChildrenOf(ch, ch.visibleChildren, side);
        cursorY += ch.subtreeH + vGap;
      }
    }

    placeChildrenOf(rootInfo, rightGroup, 'right');
    placeChildrenOf(rootInfo, leftGroup, 'left');
  }

  /* ---------- Rendering SVG + HTML ---------- */

  function applyViewportTransform() {
    const t = `translate(${round1(state.viewport.x)}, ${round1(state.viewport.y)}) scale(${state.viewport.zoom})`;
    svgTransformG.setAttribute('transform', t);
    worldLayer.style.transform = `translate(${round1(state.viewport.x)}px, ${round1(state.viewport.y)}px) scale(${state.viewport.zoom})`;
    updateToolbarUI();
  }

  function rebuildAndRender() {
    computeLayout();

    // Render SVG tapered Bezier branches
    svgBranchesG.innerHTML = '';
    for (const edge of edgesList) {
      const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
      path.setAttribute('d', edge.d);
      path.setAttribute('fill', resolveBranchColor(edge.colorId, theme));
      path.setAttribute('opacity', edge.depth === 0 ? '0.88' : '0.72');
      svgBranchesG.appendChild(path);
    }

    // Render HTML pill nodes
    worldLayer.innerHTML = '';
    editingInputEl = null;
    for (const info of layoutMap.values()) {
      const el = document.createElement('div');
      const depthClass = info.depth === 0 ? 'is-root' : info.depth === 1 ? 'is-depth-1' : 'is-depth-2';
      el.className = `rn-mm-node ${depthClass}`;
      if (info.id === selectedId) el.classList.add('is-selected');
      el.dataset.nodeId = info.id;
      el.style.left = `${info.x}px`;
      el.style.top = `${info.y}px`;
      el.style.width = `${info.w}px`;
      el.style.height = `${info.h}px`;

      const branchColor = resolveBranchColor(info.colorId, theme);
      el.style.setProperty('--node-color', branchColor);
      if (info.depth === 0 && info.node.color) {
        el.style.background = branchColor;
      } else if (info.depth === 1) {
        el.style.setProperty('--node-border', hexToRgba(branchColor, theme === 'dark' ? 0.52 : 0.42));
      } else if (info.depth >= 2) {
        el.style.setProperty('--node-border', hexToRgba(branchColor, theme === 'dark' ? 0.34 : 0.25));
      }

      if (info.depth >= 1) {
        const dot = document.createElement('span');
        dot.className = 'rn-mm-accent-dot';
        dot.style.background = branchColor;
        el.appendChild(dot);
      }

      if (editingId === info.id) {
        const ta = document.createElement('textarea');
        ta.className = 'rn-mm-edit-input';
        ta.value = info.node.text;
        ta.rows = Math.max(1, info.metrics.lines.length);
        editingInputEl = ta;
        ta.addEventListener('pointerdown', (e) => e.stopPropagation());
        ta.addEventListener('input', (e) => {
          if (!e.isComposing && !destroyed && editingId === info.id) {
            editingDirty = true;
            ctx.onChange?.(getContent());
          }
        });
        ta.addEventListener('compositionend', () => {
          if (!destroyed && editingId === info.id) {
            editingDirty = true;
            ctx.onChange?.(getContent());
          }
        });
        ta.addEventListener('keydown', (e) => {
          if (e.isComposing || e.keyCode === 229) {
            e.stopPropagation();
            return;
          }
          if ((e.ctrlKey || e.metaKey) && !e.altKey) {
            const k = e.key.toLowerCase();
            if (k === 's' || k === 'l' || k === 'k' || k === ',' || k === 'n') {
              return;
            }
          }
          if (e.key === 'Enter' && !e.shiftKey) {
            e.preventDefault();
            e.stopPropagation();
            commitInlineEdit(ta.value);
          } else if (e.key === 'Escape') {
            e.preventDefault();
            e.stopPropagation();
            cancelInlineEdit();
          } else if (e.key === 'Tab') {
            e.preventDefault();
            e.stopPropagation();
            commitInlineEdit(ta.value);
            addChildNode(info.id);
          } else {
            e.stopPropagation();
          }
        });
        ta.addEventListener('blur', () => {
          if (editingId === info.id && !destroyed) {
            commitInlineEdit(ta.value);
          }
        });
        el.appendChild(ta);
        requestAnimationFrame(() => {
          if (destroyed || editingId !== info.id) return;
          ta.focus();
          ta.select();
        });
      } else {
        const label = document.createElement('span');
        label.className = 'rn-mm-label';
        label.textContent = info.node.text || '新主题';
        el.appendChild(label);
      }

      // Collapse / Expand pill badge
      if (info.totalChildren > 0 && info.depth >= 1) {
        const cBtn = document.createElement('button');
        cBtn.type = 'button';
        cBtn.className = `rn-mm-collapse-btn ${info.side === 'left' ? 'is-left' : 'is-right'} ${info.node.collapsed ? 'is-collapsed' : ''}`;
        cBtn.title = info.node.collapsed ? `展开 (${info.hiddenDescendantCount} 个节点)` : '收起分支';
        cBtn.textContent = info.node.collapsed ? `+${info.hiddenDescendantCount}` : '−';
        cBtn.addEventListener('pointerdown', (e) => e.stopPropagation());
        cBtn.addEventListener('click', (e) => {
          e.stopPropagation();
          info.node.collapsed = !info.node.collapsed;
          pushHistory(true);
          rebuildAndRender();
        });
        el.appendChild(cBtn);
      }

      // Node pointer interactions (select, double-click edit, drag-to-reparent)
      el.addEventListener('pointerdown', (e) => onNodePointerDown(e, info));
      el.addEventListener('dblclick', (e) => {
        e.stopPropagation();
        startInlineEdit(info.id);
      });

      worldLayer.appendChild(el);
    }

    applyViewportTransform();
  }

  /* ---------- Editing & Tree Mutations ---------- */

  function selectNode(id, focusStage = true) {
    if (!state.nodes[id]) return;
    selectedId = id;
    worldLayer.querySelectorAll('.rn-mm-node').forEach((el) => {
      el.classList.toggle('is-selected', el.dataset.nodeId === selectedId);
    });
    updateToolbarUI();
    if (focusStage && !editingId) {
      stage.focus({ preventScroll: true });
    }
  }

  function startInlineEdit(id) {
    if (!state.nodes[id]) return;
    selectedId = id;
    editingId = id;
    editingPrevText = state.nodes[id].text;
    editingDirty = false;
    setPopover(null);
    rebuildAndRender();
  }

  function commitInlineEdit(newText, emitChange = true, restoreFocus = true) {
    if (!editingId) return;
    const id = editingId;
    editingId = null;
    editingInputEl = null;
    editingDirty = false;
    const node = state.nodes[id];
    if (node) {
      const cleaned = String(newText ?? '').trim();
      const finalText = cleaned || editingPrevText || '新主题';
      const changed = finalText !== editingPrevText;
      node.text = finalText;
      if (changed) pushHistory(emitChange);
    }
    if (!destroyed) {
      rebuildAndRender();
      if (restoreFocus) stage.focus({ preventScroll: true });
    }
  }

  function cancelInlineEdit() {
    if (!editingId) return;
    const wasDirty = editingDirty;
    const node = state.nodes[editingId];
    if (node) node.text = editingPrevText;
    editingId = null;
    editingInputEl = null;
    editingDirty = false;
    if (!destroyed) {
      rebuildAndRender();
      if (wasDirty) ctx.onChange?.(getContent());
      stage.focus({ preventScroll: true });
    }
  }

  function addChildNode(parentId) {
    const parent = state.nodes[parentId];
    if (!parent) return;
    parent.collapsed = false;
    const kids = getChildren(parentId);
    const id = uid('n');
    const isTop = parentId === state.rootId;
    state.nodes[id] = {
      id,
      parentId,
      text: isTop ? '新分支' : '子主题',
      color: null,
      collapsed: false,
      order: kids.length,
    };
    selectedId = id;
    pushHistory(true);
    startInlineEdit(id);
  }

  function addSiblingNode(nodeId) {
    const node = state.nodes[nodeId];
    if (!node) return;
    if (!node.parentId || nodeId === state.rootId) {
      addChildNode(state.rootId);
      return;
    }
    const parentId = node.parentId;
    const siblings = getChildren(parentId);
    const idx = siblings.findIndex((s) => s.id === nodeId);
    const id = uid('n');
    const newNode = {
      id,
      parentId,
      text: parentId === state.rootId ? '新分支' : '同级主题',
      color: null,
      collapsed: false,
      order: idx + 1,
    };
    siblings.splice(idx + 1, 0, newNode);
    siblings.forEach((s, i) => { s.order = i; });
    state.nodes[id] = newNode;
    selectedId = id;
    pushHistory(true);
    startInlineEdit(id);
  }

  function deleteSelectedSubtree() {
    if (!selectedId || selectedId === state.rootId) {
      ctx.onNotify?.('根节点不可删除', 'info');
      return;
    }
    const target = state.nodes[selectedId];
    if (!target) return;
    const parentId = target.parentId || state.rootId;
    const siblings = getChildren(parentId);
    const idx = siblings.findIndex((s) => s.id === selectedId);

    // Collect full subtree
    const toDelete = new Set();
    const stack = [selectedId];
    while (stack.length) {
      const cur = stack.pop();
      toDelete.add(cur);
      for (const n of Object.values(state.nodes)) {
        if (n.parentId === cur) stack.push(n.id);
      }
    }
    for (const id of toDelete) {
      delete state.nodes[id];
    }
    reindexChildren(parentId);

    // Pick next sensible selection
    const remaining = getChildren(parentId);
    if (remaining.length > 0) {
      selectedId = remaining[Math.min(idx, remaining.length - 1)].id;
    } else {
      selectedId = parentId;
    }

    pushHistory(true);
    rebuildAndRender();
    stage.focus({ preventScroll: true });
  }

  /* ---------- Drag-to-Reparent ---------- */

  function screenToWorld(clientX, clientY) {
    const rect = stage.getBoundingClientRect();
    return {
      x: (clientX - rect.left - state.viewport.x) / state.viewport.zoom,
      y: (clientY - rect.top - state.viewport.y) / state.viewport.zoom,
      sx: clientX - rect.left,
      sy: clientY - rect.top,
    };
  }

  function onNodePointerDown(e, info) {
    if (e.button !== 0 || editingId === info.id) return;
    e.stopPropagation();
    setPopover(null);
    selectNode(info.id, true);

    if (info.id === state.rootId) return; // Root cannot be reparented

    dragNode = {
      id: info.id,
      startClientX: e.clientX,
      startClientY: e.clientY,
      active: false,
      ghostEl: null,
      dropTargetId: null,
    };
  }

  function findDropTarget(wx, wy, draggedId) {
    let bestId = null;
    let bestDist = Infinity;
    for (const info of layoutMap.values()) {
      if (info.id === draggedId) continue;
      if (isDescendant(info.id, draggedId)) continue;
      // Hit test with generous padding around node pill
      const pad = 16;
      if (wx >= info.x - pad && wx <= info.x + info.w + pad && wy >= info.y - pad && wy <= info.y + info.h + pad) {
        const d = Math.hypot(wx - info.cx, wy - info.cy);
        if (d < bestDist) {
          bestDist = d;
          bestId = info.id;
        }
      }
    }
    return bestId;
  }

  function renderDropPreview(targetId, wx, wy) {
    svgPreviewG.innerHTML = '';
    worldLayer.querySelectorAll('.rn-mm-node.is-drop-target').forEach((el) => el.classList.remove('is-drop-target'));
    if (!targetId) return;

    const targetEl = worldLayer.querySelector(`.rn-mm-node[data-node-id="${CSS.escape(targetId)}"]`);
    if (targetEl) targetEl.classList.add('is-drop-target');

    const tInfo = layoutMap.get(targetId);
    if (!tInfo) return;
    const toRight = wx >= tInfo.cx;
    const x0 = toRight ? tInfo.x + tInfo.w : tInfo.x;
    const y0 = tInfo.cy;
    const dx = Math.max(36, Math.abs(wx - x0) * 0.5);
    const dir = toRight ? 1 : -1;
    const d = `M ${round1(x0)} ${round1(y0)} C ${round1(x0 + dir * dx)} ${round1(y0)}, ${round1(wx - dir * dx)} ${round1(wy)}, ${round1(wx)} ${round1(wy)}`;

    const accent = theme === 'dark' ? '#6BB39B' : '#4B8B78';
    const glow = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    glow.setAttribute('d', d);
    glow.setAttribute('fill', 'none');
    glow.setAttribute('stroke', accent);
    glow.setAttribute('stroke-width', '5');
    glow.setAttribute('stroke-linecap', 'round');
    glow.setAttribute('opacity', '0.24');

    const arc = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    arc.setAttribute('d', d);
    arc.setAttribute('fill', 'none');
    arc.setAttribute('stroke', accent);
    arc.setAttribute('stroke-width', '2.2');
    arc.setAttribute('stroke-dasharray', '6 5');
    arc.setAttribute('stroke-linecap', 'round');

    svgPreviewG.appendChild(glow);
    svgPreviewG.appendChild(arc);
  }

  function cleanupDrag() {
    if (!dragNode) return;
    if (dragNode.ghostEl) dragNode.ghostEl.remove();
    worldLayer.querySelectorAll('.is-dragging-src, .is-drop-target').forEach((el) => {
      el.classList.remove('is-dragging-src', 'is-drop-target');
    });
    svgPreviewG.innerHTML = '';
    dragNode = null;
  }

  /* ---------- Stage Panning, Zooming & Global Pointer ---------- */

  stage.addEventListener('pointerdown', (e) => {
    if (e.button !== 0 && e.button !== 1) return;
    setPopover(null);
    if (editingId) {
      const input = worldLayer.querySelector('.rn-mm-edit-input');
      commitInlineEdit(input ? input.value : editingPrevText);
    }
    stage.focus({ preventScroll: true });
    isPanning = true;
    stage.classList.add('is-panning');
    panStart = {
      x: e.clientX,
      y: e.clientY,
      vx: state.viewport.x,
      vy: state.viewport.y,
    };
  });

  const onWindowPointerMove = (e) => {
    if (isPanning && panStart) {
      state.viewport.x = round1(panStart.vx + (e.clientX - panStart.x));
      state.viewport.y = round1(panStart.vy + (e.clientY - panStart.y));
      applyViewportTransform();
      return;
    }

    if (dragNode) {
      const dist = Math.hypot(e.clientX - dragNode.startClientX, e.clientY - dragNode.startClientY);
      if (!dragNode.active && dist >= 7) {
        dragNode.active = true;
        const srcEl = worldLayer.querySelector(`.rn-mm-node[data-node-id="${CSS.escape(dragNode.id)}"]`);
        if (srcEl) srcEl.classList.add('is-dragging-src');
        const ghost = document.createElement('div');
        ghost.className = 'rn-mm-drag-ghost';
        ghost.textContent = state.nodes[dragNode.id]?.text || '';
        root.appendChild(ghost);
        dragNode.ghostEl = ghost;
      }

      if (dragNode.active) {
        const pt = screenToWorld(e.clientX, e.clientY);
        dragNode.ghostEl.style.left = `${pt.sx}px`;
        dragNode.ghostEl.style.top = `${pt.sy}px`;
        const targetId = findDropTarget(pt.x, pt.y, dragNode.id);
        dragNode.dropTargetId = targetId;
        renderDropPreview(targetId, pt.x, pt.y);
      }
    }
  };

  const onWindowPointerUp = () => {
    if (isPanning) {
      isPanning = false;
      panStart = null;
      stage.classList.remove('is-panning');
    }

    if (dragNode) {
      const { id, active, dropTargetId } = dragNode;
      cleanupDrag();
      if (active && dropTargetId && state.nodes[id] && state.nodes[dropTargetId]) {
        const node = state.nodes[id];
        if (node.parentId !== dropTargetId && !isDescendant(dropTargetId, id)) {
          const oldParent = node.parentId;
          node.parentId = dropTargetId;
          state.nodes[dropTargetId].collapsed = false;
          node.order = getChildren(dropTargetId).length;
          if (oldParent) reindexChildren(oldParent);
          reindexChildren(dropTargetId);
          selectedId = id;
          pushHistory(true);
          rebuildAndRender();
        }
      }
    }
  };

  const onWindowPointerCancel = () => {
    if (isPanning) {
      isPanning = false;
      panStart = null;
      stage.classList.remove('is-panning');
    }
    if (dragNode) {
      cleanupDrag();
    }
  };

  window.addEventListener('pointermove', onWindowPointerMove);
  window.addEventListener('pointerup', onWindowPointerUp);
  window.addEventListener('pointercancel', onWindowPointerCancel);
  window.addEventListener('blur', onWindowPointerCancel);

  // Smooth Wheel pan & Ctrl+wheel zoom
  stage.addEventListener(
    'wheel',
    (e) => {
      e.preventDefault();
      const rect = stage.getBoundingClientRect();
      const sx = e.clientX - rect.left;
      const sy = e.clientY - rect.top;
      if (e.ctrlKey || e.metaKey) {
        const factor = Math.exp(-e.deltaY * 0.0018);
        zoomAround(state.viewport.zoom * factor, sx, sy);
      } else {
        state.viewport.x = round1(state.viewport.x - e.deltaX);
        state.viewport.y = round1(state.viewport.y - e.deltaY);
        applyViewportTransform();
      }
    },
    { passive: false }
  );

  function zoomAround(newZoom, sx, sy) {
    const clamped = clamp(newZoom, MIN_ZOOM, MAX_ZOOM);
    const ratio = clamped / state.viewport.zoom;
    state.viewport.x = round1(sx - (sx - state.viewport.x) * ratio);
    state.viewport.y = round1(sy - (sy - state.viewport.y) * ratio);
    state.viewport.zoom = round2(clamped);
    applyViewportTransform();
  }

  function zoomBy(factor) {
    const rect = stage.getBoundingClientRect();
    zoomAround(state.viewport.zoom * factor, rect.width / 2, rect.height / 2);
  }

  function centerOnRoot() {
    const rect = stage.getBoundingClientRect();
    state.viewport.x = round1(rect.width / 2);
    state.viewport.y = round1((rect.height - 40) / 2);
    applyViewportTransform();
  }

  function computeGraphBounds() {
    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;
    for (const info of layoutMap.values()) {
      minX = Math.min(minX, info.x);
      minY = Math.min(minY, info.y);
      maxX = Math.max(maxX, info.x + info.w);
      maxY = Math.max(maxY, info.y + info.h);
    }
    if (!Number.isFinite(minX)) return { x: -100, y: -60, w: 200, h: 120 };
    return { x: minX, y: minY, w: maxX - minX, h: maxY - minY };
  }

  function fitToView() {
    const rect = stage.getBoundingClientRect();
    if (rect.width < 10 || rect.height < 10) return;
    const bounds = computeGraphBounds();
    const padX = 64;
    const padY = 72;
    const availW = Math.max(120, rect.width - padX * 2);
    const availH = Math.max(120, rect.height - padY * 2 - 40);
    const zoom = clamp(Math.min(availW / Math.max(1, bounds.w), availH / Math.max(1, bounds.h), 1.15), MIN_ZOOM, MAX_ZOOM);
    state.viewport.zoom = round2(zoom);
    state.viewport.x = round1(rect.width / 2 - (bounds.x + bounds.w / 2) * state.viewport.zoom);
    state.viewport.y = round1((rect.height - 32) / 2 - (bounds.y + bounds.h / 2) * state.viewport.zoom);
    applyViewportTransform();
  }

  /* ---------- Fast Keyboard Flow ---------- */

  function navigateArrow(key) {
    const cur = layoutMap.get(selectedId);
    if (!cur) return;

    if (key === 'ArrowUp' || key === 'ArrowDown') {
      const dir = key === 'ArrowUp' ? -1 : 1;
      if (cur.depth === 0) return;
      const parent = layoutMap.get(cur.node.parentId);
      if (!parent) return;
      const sameSideSiblings = parent.visibleChildren.filter((c) => c.side === cur.side);
      const idx = sameSideSiblings.findIndex((c) => c.id === cur.id);
      if (idx >= 0 && idx + dir >= 0 && idx + dir < sameSideSiblings.length) {
        selectNode(sameSideSiblings[idx + dir].id);
        return;
      }
      // Fallback: nearest visible node on same side above/below
      let best = null;
      let bestScore = Infinity;
      for (const cand of layoutMap.values()) {
        if (cand.id === cur.id || cand.depth === 0 || cand.side !== cur.side) continue;
        const dy = (cand.cy - cur.cy) * dir;
        if (dy <= 4) continue;
        const score = dy + Math.abs(cand.cx - cur.cx) * 1.4;
        if (score < bestScore) {
          bestScore = score;
          best = cand;
        }
      }
      if (best) selectNode(best.id);
      return;
    }

    if (key === 'ArrowRight' || key === 'ArrowLeft') {
      const goRight = key === 'ArrowRight';
      if (cur.depth === 0) {
        const targetSide = goRight ? 'right' : 'left';
        const candidates = cur.visibleChildren.filter((c) => c.side === targetSide);
        if (candidates.length > 0) {
          selectNode(candidates[Math.floor(candidates.length / 2)].id);
        }
        return;
      }

      const towardChildren = (cur.side === 'right' && goRight) || (cur.side === 'left' && !goRight);
      if (towardChildren) {
        if (cur.node.collapsed && cur.totalChildren > 0) {
          cur.node.collapsed = false;
          pushHistory(true);
          rebuildAndRender();
          const refreshed = layoutMap.get(cur.id);
          if (refreshed?.visibleChildren.length) selectNode(refreshed.visibleChildren[0].id);
        } else if (cur.visibleChildren.length > 0) {
          selectNode(cur.visibleChildren[0].id);
        }
      } else if (cur.node.parentId) {
        selectNode(cur.node.parentId);
      }
    }
  }

  function isExternalInputFocused() {
    const el = document.activeElement;
    if (!el || el === stage || el === document.body) return false;
    if (root.contains(el) && el.classList.contains('rn-mm-edit-input')) return true;
    const tag = el.tagName;
    return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || el.isContentEditable;
  }

  const onKeyDown = (e) => {
    if (!container.isConnected || destroyed) return;
    if (e.isComposing || e.keyCode === 229) return;
    if (document.querySelector('#modal-root .modal-backdrop, .lightbox-backdrop')) return;
    if (editingId) return;
    if (isExternalInputFocused()) return;

    const ctrl = e.ctrlKey || e.metaKey;
    if (ctrl && e.key.toLowerCase() === 'z') {
      e.preventDefault();
      if (e.shiftKey) redo();
      else undo();
      return;
    }
    if (ctrl && e.key.toLowerCase() === 'y') {
      e.preventDefault();
      redo();
      return;
    }
    if (ctrl && e.key === '0') {
      e.preventDefault();
      fitToView();
      return;
    }

    // Only intercept non-modifier mindmap keys when focus is inside editor or body
    const focusInEditor = document.activeElement === document.body || root.contains(document.activeElement);
    if (!focusInEditor) return;

    if (e.key === 'Tab') {
      e.preventDefault();
      addChildNode(selectedId);
    } else if (e.key === 'Enter') {
      e.preventDefault();
      addSiblingNode(selectedId);
    } else if (e.key === ' ' || e.key === 'F2') {
      e.preventDefault();
      startInlineEdit(selectedId);
    } else if (e.key === 'Delete' || e.key === 'Backspace') {
      e.preventDefault();
      deleteSelectedSubtree();
    } else if (e.key === 'ArrowUp' || e.key === 'ArrowDown' || e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
      e.preventDefault();
      navigateArrow(e.key);
    } else if (e.key === 'Escape') {
      setPopover(null);
    }
  };

  window.addEventListener('keydown', onKeyDown);

  const onDocClick = (e) => {
    if (!root.contains(e.target)) return;
    if (
      !toolbar.contains(e.target) &&
      !colorPopover.contains(e.target) &&
      !helpPopover.contains(e.target) &&
      !vpPill.contains(e.target)
    ) {
      setPopover(null);
    }
  };
  document.addEventListener('click', onDocClick);

  /* ---------- Exports: SVG, PNG, Markdown, Snapshot ---------- */

  function getExportFrame() {
    computeLayout();
    const bounds = computeGraphBounds();
    const pad = 52;
    const w = Math.max(420, Math.ceil(bounds.w + pad * 2));
    const h = Math.max(280, Math.ceil(bounds.h + pad * 2));
    const cx = bounds.x + bounds.w / 2;
    const cy = bounds.y + bounds.h / 2;
    return { x: cx - w / 2, y: cy - h / 2, w, h };
  }

  async function exportSVG() {
    if (editingId) {
      const input = worldLayer.querySelector('.rn-mm-edit-input');
      commitInlineEdit(input ? input.value : editingPrevText);
    }
    const frame = getExportFrame();
    const isDark = theme === 'dark';
    const paper = isDark ? '#212A26' : '#FCFBF8';
    const card1 = isDark ? '#27322D' : '#FCFBF8';
    const card2 = isDark ? '#26302C' : '#FCFBF8';
    const textPrimary = isDark ? '#E7EFEA' : '#232B27';
    const dotColor = isDark ? 'rgba(220,236,228,0.085)' : 'rgba(45,58,52,0.09)';

    const parts = [];
    parts.push(
      `<svg xmlns="http://www.w3.org/2000/svg" width="${Math.round(frame.w)}" height="${Math.round(frame.h)}" viewBox="0 0 ${round1(frame.w)} ${round1(frame.h)}">`
    );
    parts.push(`<defs>
      <pattern id="mmDot" width="24" height="24" patternUnits="userSpaceOnUse"><circle cx="12" cy="12" r="1" fill="${dotColor}"/></pattern>
      <filter id="mmShadow" x="-15%" y="-15%" width="130%" height="140%"><feDropShadow dx="0" dy="4" stdDeviation="6" flood-color="${isDark ? '#000000' : '#232B27'}" flood-opacity="${isDark ? '0.32' : '0.09'}"/></filter>
    </defs>`);
    parts.push(`<rect x="0" y="0" width="${round1(frame.w)}" height="${round1(frame.h)}" rx="18" fill="${paper}"/>`);
    parts.push(`<rect x="0" y="0" width="${round1(frame.w)}" height="${round1(frame.h)}" rx="18" fill="url(#mmDot)"/>`);
    parts.push(`<g transform="translate(${round1(-frame.x)}, ${round1(-frame.y)})">`);

    // Branches
    for (const edge of edgesList) {
      const col = resolveBranchColor(edge.colorId, theme);
      parts.push(`<path d="${edge.d}" fill="${col}" opacity="${edge.depth === 0 ? '0.88' : '0.72'}"/>`);
    }

    // Nodes
    for (const info of layoutMap.values()) {
      const col = resolveBranchColor(info.colorId, theme);
      const r = info.metrics.radius;
      if (info.depth === 0) {
        const bg = info.node.color ? col : '#4B8B78';
        parts.push(
          `<rect x="${info.x}" y="${info.y}" width="${info.w}" height="${info.h}" rx="${r}" fill="${bg}" filter="url(#mmShadow)"/>`
        );
      } else {
        const bg = info.depth === 1 ? card1 : card2;
        const strokeOp = info.depth === 1 ? (isDark ? 0.55 : 0.45) : (isDark ? 0.35 : 0.25);
        parts.push(
          `<rect x="${info.x}" y="${info.y}" width="${info.w}" height="${info.h}" rx="${r}" fill="${bg}" stroke="${col}" stroke-opacity="${strokeOp}" stroke-width="${info.depth === 1 ? 1.5 : 1}" filter="url(#mmShadow)"/>`
        );
        // Accent dot
        const dotX = info.x + (info.depth === 1 ? 16 : 13);
        parts.push(`<circle cx="${dotX}" cy="${info.cy}" r="3.5" fill="${col}"/>`);
      }

      // Text lines
      const lines = info.metrics.lines;
      const totalTextH = lines.length * info.metrics.lh;
      const startY = info.cy - totalTextH / 2 + info.metrics.fontSize * 0.85;
      const textFill = info.depth === 0 ? '#FCFBF8' : textPrimary;
      const fw = info.depth === 0 ? 600 : info.depth === 1 ? 500 : 400;
      const anchor = info.depth === 0 ? 'middle' : 'start';
      const tx = info.depth === 0 ? info.cx : info.x + (info.depth === 1 ? 26 : 22);
      const tspans = lines
        .map((ln, idx) => `<tspan x="${round1(tx)}" y="${round1(startY + idx * info.metrics.lh)}">${escapeXml(ln)}</tspan>`)
        .join('');
      parts.push(
        `<text fill="${textFill}" font-size="${info.metrics.fontSize}" font-weight="${fw}" text-anchor="${anchor}" font-family="${SVG_FONT_SANS}">${tspans}</text>`
      );

      // Collapsed badge
      if (info.node.collapsed && info.hiddenDescendantCount > 0 && info.depth >= 1) {
        const bx = info.side === 'left' ? info.x - 12 : info.x + info.w - 12;
        const by = info.cy - 10;
        parts.push(`<rect x="${round1(bx)}" y="${round1(by)}" width="24" height="20" rx="10" fill="${col}"/>`);
        parts.push(
          `<text x="${round1(bx + 12)}" y="${round1(info.cy + 4)}" fill="#FCFBF8" font-size="11" font-weight="600" text-anchor="middle" font-family="${SVG_FONT_SANS}">+${info.hiddenDescendantCount}</text>`
        );
      }
    }

    parts.push('</g></svg>');
    return parts.join('');
  }

  async function renderToPng(maxDim = 2400, rounded = false) {
    if (editingId) {
      const input = worldLayer.querySelector('.rn-mm-edit-input');
      commitInlineEdit(input ? input.value : editingPrevText);
    }
    const frame = getExportFrame();
    let scale = 2;
    if (Math.max(frame.w, frame.h) * scale > maxDim) {
      scale = maxDim / Math.max(frame.w, frame.h);
    }

    const off = document.createElement('canvas');
    off.width = Math.max(1, Math.round(frame.w * scale));
    off.height = Math.max(1, Math.round(frame.h * scale));
    const c = off.getContext('2d');
    const isDark = theme === 'dark';
    const paper = isDark ? '#212A26' : '#FCFBF8';
    const card1 = isDark ? '#27322D' : '#FCFBF8';
    const card2 = isDark ? '#26302C' : '#FCFBF8';
    const textPrimary = isDark ? '#E7EFEA' : '#232B27';
    const dotColor = isDark ? 'rgba(220,236,228,0.09)' : 'rgba(45,58,52,0.095)';
    const borderCol = isDark ? 'rgba(220,236,228,0.12)' : 'rgba(45,58,52,0.10)';

    c.save();
    c.scale(scale, scale);

    if (rounded) {
      drawRoundedRectCanvas(c, 0.5, 0.5, frame.w - 1, frame.h - 1, 18);
      c.save();
      c.clip();
    }

    // Background & subtle dots
    c.fillStyle = paper;
    c.fillRect(0, 0, frame.w, frame.h);
    c.fillStyle = dotColor;
    for (let x = 12; x < frame.w; x += 24) {
      for (let y = 12; y < frame.h; y += 24) {
        c.beginPath();
        c.arc(x, y, 1, 0, Math.PI * 2);
        c.fill();
      }
    }

    c.translate(-frame.x, -frame.y);

    // Draw tapered Bezier branches
    for (const edge of edgesList) {
      const col = resolveBranchColor(edge.colorId, theme);
      c.save();
      c.fillStyle = col;
      c.globalAlpha = edge.depth === 0 ? 0.88 : 0.72;
      c.beginPath();
      c.moveTo(edge.poly[0][0], edge.poly[0][1]);
      for (let i = 1; i < edge.poly.length; i++) {
        c.lineTo(edge.poly[i][0], edge.poly[i][1]);
      }
      c.closePath();
      c.fill();
      c.restore();
    }

    // Draw pill nodes
    for (const info of layoutMap.values()) {
      const col = resolveBranchColor(info.colorId, theme);
      c.save();
      c.shadowColor = isDark ? 'rgba(0,0,0,0.34)' : 'rgba(35,43,39,0.09)';
      c.shadowBlur = 12;
      c.shadowOffsetY = 4;

      drawRoundedRectCanvas(c, info.x, info.y, info.w, info.h, info.metrics.radius);
      if (info.depth === 0) {
        c.fillStyle = info.node.color ? col : '#4B8B78';
        c.fill();
      } else {
        c.fillStyle = info.depth === 1 ? card1 : card2;
        c.fill();
        c.shadowColor = 'transparent';
        c.lineWidth = info.depth === 1 ? 1.5 : 1;
        c.strokeStyle = hexToRgba(col, info.depth === 1 ? (isDark ? 0.55 : 0.45) : (isDark ? 0.35 : 0.25));
        c.stroke();
      }
      c.restore();

      if (info.depth >= 1) {
        const dotX = info.x + (info.depth === 1 ? 16 : 13);
        c.beginPath();
        c.arc(dotX, info.cy, 3.5, 0, Math.PI * 2);
        c.fillStyle = col;
        c.fill();
      }

      // Text
      c.save();
      c.font = info.metrics.font;
      c.fillStyle = info.depth === 0 ? '#FCFBF8' : textPrimary;
      c.textBaseline = 'middle';
      c.textAlign = info.depth === 0 ? 'center' : 'left';
      const lines = info.metrics.lines;
      const totalH = lines.length * info.metrics.lh;
      const firstY = info.cy - totalH / 2 + info.metrics.lh / 2;
      const tx = info.depth === 0 ? info.cx : info.x + (info.depth === 1 ? 26 : 22);
      for (let i = 0; i < lines.length; i++) {
        c.fillText(lines[i], tx, firstY + i * info.metrics.lh);
      }
      c.restore();

      // Collapsed count pill
      if (info.node.collapsed && info.hiddenDescendantCount > 0 && info.depth >= 1) {
        const bx = info.side === 'left' ? info.x - 12 : info.x + info.w - 12;
        const by = info.cy - 10;
        drawRoundedRectCanvas(c, bx, by, 24, 20, 10);
        c.fillStyle = col;
        c.fill();
        c.fillStyle = '#FCFBF8';
        c.font = `600 11px ${CANVAS_FONT_SANS}`;
        c.textAlign = 'center';
        c.textBaseline = 'middle';
        c.fillText(`+${info.hiddenDescendantCount}`, bx + 12, info.cy + 0.5);
      }
    }

    if (rounded) {
      c.restore();
      drawRoundedRectCanvas(c, 0.5, 0.5, frame.w - 1, frame.h - 1, 18);
      c.strokeStyle = borderCol;
      c.lineWidth = 1;
      c.stroke();
    }

    c.restore();
    return off.toDataURL('image/png');
  }

  async function exportPNG() {
    return renderToPng(2400, false);
  }

  async function captureSnapshot() {
    return renderToPng(1200, true);
  }

  async function exportMarkdown() {
    if (editingId) {
      const input = worldLayer.querySelector('.rn-mm-edit-input');
      commitInlineEdit(input ? input.value : editingPrevText);
    }
    const lines = [];
    const visited = new Set();

    function walk(nodeId, depth) {
      if (visited.has(nodeId)) return;
      visited.add(nodeId);
      const node = state.nodes[nodeId];
      if (!node) return;
      const cleanText = String(node.text || '').replace(/\r?\n/g, ' ').trim() || '未命名节点';
      if (depth === 0) {
        lines.push(`# ${cleanText}`);
        lines.push('');
      } else if (depth === 1) {
        lines.push(`## ${cleanText}`);
      } else {
        const indent = '  '.repeat(depth - 2);
        lines.push(`${indent}- ${cleanText}`);
      }
      const kids = getChildren(nodeId);
      for (const k of kids) walk(k.id, depth + 1);
      if (depth === 1) lines.push('');
    }

    walk(state.rootId, 0);
    return lines.join('\n').trimEnd() + '\n';
  }

  /* ---------- Public Contract Methods ---------- */

  function getContent() {
    const nodesOut = deepClone(state.nodes);
    if (editingId && nodesOut[editingId]) {
      const liveVal = editingInputEl ? editingInputEl.value : state.nodes[editingId]?.text;
      const cleaned = String(liveVal ?? '').trim();
      nodesOut[editingId].text = cleaned || editingPrevText || '新主题';
    }
    return {
      layout: state.layout,
      viewport: {
        x: round1(state.viewport.x),
        y: round1(state.viewport.y),
        zoom: round2(state.viewport.zoom),
      },
      rootId: state.rootId,
      nodes: nodesOut,
    };
  }

  function setTheme(nextTheme) {
    theme = nextTheme === 'dark' ? 'dark' : 'light';
    root.dataset.theme = theme;
    rebuildAndRender();
  }

  function undo() {
    if (editingId) cancelInlineEdit();
    if (historyIndex > 0) restoreHistory(historyIndex - 1);
  }

  function redo() {
    if (editingId) cancelInlineEdit();
    if (historyIndex < history.length - 1) restoreHistory(historyIndex + 1);
  }

  function destroy() {
    if (editingId) {
      commitInlineEdit(editingInputEl ? editingInputEl.value : editingPrevText, false, false);
    }
    destroyed = true;
    cleanupDrag();
    resizeObserver.disconnect();
    window.removeEventListener('pointermove', onWindowPointerMove);
    window.removeEventListener('pointerup', onWindowPointerUp);
    window.removeEventListener('pointercancel', onWindowPointerCancel);
    window.removeEventListener('blur', onWindowPointerCancel);
    window.removeEventListener('keydown', onKeyDown);
    document.removeEventListener('click', onDocClick);
    container.innerHTML = '';
  }

  const updateCompactLayout = () => {
    const w = root.clientWidth || 0;
    if (w > 0) root.classList.toggle('is-compact', w < 900);
  };

  const resizeObserver = new ResizeObserver(() => {
    updateCompactLayout();
    if (state.viewport.x === 0 && state.viewport.y === 0) {
      fitToView();
    }
  });
  resizeObserver.observe(root);

  // Initialize
  pushHistory(false);
  rebuildAndRender();
  updateCompactLayout();
  requestAnimationFrame(() => {
    if (destroyed) return;
    updateCompactLayout();
    if (state.viewport.x === 0 && state.viewport.y === 0 && state.viewport.zoom === 1) {
      fitToView();
    } else {
      applyViewportTransform();
    }
  });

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
