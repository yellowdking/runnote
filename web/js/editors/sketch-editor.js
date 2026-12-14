/**
 * RunNote (润记) — Sketch & Doodle Editor (涂鸦画板)
 * High-DPI Canvas2D vector drawing board with velocity-smoothed tapered pen,
 * translucent highlighter, whole-stroke vector eraser, rounded shapes, text boxes,
 * marquee selection/move/resize, infinite pan/zoom, undo/redo, and PNG/SVG export.
 *
 * Shared Editor Contract:
 * export function createEditor(container, note, ctx) ->
 *   { getContent(), setTheme(theme), exportPNG(), exportSVG(), exportMarkdown(), captureSnapshot(), undo(), redo(), destroy() }
 */

const STYLE_ID = 'runnote-sketch-editor-styles';
const MAX_HISTORY = 60;
const MIN_ZOOM = 0.2;
const MAX_ZOOM = 4.0;
const GRID_STEP = 24;
const IS_MAC = /Mac|iPhone|iPad|iPod/i.test(navigator.platform || navigator.userAgent || '');
const CANVAS_FONT_SANS = '-apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei UI", "Segoe UI Variable", "Segoe UI", sans-serif';
const SVG_FONT_SANS = '-apple-system, BlinkMacSystemFont, PingFang SC, Microsoft YaHei UI, Segoe UI Variable, Segoe UI, sans-serif';

export const MORANDI_PALETTE = [
  { id: 'ink', name: '寒墨', light: '#162A2E', dark: '#E6F4F5' },
  { id: '#2E8B8A', name: '冰玉', light: '#2E8B8A', dark: '#5CC6C4' },
  { id: '#387CA6', name: '冰川蓝', light: '#387CA6', dark: '#66B0DC' },
  { id: '#C4884E', name: '琥珀', light: '#C4884E', dark: '#E0A36A' },
  { id: '#C4686D', name: '胭脂', light: '#C4686D', dark: '#DC8388' },
  { id: '#8772A8', name: '藕荷', light: '#8772A8', dark: '#A893C7' },
  { id: '#549674', name: '翠竹', light: '#549674', dark: '#7BC29E' },
  { id: '#7B999E', name: '雾石', light: '#7B999E', dark: '#94B5BA' },
];

const STROKE_WIDTHS = [
  { value: 2, label: '细' },
  { value: 4, label: '中' },
  { value: 7, label: '粗' },
  { value: 12, label: '特粗' },
];

const BG_MODES = [
  { id: 'dot', label: '点阵' },
  { id: 'grid', label: '网格' },
  { id: 'blank', label: '空白' },
];

const SHAPE_KINDS = [
  { id: 'rect', label: '圆角矩形' },
  { id: 'ellipse', label: '椭圆' },
  { id: 'line', label: '直线' },
  { id: 'arrow', label: '箭头' },
];

const ICONS = {
  select: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><path d="M5 3.5L15.2 10.6L10.3 11.4L8.2 16.2L5 3.5Z"/></svg>`,
  pen: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><path d="M13.8 3.6a2 2 0 0 1 2.8 2.8L7.4 15.6l-3.9 1.1 1.1-3.9L13.8 3.6Z"/><path d="M11.8 5.6l2.8 2.8"/></svg>`,
  highlighter: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><path d="M11.7 3.7l4.6 4.6-6.9 6.9a1.6 1.6 0 0 1-1.1.5H5.2l-1.5-1.5 7.5-7.5"/><path d="M3.5 16.8h13"/></svg>`,
  eraser: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><path d="M11.6 4.2l4.7 4.7a1.5 1.5 0 0 1 0 2.1l-4.5 4.5a1.5 1.5 0 0 1-1.1.4H6.5L3.7 13a1.5 1.5 0 0 1 0-2.1l5.8-6.7a1.5 1.5 0 0 1 2.1 0Z"/><path d="M7.6 8.3l4.6 4.6"/><path d="M11.5 15.9h5"/></svg>`,
  shape: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><rect x="3.5" y="4.5" width="8.5" height="8.5" rx="2.4"/><circle cx="13.4" cy="13.4" r="3.4"/></svg>`,
  rect: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><rect x="3.5" y="4.5" width="13" height="11" rx="3"/></svg>`,
  ellipse: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><ellipse cx="10" cy="10" rx="6.8" ry="5.2"/></svg>`,
  line: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round"><line x1="4" y1="15.5" x2="16" y2="4.5"/></svg>`,
  arrow: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><line x1="4.2" y1="15.5" x2="15.5" y2="4.5"/><polyline points="9.2 4.5 15.5 4.5 15.5 10.8"/></svg>`,
  text: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M4.5 5.2h11"/><path d="M10 5.2v10.3"/><path d="M7.5 15.5h5"/></svg>`,
  undo: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><path d="M7.5 6.2L3.8 9.8l3.7 3.6"/><path d="M4.3 9.8h7.5a4.2 4.2 0 1 1 0 8.4H10"/></svg>`,
  redo: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><path d="M12.5 6.2l3.7 3.6-3.7 3.6"/><path d="M15.7 9.8H8.2a4.2 4.2 0 1 0 0 8.4H10"/></svg>`,
  trash: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M4.5 6h11"/><path d="M8 6V4.4c0-.5.4-.9.9-.9h2.2c.5 0 .9.4.9.9V6"/><path d="M6 6l.8 9.6c.1.8.7 1.4 1.5 1.4h3.4c.8 0 1.4-.6 1.5-1.4L14 6"/></svg>`,
  fit: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7.5V5.2A1.2 1.2 0 0 1 5.2 4H7.5"/><path d="M12.5 4h2.3A1.2 1.2 0 0 1 16 5.2v2.3"/><path d="M16 12.5v2.3a1.2 1.2 0 0 1-1.2 1.2h-2.3"/><path d="M7.5 16H5.2A1.2 1.2 0 0 1 4 14.8v-2.3"/><circle cx="10" cy="10" r="1.4" fill="currentColor" stroke="none"/></svg>`,
  dot: `<svg viewBox="0 0 20 20" fill="currentColor"><circle cx="5.5" cy="5.5" r="1.3"/><circle cx="10" cy="5.5" r="1.3"/><circle cx="14.5" cy="5.5" r="1.3"/><circle cx="5.5" cy="10" r="1.3"/><circle cx="10" cy="10" r="1.3"/><circle cx="14.5" cy="10" r="1.3"/><circle cx="5.5" cy="14.5" r="1.3"/><circle cx="10" cy="14.5" r="1.3"/><circle cx="14.5" cy="14.5" r="1.3"/></svg>`,
  grid: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.45" stroke-linecap="round"><rect x="3.5" y="3.5" width="13" height="13" rx="2.2"/><path d="M8 3.5v13M12 3.5v13M3.5 8h13M3.5 12h13"/></svg>`,
  blank: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.55" stroke-linecap="round"><rect x="3.8" y="3.8" width="12.4" height="12.4" rx="2.6"/></svg>`,
  minus: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M5.5 10h9"/></svg>`,
  plus: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M10 5.5v9M5.5 10h9"/></svg>`,
  scan: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7.2V5.4A1.4 1.4 0 0 1 5.4 4h1.8M12.8 4h1.8A1.4 1.4 0 0 1 16 5.4v1.8M16 12.8v1.8a1.4 1.4 0 0 1-1.4 1.4h-1.8M7.2 16H5.4A1.4 1.4 0 0 1 4 14.6v-1.8"/><path d="M6.2 10h7.6"/></svg>`,
  copy: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><rect x="7" y="7" width="9" height="9" rx="2"/><path d="M13 7V5.6A1.6 1.6 0 0 0 11.4 4H5.6A1.6 1.6 0 0 0 4 5.6v5.8A1.6 1.6 0 0 0 5.6 13H7"/></svg>`,
  fill: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><rect x="4" y="4" width="12" height="12" rx="3" fill="currentColor" fill-opacity="0.22"/></svg>`,
  bringFront: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><path d="M10 15V5"/><path d="M6.2 8.8L10 5l3.8 3.8"/></svg>`,
};

function injectStyles() {
  if (document.getElementById(STYLE_ID)) return;
  const style = document.createElement('style');
  style.id = STYLE_ID;
  style.textContent = `
.rn-sketch-root {
  position: relative;
  width: 100%;
  height: 100%;
  overflow: hidden;
  user-select: none;
  -webkit-user-select: none;
  background: var(--bg-surface, #FCFBF8);
  border-radius: var(--radius-canvas, 18px);
  font-family: var(--font-sans, -apple-system, BlinkMacSystemFont, 'PingFang SC', 'Microsoft YaHei UI', 'Segoe UI Variable', 'Segoe UI', sans-serif);
  color: var(--text-primary, #232B27);
  touch-action: none;
}
.rn-sketch-root[data-theme="dark"] {
  background: var(--bg-surface, #212A26);
  color: var(--text-primary, #E7EFEA);
}
.rn-sketch-canvas {
  display: block;
  width: 100%;
  height: 100%;
  cursor: crosshair;
  touch-action: none;
  -webkit-touch-callout: none;
  -webkit-user-select: none;
  user-select: none;
}
.rn-sketch-root[data-tool="select"] .rn-sketch-canvas { cursor: default; }
.rn-sketch-root[data-tool="eraser"] .rn-sketch-canvas { cursor: none; }
.rn-sketch-root[data-tool="text"] .rn-sketch-canvas { cursor: text; }
.rn-sketch-root[data-panning="ready"] .rn-sketch-canvas { cursor: grab; }
.rn-sketch-root[data-panning="active"] .rn-sketch-canvas { cursor: grabbing; }

.rn-sketch-eraser-cursor {
  position: absolute;
  pointer-events: none;
  width: 22px;
  height: 22px;
  border-radius: 999px;
  border: 1.5px solid var(--danger, #C75D57);
  background: rgba(199, 93, 87, 0.12);
  transform: translate(-50%, -50%);
  display: none;
  z-index: 6;
}

.rn-sketch-text-editor {
  position: absolute;
  z-index: 15;
  min-width: 84px;
  min-height: 30px;
  padding: 5px 8px;
  margin: 0;
  border: 1.5px solid var(--accent, #2E8B8A);
  border-radius: 10px;
  background: var(--bg-surface, #E8EFEF);
  box-shadow: 0 6px 20px rgba(35, 43, 39, 0.12);
  outline: none;
  resize: none;
  overflow: hidden;
  line-height: 1.45;
  font-family: var(--font-sans, -apple-system, BlinkMacSystemFont, 'PingFang SC', 'Microsoft YaHei UI', 'Segoe UI Variable', 'Segoe UI', sans-serif);
  white-space: pre-wrap;
  word-break: break-word;
}
.rn-sketch-root[data-theme="dark"] .rn-sketch-text-editor {
  background: rgba(33, 42, 38, 0.94);
  box-shadow: 0 8px 24px rgba(0, 0, 0, 0.35);
}

/* Unified Floating Frosted Pill Toolbars */
.rn-sketch-pill {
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
  transition: transform 180ms cubic-bezier(0.22, 1, 0.36, 1), opacity 180ms ease;
}
.rn-sketch-root[data-theme="dark"] .rn-sketch-pill {
  background: var(--bg-pill, rgba(33, 42, 38, 0.88));
  border-color: var(--border-soft, rgba(220, 236, 228, 0.09));
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.06),
    0 4px 12px rgba(0, 0, 0, 0.28),
    0 12px 30px rgba(0, 0, 0, 0.32);
}

.rn-sketch-toolbar {
  left: 50%;
  bottom: 18px;
  transform: translateX(-50%);
}
.rn-sketch-root.is-compact .rn-sketch-toolbar {
  left: 16px;
  transform: none;
  gap: 2px;
  padding: 4px 6px;
}
.rn-sketch-root.is-compact .rn-sketch-toolbar .rn-sketch-btn,
.rn-sketch-root.is-compact .rn-sketch-toolbar .rn-sketch-swatch-trigger {
  width: 31px;
  height: 31px;
}
.rn-sketch-root.is-compact .rn-sketch-viewport-pill {
  right: 16px;
}
.rn-sketch-viewport-pill {
  right: 18px;
  bottom: 18px;
  height: 38px;
  padding: 4px 6px;
  gap: 2px;
}
.rn-sketch-root.is-narrow .rn-sketch-viewport-pill {
  top: 10px;
  left: 12px;
  right: auto;
  bottom: auto;
  height: 36px;
}
.rn-sketch-root.is-narrow .rn-sketch-toolbar {
  left: 50%;
  bottom: 14px;
  transform: translateX(-50%);
  max-width: calc(100% - 20px);
  overflow-x: auto;
  scrollbar-width: none;
  gap: 2px;
  padding: 4px 6px;
}
.rn-sketch-root.is-narrow .rn-sketch-toolbar::-webkit-scrollbar {
  display: none;
}
.rn-sketch-root.is-narrow .rn-sketch-toolbar .rn-sketch-btn,
.rn-sketch-root.is-narrow .rn-sketch-toolbar .rn-sketch-swatch-trigger {
  width: 34px;
  height: 34px;
  flex-shrink: 0;
}

.rn-sketch-selection-pill {
  position: absolute;
  z-index: 22;
  display: none;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  pointer-events: auto;
}
.rn-sketch-selection-pill.is-open {
  display: flex;
}
.rn-sketch-sel-bar {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  height: 40px;
  padding: 4px 6px;
  box-sizing: border-box;
  border-radius: 999px;
  background: var(--bg-pill, rgba(232, 239, 239, 0.92));
  backdrop-filter: blur(14px);
  -webkit-backdrop-filter: blur(14px);
  border: 1px solid rgba(46, 139, 138, 0.24);
  box-shadow: 0 6px 20px rgba(16, 46, 52, 0.14), 0 1px 4px rgba(16, 46, 52, 0.06);
}
.rn-sketch-sel-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 32px;
  height: 32px;
  border: none;
  border-radius: 999px;
  background: transparent;
  color: var(--text-primary, #162A2E);
  cursor: pointer;
  padding: 0;
}
.rn-sketch-sel-btn svg {
  width: 17px;
  height: 17px;
}
.rn-sketch-sel-btn.is-active {
  background: rgba(46, 139, 138, 0.16);
  color: var(--accent, #2E8B8A);
}
.rn-sketch-sel-btn.is-danger {
  color: var(--danger, #C6585A);
}
.rn-sketch-sel-color-dot {
  width: 16px;
  height: 16px;
  border-radius: 999px;
  border: 2px solid rgba(255, 255, 255, 0.9);
  box-shadow: 0 0 0 1px rgba(22, 42, 46, 0.22);
}
.rn-sketch-sel-colors {
  display: none;
  align-items: center;
  gap: 6px;
  padding: 6px 8px;
  border-radius: 999px;
  background: var(--bg-pill, rgba(232, 239, 239, 0.95));
  backdrop-filter: blur(14px);
  -webkit-backdrop-filter: blur(14px);
  border: 1px solid rgba(46, 139, 138, 0.22);
  box-shadow: 0 6px 18px rgba(16, 46, 52, 0.14);
}
.rn-sketch-sel-colors.is-open {
  display: inline-flex;
}

.rn-sketch-btn {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  width: 34px;
  height: 34px;
  border: none;
  border-radius: 999px;
  background: transparent;
  color: var(--text-secondary, #5B6862);
  cursor: pointer;
  padding: 0;
  transition: background 150ms cubic-bezier(0.22, 1, 0.36, 1), color 150ms ease, transform 120ms ease;
}
.rn-sketch-root[data-theme="dark"] .rn-sketch-btn {
  color: var(--text-secondary, #9FB0A7);
}
.rn-sketch-btn svg {
  width: 18px;
  height: 18px;
  flex-shrink: 0;
}
.rn-sketch-btn:hover:not(:disabled) {
  background: rgba(75, 139, 120, 0.1);
  color: var(--text-primary, #232B27);
}
.rn-sketch-root[data-theme="dark"] .rn-sketch-btn:hover:not(:disabled) {
  background: rgba(107, 179, 155, 0.14);
  color: var(--text-primary, #E7EFEA);
}
.rn-sketch-btn:active:not(:disabled) {
  transform: scale(0.94);
}
.rn-sketch-btn.is-active {
  background: var(--accent-soft, #E5F1EC);
  color: var(--accent, #4B8B78);
}
.rn-sketch-root[data-theme="dark"] .rn-sketch-btn.is-active {
  background: var(--accent-soft, rgba(107, 179, 155, 0.18));
  color: var(--accent, #6BB39B);
}
.rn-sketch-btn:disabled {
  opacity: 0.35;
  cursor: default;
}
.rn-sketch-btn.is-danger:hover:not(:disabled) {
  background: rgba(199, 93, 87, 0.12);
  color: var(--danger, #C75D57);
}

.rn-sketch-viewport-pill .rn-sketch-btn {
  width: 28px;
  height: 28px;
}
.rn-sketch-viewport-pill .rn-sketch-btn svg {
  width: 15px;
  height: 15px;
}
.rn-sketch-zoom-label {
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
  transition: background 150ms ease, color 150ms ease;
}
.rn-sketch-root[data-theme="dark"] .rn-sketch-zoom-label {
  color: var(--text-secondary, #9FB0A7);
}
.rn-sketch-zoom-label:hover {
  background: rgba(75, 139, 120, 0.1);
  color: var(--text-primary, #232B27);
}
.rn-sketch-root[data-theme="dark"] .rn-sketch-zoom-label:hover {
  color: var(--text-primary, #E7EFEA);
}

.rn-sketch-sep {
  width: 1px;
  height: 20px;
  margin: 0 3px;
  background: var(--border-soft, rgba(45, 58, 52, 0.11));
  flex-shrink: 0;
}
.rn-sketch-root[data-theme="dark"] .rn-sketch-sep {
  background: var(--border-soft, rgba(220, 236, 228, 0.11));
}

.rn-sketch-swatch-trigger {
  width: 34px;
  height: 34px;
  border-radius: 999px;
  border: none;
  background: transparent;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  padding: 0;
  transition: background 150ms ease;
}
.rn-sketch-swatch-trigger:hover {
  background: rgba(75, 139, 120, 0.1);
}
.rn-sketch-swatch-dot {
  width: 19px;
  height: 19px;
  border-radius: 999px;
  box-shadow: inset 0 0 0 1.5px rgba(255, 255, 255, 0.65), 0 0 0 1.5px rgba(45, 58, 52, 0.18);
  transition: transform 150ms ease;
}
.rn-sketch-root[data-theme="dark"] .rn-sketch-swatch-dot {
  box-shadow: inset 0 0 0 1.5px rgba(0, 0, 0, 0.25), 0 0 0 1.5px rgba(220, 236, 228, 0.25);
}

/* Popover sub-pills */
.rn-sketch-popover {
  position: absolute;
  bottom: 72px;
  left: 50%;
  transform: translateX(-50%) translateY(6px);
  z-index: 25;
  display: none;
  flex-direction: column;
  gap: 10px;
  padding: 10px 14px;
  border-radius: 18px;
  background: var(--bg-pill, rgba(252, 251, 248, 0.94));
  backdrop-filter: blur(16px);
  -webkit-backdrop-filter: blur(16px);
  border: 1px solid var(--border-soft, rgba(45, 58, 52, 0.1));
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.75),
    0 8px 28px rgba(35, 43, 39, 0.12);
  opacity: 0;
  transition: opacity 160ms ease, transform 180ms cubic-bezier(0.22, 1, 0.36, 1);
}
.rn-sketch-root[data-theme="dark"] .rn-sketch-popover {
  background: var(--bg-pill, rgba(33, 42, 38, 0.95));
  border-color: var(--border-soft, rgba(220, 236, 228, 0.11));
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.06),
    0 12px 34px rgba(0, 0, 0, 0.42);
}
.rn-sketch-popover.is-open {
  display: flex;
  opacity: 1;
  transform: translateX(-50%) translateY(0);
}
.rn-sketch-popover-row {
  display: flex;
  align-items: center;
  gap: 7px;
}
.rn-sketch-color-chip {
  width: 24px;
  height: 24px;
  border-radius: 999px;
  border: none;
  padding: 0;
  cursor: pointer;
  position: relative;
  transition: transform 140ms cubic-bezier(0.22, 1, 0.36, 1);
  box-shadow: inset 0 0 0 1px rgba(0, 0, 0, 0.1);
}
.rn-sketch-color-chip:hover {
  transform: scale(1.14);
}
.rn-sketch-color-chip.is-active {
  transform: scale(1.1);
  box-shadow: 0 0 0 2px var(--bg-surface, #FCFBF8), 0 0 0 4px var(--accent, #4B8B78);
}

.rn-sketch-width-btn {
  height: 28px;
  min-width: 34px;
  padding: 0 8px;
  border-radius: 999px;
  border: 1px solid transparent;
  background: transparent;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  color: var(--text-primary, #232B27);
  transition: background 140ms ease, border-color 140ms ease;
}
.rn-sketch-root[data-theme="dark"] .rn-sketch-width-btn {
  color: var(--text-primary, #E7EFEA);
}
.rn-sketch-width-btn:hover {
  background: rgba(75, 139, 120, 0.1);
}
.rn-sketch-width-btn.is-active {
  background: var(--accent-soft, #E5F1EC);
  border-color: rgba(75, 139, 120, 0.25);
}
.rn-sketch-root[data-theme="dark"] .rn-sketch-width-btn.is-active {
  background: var(--accent-soft, rgba(107, 179, 155, 0.18));
}
.rn-sketch-width-dot {
  border-radius: 999px;
  background: currentColor;
  display: block;
}

.rn-sketch-shape-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 32px;
  padding: 0 11px;
  border-radius: 999px;
  border: none;
  background: transparent;
  color: var(--text-secondary, #5B6862);
  font-size: 12.5px;
  cursor: pointer;
  transition: background 140ms ease, color 140ms ease;
}
.rn-sketch-root[data-theme="dark"] .rn-sketch-shape-chip {
  color: var(--text-secondary, #9FB0A7);
}
.rn-sketch-shape-chip svg { width: 16px; height: 16px; }
.rn-sketch-shape-chip:hover {
  background: rgba(75, 139, 120, 0.1);
  color: var(--text-primary, #232B27);
}
.rn-sketch-root[data-theme="dark"] .rn-sketch-shape-chip:hover {
  color: var(--text-primary, #E7EFEA);
}
.rn-sketch-shape-chip.is-active {
  background: var(--accent-soft, #E5F1EC);
  color: var(--accent, #4B8B78);
  font-weight: 500;
}
.rn-sketch-root[data-theme="dark"] .rn-sketch-shape-chip.is-active {
  background: var(--accent-soft, rgba(107, 179, 155, 0.18));
  color: var(--accent, #6BB39B);
}

.rn-sketch-confirm-text {
  font-size: 13px;
  color: var(--text-primary, #232B27);
  margin-right: 6px;
}
.rn-sketch-root[data-theme="dark"] .rn-sketch-confirm-text {
  color: var(--text-primary, #E7EFEA);
}
.rn-sketch-confirm-btn {
  height: 28px;
  padding: 0 12px;
  border-radius: 999px;
  border: none;
  font-size: 12.5px;
  cursor: pointer;
  transition: filter 140ms ease, background 140ms ease;
}
.rn-sketch-confirm-cancel {
  background: var(--bg-inset, #F0EFE9);
  color: var(--text-secondary, #5B6862);
}
.rn-sketch-root[data-theme="dark"] .rn-sketch-confirm-cancel {
  background: var(--bg-inset, #181F1C);
  color: var(--text-secondary, #9FB0A7);
}
.rn-sketch-confirm-ok {
  background: var(--danger, #C75D57);
  color: #FCFBF8;
}
.rn-sketch-confirm-ok:hover {
  filter: brightness(1.06);
}
`;
  document.head.appendChild(style);
}

function uid(prefix = 'sk') {
  return `${prefix}_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 7)}`;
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

function resolveColor(color, theme) {
  const isDark = theme === 'dark';
  if (!color || color === 'ink') {
    return isDark ? '#E6F4F5' : '#162A2E';
  }
  const lower = String(color).toLowerCase();
  if ((lower === '#2b3530' || lower === '#162a2e') && isDark) return '#E6F4F5';
  if ((lower === '#e7efea' || lower === '#e6f4f5') && !isDark) return '#162A2E';
  if (lower === '#4b8b78') return isDark ? '#5CC6C4' : '#2E8B8A';
  const entry = MORANDI_PALETTE.find((c) => c.id.toLowerCase() === lower);
  if (entry) return isDark ? entry.dark : entry.light;
  return color;
}

function getThemeColors(theme) {
  if (theme === 'dark') {
    return {
      paper: '#212A26',
      border: 'rgba(220,236,228,0.12)',
      dot: 'rgba(220,236,228,0.14)',
      gridMinor: 'rgba(220,236,228,0.05)',
      gridMajor: 'rgba(220,236,228,0.10)',
      accent: '#5CC6C4',
      accentFill: 'rgba(92,198,196,0.14)',
      textMuted: '#74867D',
    };
  }
  return {
    paper: '#E8EFEF',
    border: 'rgba(22,54,58,0.13)',
    dot: 'rgba(24,72,78,0.15)',
    gridMinor: 'rgba(24,72,78,0.055)',
    gridMajor: 'rgba(24,72,78,0.105)',
    accent: '#2E8B8A',
    accentFill: 'rgba(46,139,138,0.12)',
    textMuted: '#688287',
  };
}

function normalizePoints(rawPoints) {
  if (!Array.isArray(rawPoints)) return [];
  const pts = [];
  for (const pt of rawPoints) {
    if (Array.isArray(pt) && pt.length >= 2) {
      const x = Number(pt[0]);
      const y = Number(pt[1]);
      const p = pt.length >= 3 ? Number(pt[2]) : 1;
      if (Number.isFinite(x) && Number.isFinite(y)) {
        pts.push([round1(x), round1(y), Number.isFinite(p) ? round2(clamp(p, 0.35, 1.5)) : 1]);
      }
    } else if (pt && typeof pt === 'object') {
      const x = Number(pt.x);
      const y = Number(pt.y);
      const p = pt.p != null ? Number(pt.p) : (pt.pressure != null ? Number(pt.pressure) : 1);
      if (Number.isFinite(x) && Number.isFinite(y)) {
        pts.push([round1(x), round1(y), Number.isFinite(p) ? round2(clamp(p, 0.35, 1.5)) : 1]);
      }
    }
  }
  return pts;
}

function normalizeShape(raw) {
  if (!raw || typeof raw !== 'object') return null;
  let kind = String(raw.kind || raw.type || 'rect').toLowerCase();
  if (kind === 'roundrect' || kind === 'roundedrect' || kind === 'rectangle') kind = 'rect';
  if (kind === 'circle' || kind === 'oval') kind = 'ellipse';
  if (!['rect', 'ellipse', 'line', 'arrow', 'text'].includes(kind)) kind = 'rect';

  const rawW = raw.width != null ? raw.width : raw.strokeWidth;
  const base = {
    id: raw.id || uid('sh'),
    kind,
    color: raw.color || 'ink',
    width: Number.isFinite(Number(rawW)) ? Number(rawW) : 3,
  };

  if (kind === 'line' || kind === 'arrow') {
    const x1 = Number.isFinite(Number(raw.x1)) ? Number(raw.x1) : Number(raw.x || 0);
    const y1 = Number.isFinite(Number(raw.y1)) ? Number(raw.y1) : Number(raw.y || 0);
    const x2 = Number.isFinite(Number(raw.x2)) ? Number(raw.x2) : x1 + Number(raw.w || 100);
    const y2 = Number.isFinite(Number(raw.y2)) ? Number(raw.y2) : y1 + Number(raw.h || 0);
    return { ...base, x1: round1(x1), y1: round1(y1), x2: round1(x2), y2: round1(y2) };
  }

  const x = Number.isFinite(Number(raw.x)) ? Number(raw.x) : 0;
  const y = Number.isFinite(Number(raw.y)) ? Number(raw.y) : 0;
  const w = Number.isFinite(Number(raw.w)) ? Number(raw.w) : (kind === 'text' ? 160 : 120);
  const h = Number.isFinite(Number(raw.h)) ? Number(raw.h) : (kind === 'text' ? 32 : 80);

  if (kind === 'text') {
    return {
      ...base,
      x: round1(x),
      y: round1(y),
      w: round1(Math.max(40, w)),
      h: round1(Math.max(24, h)),
      text: String(raw.text ?? ''),
      fontSize: Number.isFinite(Number(raw.fontSize)) ? Number(raw.fontSize) : 16,
    };
  }

  return {
    ...base,
    x: round1(x),
    y: round1(y),
    w: round1(w),
    h: round1(h),
    radius: Number.isFinite(Number(raw.radius)) ? Number(raw.radius) : 14,
    fill: raw.fill || null,
  };
}

function normalizeContent(raw) {
  const src = raw && typeof raw === 'object' ? raw : {};
  const rawBg = String(src.background || '').toLowerCase();
  const background = rawBg === 'plain' ? 'blank' : (['dot', 'grid', 'blank'].includes(rawBg) ? rawBg : 'dot');
  const vp = src.viewport && typeof src.viewport === 'object' ? src.viewport : {};
  const viewport = {
    x: Number.isFinite(Number(vp.x)) ? Number(vp.x) : 0,
    y: Number.isFinite(Number(vp.y)) ? Number(vp.y) : 0,
    zoom: Number.isFinite(Number(vp.zoom)) ? clamp(Number(vp.zoom), MIN_ZOOM, MAX_ZOOM) : 1,
  };

  const strokes = Array.isArray(src.strokes)
    ? src.strokes
        .map((s) => {
          if (!s || typeof s !== 'object') return null;
          const points = normalizePoints(s.points);
          if (points.length === 0) return null;
          const tool = s.tool === 'highlighter' ? 'highlighter' : 'pen';
          return {
            id: s.id || uid('st'),
            tool,
            color: s.color || 'ink',
            width: Number.isFinite(Number(s.width)) ? Number(s.width) : 4,
            opacity: Number.isFinite(Number(s.opacity))
              ? clamp(Number(s.opacity), 0.1, 1)
              : tool === 'highlighter'
              ? 0.34
              : 1,
            points,
          };
        })
        .filter(Boolean)
    : [];

  const shapes = Array.isArray(src.shapes)
    ? src.shapes.map(normalizeShape).filter(Boolean)
    : [];

  return { background, viewport, strokes, shapes };
}

/* ---------- Geometry & Variable-Width Ribbon Engine ---------- */

function dist2(ax, ay, bx, by) {
  const dx = bx - ax;
  const dy = by - ay;
  return dx * dx + dy * dy;
}

function distToSegment(px, py, ax, ay, bx, by) {
  const dx = bx - ax;
  const dy = by - ay;
  const lenSq = dx * dx + dy * dy;
  if (lenSq < 1e-6) return Math.hypot(px - ax, py - ay);
  const t = clamp(((px - ax) * dx + (py - ay) * dy) / lenSq, 0, 1);
  return Math.hypot(px - (ax + t * dx), py - (ay + t * dy));
}

function segmentsIntersect(a1x, a1y, a2x, a2y, b1x, b1y, b2x, b2y) {
  const ccw = (px, py, qx, qy, rx, ry) => (ry - py) * (qx - px) > (qy - py) * (rx - px);
  return (
    ccw(a1x, a1y, b1x, b1y, b2x, b2y) !== ccw(a2x, a2y, b1x, b1y, b2x, b2y) &&
    ccw(a1x, a1y, a2x, a2y, b1x, b1y) !== ccw(a1x, a1y, a2x, a2y, b2x, b2y)
  );
}

function segmentToSegmentDist(a1x, a1y, a2x, a2y, b1x, b1y, b2x, b2y) {
  if (segmentsIntersect(a1x, a1y, a2x, a2y, b1x, b1y, b2x, b2y)) return 0;
  return Math.min(
    distToSegment(a1x, a1y, b1x, b1y, b2x, b2y),
    distToSegment(a2x, a2y, b1x, b1y, b2x, b2y),
    distToSegment(b1x, b1y, a1x, a1y, a2x, a2y),
    distToSegment(b2x, b2y, a1x, a1y, a2x, a2y)
  );
}

/**
 * Sample smoothed points along a freehand stroke using quadratic midpoint interpolation
 * and return an outline polygon (left side forward, right side backward) for natural tapered pen rendering.
 */
function buildTaperedStrokeOutline(points, baseWidth) {
  const n = points.length;
  if (n === 0) return null;
  if (n === 1) {
    return { dot: true, x: points[0][0], y: points[0][1], r: Math.max(1.2, (baseWidth * (points[0][2] || 1)) / 2) };
  }

  // Build smoothed spine samples: [x, y, radius]
  const spine = [];
  const pushSample = (x, y, p) => {
    if (spine.length > 0) {
      const prev = spine[spine.length - 1];
      if (dist2(prev[0], prev[1], x, y) < 0.36) return;
    }
    spine.push([x, y, Math.max(0.6, (baseWidth * p) / 2)]);
  };

  pushSample(points[0][0], points[0][1], points[0][2] || 1);
  if (n === 2) {
    const steps = Math.max(2, Math.min(12, Math.ceil(Math.hypot(points[1][0] - points[0][0], points[1][1] - points[0][1]) / 4)));
    for (let i = 1; i <= steps; i++) {
      const t = i / steps;
      const x = points[0][0] + (points[1][0] - points[0][0]) * t;
      const y = points[0][1] + (points[1][1] - points[0][1]) * t;
      const p = (points[0][2] || 1) + ((points[1][2] || 1) - (points[0][2] || 1)) * t;
      pushSample(x, y, p);
    }
  } else {
    let prevMidX = points[0][0];
    let prevMidY = points[0][1];
    let prevMidP = points[0][2] || 1;
    for (let i = 1; i < n - 1; i++) {
      const cx = points[i][0];
      const cy = points[i][1];
      const cp = points[i][2] || 1;
      const midX = (cx + points[i + 1][0]) * 0.5;
      const midY = (cy + points[i + 1][1]) * 0.5;
      const midP = (cp + (points[i + 1][2] || 1)) * 0.5;
      const segLen = Math.hypot(cx - prevMidX, cy - prevMidY) + Math.hypot(midX - cx, midY - cy);
      const steps = Math.max(2, Math.min(8, Math.ceil(segLen / 5)));
      for (let s = 1; s <= steps; s++) {
        const t = s / steps;
        const u = 1 - t;
        const x = u * u * prevMidX + 2 * u * t * cx + t * t * midX;
        const y = u * u * prevMidY + 2 * u * t * cy + t * t * midY;
        const p = u * u * prevMidP + 2 * u * t * cp + t * t * midP;
        pushSample(x, y, p);
      }
      prevMidX = midX;
      prevMidY = midY;
      prevMidP = midP;
    }
    const last = points[n - 1];
    pushSample(last[0], last[1], last[2] || 1);
  }

  if (spine.length < 2) {
    return { dot: true, x: points[0][0], y: points[0][1], r: Math.max(1.2, (baseWidth * (points[0][2] || 1)) / 2) };
  }

  // Subtle organic taper on stroke tail if stroke is long enough
  const m = spine.length;
  const left = [];
  const right = [];

  for (let i = 0; i < m; i++) {
    const prev = spine[Math.max(0, i - 1)];
    const next = spine[Math.min(m - 1, i + 1)];
    let tx = next[0] - prev[0];
    let ty = next[1] - prev[1];
    const len = Math.hypot(tx, ty) || 1;
    tx /= len;
    ty /= len;
    const nx = -ty;
    const ny = tx;

    let r = spine[i][2];
    if (m >= 6) {
      if (i === 0) r *= 0.78;
      else if (i === 1) r *= 0.9;
      if (i === m - 1) r *= 0.65;
      else if (i === m - 2) r *= 0.84;
    }

    left.push([spine[i][0] + nx * r, spine[i][1] + ny * r]);
    right.push([spine[i][0] - nx * r, spine[i][1] - ny * r]);
  }

  // Build rounded start and end semicircle cap points
  const startCap = [];
  const s0 = spine[0];
  const s1 = spine[1];
  const sAngle = Math.atan2(s0[1] - s1[1], s0[0] - s1[0]);
  const sR = Math.hypot(left[0][0] - s0[0], left[0][1] - s0[1]);
  for (let k = 1; k <= 4; k++) {
    const a = sAngle - Math.PI / 2 + (Math.PI * k) / 5;
    startCap.push([s0[0] + Math.cos(a) * sR, s0[1] + Math.sin(a) * sR]);
  }

  const endCap = [];
  const e0 = spine[m - 1];
  const e1 = spine[m - 2];
  const eAngle = Math.atan2(e0[1] - e1[1], e0[0] - e1[0]);
  const eR = Math.hypot(left[m - 1][0] - e0[0], left[m - 1][1] - e0[1]);
  for (let k = 1; k <= 4; k++) {
    const a = eAngle - Math.PI / 2 + (Math.PI * k) / 5;
    endCap.push([e0[0] + Math.cos(a) * eR, e0[1] + Math.sin(a) * eR]);
  }

  const poly = [...left, ...endCap, ...right.reverse(), ...startCap];
  return { dot: false, poly };
}

function getStrokeBBox(stroke) {
  let minX = Infinity;
  let minY = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  const pad = stroke.tool === 'highlighter' ? Math.max(8, stroke.width || 16) * 0.55 : stroke.width * 0.8 + 2;
  for (const pt of stroke.points) {
    if (pt[0] < minX) minX = pt[0];
    if (pt[1] < minY) minY = pt[1];
    if (pt[0] > maxX) maxX = pt[0];
    if (pt[1] > maxY) maxY = pt[1];
  }
  if (!Number.isFinite(minX)) return null;
  return { x: minX - pad, y: minY - pad, w: maxX - minX + pad * 2, h: maxY - minY + pad * 2 };
}

function getShapeBBox(shape) {
  if (shape.kind === 'line' || shape.kind === 'arrow') {
    const pad = Math.max(8, shape.width * 2.2);
    const minX = Math.min(shape.x1, shape.x2) - pad;
    const minY = Math.min(shape.y1, shape.y2) - pad;
    const maxX = Math.max(shape.x1, shape.x2) + pad;
    const maxY = Math.max(shape.y1, shape.y2) + pad;
    return { x: minX, y: minY, w: maxX - minX, h: maxY - minY };
  }
  const x = Math.min(shape.x, shape.x + shape.w);
  const y = Math.min(shape.y, shape.y + shape.h);
  const w = Math.abs(shape.w);
  const h = Math.abs(shape.h);
  const pad = shape.kind === 'text' ? 4 : shape.width * 0.6 + 2;
  return { x: x - pad, y: y - pad, w: w + pad * 2, h: h + pad * 2 };
}

function bboxIntersects(a, b) {
  return !(a.x + a.w < b.x || b.x + b.w < a.x || a.y + a.h < b.y || b.y + b.h < a.y);
}

function pointInBBox(px, py, b, pad = 0) {
  return px >= b.x - pad && px <= b.x + b.w + pad && py >= b.y - pad && py <= b.y + b.h + pad;
}

function hitTestStrokeSegment(stroke, ax, ay, bx, by, tol) {
  const pts = stroke.points;
  if (!pts.length) return false;
  const effTol = tol + (stroke.tool === 'highlighter' ? Math.max(8, stroke.width || 16) * 0.5 : stroke.width * 0.65);
  const box = getStrokeBBox(stroke);
  const segBox = {
    x: Math.min(ax, bx) - effTol,
    y: Math.min(ay, by) - effTol,
    w: Math.abs(bx - ax) + effTol * 2,
    h: Math.abs(by - ay) + effTol * 2,
  };
  if (box && !bboxIntersects(box, segBox)) return false;

  if (pts.length === 1) {
    return distToSegment(pts[0][0], pts[0][1], ax, ay, bx, by) <= effTol;
  }
  for (let i = 0; i < pts.length - 1; i++) {
    const d = segmentToSegmentDist(ax, ay, bx, by, pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1]);
    if (d <= effTol) return true;
  }
  return false;
}

function hitTestShapeSegment(shape, ax, ay, bx, by, tol, includeInterior = false) {
  const effTol = tol + (shape.width || 3) * 0.65;
  if (shape.kind === 'line' || shape.kind === 'arrow') {
    return segmentToSegmentDist(ax, ay, bx, by, shape.x1, shape.y1, shape.x2, shape.y2) <= effTol;
  }
  const rx = Math.min(shape.x, shape.x + shape.w);
  const ry = Math.min(shape.y, shape.y + shape.h);
  const rw = Math.abs(shape.w);
  const rh = Math.abs(shape.h);
  if (shape.kind === 'text') {
    const b = { x: rx, y: ry, w: rw, h: rh };
    return (
      pointInBBox(ax, ay, b, tol) ||
      pointInBBox(bx, by, b, tol) ||
      bboxIntersects(b, { x: Math.min(ax, bx), y: Math.min(ay, by), w: Math.abs(bx - ax), h: Math.abs(by - ay) })
    );
  }
  if (shape.kind === 'ellipse') {
    const cx = rx + rw / 2;
    const cy = ry + rh / 2;
    const radX = Math.max(1, rw / 2);
    const radY = Math.max(1, rh / 2);
    const hitPad = includeInterior ? tol : 0;
    for (let s = 0; s <= 4; s++) {
      const t = s / 4;
      const px = ax + (bx - ax) * t;
      const py = ay + (by - ay) * t;
      const norm = Math.hypot((px - cx) / radX, (py - cy) / radY);
      const radialDist = Math.abs(norm - 1) * Math.min(radX, radY);
      if (radialDist <= effTol + 4) return true;
      if ((includeInterior || shape.fill) && Math.hypot((px - cx) / (radX + hitPad), (py - cy) / (radY + hitPad)) <= 1) {
        return true;
      }
    }
    return false;
  }
  // Rounded rectangle: hit perimeter edges (or interior if filled / includeInterior)
  const edges = [
    [rx, ry, rx + rw, ry],
    [rx + rw, ry, rx + rw, ry + rh],
    [rx + rw, ry + rh, rx, ry + rh],
    [rx, ry + rh, rx, ry],
  ];
  for (const [e1x, e1y, e2x, e2y] of edges) {
    if (segmentToSegmentDist(ax, ay, bx, by, e1x, e1y, e2x, e2y) <= effTol + 2) return true;
  }
  const rectBox = { x: rx, y: ry, w: rw, h: rh };
  const hitPad = includeInterior ? tol : 0;
  if ((includeInterior || shape.fill) && (pointInBBox(ax, ay, rectBox, hitPad) || pointInBBox(bx, by, rectBox, hitPad))) {
    return true;
  }
  return false;
}

/* ---------- Canvas2D Drawing Primitives (Shared by Live & Export) ---------- */

function drawRoundedRectPath(ctx2d, x, y, w, h, r) {
  const rad = Math.max(0, Math.min(r, Math.abs(w) / 2, Math.abs(h) / 2));
  ctx2d.beginPath();
  ctx2d.moveTo(x + rad, y);
  ctx2d.lineTo(x + w - rad, y);
  ctx2d.quadraticCurveTo(x + w, y, x + w, y + rad);
  ctx2d.lineTo(x + w, y + h - rad);
  ctx2d.quadraticCurveTo(x + w, y + h, x + w - rad, y + h);
  ctx2d.lineTo(x + rad, y + h);
  ctx2d.quadraticCurveTo(x, y + h, x, y + h - rad);
  ctx2d.lineTo(x, y + rad);
  ctx2d.quadraticCurveTo(x, y, x + rad, y);
  ctx2d.closePath();
}

function drawStroke(ctx2d, stroke, theme, ghostAlpha = 1) {
  const pts = stroke.points;
  if (!pts || pts.length === 0) return;
  const color = resolveColor(stroke.color, theme);

  ctx2d.save();
  if (stroke.tool === 'highlighter') {
    const hlAlpha = theme === 'dark' ? 0.38 : 0.32;
    ctx2d.globalAlpha = (stroke.opacity ?? hlAlpha) * ghostAlpha;
    ctx2d.strokeStyle = color;
    ctx2d.lineWidth = Math.max(8, stroke.width || 16);
    ctx2d.lineCap = 'round';
    ctx2d.lineJoin = 'round';
    ctx2d.beginPath();
    ctx2d.moveTo(pts[0][0], pts[0][1]);
    if (pts.length === 1) {
      ctx2d.lineTo(pts[0][0] + 0.1, pts[0][1] + 0.1);
    } else if (pts.length === 2) {
      ctx2d.lineTo(pts[1][0], pts[1][1]);
    } else {
      for (let i = 1; i < pts.length - 1; i++) {
        const mx = (pts[i][0] + pts[i + 1][0]) * 0.5;
        const my = (pts[i][1] + pts[i + 1][1]) * 0.5;
        ctx2d.quadraticCurveTo(pts[i][0], pts[i][1], mx, my);
      }
      const last = pts[pts.length - 1];
      ctx2d.lineTo(last[0], last[1]);
    }
    ctx2d.stroke();
    ctx2d.restore();
    return;
  }

  // Velocity-sensitive tapered pen
  ctx2d.globalAlpha = (stroke.opacity ?? 1) * ghostAlpha;
  ctx2d.fillStyle = color;
  const outline = buildTaperedStrokeOutline(pts, stroke.width);
  if (!outline) {
    ctx2d.restore();
    return;
  }
  if (outline.dot) {
    ctx2d.beginPath();
    ctx2d.arc(outline.x, outline.y, outline.r, 0, Math.PI * 2);
    ctx2d.fill();
  } else {
    const poly = outline.poly;
    ctx2d.beginPath();
    ctx2d.moveTo(poly[0][0], poly[0][1]);
    for (let i = 1; i < poly.length; i++) {
      ctx2d.lineTo(poly[i][0], poly[i][1]);
    }
    ctx2d.closePath();
    ctx2d.fill();
  }
  ctx2d.restore();
}

function wrapTextLines(ctx2d, text, maxWidth) {
  const paragraphs = String(text || '').split('\n');
  const lines = [];
  for (const para of paragraphs) {
    if (!para) {
      lines.push('');
      continue;
    }
    if (!maxWidth || maxWidth <= 20) {
      lines.push(para);
      continue;
    }
    let current = '';
    for (const ch of para) {
      const test = current + ch;
      if (ctx2d.measureText(test).width > maxWidth && current.length > 0) {
        lines.push(current);
        current = ch;
      } else {
        current = test;
      }
    }
    lines.push(current);
  }
  return lines;
}

function hasExplicitAlpha(colorStr) {
  return /^(rgba|hsla)\s*\(/i.test(String(colorStr || '').trim());
}

function drawShape(ctx2d, shape, theme, ghostAlpha = 1) {
  const color = resolveColor(shape.color, theme);
  ctx2d.save();
  ctx2d.globalAlpha = ghostAlpha;
  ctx2d.strokeStyle = color;
  ctx2d.fillStyle = color;
  ctx2d.lineWidth = shape.width || 3;
  ctx2d.lineCap = 'round';
  ctx2d.lineJoin = 'round';

  if (shape.kind === 'rect') {
    const x = Math.min(shape.x, shape.x + shape.w);
    const y = Math.min(shape.y, shape.y + shape.h);
    const w = Math.abs(shape.w);
    const h = Math.abs(shape.h);
    const r = shape.radius ?? 14;
    drawRoundedRectPath(ctx2d, x, y, w, h, r);
    if (shape.fill) {
      ctx2d.save();
      ctx2d.globalAlpha = hasExplicitAlpha(shape.fill) ? ghostAlpha : 0.12 * ghostAlpha;
      ctx2d.fillStyle = resolveColor(shape.fill, theme);
      ctx2d.fill();
      ctx2d.restore();
    }
    ctx2d.stroke();
  } else if (shape.kind === 'ellipse') {
    const x = Math.min(shape.x, shape.x + shape.w);
    const y = Math.min(shape.y, shape.y + shape.h);
    const w = Math.abs(shape.w);
    const h = Math.abs(shape.h);
    ctx2d.beginPath();
    ctx2d.ellipse(x + w / 2, y + h / 2, Math.max(0.5, w / 2), Math.max(0.5, h / 2), 0, 0, Math.PI * 2);
    if (shape.fill) {
      ctx2d.save();
      ctx2d.globalAlpha = hasExplicitAlpha(shape.fill) ? ghostAlpha : 0.12 * ghostAlpha;
      ctx2d.fillStyle = resolveColor(shape.fill, theme);
      ctx2d.fill();
      ctx2d.restore();
    }
    ctx2d.stroke();
  } else if (shape.kind === 'line' || shape.kind === 'arrow') {
    ctx2d.beginPath();
    ctx2d.moveTo(shape.x1, shape.y1);
    ctx2d.lineTo(shape.x2, shape.y2);
    ctx2d.stroke();

    if (shape.kind === 'arrow') {
      const angle = Math.atan2(shape.y2 - shape.y1, shape.x2 - shape.x1);
      const len = Math.hypot(shape.x2 - shape.x1, shape.y2 - shape.y1);
      const headLen = Math.min(Math.max(11, (shape.width || 3) * 3.4), Math.max(8, len * 0.45));
      const spread = Math.PI / 6.2;
      ctx2d.beginPath();
      ctx2d.moveTo(shape.x2 - headLen * Math.cos(angle - spread), shape.y2 - headLen * Math.sin(angle - spread));
      ctx2d.lineTo(shape.x2, shape.y2);
      ctx2d.lineTo(shape.x2 - headLen * Math.cos(angle + spread), shape.y2 - headLen * Math.sin(angle + spread));
      ctx2d.stroke();
    }
  } else if (shape.kind === 'text') {
    const fontSize = shape.fontSize || 16;
    const lineHeight = fontSize * 1.45;
    ctx2d.font = `500 ${fontSize}px ${CANVAS_FONT_SANS}`;
    ctx2d.textBaseline = 'top';
    ctx2d.fillStyle = color;
    const lines = wrapTextLines(ctx2d, shape.text || '', Math.max(60, shape.w || 240));
    for (let i = 0; i < lines.length; i++) {
      ctx2d.fillText(lines[i], shape.x + 6, shape.y + 4 + i * lineHeight);
    }
  }

  ctx2d.restore();
}

function drawBackgroundPattern(ctx2d, width, height, viewport, mode, theme) {
  const tc = getThemeColors(theme);
  ctx2d.fillStyle = tc.paper;
  ctx2d.fillRect(0, 0, width, height);
  if (mode === 'blank') return;

  const zoom = viewport.zoom;
  let step = GRID_STEP;
  if (zoom < 0.45) step = GRID_STEP * 2;
  const screenStep = step * zoom;
  if (screenStep < 8) return;

  const startWorldX = Math.floor(-viewport.x / zoom / step) * step;
  const endWorldX = Math.ceil((width - viewport.x) / zoom / step) * step;
  const startWorldY = Math.floor(-viewport.y / zoom / step) * step;
  const endWorldY = Math.ceil((height - viewport.y) / zoom / step) * step;

  ctx2d.save();
  if (mode === 'dot') {
    ctx2d.fillStyle = tc.dot;
    const r = clamp(1.15 * Math.sqrt(zoom), 0.9, 2.0);
    for (let wx = startWorldX; wx <= endWorldX; wx += step) {
      const sx = wx * zoom + viewport.x;
      for (let wy = startWorldY; wy <= endWorldY; wy += step) {
        const sy = wy * zoom + viewport.y;
        ctx2d.beginPath();
        ctx2d.arc(sx, sy, r, 0, Math.PI * 2);
        ctx2d.fill();
      }
    }
  } else if (mode === 'grid') {
    const majorStep = step * 4;
    ctx2d.lineWidth = 1;
    for (let wx = startWorldX; wx <= endWorldX; wx += step) {
      const sx = Math.round(wx * zoom + viewport.x) + 0.5;
      const isMajor = Math.abs(wx % majorStep) < 0.001;
      ctx2d.strokeStyle = isMajor ? tc.gridMajor : tc.gridMinor;
      ctx2d.beginPath();
      ctx2d.moveTo(sx, 0);
      ctx2d.lineTo(sx, height);
      ctx2d.stroke();
    }
    for (let wy = startWorldY; wy <= endWorldY; wy += step) {
      const sy = Math.round(wy * zoom + viewport.y) + 0.5;
      const isMajor = Math.abs(wy % majorStep) < 0.001;
      ctx2d.strokeStyle = isMajor ? tc.gridMajor : tc.gridMinor;
      ctx2d.beginPath();
      ctx2d.moveTo(0, sy);
      ctx2d.lineTo(width, sy);
      ctx2d.stroke();
    }
  }
  ctx2d.restore();
}

function escapeXml(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

/* ---------- Main Editor Factory ---------- */

export function createEditor(container, note, ctx = {}) {
  injectStyles();

  let theme = ctx.theme === 'dark' ? 'dark' : 'light';
  const state = normalizeContent(note?.content);

  // Tool & interaction state
  let activeTool = 'pen'; // 'select' | 'pen' | 'highlighter' | 'eraser' | 'shape' | 'text'
  let activeShapeKind = 'rect'; // 'rect' | 'ellipse' | 'line' | 'arrow'
  let activeColor = 'ink';
  let activeWidth = 4;
  let openPopover = null; // null | 'style' | 'shape' | 'clear'

  let selectedIds = new Set();
  let hoveredEraseIds = new Set();
  let activeDraftStroke = null;
  let activeDraftShape = null;
  let marqueeRect = null; // { x1, y1, x2, y2 } in world coords

  let isSpaceDown = false;
  let isPanning = false;
  let panStart = null; // { sx, sy, vx, vy }
  let dragMode = null; // 'draw' | 'shape' | 'erase' | 'marquee' | 'move' | 'resize'
  let dragStartWorld = null;
  let lastWorldPt = null;
  let lastStrokeTime = 0;
  let smoothPressure = 1;
  let moveSnapshots = null; // Map of id -> original geometry
  let moveStartScreen = null; // { sx, sy }
  let moveActivated = false;
  let moveWasAlreadySelected = false;
  let activePointerId = null;
  let activePointerType = 'mouse';
  let resizeInfo = null; // { shapeId, handle, orig, moved }
  let activeTextEditor = null; // { el, shape, isNew, prevText, blurTimer }
  let selectionColorStripOpen = false;
  let destroyed = false;

  // Undo / Redo history
  const history = [];
  let historyIndex = -1;

  function snapshotPayload() {
    return {
      background: state.background,
      strokes: deepClone(state.strokes),
      shapes: deepClone(state.shapes),
    };
  }

  function pushHistory(emitChange = true) {
    if (historyIndex < history.length - 1) {
      history.splice(historyIndex + 1);
    }
    history.push(snapshotPayload());
    if (history.length > MAX_HISTORY) {
      history.shift();
    }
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
    state.background = snap.background;
    state.strokes = snap.strokes;
    state.shapes = snap.shapes;
    selectedIds.clear();
    updateToolbarUI();
    scheduleRender();
    if (typeof ctx.onChange === 'function') {
      ctx.onChange(getContent());
    }
  }

  // Build DOM
  container.innerHTML = '';
  const root = document.createElement('div');
  root.className = 'rn-sketch-root';
  root.dataset.theme = theme;
  root.dataset.tool = activeTool;

  const canvas = document.createElement('canvas');
  canvas.className = 'rn-sketch-canvas';
  root.appendChild(canvas);

  const eraserCursor = document.createElement('div');
  eraserCursor.className = 'rn-sketch-eraser-cursor';
  root.appendChild(eraserCursor);

  // Bottom-center floating toolbar
  const toolbar = document.createElement('div');
  toolbar.className = 'rn-sketch-pill rn-sketch-toolbar';
  root.appendChild(toolbar);

  // Popovers (Style, Shape, Clear Confirm)
  const stylePopover = document.createElement('div');
  stylePopover.className = 'rn-sketch-popover';
  root.appendChild(stylePopover);

  const shapePopover = document.createElement('div');
  shapePopover.className = 'rn-sketch-popover';
  root.appendChild(shapePopover);

  const clearPopover = document.createElement('div');
  clearPopover.className = 'rn-sketch-popover';
  clearPopover.innerHTML = `
    <div class="rn-sketch-popover-row">
      <span class="rn-sketch-confirm-text">清空画布？</span>
      <button type="button" class="rn-sketch-confirm-btn rn-sketch-confirm-cancel" data-act="cancel-clear">取消</button>
      <button type="button" class="rn-sketch-confirm-btn rn-sketch-confirm-ok" data-act="confirm-clear">清空</button>
    </div>
  `;
  root.appendChild(clearPopover);

  const ocrPopover = document.createElement('div');
  ocrPopover.className = 'rn-sketch-popover';
  ocrPopover.style.width = '340px';
  ocrPopover.style.maxWidth = 'calc(100% - 32px)';
  ocrPopover.innerHTML = `
    <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;width:100%;">
      <span style="font-size:13px;font-weight:600;" data-ocr-title>识字结果</span>
      <div style="display:flex;align-items:center;gap:6px;">
        <div class="ocr-fmt-tabs">
          <button type="button" class="ocr-fmt-btn active" data-ocr-fmt="text">文本</button>
          <button type="button" class="ocr-fmt-btn" data-ocr-fmt="markdown">表格</button>
        </div>
        <button type="button" class="rn-sketch-confirm-btn rn-sketch-confirm-cancel" style="padding:2px 8px;" data-ocr-act="close">×</button>
      </div>
    </div>
    <textarea data-ocr-text style="width:100%;min-height:96px;max-height:200px;padding:8px 10px;border-radius:12px;border:1px solid var(--border-soft,rgba(45,58,52,0.12));background:var(--bg-surface,#FCFBF8);color:var(--text-primary,#232B27);font-family:inherit;font-size:13px;line-height:1.6;resize:vertical;outline:none;box-sizing:border-box;user-select:text;-webkit-user-select:text;"></textarea>
    <div style="display:flex;align-items:center;justify-content:flex-end;gap:6px;width:100%;">
      <button type="button" class="rn-sketch-confirm-btn rn-sketch-confirm-cancel" data-ocr-act="copy">复制</button>
      <button type="button" class="rn-sketch-confirm-btn" style="background:var(--accent,#4B8B78);color:#fff;" data-ocr-act="new-note">新建图文</button>
    </div>
  `;
  root.appendChild(ocrPopover);

  // Bottom-right viewport pill
  const vpPill = document.createElement('div');
  vpPill.className = 'rn-sketch-pill rn-sketch-viewport-pill';
  root.appendChild(vpPill);

  // Contextual Floating Selection Action Pill (touch & desktop)
  const selPill = document.createElement('div');
  selPill.className = 'rn-sketch-selection-pill';
  selPill.innerHTML = `
    <div class="rn-sketch-sel-colors" data-sel-colors></div>
    <div class="rn-sketch-sel-bar">
      <button type="button" class="rn-sketch-sel-btn" data-sel-act="edit" title="编辑">${ICONS.pen}</button>
      <button type="button" class="rn-sketch-sel-btn" data-sel-act="color" title="颜色"><span class="rn-sketch-sel-color-dot" data-sel-color-dot></span></button>
      <button type="button" class="rn-sketch-sel-btn" data-sel-act="fill" title="填充">${ICONS.fill}</button>
      <button type="button" class="rn-sketch-sel-btn" data-sel-act="duplicate" title="复制">${ICONS.copy}</button>
      <button type="button" class="rn-sketch-sel-btn" data-sel-act="front" title="置顶">${ICONS.bringFront}</button>
      <button type="button" class="rn-sketch-sel-btn is-danger" data-sel-act="delete" title="删除">${ICONS.trash}</button>
    </div>
  `;
  selPill.addEventListener('pointerdown', (ev) => ev.stopPropagation());
  selPill.addEventListener('mousedown', (ev) => ev.stopPropagation());
  root.appendChild(selPill);

  const selColorsRow = selPill.querySelector('[data-sel-colors]');
  const selEditBtn = selPill.querySelector('[data-sel-act="edit"]');
  const selColorBtn = selPill.querySelector('[data-sel-act="color"]');
  const selColorDot = selPill.querySelector('[data-sel-color-dot]');
  const selFillBtn = selPill.querySelector('[data-sel-act="fill"]');
  const selDupBtn = selPill.querySelector('[data-sel-act="duplicate"]');
  const selFrontBtn = selPill.querySelector('[data-sel-act="front"]');
  const selDeleteBtn = selPill.querySelector('[data-sel-act="delete"]');

  for (const item of MORANDI_PALETTE) {
    const dot = document.createElement('button');
    dot.type = 'button';
    dot.className = 'rn-sketch-color-chip';
    dot.title = item.name;
    dot.dataset.colorId = item.id;
    dot.addEventListener('click', (ev) => {
      ev.stopPropagation();
      activeColor = item.id;
      applyColorToSelection(item.id);
      selectionColorStripOpen = false;
      updateToolbarUI();
    });
    selColorsRow.appendChild(dot);
  }

  container.appendChild(root);

  const ctx2d = canvas.getContext('2d');
  let viewWidth = 800;
  let viewHeight = 600;
  let dpr = window.devicePixelRatio || 1;
  let rafId = 0;

  /* ---------- Build Toolbar & Popovers ---------- */

  const toolButtons = {};
  function makeToolBtn(key, iconSvg, title, extraClass = '') {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = `rn-sketch-btn ${extraClass}`.trim();
    btn.dataset.action = key;
    btn.title = title;
    btn.innerHTML = iconSvg;
    toolButtons[key] = btn;
    return btn;
  }

  const sep = () => {
    const el = document.createElement('span');
    el.className = 'rn-sketch-sep';
    return el;
  };

  toolbar.appendChild(makeToolBtn('select', ICONS.select, '选择 / 移动 (V)'));
  toolbar.appendChild(makeToolBtn('pen', ICONS.pen, '钢笔 (P)'));
  toolbar.appendChild(makeToolBtn('highlighter', ICONS.highlighter, '荧光笔 (H)'));
  toolbar.appendChild(makeToolBtn('eraser', ICONS.eraser, '整笔橡皮擦 (E)'));
  toolbar.appendChild(makeToolBtn('shape', ICONS.rect, '圆角图形 / 箭头 (S)'));
  toolbar.appendChild(makeToolBtn('text', ICONS.text, '文字框 (T)'));
  toolbar.appendChild(sep());

  const swatchTrigger = document.createElement('button');
  swatchTrigger.type = 'button';
  swatchTrigger.className = 'rn-sketch-swatch-trigger';
  swatchTrigger.title = '配色与粗细';
  const swatchDot = document.createElement('span');
  swatchDot.className = 'rn-sketch-swatch-dot';
  swatchTrigger.appendChild(swatchDot);
  toolbar.appendChild(swatchTrigger);

  toolbar.appendChild(sep());
  toolbar.appendChild(makeToolBtn('ocr', ICONS.scan, '识字'));
  toolbar.appendChild(makeToolBtn('undo', ICONS.undo, IS_MAC ? '撤销 (⌘Z)' : '撤销 (Ctrl+Z)'));
  toolbar.appendChild(makeToolBtn('redo', ICONS.redo, IS_MAC ? '重做 (⇧⌘Z)' : '重做 (Ctrl+Y)'));
  toolbar.appendChild(makeToolBtn('clear', ICONS.trash, '清空画布', 'is-danger'));

  // Style popover contents
  const colorRow = document.createElement('div');
  colorRow.className = 'rn-sketch-popover-row';
  const colorChips = [];
  for (const item of MORANDI_PALETTE) {
    const chip = document.createElement('button');
    chip.type = 'button';
    chip.className = 'rn-sketch-color-chip';
    chip.title = item.name;
    chip.dataset.colorId = item.id;
    chip.addEventListener('click', (e) => {
      e.stopPropagation();
      activeColor = item.id;
      applyColorToSelection(item.id);
      updateToolbarUI();
    });
    colorRow.appendChild(chip);
    colorChips.push(chip);
  }
  stylePopover.appendChild(colorRow);

  const widthRow = document.createElement('div');
  widthRow.className = 'rn-sketch-popover-row';
  const widthBtns = [];
  for (const w of STROKE_WIDTHS) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'rn-sketch-width-btn';
    btn.title = w.label;
    btn.dataset.width = String(w.value);
    const dot = document.createElement('span');
    dot.className = 'rn-sketch-width-dot';
    const dSize = clamp(w.value + 3, 5, 14);
    dot.style.width = `${dSize}px`;
    dot.style.height = `${dSize}px`;
    btn.appendChild(dot);
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      activeWidth = w.value;
      applyWidthToSelection(w.value);
      updateToolbarUI();
    });
    widthRow.appendChild(btn);
    widthBtns.push(btn);
  }
  stylePopover.appendChild(widthRow);

  // Shape popover contents
  const shapeRow = document.createElement('div');
  shapeRow.className = 'rn-sketch-popover-row';
  const shapeChips = [];
  for (const sk of SHAPE_KINDS) {
    const chip = document.createElement('button');
    chip.type = 'button';
    chip.className = 'rn-sketch-shape-chip';
    chip.dataset.kind = sk.id;
    chip.innerHTML = `${ICONS[sk.id]}<span>${sk.label}</span>`;
    chip.addEventListener('click', (e) => {
      e.stopPropagation();
      activeShapeKind = sk.id;
      setTool('shape');
      setPopover(null);
    });
    shapeRow.appendChild(chip);
    shapeChips.push(chip);
  }
  shapePopover.appendChild(shapeRow);

  // Viewport pill contents
  const zoomOutBtn = makeToolBtn('zoomOut', ICONS.minus, '缩小');
  const zoomLabelBtn = document.createElement('button');
  zoomLabelBtn.type = 'button';
  zoomLabelBtn.className = 'rn-sketch-zoom-label';
  zoomLabelBtn.title = '重置为 100%';
  zoomLabelBtn.textContent = '100%';
  const zoomInBtn = makeToolBtn('zoomIn', ICONS.plus, '放大');
  const fitBtn = makeToolBtn('fit', ICONS.fit, '居中适配内容');
  const bgBtn = makeToolBtn('bg', ICONS.dot, '切换纸面：点阵 / 网格 / 空白');

  vpPill.appendChild(zoomOutBtn);
  vpPill.appendChild(zoomLabelBtn);
  vpPill.appendChild(zoomInBtn);
  vpPill.appendChild(sep());
  vpPill.appendChild(fitBtn);
  vpPill.appendChild(bgBtn);

  function setPopover(name) {
    openPopover = openPopover === name ? null : name;
    stylePopover.classList.toggle('is-open', openPopover === 'style');
    shapePopover.classList.toggle('is-open', openPopover === 'shape');
    clearPopover.classList.toggle('is-open', openPopover === 'clear');
    ocrPopover.classList.toggle('is-open', openPopover === 'ocr');
  }

  function setTool(tool) {
    commitTextEditor();
    activeTool = tool;
    root.dataset.tool = tool;
    if (tool !== 'select') {
      selectedIds.clear();
      selectionColorStripOpen = false;
    }
    if (tool !== 'eraser') {
      eraserCursor.style.display = 'none';
    }
    canvas.style.cursor = '';
    updateToolbarUI();
    scheduleRender();
  }

  function applyColorToSelection(colorId) {
    if (selectedIds.size === 0) return;
    let changed = false;
    for (const s of state.strokes) {
      if (selectedIds.has(s.id)) {
        s.color = colorId;
        changed = true;
      }
    }
    for (const sh of state.shapes) {
      if (selectedIds.has(sh.id)) {
        sh.color = colorId;
        if (sh.fill) sh.fill = colorId;
        changed = true;
      }
    }
    if (changed) {
      pushHistory(true);
      scheduleRender();
    }
  }

  function applyWidthToSelection(widthVal) {
    if (selectedIds.size === 0) return;
    let changed = false;
    for (const s of state.strokes) {
      if (selectedIds.has(s.id)) {
        s.width = s.tool === 'highlighter' ? Math.max(14, Math.round(widthVal * 3.2)) : widthVal;
        changed = true;
      }
    }
    for (const sh of state.shapes) {
      if (selectedIds.has(sh.id)) {
        sh.width = widthVal;
        if (sh.kind === 'text') {
          sh.fontSize = widthVal <= 2 ? 14 : widthVal <= 4 ? 17 : widthVal <= 7 ? 21 : 26;
          const m = measureTextBoxBounds(sh);
          sh.w = m.w;
          sh.h = m.h;
        }
        changed = true;
      }
    }
    if (changed) {
      pushHistory(true);
      scheduleRender();
    }
  }

  function duplicateSelection() {
    if (selectedIds.size === 0) return;
    const nextIds = new Set();
    const newStrokes = [];
    const newShapes = [];
    for (const s of state.strokes) {
      if (!selectedIds.has(s.id)) continue;
      const copy = deepClone(s);
      copy.id = uid('st');
      copy.points = copy.points.map((pt) => [round1(pt[0] + 16), round1(pt[1] + 16), ...pt.slice(2)]);
      newStrokes.push(copy);
      nextIds.add(copy.id);
    }
    for (const sh of state.shapes) {
      if (!selectedIds.has(sh.id)) continue;
      const copy = deepClone(sh);
      copy.id = uid('sh');
      if (copy.kind === 'line' || copy.kind === 'arrow') {
        copy.x1 = round1(copy.x1 + 16);
        copy.y1 = round1(copy.y1 + 16);
        copy.x2 = round1(copy.x2 + 16);
        copy.y2 = round1(copy.y2 + 16);
      } else {
        copy.x = round1(copy.x + 16);
        copy.y = round1(copy.y + 16);
      }
      newShapes.push(copy);
      nextIds.add(copy.id);
    }
    if (nextIds.size === 0) return;
    state.strokes.push(...newStrokes);
    state.shapes.push(...newShapes);
    selectedIds = nextIds;
    selectionColorStripOpen = false;
    pushHistory(true);
    scheduleRender();
  }

  function bringSelectionToFront() {
    if (selectedIds.size === 0) return;
    const keptStrokes = state.strokes.filter((s) => !selectedIds.has(s.id));
    const frontStrokes = state.strokes.filter((s) => selectedIds.has(s.id));
    const keptShapes = state.shapes.filter((sh) => !selectedIds.has(sh.id));
    const frontShapes = state.shapes.filter((sh) => selectedIds.has(sh.id));
    const changed =
      keptStrokes.length + frontStrokes.length === state.strokes.length &&
      (frontStrokes.some((s, i) => state.strokes[keptStrokes.length + i]?.id !== s.id) ||
        frontShapes.some((sh, i) => state.shapes[keptShapes.length + i]?.id !== sh.id));
    if (!changed) return;
    state.strokes = [...keptStrokes, ...frontStrokes];
    state.shapes = [...keptShapes, ...frontShapes];
    pushHistory(true);
    scheduleRender();
  }

  function deleteSelection() {
    if (selectedIds.size === 0) return;
    state.strokes = state.strokes.filter((s) => !selectedIds.has(s.id));
    state.shapes = state.shapes.filter((sh) => !selectedIds.has(sh.id));
    selectedIds.clear();
    selectionColorStripOpen = false;
    pushHistory(true);
    scheduleRender();
  }

  function toggleSelectionFill() {
    const single = getSingleSelectedShape();
    if (!single || (single.kind !== 'rect' && single.kind !== 'ellipse')) return;
    single.fill = single.fill ? null : single.color || activeColor;
    pushHistory(true);
    scheduleRender();
  }

  function updateSelectionPillUI() {
    const selBox = !dragMode && !activeTextEditor ? getSelectionBBox() : null;
    if (!selBox || selectedIds.size === 0 || activeTool !== 'select') {
      selPill.classList.remove('is-open');
      selColorsRow.classList.remove('is-open');
      return;
    }
    const single = getSingleSelectedShape();
    const isText = single?.kind === 'text';
    const isBoxShape = single?.kind === 'rect' || single?.kind === 'ellipse';
    selEditBtn.style.display = isText ? 'inline-flex' : 'none';
    selFillBtn.style.display = isBoxShape ? 'inline-flex' : 'none';
    selFillBtn.classList.toggle('is-active', Boolean(single?.fill));

    let sampleColor = activeColor;
    if (single) sampleColor = single.color || activeColor;
    else {
      const firstStroke = state.strokes.find((s) => selectedIds.has(s.id));
      const firstShape = state.shapes.find((sh) => selectedIds.has(sh.id));
      sampleColor = firstShape?.color || firstStroke?.color || activeColor;
    }
    selColorDot.style.background = resolveColor(sampleColor, theme);
    for (const chip of selColorsRow.querySelectorAll('.rn-sketch-color-chip')) {
      const cid = chip.dataset.colorId;
      chip.style.background = resolveColor(cid, theme);
      chip.classList.toggle('is-active', cid === sampleColor);
    }
    selColorsRow.classList.toggle('is-open', selectionColorStripOpen);
    selPill.classList.add('is-open');

    const tl = worldToScreen(selBox.x, selBox.y);
    const br = worldToScreen(selBox.x + selBox.w, selBox.y + selBox.h);
    const pillW = selPill.offsetWidth || 196;
    const pillH = selPill.offsetHeight || 42;
    const topReserve = root.classList.contains('is-narrow') ? 54 : 14;
    const bottomReserve = 74;
    const left = clamp((tl.x + br.x) * 0.5 - pillW * 0.5, 10, Math.max(10, viewWidth - pillW - 10));
    const aboveTop = tl.y - 14 - pillH;
    const belowTop = br.y + 14;
    let top;
    if (aboveTop >= topReserve) {
      top = aboveTop;
    } else if (belowTop + pillH <= viewHeight - bottomReserve) {
      top = belowTop;
    } else {
      top = topReserve;
    }
    selPill.style.left = `${Math.round(left)}px`;
    selPill.style.top = `${Math.round(top)}px`;
  }

  selEditBtn.addEventListener('click', (ev) => {
    ev.stopPropagation();
    const single = getSingleSelectedShape();
    if (single && single.kind === 'text') {
      selectionColorStripOpen = false;
      openTextEditor(single, false);
    }
  });
  selColorBtn.addEventListener('click', (ev) => {
    ev.stopPropagation();
    selectionColorStripOpen = !selectionColorStripOpen;
    updateSelectionPillUI();
  });
  selFillBtn.addEventListener('click', (ev) => {
    ev.stopPropagation();
    toggleSelectionFill();
  });
  selDupBtn.addEventListener('click', (ev) => {
    ev.stopPropagation();
    duplicateSelection();
  });
  selFrontBtn.addEventListener('click', (ev) => {
    ev.stopPropagation();
    bringSelectionToFront();
  });
  selDeleteBtn.addEventListener('click', (ev) => {
    ev.stopPropagation();
    deleteSelection();
  });

  function updateToolbarUI() {
    for (const k of ['select', 'pen', 'highlighter', 'eraser', 'shape', 'text']) {
      toolButtons[k]?.classList.toggle('is-active', activeTool === k);
    }
    toolButtons.shape.innerHTML = ICONS[activeShapeKind] || ICONS.shape;
    toolButtons.undo.disabled = historyIndex <= 0;
    toolButtons.redo.disabled = historyIndex >= history.length - 1;
    toolButtons.clear.disabled = state.strokes.length === 0 && state.shapes.length === 0;

    swatchDot.style.background = resolveColor(activeColor, theme);
    for (const chip of colorChips) {
      const id = chip.dataset.colorId;
      chip.style.background = resolveColor(id, theme);
      chip.classList.toggle('is-active', id === activeColor);
    }
    for (const btn of widthBtns) {
      btn.classList.toggle('is-active', Number(btn.dataset.width) === activeWidth);
    }
    for (const chip of shapeChips) {
      chip.classList.toggle('is-active', chip.dataset.kind === activeShapeKind);
    }

    zoomLabelBtn.textContent = `${Math.round(state.viewport.zoom * 100)}%`;
    const bgInfo = BG_MODES.find((b) => b.id === state.background) || BG_MODES[0];
    bgBtn.innerHTML = ICONS[bgInfo.id] || ICONS.dot;
    bgBtn.title = `纸面：${bgInfo.label}（点击切换）`;
  }

  // Toolbar event handlers
  toolButtons.select.addEventListener('click', () => { setTool('select'); setPopover(null); });
  toolButtons.pen.addEventListener('click', () => { setTool('pen'); setPopover(null); });
  toolButtons.highlighter.addEventListener('click', () => { setTool('highlighter'); setPopover(null); });
  toolButtons.eraser.addEventListener('click', () => { setTool('eraser'); setPopover(null); });
  toolButtons.text.addEventListener('click', () => { setTool('text'); setPopover(null); });
  toolButtons.shape.addEventListener('click', (e) => {
    e.stopPropagation();
    if (activeTool !== 'shape') {
      setTool('shape');
      openPopover = null;
      setPopover('shape');
    } else {
      setPopover('shape');
    }
  });
  swatchTrigger.addEventListener('click', (e) => {
    e.stopPropagation();
    setPopover('style');
  });
  toolButtons.undo.addEventListener('click', () => { setPopover(null); undo(); });
  toolButtons.redo.addEventListener('click', () => { setPopover(null); redo(); });

  let sketchOcrPng = '';
  let sketchOcrFmt = 'text';
  let sketchOcrCache = {};
  let sketchOcrBusy = false;

  const syncSketchOcrTabs = () => {
    ocrPopover.querySelectorAll('[data-ocr-fmt]').forEach((b) => {
      b.classList.toggle('active', b.dataset.ocrFmt === sketchOcrFmt);
      b.disabled = sketchOcrBusy;
    });
  };

  const runSketchOcrFmt = async (fmt) => {
    sketchOcrFmt = fmt === 'markdown' ? 'markdown' : 'text';
    const titleEl = ocrPopover.querySelector('[data-ocr-title]');
    const textEl = ocrPopover.querySelector('[data-ocr-text]');
    syncSketchOcrTabs();
    if (Object.prototype.hasOwnProperty.call(sketchOcrCache, sketchOcrFmt)) {
      titleEl.textContent = '识字结果';
      textEl.value = sketchOcrCache[sketchOcrFmt];
      return;
    }
    sketchOcrBusy = true;
    toolButtons.ocr.disabled = true;
    syncSketchOcrTabs();
    titleEl.textContent = '识别中…';
    textEl.value = '';
    try {
      if (!sketchOcrPng) {
        sketchOcrPng = await renderToPng(3840, false, true);
      }
      if (destroyed) return;
      const res = await ctx.api.ocr_recognize_data_url(sketchOcrPng, note.id, sketchOcrFmt === 'text', sketchOcrFmt);
      if (destroyed) return;
      if (!res?.ok) {
        titleEl.textContent = '识别失败';
        textEl.value = res?.error || '识别失败';
        ctx.onNotify?.(res?.error || '识别失败', 'error');
      } else {
        const txt = res.text || '';
        sketchOcrCache[sketchOcrFmt] = txt;
        if (sketchOcrFmt === 'markdown' && res.format === 'text' && !Object.prototype.hasOwnProperty.call(sketchOcrCache, 'text')) {
          sketchOcrCache.text = txt;
        }
        titleEl.textContent = '识字结果';
        textEl.value = txt;
        if (!txt) ctx.onNotify?.('未识别到文字', 'warn');
      }
    } catch {
      titleEl.textContent = '识别失败';
      ctx.onNotify?.('识别失败', 'error');
    } finally {
      sketchOcrBusy = false;
      toolButtons.ocr.disabled = false;
      syncSketchOcrTabs();
    }
  };

  toolButtons.ocr.addEventListener('click', async (e) => {
    e.stopPropagation();
    if (!ctx.api?.ocr_recognize_data_url) {
      ctx.onNotify?.('未配置识别服务', 'warn');
      return;
    }
    if (state.strokes.length === 0 && state.shapes.length === 0) {
      ctx.onNotify?.('画布为空', 'warn');
      return;
    }
    sketchOcrPng = '';
    sketchOcrCache = {};
    openPopover = null;
    setPopover('ocr');
    await runSketchOcrFmt('text');
  });
  ocrPopover.addEventListener('click', async (e) => {
    e.stopPropagation();
    const fmtBtn = e.target.closest?.('[data-ocr-fmt]');
    if (fmtBtn) {
      const nextFmt = fmtBtn.dataset.ocrFmt;
      if (!sketchOcrBusy && nextFmt && nextFmt !== sketchOcrFmt) {
        const textEl = ocrPopover.querySelector('[data-ocr-text]');
        if (Object.prototype.hasOwnProperty.call(sketchOcrCache, sketchOcrFmt) && textEl) {
          sketchOcrCache[sketchOcrFmt] = textEl.value;
        }
        await runSketchOcrFmt(nextFmt);
      }
      return;
    }
    const act = e.target?.dataset?.ocrAct;
    if (!act) return;
    const textVal = (ocrPopover.querySelector('[data-ocr-text]')?.value || '').trim();
    if (act === 'close') {
      setPopover(null);
    } else if (act === 'copy') {
      if (!textVal) return;
      try {
        await navigator.clipboard.writeText(textVal);
        ctx.onNotify?.('已复制', 'info');
      } catch {
        ctx.onNotify?.('复制失败', 'warn');
      }
    } else if (act === 'new-note') {
      if (!textVal) return;
      setPopover(null);
      ctx.onCreateTextFromOcr?.(`${note.title || '手写'} · 识字`, textVal, sketchOcrFmt);
    }
  });
  toolButtons.clear.addEventListener('click', (e) => {
    e.stopPropagation();
    if (state.strokes.length === 0 && state.shapes.length === 0) return;
    setPopover('clear');
  });
  clearPopover.addEventListener('click', (e) => {
    const act = e.target?.dataset?.act;
    if (act === 'cancel-clear') {
      setPopover(null);
    } else if (act === 'confirm-clear') {
      state.strokes = [];
      state.shapes = [];
      selectedIds.clear();
      setPopover(null);
      pushHistory(true);
      scheduleRender();
      ctx.onNotify?.('已清空画布', 'info');
    }
  });

  zoomOutBtn.addEventListener('click', () => zoomBy(1 / 1.2));
  zoomInBtn.addEventListener('click', () => zoomBy(1.2));
  zoomLabelBtn.addEventListener('click', () => {
    state.viewport.zoom = 1;
    state.viewport.x = 0;
    state.viewport.y = 0;
    updateToolbarUI();
    scheduleRender();
  });
  fitBtn.addEventListener('click', () => fitToContent());
  bgBtn.addEventListener('click', () => {
    const idx = BG_MODES.findIndex((b) => b.id === state.background);
    state.background = BG_MODES[(idx + 1) % BG_MODES.length].id;
    pushHistory(true);
    scheduleRender();
  });

  /* ---------- Coordinate & Viewport Helpers ---------- */

  function screenToWorld(sx, sy) {
    return {
      x: (sx - state.viewport.x) / state.viewport.zoom,
      y: (sy - state.viewport.y) / state.viewport.zoom,
    };
  }

  function worldToScreen(wx, wy) {
    return {
      x: wx * state.viewport.zoom + state.viewport.x,
      y: wy * state.viewport.zoom + state.viewport.y,
    };
  }

  function getPointerLocal(e) {
    const rect = canvas.getBoundingClientRect();
    return { sx: e.clientX - rect.left, sy: e.clientY - rect.top };
  }

  function zoomAround(newZoom, sx, sy) {
    const clamped = clamp(newZoom, MIN_ZOOM, MAX_ZOOM);
    const ratio = clamped / state.viewport.zoom;
    state.viewport.x = sx - (sx - state.viewport.x) * ratio;
    state.viewport.y = sy - (sy - state.viewport.y) * ratio;
    state.viewport.zoom = round2(clamped);
    updateToolbarUI();
    scheduleRender();
  }

  function zoomBy(factor) {
    zoomAround(state.viewport.zoom * factor, viewWidth / 2, viewHeight / 2);
  }

  function computeContentBounds() {
    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;
    for (const s of state.strokes) {
      const b = getStrokeBBox(s);
      if (!b) continue;
      minX = Math.min(minX, b.x);
      minY = Math.min(minY, b.y);
      maxX = Math.max(maxX, b.x + b.w);
      maxY = Math.max(maxY, b.y + b.h);
    }
    for (const sh of state.shapes) {
      const b = getShapeBBox(sh);
      if (!b) continue;
      minX = Math.min(minX, b.x);
      minY = Math.min(minY, b.y);
      maxX = Math.max(maxX, b.x + b.w);
      maxY = Math.max(maxY, b.y + b.h);
    }
    if (!Number.isFinite(minX)) return null;
    return { x: minX, y: minY, w: maxX - minX, h: maxY - minY };
  }

  function fitToContent() {
    const bounds = computeContentBounds();
    if (!bounds) {
      state.viewport.x = 0;
      state.viewport.y = 0;
      state.viewport.zoom = 1;
      updateToolbarUI();
      scheduleRender();
      return;
    }
    const pad = 72;
    const availW = Math.max(120, viewWidth - pad * 2);
    const availH = Math.max(120, viewHeight - pad * 2 - 48);
    const zoom = clamp(Math.min(availW / Math.max(1, bounds.w), availH / Math.max(1, bounds.h), 1.5), MIN_ZOOM, MAX_ZOOM);
    state.viewport.zoom = round2(zoom);
    state.viewport.x = round1(viewWidth / 2 - (bounds.x + bounds.w / 2) * state.viewport.zoom);
    state.viewport.y = round1((viewHeight - 36) / 2 - (bounds.y + bounds.h / 2) * state.viewport.zoom);
    updateToolbarUI();
    scheduleRender();
  }

  /* ---------- Selection & Resize Helpers ---------- */

  function getSelectionBBox() {
    if (selectedIds.size === 0) return null;
    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;
    for (const s of state.strokes) {
      if (!selectedIds.has(s.id)) continue;
      const b = getStrokeBBox(s);
      if (!b) continue;
      minX = Math.min(minX, b.x);
      minY = Math.min(minY, b.y);
      maxX = Math.max(maxX, b.x + b.w);
      maxY = Math.max(maxY, b.y + b.h);
    }
    for (const sh of state.shapes) {
      if (!selectedIds.has(sh.id)) continue;
      const b = getShapeBBox(sh);
      if (!b) continue;
      minX = Math.min(minX, b.x);
      minY = Math.min(minY, b.y);
      maxX = Math.max(maxX, b.x + b.w);
      maxY = Math.max(maxY, b.y + b.h);
    }
    if (!Number.isFinite(minX)) return null;
    return { x: minX, y: minY, w: maxX - minX, h: maxY - minY };
  }

  function getSingleSelectedShape() {
    if (selectedIds.size !== 1) return null;
    const onlyId = [...selectedIds][0];
    return state.shapes.find((sh) => sh.id === onlyId) || null;
  }

  function getShapeResizeHandles(shape) {
    if (!shape) return [];
    if (shape.kind === 'line' || shape.kind === 'arrow') {
      return [
        { id: 'p1', x: shape.x1, y: shape.y1 },
        { id: 'p2', x: shape.x2, y: shape.y2 },
      ];
    }
    const x = Math.min(shape.x, shape.x + shape.w);
    const y = Math.min(shape.y, shape.y + shape.h);
    const w = Math.abs(shape.w);
    const h = Math.abs(shape.h);
    return [
      { id: 'nw', x, y },
      { id: 'ne', x: x + w, y },
      { id: 'se', x: x + w, y: y + h },
      { id: 'sw', x, y: y + h },
    ];
  }

  function isClosedStroke(stroke) {
    const pts = stroke?.points;
    if (!pts || pts.length < 4) return false;
    const b = getStrokeBBox(stroke);
    if (!b || b.w < 16 || b.h < 16) return false;
    const first = pts[0];
    const last = pts[pts.length - 1];
    const closeDist = Math.hypot(first[0] - last[0], first[1] - last[1]);
    return closeDist <= Math.max(28, Math.max(b.w, b.h) * 0.38);
  }

  function pointInStrokePolygon(wx, wy, pts) {
    if (!pts || pts.length < 3) return false;
    let inside = false;
    for (let i = 0, j = pts.length - 1; i < pts.length; j = i++) {
      const xi = pts[i][0];
      const yi = pts[i][1];
      const xj = pts[j][0];
      const yj = pts[j][1];
      const intersect = (yi > wy) !== (yj > wy) && wx < ((xj - xi) * (wy - yi)) / ((yj - yi) || 1e-9) + xi;
      if (intersect) inside = !inside;
    }
    return inside;
  }

  function hitTestShapeResizeHandle(shape, wx, wy, handleTol) {
    if (!shape) return null;
    if (shape.kind === 'line' || shape.kind === 'arrow') {
      const len = Math.hypot(shape.x2 - shape.x1, shape.y2 - shape.y1);
      const midX = (shape.x1 + shape.x2) * 0.5;
      const midY = (shape.y1 + shape.y2) * 0.5;
      const distMid = Math.hypot(wx - midX, wy - midY);
      const effTol = distMid < Math.max(12, len * 0.25) ? Math.min(handleTol, len * 0.32) : handleTol;
      let bestHandle = null;
      let bestDist = Infinity;
      for (const h of getShapeResizeHandles(shape)) {
        const d = Math.hypot(wx - h.x, wy - h.y);
        if (d <= effTol && d < bestDist) {
          bestDist = d;
          bestHandle = h;
        }
      }
      return bestHandle;
    }

    const rx = Math.min(shape.x, shape.x + shape.w);
    const ry = Math.min(shape.y, shape.y + shape.h);
    const rw = Math.abs(shape.w);
    const rh = Math.abs(shape.h);
    const coreInsetX = Math.min(rw * 0.25, handleTol * 0.65);
    const coreInsetY = Math.min(rh * 0.25, handleTol * 0.65);
    if (
      wx > rx + coreInsetX &&
      wx < rx + rw - coreInsetX &&
      wy > ry + coreInsetY &&
      wy < ry + rh - coreInsetY
    ) {
      return null;
    }

    const insideBox = wx >= rx && wx <= rx + rw && wy >= ry && wy <= ry + rh;
    const effTol = insideBox
      ? Math.min(handleTol, Math.max(8 / state.viewport.zoom, Math.min(rw, rh) * 0.26))
      : handleTol;
    let bestHandle = null;
    let bestDist = Infinity;
    for (const h of getShapeResizeHandles(shape)) {
      const d = Math.hypot(wx - h.x, wy - h.y);
      if (d <= effTol && d < bestDist) {
        bestDist = d;
        bestHandle = h;
      }
    }
    return bestHandle;
  }

  function getTouchTolerance(pointerType) {
    if (pointerType === 'touch') {
      return { strokeTol: 20 / state.viewport.zoom, boxPad: 14 / state.viewport.zoom, handleTol: 24 / state.viewport.zoom, dragSlop: 6 };
    }
    if (pointerType === 'pen') {
      return { strokeTol: 14 / state.viewport.zoom, boxPad: 10 / state.viewport.zoom, handleTol: 16 / state.viewport.zoom, dragSlop: 4 };
    }
    return { strokeTol: 9 / state.viewport.zoom, boxPad: 6 / state.viewport.zoom, handleTol: 11 / state.viewport.zoom, dragSlop: 2 };
  }

  function hitTestTopItem(wx, wy, pointerType = 'mouse') {
    const { strokeTol, boxPad } = getTouchTolerance(pointerType);
    // 1. Topmost text shape (interior + boxPad)
    for (let i = state.shapes.length - 1; i >= 0; i--) {
      const sh = state.shapes[i];
      if (sh.kind === 'text' && hitTestShapeSegment(sh, wx, wy, wx, wy, boxPad, true)) return sh.id;
    }
    // 2. Topmost line/arrow or shape perimeter
    for (let i = state.shapes.length - 1; i >= 0; i--) {
      const sh = state.shapes[i];
      if (sh.kind === 'text') continue;
      if (hitTestShapeSegment(sh, wx, wy, wx, wy, strokeTol, false)) return sh.id;
    }
    // 3. Topmost stroke
    for (let i = state.strokes.length - 1; i >= 0; i--) {
      const st = state.strokes[i];
      if (hitTestStrokeSegment(st, wx, wy, wx, wy, strokeTol)) return st.id;
    }
    // 4. Hollow rect/ellipse OR closed hand-drawn stroke interior fallback (smallest area wins)
    let bestInteriorId = null;
    let bestArea = Infinity;
    for (let i = state.shapes.length - 1; i >= 0; i--) {
      const sh = state.shapes[i];
      if (sh.kind !== 'rect' && sh.kind !== 'ellipse') continue;
      if (hitTestShapeSegment(sh, wx, wy, wx, wy, boxPad, true)) {
        const area = Math.abs(sh.w) * Math.abs(sh.h);
        if (area < bestArea) {
          bestArea = area;
          bestInteriorId = sh.id;
        }
      }
    }
    for (let i = state.strokes.length - 1; i >= 0; i--) {
      const st = state.strokes[i];
      if (!isClosedStroke(st)) continue;
      const b = getStrokeBBox(st);
      if (b && pointInStrokePolygon(wx, wy, st.points)) {
        const area = Math.max(1, b.w) * Math.max(1, b.h);
        if (area < bestArea) {
          bestArea = area;
          bestInteriorId = st.id;
        }
      }
    }
    return bestInteriorId;
  }

  /* ---------- Inline Text Box Editor ---------- */

  function openTextEditor(shape, isNew) {
    commitTextEditor();
    selectionColorStripOpen = false;
    const pos = worldToScreen(shape.x, shape.y);
    const ta = document.createElement('textarea');
    ta.className = 'rn-sketch-text-editor';
    ta.value = shape.text || '';
    ta.placeholder = '输入文字...';
    const fontSize = Math.round((shape.fontSize || 16) * state.viewport.zoom);
    const boxW = Math.max(120, Math.round((shape.w || 180) * state.viewport.zoom));
    const clampedLeft = clamp(pos.x, 8, Math.max(8, viewWidth - boxW - 8));
    const clampedTop = clamp(pos.y, 8, Math.max(8, viewHeight - 96));
    ta.style.left = `${Math.round(clampedLeft)}px`;
    ta.style.top = `${Math.round(clampedTop)}px`;
    ta.style.fontSize = `${clamp(fontSize, 11, 56)}px`;
    ta.style.color = resolveColor(shape.color, theme);
    ta.style.width = `${boxW}px`;

    const autoGrow = () => {
      ta.style.height = 'auto';
      ta.style.height = `${Math.max(30, ta.scrollHeight)}px`;
    };

    const emitLiveDraft = () => {
      if (destroyed || !activeTextEditor || activeTextEditor.el !== ta) return;
      activeTextEditor.dirty = true;
      ctx.onChange?.(getContent());
    };

    ta.addEventListener('input', (e) => {
      autoGrow();
      if (!e.isComposing) emitLiveDraft();
    });
    ta.addEventListener('compositionend', () => {
      autoGrow();
      emitLiveDraft();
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
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        cancelTextEditor();
        return;
      }
      if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
        e.preventDefault();
        e.stopPropagation();
        commitTextEditor(true);
        return;
      }
      e.stopPropagation();
    });
    ta.addEventListener('pointerdown', (ev) => ev.stopPropagation());
    ta.addEventListener('mousedown', (ev) => ev.stopPropagation());
    ta.addEventListener('blur', (ev) => {
      if (!activeTextEditor || activeTextEditor.el !== ta) return;
      if (!ev.relatedTarget && document.hasFocus() && performance.now() - activeTextEditor.openedAt < 120) {
        ta.focus({ preventScroll: true });
        return;
      }
      activeTextEditor.blurPending = true;
      activeTextEditor.blurTimer = setTimeout(() => {
        if (activeTextEditor && activeTextEditor.el === ta) {
          commitTextEditor(true);
        }
      }, 0);
    });

    root.appendChild(ta);
    activeTextEditor = {
      el: ta,
      shape,
      isNew,
      prevText: shape.text || '',
      dirty: false,
      openedAt: performance.now(),
      blurPending: false,
      blurTimer: 0,
    };
    autoGrow();
    ta.focus({ preventScroll: true });
    ta.select();
    requestAnimationFrame(() => {
      if (!destroyed && activeTextEditor && activeTextEditor.el === ta && document.activeElement !== ta && document.hasFocus()) {
        ta.focus({ preventScroll: true });
        if (!isNew) ta.select();
      }
    });
    scheduleRender();
  }

  function measureTextBoxBounds(shape) {
    const fontSize = shape.fontSize || 16;
    const lineHeight = fontSize * 1.45;
    ctx2d.save();
    ctx2d.font = `500 ${fontSize}px ${CANVAS_FONT_SANS}`;
    const lines = wrapTextLines(ctx2d, shape.text || '', Math.max(120, shape.w || 220));
    let maxW = 48;
    for (const line of lines) {
      maxW = Math.max(maxW, ctx2d.measureText(line).width + 16);
    }
    ctx2d.restore();
    return {
      w: round1(Math.max(maxW, 60)),
      h: round1(Math.max(lineHeight + 10, lines.length * lineHeight + 10)),
    };
  }

  function commitTextEditor(emitChange = true) {
    if (!activeTextEditor) return;
    const { el, shape, isNew, prevText, blurTimer } = activeTextEditor;
    if (blurTimer) clearTimeout(blurTimer);
    activeTextEditor = null;
    const text = el.value.trimEnd();
    el.remove();

    if (!text.trim()) {
      if (!isNew) {
        state.shapes = state.shapes.filter((s) => s.id !== shape.id);
        selectedIds.delete(shape.id);
        pushHistory(emitChange);
      } else if (emitChange) {
        ctx.onChange?.(getContent());
      }
      scheduleRender();
      return;
    }

    const changed = isNew || text !== prevText;
    shape.text = text;
    const measured = measureTextBoxBounds(shape);
    shape.w = measured.w;
    shape.h = measured.h;
    if (isNew) {
      state.shapes.push(shape);
      selectedIds.clear();
      selectedIds.add(shape.id);
      if (activeTool === 'text') {
        activeTool = 'select';
        root.dataset.tool = 'select';
        updateToolbarUI();
      }
    }
    if (changed) {
      pushHistory(emitChange);
    }
    scheduleRender();
  }

  function cancelTextEditor() {
    if (!activeTextEditor) return;
    const { el, shape, isNew, prevText, dirty, blurTimer } = activeTextEditor;
    if (blurTimer) clearTimeout(blurTimer);
    activeTextEditor = null;
    if (!isNew) shape.text = prevText;
    el.remove();
    if (dirty && !destroyed) {
      ctx.onChange?.(getContent());
    }
    scheduleRender();
  }

  /* ---------- Pointer & Wheel Interaction ---------- */

  canvas.addEventListener('pointerdown', (e) => {
    setPopover(null);
    if (activeTextEditor) {
      commitTextEditor();
      return;
    }

    const { sx, sy } = getPointerLocal(e);
    const world = screenToWorld(sx, sy);

    // Middle mouse or Spacebar -> Pan
    if (e.button === 1 || (e.button === 0 && isSpaceDown)) {
      isPanning = true;
      root.dataset.panning = 'active';
      panStart = { sx, sy, vx: state.viewport.x, vy: state.viewport.y };
      try {
        canvas.setPointerCapture(e.pointerId);
      } catch {}
      return;
    }
    if (e.button !== 0) return;

    if (activeTool === 'text') {
      e.preventDefault();
      const fontSize = activeWidth <= 2 ? 14 : activeWidth <= 4 ? 17 : activeWidth <= 7 ? 21 : 26;
      const newShape = {
        id: uid('sh'),
        kind: 'text',
        x: round1(world.x),
        y: round1(world.y - fontSize * 0.5),
        w: 180,
        h: 34,
        text: '',
        fontSize,
        color: activeColor,
        width: activeWidth,
      };
      openTextEditor(newShape, true);
      return;
    }

    e.preventDefault();
    try {
      canvas.setPointerCapture(e.pointerId);
    } catch {}
    dragStartWorld = world;
    lastWorldPt = world;

    if (activeTool === 'pen' || activeTool === 'highlighter') {
      dragMode = 'draw';
      lastStrokeTime = performance.now();
      smoothPressure = e.pointerType === 'pen' && e.pressure > 0 ? clamp(0.55 + e.pressure * 0.75, 0.45, 1.35) : 1;
      activeDraftStroke = {
        id: uid('st'),
        tool: activeTool,
        color: activeColor,
        width: activeTool === 'highlighter' ? Math.max(14, Math.round(activeWidth * 3.2)) : activeWidth,
        opacity: activeTool === 'highlighter' ? (theme === 'dark' ? 0.38 : 0.32) : 1,
        points: [[round1(world.x), round1(world.y), round2(smoothPressure)]],
      };
      scheduleRender();
      return;
    }

    if (activeTool === 'eraser') {
      dragMode = 'erase';
      hoveredEraseIds.clear();
      markEraseHit(world.x, world.y, world.x, world.y);
      scheduleRender();
      return;
    }

    if (activeTool === 'shape') {
      dragMode = 'shape';
      if (activeShapeKind === 'line' || activeShapeKind === 'arrow') {
        activeDraftShape = {
          id: uid('sh'),
          kind: activeShapeKind,
          x1: round1(world.x),
          y1: round1(world.y),
          x2: round1(world.x),
          y2: round1(world.y),
          color: activeColor,
          width: activeWidth,
        };
      } else {
        activeDraftShape = {
          id: uid('sh'),
          kind: activeShapeKind,
          x: round1(world.x),
          y: round1(world.y),
          w: 0,
          h: 0,
          radius: 14,
          color: activeColor,
          width: activeWidth,
          fill: null,
        };
      }
      scheduleRender();
      return;
    }

    if (activeTool === 'select') {
      const { boxPad, handleTol } = getTouchTolerance(e.pointerType);
      // Check resize handle on single selected shape first (protecting inner box body for move)
      const single = getSingleSelectedShape();
      if (single) {
        const bestHandle = hitTestShapeResizeHandle(single, world.x, world.y, handleTol);
        if (bestHandle) {
          activePointerId = e.pointerId;
          activePointerType = e.pointerType || 'mouse';
          dragMode = 'resize';
          selectionColorStripOpen = false;
          resizeInfo = { shapeId: single.id, handle: bestHandle.id, orig: deepClone(single), moved: false };
          scheduleRender();
          return;
        }
      }

      const hitId = hitTestTopItem(world.x, world.y, e.pointerType);
      if (hitId) {
        const wasAlreadySelected = selectedIds.has(hitId);
        if (e.shiftKey) {
          if (selectedIds.has(hitId)) selectedIds.delete(hitId);
          else selectedIds.add(hitId);
        } else if (!selectedIds.has(hitId)) {
          selectedIds.clear();
          selectedIds.add(hitId);
          selectionColorStripOpen = false;
        }
        activePointerId = e.pointerId;
        activePointerType = e.pointerType || 'mouse';
        startMovingSelection(sx, sy, wasAlreadySelected);
        scheduleRender();
        return;
      }

      // If clicking inside current selection bbox, allow dragging selection
      const selBox = getSelectionBBox();
      if (selBox && pointInBBox(world.x, world.y, selBox, boxPad)) {
        activePointerId = e.pointerId;
        activePointerType = e.pointerType || 'mouse';
        startMovingSelection(sx, sy, true);
        scheduleRender();
        return;
      }

      // Otherwise start marquee selection
      if (!e.shiftKey) {
        selectedIds.clear();
        selectionColorStripOpen = false;
      }
      activePointerId = e.pointerId;
      activePointerType = e.pointerType || 'mouse';
      dragMode = 'marquee';
      marqueeRect = { x1: world.x, y1: world.y, x2: world.x, y2: world.y };
      scheduleRender();
    }
  });

  function startMovingSelection(sx = 0, sy = 0, alreadySelected = false) {
    dragMode = 'move';
    moveStartScreen = { sx, sy };
    moveActivated = false;
    moveWasAlreadySelected = alreadySelected;
    moveSnapshots = new Map();
    for (const s of state.strokes) {
      if (selectedIds.has(s.id)) moveSnapshots.set(s.id, deepClone(s.points));
    }
    for (const sh of state.shapes) {
      if (selectedIds.has(sh.id)) moveSnapshots.set(sh.id, deepClone(sh));
    }
  }

  function markEraseHit(ax, ay, bx, by) {
    const tol = 11 / state.viewport.zoom;
    for (const s of state.strokes) {
      if (!hoveredEraseIds.has(s.id) && hitTestStrokeSegment(s, ax, ay, bx, by, tol)) {
        hoveredEraseIds.add(s.id);
      }
    }
    for (const sh of state.shapes) {
      if (!hoveredEraseIds.has(sh.id) && hitTestShapeSegment(sh, ax, ay, bx, by, tol)) {
        hoveredEraseIds.add(sh.id);
      }
    }
  }

  function handleActivePointerMove(e) {
    if (activePointerId !== null && typeof e.pointerId === 'number' && e.pointerId !== activePointerId) {
      return;
    }
    const { sx, sy } = getPointerLocal(e);

    if (activeTool === 'eraser' && !isPanning && !isSpaceDown) {
      eraserCursor.style.display = 'block';
      eraserCursor.style.left = `${sx}px`;
      eraserCursor.style.top = `${sy}px`;
    } else {
      eraserCursor.style.display = 'none';
    }

    if (isPanning || dragMode) {
      if (e.cancelable) e.preventDefault();
    }

    if (isPanning && panStart) {
      state.viewport.x = round1(panStart.vx + (sx - panStart.sx));
      state.viewport.y = round1(panStart.vy + (sy - panStart.sy));
      scheduleRender();
      return;
    }

    if (!dragMode) {
      if (activeTool === 'select' && e.pointerType !== 'touch') {
        const w = screenToWorld(sx, sy);
        const { boxPad, handleTol } = getTouchTolerance(e.pointerType);
        const single = getSingleSelectedShape();
        const overHandle = single ? hitTestShapeResizeHandle(single, w.x, w.y, handleTol) : null;
        if (overHandle) {
          canvas.style.cursor =
            overHandle.id === 'nw' || overHandle.id === 'se'
              ? 'nwse-resize'
              : overHandle.id === 'ne' || overHandle.id === 'sw'
                ? 'nesw-resize'
                : 'grab';
        } else {
          const selBox = getSelectionBBox();
          const overItem =
            (selBox && pointInBBox(w.x, w.y, selBox, boxPad)) || hitTestTopItem(w.x, w.y, e.pointerType);
          canvas.style.cursor = overItem ? 'move' : 'default';
        }
      }
      return;
    }
    const world = screenToWorld(sx, sy);

    if (dragMode === 'draw' && activeDraftStroke) {
      const pts = activeDraftStroke.points;
      const prev = pts[pts.length - 1];
      const dist = Math.hypot(world.x - prev[0], world.y - prev[1]);
      if (dist < 1.5 / state.viewport.zoom) return;

      const now = performance.now();
      const dt = Math.max(4, now - lastStrokeTime);
      lastStrokeTime = now;
      const velocity = dist / dt; // world px per ms

      let targetP;
      if (e.pointerType === 'pen' && e.pressure > 0 && e.pressure !== 0.5) {
        targetP = clamp(0.45 + e.pressure * 0.9, 0.45, 1.35);
      } else {
        // Slower -> fuller (1.16), faster -> sleeker (0.68)
        targetP = clamp(1.18 - velocity * 0.28, 0.66, 1.18);
      }
      smoothPressure = smoothPressure * 0.68 + targetP * 0.32;
      pts.push([round1(world.x), round1(world.y), round2(smoothPressure)]);
      scheduleRender();
      return;
    }

    if (dragMode === 'erase') {
      markEraseHit(lastWorldPt.x, lastWorldPt.y, world.x, world.y);
      lastWorldPt = world;
      scheduleRender();
      return;
    }

    if (dragMode === 'shape' && activeDraftShape) {
      if (activeDraftShape.kind === 'line' || activeDraftShape.kind === 'arrow') {
        let x2 = world.x;
        let y2 = world.y;
        if (e.shiftKey) {
          const dx = x2 - activeDraftShape.x1;
          const dy = y2 - activeDraftShape.y1;
          const len = Math.hypot(dx, dy);
          const snapped = Math.round(Math.atan2(dy, dx) / (Math.PI / 12)) * (Math.PI / 12);
          x2 = activeDraftShape.x1 + Math.cos(snapped) * len;
          y2 = activeDraftShape.y1 + Math.sin(snapped) * len;
        }
        activeDraftShape.x2 = round1(x2);
        activeDraftShape.y2 = round1(y2);
      } else {
        let w = world.x - dragStartWorld.x;
        let h = world.y - dragStartWorld.y;
        if (e.shiftKey) {
          const s = Math.max(Math.abs(w), Math.abs(h));
          w = Math.sign(w || 1) * s;
          h = Math.sign(h || 1) * s;
        }
        activeDraftShape.x = round1(dragStartWorld.x);
        activeDraftShape.y = round1(dragStartWorld.y);
        activeDraftShape.w = round1(w);
        activeDraftShape.h = round1(h);
      }
      scheduleRender();
      return;
    }

    if (dragMode === 'marquee' && marqueeRect) {
      marqueeRect.x2 = world.x;
      marqueeRect.y2 = world.y;
      scheduleRender();
      return;
    }

    if (dragMode === 'move' && moveSnapshots && dragStartWorld) {
      if (!moveActivated && moveStartScreen) {
        const { dragSlop } = getTouchTolerance(activePointerType);
        const effSlop = moveWasAlreadySelected ? Math.min(dragSlop, activePointerType === 'touch' ? 4 : 1) : dragSlop;
        if (Math.hypot(sx - moveStartScreen.sx, sy - moveStartScreen.sy) < effSlop) {
          return;
        }
        moveActivated = true;
      }
      const dx = world.x - dragStartWorld.x;
      const dy = world.y - dragStartWorld.y;
      for (const s of state.strokes) {
        const origPts = moveSnapshots.get(s.id);
        if (!origPts) continue;
        s.points = origPts.map((pt) => [round1(pt[0] + dx), round1(pt[1] + dy), pt[2]]);
      }
      for (const sh of state.shapes) {
        const orig = moveSnapshots.get(sh.id);
        if (!orig) continue;
        if (sh.kind === 'line' || sh.kind === 'arrow') {
          sh.x1 = round1(orig.x1 + dx);
          sh.y1 = round1(orig.y1 + dy);
          sh.x2 = round1(orig.x2 + dx);
          sh.y2 = round1(orig.y2 + dy);
        } else {
          sh.x = round1(orig.x + dx);
          sh.y = round1(orig.y + dy);
        }
      }
      scheduleRender();
      return;
    }

    if (dragMode === 'resize' && resizeInfo) {
      const sh = state.shapes.find((s) => s.id === resizeInfo.shapeId);
      if (!sh) return;
      const o = resizeInfo.orig;
      resizeInfo.moved = true;
      if (sh.kind === 'line' || sh.kind === 'arrow') {
        if (resizeInfo.handle === 'p1') {
          sh.x1 = round1(world.x);
          sh.y1 = round1(world.y);
        } else {
          sh.x2 = round1(world.x);
          sh.y2 = round1(world.y);
        }
      } else {
        const ox = Math.min(o.x, o.x + o.w);
        const oy = Math.min(o.y, o.y + o.h);
        const ow = Math.max(1, Math.abs(o.w));
        const oh = Math.max(1, Math.abs(o.h));
        let x1 = ox;
        let y1 = oy;
        let x2 = ox + ow;
        let y2 = oy + oh;
        if (resizeInfo.handle.includes('w')) x1 = world.x;
        if (resizeInfo.handle.includes('e')) x2 = world.x;
        if (resizeInfo.handle.includes('n')) y1 = world.y;
        if (resizeInfo.handle.includes('s')) y2 = world.y;
        const minW = sh.kind === 'text' ? 60 : 18;
        const minH = sh.kind === 'text' ? 24 : 18;
        sh.x = round1(Math.min(x1, x2));
        sh.y = round1(Math.min(y1, y2));
        sh.w = round1(Math.max(minW, Math.abs(x2 - x1)));
        sh.h = round1(Math.max(minH, Math.abs(y2 - y1)));
        if (sh.kind === 'text') {
          const origFs = o.fontSize || 16;
          const ratio = Math.max(0.4, Math.min(3.0, sh.h / Math.max(20, oh)));
          sh.fontSize = Math.round(clamp(origFs * ratio, 12, 48));
          const measured = measureTextBoxBounds(sh);
          sh.h = measured.h;
        }
      }
      scheduleRender();
    }
  }

  canvas.addEventListener('pointermove', handleActivePointerMove);
  const onWindowPointerMove = (e) => {
    if ((isPanning || dragMode) && e.target !== canvas) {
      handleActivePointerMove(e);
    }
  };
  const onWindowPointerUp = (e) => {
    if ((isPanning || dragMode) && (activePointerId === null || e.pointerId === activePointerId)) {
      finishPointerInteraction(e);
    }
  };
  const onWindowPointerCancel = (e) => {
    if ((isPanning || dragMode) && (activePointerId === null || e.pointerId === activePointerId)) {
      cancelPointerInteraction(e);
    }
  };
  window.addEventListener('pointermove', onWindowPointerMove);
  window.addEventListener('pointerup', onWindowPointerUp);
  window.addEventListener('pointercancel', onWindowPointerCancel);

  canvas.addEventListener('pointerleave', () => {
    eraserCursor.style.display = 'none';
  });

  function cancelPointerInteraction(e) {
    if (e && typeof e.pointerId === 'number') {
      try {
        if (!canvas.hasPointerCapture || canvas.hasPointerCapture(e.pointerId)) {
          canvas.releasePointerCapture(e.pointerId);
        }
      } catch {}
    }
    activePointerId = null;
    if (isPanning) {
      isPanning = false;
      panStart = null;
      root.dataset.panning = isSpaceDown ? 'ready' : '';
      return;
    }
    if (!dragMode) return;
    const mode = dragMode;
    dragMode = null;

    if (mode === 'draw') {
      activeDraftStroke = null;
    } else if (mode === 'erase') {
      hoveredEraseIds.clear();
    } else if (mode === 'shape') {
      activeDraftShape = null;
    } else if (mode === 'marquee') {
      marqueeRect = null;
    } else if (mode === 'move' && moveSnapshots) {
      for (const s of state.strokes) {
        const origPts = moveSnapshots.get(s.id);
        if (origPts) s.points = origPts;
      }
      for (const sh of state.shapes) {
        const orig = moveSnapshots.get(sh.id);
        if (orig) Object.assign(sh, orig);
      }
      moveSnapshots = null;
      moveStartScreen = null;
      moveActivated = false;
    } else if (mode === 'resize' && resizeInfo) {
      const sh = state.shapes.find((s) => s.id === resizeInfo.shapeId);
      if (sh) Object.assign(sh, resizeInfo.orig);
      resizeInfo = null;
    }
    dragStartWorld = null;
    lastWorldPt = null;
    scheduleRender();
  }

  function finishPointerInteraction(e) {
    if (e && typeof e.pointerId === 'number') {
      try {
        if (!canvas.hasPointerCapture || canvas.hasPointerCapture(e.pointerId)) {
          canvas.releasePointerCapture(e.pointerId);
        }
      } catch {}
    }
    activePointerId = null;
    if (isPanning) {
      isPanning = false;
      panStart = null;
      root.dataset.panning = isSpaceDown ? 'ready' : '';
      return;
    }

    if (!dragMode) return;
    const mode = dragMode;
    dragMode = null;

    if (mode === 'draw' && activeDraftStroke) {
      const stroke = activeDraftStroke;
      activeDraftStroke = null;
      state.strokes.push(stroke);
      pushHistory(true);
    } else if (mode === 'erase') {
      if (hoveredEraseIds.size > 0) {
        state.strokes = state.strokes.filter((s) => !hoveredEraseIds.has(s.id));
        state.shapes = state.shapes.filter((sh) => !hoveredEraseIds.has(sh.id));
        for (const id of hoveredEraseIds) selectedIds.delete(id);
        hoveredEraseIds.clear();
        pushHistory(true);
      }
    } else if (mode === 'shape' && activeDraftShape) {
      const sh = activeDraftShape;
      activeDraftShape = null;
      const valid =
        sh.kind === 'line' || sh.kind === 'arrow'
          ? Math.hypot(sh.x2 - sh.x1, sh.y2 - sh.y1) >= 6
          : Math.abs(sh.w) >= 6 || Math.abs(sh.h) >= 6;
      if (valid) {
        if (sh.kind === 'rect' || sh.kind === 'ellipse') {
          const x = Math.min(sh.x, sh.x + sh.w);
          const y = Math.min(sh.y, sh.y + sh.h);
          sh.x = round1(x);
          sh.y = round1(y);
          sh.w = round1(Math.abs(sh.w));
          sh.h = round1(Math.abs(sh.h));
        }
        state.shapes.push(sh);
        selectedIds.clear();
        selectedIds.add(sh.id);
        activeTool = 'select';
        root.dataset.tool = 'select';
        updateToolbarUI();
        pushHistory(true);
      }
    } else if (mode === 'marquee' && marqueeRect) {
      const mBox = {
        x: Math.min(marqueeRect.x1, marqueeRect.x2),
        y: Math.min(marqueeRect.y1, marqueeRect.y2),
        w: Math.abs(marqueeRect.x2 - marqueeRect.x1),
        h: Math.abs(marqueeRect.y2 - marqueeRect.y1),
      };
      marqueeRect = null;
      if (mBox.w > 4 || mBox.h > 4) {
        for (const s of state.strokes) {
          const b = getStrokeBBox(s);
          if (b && bboxIntersects(b, mBox)) selectedIds.add(s.id);
        }
        for (const sh of state.shapes) {
          const b = getShapeBBox(sh);
          if (b && bboxIntersects(b, mBox)) selectedIds.add(sh.id);
        }
      }
    } else if (mode === 'move') {
      const didMove = moveActivated;
      moveSnapshots = null;
      moveStartScreen = null;
      moveActivated = false;
      if (didMove) pushHistory(true);
    } else if (mode === 'resize') {
      const didResize = Boolean(resizeInfo?.moved);
      resizeInfo = null;
      if (didResize) pushHistory(true);
    }

    dragStartWorld = null;
    lastWorldPt = null;
    scheduleRender();
  }

  const onWindowBlur = () => {
    isSpaceDown = false;
    eraserCursor.style.display = 'none';
    if (isPanning || dragMode) {
      finishPointerInteraction(null);
    } else {
      root.dataset.panning = '';
    }
  };

  canvas.addEventListener('pointerup', finishPointerInteraction);
  canvas.addEventListener('pointercancel', cancelPointerInteraction);
  window.addEventListener('blur', onWindowBlur);

  // Double-click text shape to re-edit inline
  canvas.addEventListener('dblclick', (e) => {
    const { sx, sy } = getPointerLocal(e);
    const world = screenToWorld(sx, sy);
    const tol = (e.pointerType === 'touch' ? 20 : 12) / state.viewport.zoom;
    for (let i = state.shapes.length - 1; i >= 0; i--) {
      const sh = state.shapes[i];
      if (sh.kind === 'text' && hitTestShapeSegment(sh, world.x, world.y, world.x, world.y, tol, true)) {
        e.preventDefault();
        openTextEditor(sh, false);
        return;
      }
    }
  });

  // Wheel zoom (Ctrl+wheel) & pan (plain wheel)
  canvas.addEventListener(
    'wheel',
    (e) => {
      e.preventDefault();
      const { sx, sy } = getPointerLocal(e);
      if (e.ctrlKey || e.metaKey) {
        const factor = Math.exp(-e.deltaY * 0.0018);
        zoomAround(state.viewport.zoom * factor, sx, sy);
      } else {
        state.viewport.x = round1(state.viewport.x - e.deltaX);
        state.viewport.y = round1(state.viewport.y - e.deltaY);
        scheduleRender();
      }
    },
    { passive: false }
  );

  // Click outside popovers closes them
  const onDocClick = (e) => {
    if (!root.contains(e.target)) return;
    if (
      !toolbar.contains(e.target) &&
      !stylePopover.contains(e.target) &&
      !shapePopover.contains(e.target) &&
      !clearPopover.contains(e.target) &&
      !ocrPopover.contains(e.target)
    ) {
      setPopover(null);
    }
  };
  document.addEventListener('click', onDocClick);

  /* ---------- Keyboard Shortcuts ---------- */

  function isTypingOutside() {
    const el = document.activeElement;
    if (!el) return false;
    if (activeTextEditor && el === activeTextEditor.el) return true;
    const tag = el.tagName;
    return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || el.isContentEditable;
  }

  const onKeyDown = (e) => {
    if (!container.isConnected || destroyed) return;
    if (e.isComposing || e.keyCode === 229) return;
    if (document.querySelector('#modal-root .modal-backdrop, .lightbox-backdrop')) return;
    if (isTypingOutside()) return;

    if (e.code === 'Space' && !e.repeat) {
      e.preventDefault();
      isSpaceDown = true;
      if (!isPanning) root.dataset.panning = 'ready';
      return;
    }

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
      fitToContent();
      return;
    }

    if (ctrl && e.key.toLowerCase() === 'd' && selectedIds.size > 0) {
      e.preventDefault();
      duplicateSelection();
      return;
    }

    if ((e.key === 'Delete' || e.key === 'Backspace') && selectedIds.size > 0) {
      e.preventDefault();
      deleteSelection();
      return;
    }

    if (e.key === 'Escape') {
      selectedIds.clear();
      setPopover(null);
      scheduleRender();
      return;
    }

    if (!ctrl && !e.altKey) {
      const k = e.key.toLowerCase();
      if (k === 'v') setTool('select');
      else if (k === 'p') setTool('pen');
      else if (k === 'h') setTool('highlighter');
      else if (k === 'e') setTool('eraser');
      else if (k === 's') setTool('shape');
      else if (k === 't') setTool('text');
    }
  };

  const onKeyUp = (e) => {
    if (e.code === 'Space') {
      isSpaceDown = false;
      if (!isPanning) root.dataset.panning = '';
    }
  };

  window.addEventListener('keydown', onKeyDown);
  window.addEventListener('keyup', onKeyUp);

  /* ---------- Rendering ---------- */

  function resizeCanvas() {
    const rect = root.getBoundingClientRect();
    if (rect.width < 2 || rect.height < 2) return;
    viewWidth = rect.width;
    viewHeight = rect.height;
    root.classList.toggle('is-compact', viewWidth < 940);
    root.classList.toggle('is-narrow', viewWidth < 680);
    dpr = window.devicePixelRatio || 1;
    canvas.width = Math.round(viewWidth * dpr);
    canvas.height = Math.round(viewHeight * dpr);
    scheduleRender();
  }

  const resizeObserver = new ResizeObserver(() => resizeCanvas());
  resizeObserver.observe(root);
  window.addEventListener('resize', resizeCanvas);

  function scheduleRender() {
    if (destroyed || rafId) return;
    rafId = requestAnimationFrame(() => {
      rafId = 0;
      if (!destroyed) render();
    });
  }

  function render() {
    const curDpr = window.devicePixelRatio || 1;
    if (curDpr !== dpr && viewWidth >= 2 && viewHeight >= 2) {
      dpr = curDpr;
      canvas.width = Math.round(viewWidth * dpr);
      canvas.height = Math.round(viewHeight * dpr);
    }
    ctx2d.save();
    ctx2d.setTransform(dpr, 0, 0, dpr, 0, 0);

    drawBackgroundPattern(ctx2d, viewWidth, viewHeight, state.viewport, state.background, theme);

    // World space
    ctx2d.translate(state.viewport.x, state.viewport.y);
    ctx2d.scale(state.viewport.zoom, state.viewport.zoom);

    for (const st of state.strokes) {
      const ghost = hoveredEraseIds.has(st.id) ? 0.22 : 1;
      drawStroke(ctx2d, st, theme, ghost);
    }
    if (activeDraftStroke) {
      drawStroke(ctx2d, activeDraftStroke, theme, 1);
    }

    for (const sh of state.shapes) {
      if (activeTextEditor && activeTextEditor.shape.id === sh.id) continue;
      const ghost = hoveredEraseIds.has(sh.id) ? 0.22 : 1;
      drawShape(ctx2d, sh, theme, ghost);
    }
    if (activeDraftShape) {
      drawShape(ctx2d, activeDraftShape, theme, 0.9);
    }

    const tc = getThemeColors(theme);

    // Selection overlay
    const selBox = getSelectionBBox();
    if (selBox) {
      const pad = 6 / state.viewport.zoom;
      ctx2d.save();
      ctx2d.strokeStyle = tc.accent;
      ctx2d.lineWidth = 1.5 / state.viewport.zoom;
      ctx2d.setLineDash([6 / state.viewport.zoom, 4 / state.viewport.zoom]);
      drawRoundedRectPath(ctx2d, selBox.x - pad, selBox.y - pad, selBox.w + pad * 2, selBox.h + pad * 2, 8 / state.viewport.zoom);
      ctx2d.stroke();
      ctx2d.setLineDash([]);

      // Resize handles when single shape selected
      const single = getSingleSelectedShape();
      if (single) {
        const isCoarse = window.matchMedia?.('(pointer: coarse)')?.matches || activePointerType === 'touch';
        const baseR = (isCoarse ? 7 : 5.5) / state.viewport.zoom;
        const activeHandleId = dragMode === 'resize' ? resizeInfo?.handle : null;
        for (const h of getShapeResizeHandles(single)) {
          const isActiveH = activeHandleId === h.id;
          const hr = isActiveH ? (baseR * 1.28) : baseR;
          ctx2d.beginPath();
          ctx2d.arc(h.x, h.y, hr, 0, Math.PI * 2);
          ctx2d.fillStyle = isActiveH ? tc.accent : tc.paper;
          ctx2d.shadowColor = 'rgba(16, 46, 52, 0.20)';
          ctx2d.shadowBlur = 4 / state.viewport.zoom;
          ctx2d.fill();
          ctx2d.shadowBlur = 0;
          ctx2d.lineWidth = (isActiveH ? 2 : 1.8) / state.viewport.zoom;
          ctx2d.strokeStyle = isActiveH ? '#FFFFFF' : tc.accent;
          ctx2d.stroke();
        }
        if (dragMode === 'resize' && resizeInfo?.moved) {
          let label = '';
          if (single.kind === 'line' || single.kind === 'arrow') {
            label = `${Math.round(Math.hypot(single.x2 - single.x1, single.y2 - single.y1))}`;
          } else if (single.kind === 'text') {
            label = `${Math.round(single.fontSize || 16)}pt`;
          } else {
            label = `${Math.round(Math.abs(single.w))} × ${Math.round(Math.abs(single.h))}`;
          }
          ctx2d.save();
          const bFont = 11 / state.viewport.zoom;
          ctx2d.font = `600 ${bFont}px ${CANVAS_FONT_SANS}`;
          const tw = ctx2d.measureText(label).width;
          const bw = tw + 12 / state.viewport.zoom;
          const bh = 20 / state.viewport.zoom;
          const bx = selBox.x + selBox.w * 0.5 - bw * 0.5;
          const by = selBox.y + selBox.h + 10 / state.viewport.zoom;
          drawRoundedRectPath(ctx2d, bx, by, bw, bh, 999 / state.viewport.zoom);
          ctx2d.fillStyle = 'rgba(22, 42, 46, 0.82)';
          ctx2d.fill();
          ctx2d.fillStyle = '#FFFFFF';
          ctx2d.textAlign = 'center';
          ctx2d.textBaseline = 'middle';
          ctx2d.fillText(label, bx + bw * 0.5, by + bh * 0.5);
          ctx2d.restore();
        }
      }
      ctx2d.restore();
    }

    // Marquee overlay
    if (marqueeRect) {
      const mx = Math.min(marqueeRect.x1, marqueeRect.x2);
      const my = Math.min(marqueeRect.y1, marqueeRect.y2);
      const mw = Math.abs(marqueeRect.x2 - marqueeRect.x1);
      const mh = Math.abs(marqueeRect.y2 - marqueeRect.y1);
      ctx2d.save();
      drawRoundedRectPath(ctx2d, mx, my, mw, mh, 8 / state.viewport.zoom);
      ctx2d.fillStyle = tc.accentFill;
      ctx2d.fill();
      ctx2d.strokeStyle = tc.accent;
      ctx2d.lineWidth = 1.25 / state.viewport.zoom;
      ctx2d.stroke();
      ctx2d.restore();
    }

    ctx2d.restore();
    updateSelectionPillUI();
  }

  /* ---------- Export PNG / SVG / Snapshot ---------- */

  function getExportFrame() {
    const bounds = computeContentBounds();
    const pad = 44;
    if (!bounds) {
      return { x: 0, y: 0, w: 640, h: 400, empty: true };
    }
    const w = Math.max(320, Math.ceil(bounds.w + pad * 2));
    const h = Math.max(220, Math.ceil(bounds.h + pad * 2));
    const cx = bounds.x + bounds.w / 2;
    const cy = bounds.y + bounds.h / 2;
    return { x: cx - w / 2, y: cy - h / 2, w, h, empty: false };
  }

  async function renderToPng(maxDim = 2400, rounded = false, forceLight = false) {
    commitTextEditor();
    const renderTheme = forceLight ? 'light' : theme;
    const frame = getExportFrame();
    let scale = 2;
    if (Math.max(frame.w, frame.h) * scale > maxDim) {
      scale = maxDim / Math.max(frame.w, frame.h);
    }
    const off = document.createElement('canvas');
    off.width = Math.max(1, Math.round(frame.w * scale));
    off.height = Math.max(1, Math.round(frame.h * scale));
    const octx = off.getContext('2d');
    const tc = getThemeColors(renderTheme);

    octx.save();
    octx.scale(scale, scale);

    if (rounded) {
      drawRoundedRectPath(octx, 0.5, 0.5, frame.w - 1, frame.h - 1, 18);
      octx.save();
      octx.clip();
    }

    drawBackgroundPattern(octx, frame.w, frame.h, { x: -frame.x, y: -frame.y, zoom: 1 }, forceLight ? 'blank' : state.background, renderTheme);

    octx.translate(-frame.x, -frame.y);
    for (const st of state.strokes) drawStroke(octx, st, renderTheme, 1);
    for (const sh of state.shapes) drawShape(octx, sh, renderTheme, 1);

    if (frame.empty) {
      octx.fillStyle = tc.textMuted;
      octx.font = `15px ${CANVAS_FONT_SANS}`;
      octx.textAlign = 'center';
      octx.textBaseline = 'middle';
      octx.fillText('空白涂鸦画板', frame.x + frame.w / 2, frame.y + frame.h / 2);
    }

    if (rounded) {
      octx.restore();
      drawRoundedRectPath(octx, 0.5, 0.5, frame.w - 1, frame.h - 1, 18);
      octx.strokeStyle = tc.border;
      octx.lineWidth = 1;
      octx.stroke();
    }

    octx.restore();
    return off.toDataURL('image/png');
  }

  async function exportPNG() {
    return renderToPng(2400, false);
  }

  async function captureSnapshot() {
    return renderToPng(1200, true);
  }

  async function exportSVG() {
    commitTextEditor();
    const frame = getExportFrame();
    const tc = getThemeColors(theme);
    const parts = [];
    parts.push(
      `<svg xmlns="http://www.w3.org/2000/svg" width="${Math.round(frame.w)}" height="${Math.round(frame.h)}" viewBox="0 0 ${round1(frame.w)} ${round1(frame.h)}">`
    );
    parts.push('<defs>');
    if (state.background === 'dot') {
      parts.push(
        `<pattern id="rnDot" width="${GRID_STEP}" height="${GRID_STEP}" patternUnits="userSpaceOnUse"><circle cx="${GRID_STEP / 2}" cy="${GRID_STEP / 2}" r="1.15" fill="${tc.dot}"/></pattern>`
      );
    } else if (state.background === 'grid') {
      parts.push(
        `<pattern id="rnGrid" width="${GRID_STEP}" height="${GRID_STEP}" patternUnits="userSpaceOnUse"><path d="M ${GRID_STEP} 0 L 0 0 0 ${GRID_STEP}" fill="none" stroke="${tc.gridMinor}" stroke-width="1"/></pattern>`
      );
    }
    parts.push('</defs>');

    // Warm rounded background
    parts.push(`<rect x="0" y="0" width="${round1(frame.w)}" height="${round1(frame.h)}" rx="18" fill="${tc.paper}"/>`);
    if (state.background === 'dot') {
      parts.push(`<rect x="0" y="0" width="${round1(frame.w)}" height="${round1(frame.h)}" rx="18" fill="url(#rnDot)"/>`);
    } else if (state.background === 'grid') {
      parts.push(`<rect x="0" y="0" width="${round1(frame.w)}" height="${round1(frame.h)}" rx="18" fill="url(#rnGrid)"/>`);
    }

    parts.push(`<g transform="translate(${round1(-frame.x)}, ${round1(-frame.y)})">`);

    for (const st of state.strokes) {
      const color = resolveColor(st.color, theme);
      const pts = st.points;
      if (!pts.length) continue;
      if (st.tool === 'highlighter') {
        const op = st.opacity ?? (theme === 'dark' ? 0.38 : 0.32);
        const w = Math.max(8, st.width || 16);
        let d = `M ${round1(pts[0][0])} ${round1(pts[0][1])}`;
        if (pts.length === 1) {
          d += ` L ${round1(pts[0][0] + 0.1)} ${round1(pts[0][1])}`;
        } else if (pts.length === 2) {
          d += ` L ${round1(pts[1][0])} ${round1(pts[1][1])}`;
        } else {
          for (let i = 1; i < pts.length - 1; i++) {
            const mx = (pts[i][0] + pts[i + 1][0]) * 0.5;
            const my = (pts[i][1] + pts[i + 1][1]) * 0.5;
            d += ` Q ${round1(pts[i][0])} ${round1(pts[i][1])} ${round1(mx)} ${round1(my)}`;
          }
          const last = pts[pts.length - 1];
          d += ` L ${round1(last[0])} ${round1(last[1])}`;
        }
        parts.push(
          `<path d="${d}" fill="none" stroke="${color}" stroke-width="${round1(w)}" stroke-linecap="round" stroke-linejoin="round" opacity="${round2(op)}"/>`
        );
      } else {
        const outline = buildTaperedStrokeOutline(pts, st.width);
        if (!outline) continue;
        if (outline.dot) {
          parts.push(`<circle cx="${round1(outline.x)}" cy="${round1(outline.y)}" r="${round2(outline.r)}" fill="${color}"/>`);
        } else {
          const d =
            'M ' +
            outline.poly.map((p) => `${round1(p[0])} ${round1(p[1])}`).join(' L ') +
            ' Z';
          parts.push(`<path d="${d}" fill="${color}"/>`);
        }
      }
    }

    for (const sh of state.shapes) {
      const color = resolveColor(sh.color, theme);
      const sw = sh.width || 3;
      if (sh.kind === 'rect') {
        const x = Math.min(sh.x, sh.x + sh.w);
        const y = Math.min(sh.y, sh.y + sh.h);
        const w = Math.abs(sh.w);
        const h = Math.abs(sh.h);
        const r = Math.min(sh.radius ?? 14, w / 2, h / 2);
        const fillAttr = !sh.fill
          ? 'fill="none"'
          : hasExplicitAlpha(sh.fill)
          ? `fill="${escapeXml(sh.fill)}"`
          : `fill="${resolveColor(sh.fill, theme)}" fill-opacity="0.12"`;
        parts.push(`<rect x="${round1(x)}" y="${round1(y)}" width="${round1(w)}" height="${round1(h)}" rx="${round1(r)}" ${fillAttr} stroke="${color}" stroke-width="${sw}"/>`);
      } else if (sh.kind === 'ellipse') {
        const x = Math.min(sh.x, sh.x + sh.w);
        const y = Math.min(sh.y, sh.y + sh.h);
        const w = Math.abs(sh.w);
        const h = Math.abs(sh.h);
        const fillAttr = !sh.fill
          ? 'fill="none"'
          : hasExplicitAlpha(sh.fill)
          ? `fill="${escapeXml(sh.fill)}"`
          : `fill="${resolveColor(sh.fill, theme)}" fill-opacity="0.12"`;
        parts.push(`<ellipse cx="${round1(x + w / 2)}" cy="${round1(y + h / 2)}" rx="${round1(w / 2)}" ry="${round1(h / 2)}" ${fillAttr} stroke="${color}" stroke-width="${sw}"/>`);
      } else if (sh.kind === 'line' || sh.kind === 'arrow') {
        parts.push(
          `<line x1="${round1(sh.x1)}" y1="${round1(sh.y1)}" x2="${round1(sh.x2)}" y2="${round1(sh.y2)}" stroke="${color}" stroke-width="${sw}" stroke-linecap="round"/>`
        );
        if (sh.kind === 'arrow') {
          const angle = Math.atan2(sh.y2 - sh.y1, sh.x2 - sh.x1);
          const len = Math.hypot(sh.x2 - sh.x1, sh.y2 - sh.y1);
          const headLen = Math.min(Math.max(11, sw * 3.4), Math.max(8, len * 0.45));
          const spread = Math.PI / 6.2;
          const p1x = round1(sh.x2 - headLen * Math.cos(angle - spread));
          const p1y = round1(sh.y2 - headLen * Math.sin(angle - spread));
          const p2x = round1(sh.x2 - headLen * Math.cos(angle + spread));
          const p2y = round1(sh.y2 - headLen * Math.sin(angle + spread));
          parts.push(
            `<polyline points="${p1x},${p1y} ${round1(sh.x2)},${round1(sh.y2)} ${p2x},${p2y}" fill="none" stroke="${color}" stroke-width="${sw}" stroke-linecap="round" stroke-linejoin="round"/>`
          );
        }
      } else if (sh.kind === 'text') {
        const fontSize = sh.fontSize || 16;
        const lh = fontSize * 1.45;
        ctx2d.save();
        ctx2d.font = `500 ${fontSize}px ${CANVAS_FONT_SANS}`;
        const lines = wrapTextLines(ctx2d, sh.text || '', Math.max(60, sh.w || 240));
        ctx2d.restore();
        const tspans = lines
          .map(
            (ln, i) =>
              `<tspan x="${round1(sh.x + 6)}" y="${round1(sh.y + 4 + fontSize * 0.88 + i * lh)}">${escapeXml(ln)}</tspan>`
          )
          .join('');
        parts.push(
          `<text fill="${color}" font-size="${fontSize}" font-weight="500" font-family="${SVG_FONT_SANS}">${tspans}</text>`
        );
      }
    }

    parts.push('</g></svg>');
    return parts.join('');
  }

  /* ---------- Public Contract Methods ---------- */

  function getContent() {
    if (activeTextEditor && activeTextEditor.blurPending) {
      commitTextEditor(false);
    }
    let shapesOut = deepClone(state.shapes);
    if (activeTextEditor) {
      const { el, shape, isNew } = activeTextEditor;
      const liveText = el.value.trimEnd();
      if (!liveText.trim()) {
        if (!isNew) {
          shapesOut = shapesOut.filter((s) => s.id !== shape.id);
        }
      } else {
        const draftShape = { ...deepClone(shape), text: liveText };
        const measured = measureTextBoxBounds(draftShape);
        draftShape.w = measured.w;
        draftShape.h = measured.h;
        if (isNew) {
          shapesOut.push(draftShape);
        } else {
          shapesOut = shapesOut.map((s) => (s.id === shape.id ? draftShape : s));
        }
      }
    }
    return {
      background: state.background,
      viewport: {
        x: round1(state.viewport.x),
        y: round1(state.viewport.y),
        zoom: round2(state.viewport.zoom),
      },
      strokes: deepClone(state.strokes),
      shapes: shapesOut,
    };
  }

  function setTheme(nextTheme) {
    theme = nextTheme === 'dark' ? 'dark' : 'light';
    root.dataset.theme = theme;
    updateToolbarUI();
    scheduleRender();
  }

  function undo() {
    commitTextEditor();
    if (historyIndex > 0) restoreHistory(historyIndex - 1);
  }

  function redo() {
    commitTextEditor();
    if (historyIndex < history.length - 1) restoreHistory(historyIndex + 1);
  }

  function destroy() {
    commitTextEditor(false);
    destroyed = true;
    if (rafId) cancelAnimationFrame(rafId);
    resizeObserver.disconnect();
    window.removeEventListener('resize', resizeCanvas);
    window.removeEventListener('blur', onWindowBlur);
    window.removeEventListener('pointermove', onWindowPointerMove);
    window.removeEventListener('pointerup', onWindowPointerUp);
    window.removeEventListener('pointercancel', onWindowPointerCancel);
    document.removeEventListener('click', onDocClick);
    window.removeEventListener('keydown', onKeyDown);
    window.removeEventListener('keyup', onKeyUp);
    container.innerHTML = '';
  }

  // Initialize history & first render
  pushHistory(false);
  resizeCanvas();
  // Auto-fit on first mount if viewport is default (0,0,1) and content exists outside view
  if (
    state.viewport.x === 0 &&
    state.viewport.y === 0 &&
    state.viewport.zoom === 1 &&
    (state.strokes.length > 0 || state.shapes.length > 0)
  ) {
    requestAnimationFrame(() => {
      if (!destroyed) fitToContent();
    });
  }

  return {
    getContent,
    setTheme,
    exportPNG,
    exportSVG,
    exportMarkdown: async () => null,
    captureSnapshot,
    undo,
    redo,
    destroy,
  };
}
