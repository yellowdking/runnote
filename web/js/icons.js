/**
 * 润记 (RunNote) — 零依赖圆头描边 SVG 图标库与莫兰迪玉色盘
 * 供 app.js 及四大编辑器共享使用
 */

export const PALETTE = [
  { key: 'ink', name: '寒墨', light: '#142A2E', dark: '#E6F4F5' },
  { key: 'jade', name: '冰玉', light: '#2E8B8A', dark: '#5CC6C4' },
  { key: 'blue', name: '冰川蓝', light: '#387CA6', dark: '#66B0DC' },
  { key: 'amber', name: '琥珀', light: '#C4884E', dark: '#E0A36A' },
  { key: 'rose', name: '胭脂', light: '#C4686D', dark: '#DC8388' },
  { key: 'plum', name: '藕荷', light: '#8772A8', dark: '#A893C7' },
  { key: 'bamboo', name: '翠竹', light: '#549674', dark: '#7BC29E' },
  { key: 'stone', name: '雾石', light: '#7B999E', dark: '#94B5BA' },
];

export function getPaletteColor(key, theme = 'light') {
  if (!key) return theme === 'dark' ? '#5CC6C4' : '#2E8B8A';
  const found = PALETTE.find((p) => p.key === key);
  if (found) return theme === 'dark' ? found.dark : found.light;
  // 若传入自定义 hex 且等于浅色寒墨，深色模式自动反色
  if (theme === 'dark' && key.toUpperCase() === '#142A2E') return '#E6F4F5';
  if (theme === 'light' && key.toUpperCase() === '#E6F4F5') return '#142A2E';
  return key;
}

const S = 'fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"';

export const UI_ICONS = {
  logo: `<svg viewBox="0 0 108 108" fill="none"><path d="M63.5 26.5Q73.8 38.8 80.5 54L63.5 54Z" fill="currentColor" fill-opacity="0.22"/><path d="M27.5 54Q34.2 69.2 44.5 81.5L44.5 54Z" fill="currentColor" fill-opacity="0.16"/><path d="M44.5 26.5V81.5M63.5 26.5V81.5M27.5 54H80.5M63.5 26.5Q73.8 38.8 80.5 54M27.5 54Q34.2 69.2 44.5 81.5" stroke="currentColor" stroke-width="6.4" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
  sidebar: `<svg viewBox="0 0 24 24" ${S}><rect x="3" y="4" width="18" height="16" rx="4"/><line x1="9" y1="4" x2="9" y2="20"/></svg>`,
  search: `<svg viewBox="0 0 24 24" ${S}><circle cx="11" cy="11" r="6.5"/><path d="M20 20l-3.8-3.8"/></svg>`,
  plus: `<svg viewBox="0 0 24 24" ${S}><path d="M12 5v14M5 12h14"/></svg>`,
  text: `<svg viewBox="0 0 24 24" ${S}><rect x="4" y="3.5" width="16" height="17" rx="4"/><path d="M8.5 9h7M8.5 13h7M8.5 17h4.5"/></svg>`,
  sketch: `<svg viewBox="0 0 24 24" ${S}><path d="M4.5 19.5l3.6-1 9.8-9.8a2.2 2.2 0 0 0-3.1-3.1L5 15.4l-.5 4.1z"/><path d="M13.5 7l3.5 3.5"/></svg>`,
  mindmap: `<svg viewBox="0 0 24 24" ${S}><rect x="3" y="9.5" width="6" height="5" rx="2.2"/><rect x="15" y="4" width="6" height="4.5" rx="2"/><rect x="15" y="15.5" width="6" height="4.5" rx="2"/><path d="M9 12c3 0 2.5-5.7 6-5.7M9 12c3 0 2.5 5.7 6 5.7"/></svg>`,
  topology: `<svg viewBox="0 0 24 24" ${S}><rect x="9" y="3.5" width="6" height="5" rx="2"/><rect x="3" y="15.5" width="6" height="5" rx="2"/><rect x="15" y="15.5" width="6" height="5" rx="2"/><path d="M12 8.5v3.5M12 12H6v3.5M12 12h6v3.5"/></svg>`,
  lock: `<svg viewBox="0 0 24 24" ${S}><rect x="5" y="10.5" width="14" height="10" rx="3.5"/><path d="M8.5 10.5V7.8a3.5 3.5 0 0 1 7 0v2.7"/><circle cx="12" cy="15.5" r="1.2" fill="currentColor" stroke="none"/></svg>`,
  unlock: `<svg viewBox="0 0 24 24" ${S}><rect x="5" y="10.5" width="14" height="10" rx="3.5"/><path d="M8.5 10.5V7.8a3.5 3.5 0 0 1 6.7-1.4"/></svg>`,
  sun: `<svg viewBox="0 0 24 24" ${S}><circle cx="12" cy="12" r="4"/><path d="M12 3v2M12 19v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M3 12h2M19 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg>`,
  moon: `<svg viewBox="0 0 24 24" ${S}><path d="M19.5 14.5A7.5 7.5 0 0 1 9.5 4.5a7.5 7.5 0 1 0 10 10z"/></svg>`,
  export: `<svg viewBox="0 0 24 24" ${S}><path d="M12 15V4M8 8l4-4 4 4"/><path d="M4.5 14.5v3a3 3 0 0 0 3 3h9a3 3 0 0 0 3-3v-3"/></svg>`,
  settings: `<svg viewBox="0 0 24 24" ${S}><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9c.2.6.8 1 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/></svg>`,
  pin: `<svg viewBox="0 0 24 24" ${S}><path d="M15 4.5l4.5 4.5-3 3 .5 4.5-3.5-3.5-5 5-1.5-1.5 5-5-3.5-3.5L13 7.5z"/></svg>`,
  star: `<svg viewBox="0 0 24 24" ${S}><path d="M12 3.8l2.5 5.1 5.6.8-4.1 4 1 5.6L12 16.6l-5 2.7 1-5.6-4.1-4 5.6-.8z"/></svg>`,
  starFilled: `<svg viewBox="0 0 24 24" fill="currentColor" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"><path d="M12 3.8l2.5 5.1 5.6.8-4.1 4 1 5.6L12 16.6l-5 2.7 1-5.6-4.1-4 5.6-.8z"/></svg>`,
  trash: `<svg viewBox="0 0 24 24" ${S}><path d="M4.5 7h15M9.5 7V5a1.5 1.5 0 0 1 1.5-1.5h2A1.5 1.5 0 0 1 14.5 5v2"/><path d="M6.5 7l.9 11.4A2.5 2.5 0 0 0 9.9 20.5h4.2a2.5 2.5 0 0 0 2.5-2.1L17.5 7"/></svg>`,
  restore: `<svg viewBox="0 0 24 24" ${S}><path d="M4.5 11a7.5 7.5 0 1 1 2.2 5.3"/><path d="M4.5 6.5V11H9"/></svg>`,
  folder: `<svg viewBox="0 0 24 24" ${S}><path d="M3.5 7.5a3 3 0 0 1 3-3h3.2l2 2.2h5.8a3 3 0 0 1 3 3v7.3a3 3 0 0 1-3 3h-11a3 3 0 0 1-3-3z"/></svg>`,
  tag: `<svg viewBox="0 0 24 24" ${S}><path d="M11 4.5H6.5a2 2 0 0 0-2 2V11l7.6 7.6a2.2 2.2 0 0 0 3.1 0l3.4-3.4a2.2 2.2 0 0 0 0-3.1z"/><circle cx="8.5" cy="8.5" r="1.2" fill="currentColor" stroke="none"/></svg>`,
  check: `<svg viewBox="0 0 24 24" ${S}><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>`,
  close: `<svg viewBox="0 0 24 24" ${S}><path d="M6.5 6.5l11 11M17.5 6.5l-11 11"/></svg>`,
  undo: `<svg viewBox="0 0 24 24" ${S}><path d="M8.5 7.5L4 12l4.5 4.5"/><path d="M4 12h10.5a5 5 0 0 1 0 10H12"/></svg>`,
  redo: `<svg viewBox="0 0 24 24" ${S}><path d="M15.5 7.5L20 12l-4.5 4.5"/><path d="M20 12H9.5a5 5 0 0 0 0 10H12"/></svg>`,
  zoomIn: `<svg viewBox="0 0 24 24" ${S}><circle cx="11" cy="11" r="6.5"/><path d="M20 20l-3.8-3.8M11 8.2v5.6M8.2 11h5.6"/></svg>`,
  zoomOut: `<svg viewBox="0 0 24 24" ${S}><circle cx="11" cy="11" r="6.5"/><path d="M20 20l-3.8-3.8M8.2 11h5.6"/></svg>`,
  fit: `<svg viewBox="0 0 24 24" ${S}><path d="M4 9V6.5A2.5 2.5 0 0 1 6.5 4H9M15 4h2.5A2.5 2.5 0 0 1 20 6.5V9M20 15v2.5a2.5 2.5 0 0 1-2.5 2.5H15M9 20H6.5A2.5 2.5 0 0 1 4 17.5V15"/></svg>`,
  grid: `<svg viewBox="0 0 24 24" ${S}><rect x="4" y="4" width="6.5" height="6.5" rx="2"/><rect x="13.5" y="4" width="6.5" height="6.5" rx="2"/><rect x="4" y="13.5" width="6.5" height="6.5" rx="2"/><rect x="13.5" y="13.5" width="6.5" height="6.5" rx="2"/></svg>`,
  pen: `<svg viewBox="0 0 24 24" ${S}><path d="M4.5 19.5l3.6-1 9.8-9.8a2.2 2.2 0 0 0-3.1-3.1L5 15.4l-.5 4.1z"/></svg>`,
  highlighter: `<svg viewBox="0 0 24 24" ${S}><path d="M15.5 4.5l4 4-8.5 8.5-4.5.5.5-4.5z"/><path d="M4.5 20h15"/></svg>`,
  eraser: `<svg viewBox="0 0 24 24" ${S}><path d="M7.5 19.5h12M5.2 14.8l6.8-6.8a2.5 2.5 0 0 1 3.5 0l3.3 3.3a2.5 2.5 0 0 1 0 3.5l-4.7 4.7H8.8l-3.6-3.6a.8.8 0 0 1 0-1.1z"/></svg>`,
  shape: `<svg viewBox="0 0 24 24" ${S}><rect x="4" y="5" width="11" height="10" rx="3"/><circle cx="16.5" cy="15.5" r="4"/></svg>`,
  arrow: `<svg viewBox="0 0 24 24" ${S}><path d="M5 19L19 5M11 5h8v8"/></svg>`,
  select: `<svg viewBox="0 0 24 24" ${S}><path d="M6 4.5l12 6.8-5.5 1.8-2.2 5.4z"/></svg>`,
  image: `<svg viewBox="0 0 24 24" ${S}><rect x="3.5" y="4.5" width="17" height="15" rx="3.5"/><circle cx="9" cy="9.5" r="1.5"/><path d="M4.5 16.5l4.2-4.2a1.8 1.8 0 0 1 2.5 0l2.8 2.8 1.7-1.7a1.8 1.8 0 0 1 2.5 0l2.3 2.3"/></svg>`,
  link: `<svg viewBox="0 0 24 24" ${S}><path d="M10 14a4.5 4.5 0 0 0 6.4 0l2.4-2.4a4.5 4.5 0 0 0-6.4-6.4L11 6.6"/><path d="M14 10a4.5 4.5 0 0 0-6.4 0L5.2 12.4a4.5 4.5 0 0 0 6.4 6.4L13 17.4"/></svg>`,
  refresh: `<svg viewBox="0 0 24 24" ${S}><path d="M19.5 12a7.5 7.5 0 1 1-2.2-5.3"/><path d="M19.5 4.5v4.8h-4.8"/></svg>`,
  back: `<svg viewBox="0 0 24 24" ${S}><path d="M10 6.5L4.5 12 10 17.5M5 12h14.5"/></svg>`,
  duplicate: `<svg viewBox="0 0 24 24" ${S}><rect x="8" y="8" width="11.5" height="11.5" rx="3"/><path d="M16 8V6.5a2.5 2.5 0 0 0-2.5-2.5H6.5A2.5 2.5 0 0 0 4 6.5v7A2.5 2.5 0 0 0 6.5 16H8"/></svg>`,
  eye: `<svg viewBox="0 0 24 24" ${S}><path d="M2.5 12s3.5-6.5 9.5-6.5S21.5 12 21.5 12s-3.5 6.5-9.5 6.5S2.5 12 2.5 12z"/><circle cx="12" cy="12" r="2.6"/></svg>`,
  eyeOff: `<svg viewBox="0 0 24 24" ${S}><path d="M4 4l16 16M10.2 10.3a2.6 2.6 0 0 0 3.5 3.5"/><path d="M6.4 6.7C4 8.4 2.5 12 2.5 12s3.5 6.5 9.5 6.5c1.8 0 3.4-.5 4.8-1.3M9.8 5.8c.7-.2 1.4-.3 2.2-.3 6 0 9.5 6.5 9.5 6.5a15 15 0 0 1-2.4 3.2"/></svg>`,
  shield: `<svg viewBox="0 0 24 24" ${S}><path d="M12 3.5l7 3v5.2c0 4.6-3 7.8-7 9.3-4-1.5-7-4.7-7-9.3V6.5z"/><path d="M9.2 12.2l2 2 3.8-4"/></svg>`,
  backup: `<svg viewBox="0 0 24 24" ${S}><path d="M5 16.5A4.5 4.5 0 0 1 6.5 8a6 6 0 0 1 11.4 1.6A4 4 0 0 1 18.5 17"/><path d="M12 12v8M9 17l3 3 3-3"/></svg>`,
  sparkle: `<svg viewBox="0 0 24 24" ${S}><path d="M12 3.5l1.9 5.6 5.6 1.9-5.6 1.9L12 18.5l-1.9-5.6-5.6-1.9 5.6-1.9z"/></svg>`,
  layout: `<svg viewBox="0 0 24 24" ${S}><rect x="3.5" y="4" width="17" height="16" rx="3.5"/><path d="M3.5 9.5h17M10 9.5V20"/></svg>`,
  clear: `<svg viewBox="0 0 24 24" ${S}><path d="M5 19h14M6.5 15l7.5-9.5a2 2 0 0 1 3.1 0l1.4 1.8a2 2 0 0 1-.1 2.6L11 19"/></svg>`,
  checklist: `<svg viewBox="0 0 24 24" ${S}><rect x="4" y="5" width="5.5" height="5.5" rx="1.8"/><path d="M5.5 7.8l1.2 1.2 2-2.2M12.5 7.8H20"/><rect x="4" y="13.5" width="5.5" height="5.5" rx="1.8"/><path d="M12.5 16.2H20"/></svg>`,
  quote: `<svg viewBox="0 0 24 24" ${S}><path d="M9.5 8.5H6a2 2 0 0 0-2 2v3a2 2 0 0 0 2 2h2.5v1.5a2.5 2.5 0 0 1-2.5 2.5M19.5 8.5H16a2 2 0 0 0-2 2v3a2 2 0 0 0 2 2h2.5v1.5a2.5 2.5 0 0 1-2.5 2.5"/></svg>`,
  code: `<svg viewBox="0 0 24 24" ${S}><path d="M8.5 8L4 12l4.5 4M15.5 8L20 12l-4.5 4M13.5 5.5l-3 13"/></svg>`,
  subnet: `<svg viewBox="0 0 24 24" ${S}><rect x="3.5" y="4.5" width="17" height="15" rx="4" stroke-dasharray="3.5 2.5"/><path d="M7.5 9h5"/></svg>`,
  sync: `<svg viewBox="0 0 24 24" ${S}><path d="M19.5 11.5A7.5 7.5 0 0 0 6.7 6.8L4.5 9M4.5 4.8V9h4.2"/><path d="M4.5 12.5a7.5 7.5 0 0 0 12.8 4.7l2.2-2.2M19.5 19.2V15h-4.2"/></svg>`,
  history: `<svg viewBox="0 0 24 24" ${S}><path d="M4.5 12a7.5 7.5 0 1 0 2.2-5.3L4.5 9"/><path d="M4.5 4.8V9h4.2"/><path d="M12 8v4.2l2.8 1.8"/></svg>`,
  zap: `<svg viewBox="0 0 24 24" ${S}><path d="M13 3.5L5.5 13h6l-1 7.5L18.5 11h-6z"/></svg>`,
  radar: `<svg viewBox="0 0 24 24" ${S}><circle cx="12" cy="12" r="8"/><path d="M12 12l5.2-5.2"/><path d="M12 7.5A4.5 4.5 0 1 0 16.5 12"/><circle cx="12" cy="12" r="1.4" fill="currentColor" stroke="none"/></svg>`,
  scan: `<svg viewBox="0 0 24 24" ${S}><path d="M4.5 8.5V6.5a2 2 0 0 1 2-2h2M15.5 4.5h2a2 2 0 0 1 2 2v2M19.5 15.5v2a2 2 0 0 1-2 2h-2M8.5 19.5h-2a2 2 0 0 1-2-2v-2"/><path d="M6.5 12h11"/></svg>`,
  qr: `<svg viewBox="0 0 24 24" ${S}><rect x="4" y="4" width="6" height="6" rx="1.5"/><rect x="14" y="4" width="6" height="6" rx="1.5"/><rect x="4" y="14" width="6" height="6" rx="1.5"/><path d="M14 14h2v2h-2zM18 14h2v2M14 18h2v2M18 18h2v2"/></svg>`,
  send: `<svg viewBox="0 0 24 24" ${S}><path d="M20 4.5L10.5 14"/><path d="M20 4.5l-5.8 15.5-3.4-6-6-3.4z"/></svg>`,
  inbox: `<svg viewBox="0 0 24 24" ${S}><rect x="4" y="5" width="16" height="14" rx="3.5"/><path d="M4 13.5h4.5l1.6 2h3.8l1.6-2H20"/></svg>`,
  device: `<svg viewBox="0 0 24 24" ${S}><rect x="4" y="5" width="16" height="11" rx="2.8"/><path d="M9.5 19.5h5M12 16v3.5"/></svg>`,
  phone: `<svg viewBox="0 0 24 24" ${S}><rect x="7" y="3.5" width="10" height="17" rx="2.8"/><path d="M10.5 17.2h3"/></svg>`,
  copy: `<svg viewBox="0 0 24 24" ${S}><rect x="8.5" y="8.5" width="11" height="11" rx="2.5"/><path d="M15.5 8.5V6.5a2 2 0 0 0-2-2h-7a2 2 0 0 0-2 2v7a2 2 0 0 0 2 2h2"/></svg>`,
};

/** 11 种网络与设备拓扑圆角线面 SVG 图标 */
export const DEVICE_ICONS = {
  router: `<svg viewBox="0 0 28 28" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3.5" y="13" width="21" height="9" rx="4" fill="currentColor" fill-opacity="0.12"/><path d="M9 13V7.5M19 13V7.5"/><path d="M6.8 6.5a3.2 3.2 0 0 1 4.4 0M16.8 6.5a3.2 3.2 0 0 1 4.4 0"/><circle cx="8.5" cy="17.5" r="1.1" fill="currentColor" stroke="none"/><circle cx="12.5" cy="17.5" r="1.1" fill="currentColor" stroke="none"/><path d="M16.5 17.5h4"/></svg>`,
  switch: `<svg viewBox="0 0 28 28" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3.5" y="8" width="21" height="12" rx="4" fill="currentColor" fill-opacity="0.12"/><path d="M8 12h5l-1.5-1.5M20 16h-5l1.5 1.5"/><circle cx="8" cy="16.5" r="1" fill="currentColor" stroke="none"/><circle cx="11.2" cy="16.5" r="1" fill="currentColor" stroke="none"/><circle cx="19.5" cy="11.5" r="1" fill="currentColor" stroke="none"/></svg>`,
  firewall: `<svg viewBox="0 0 28 28" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M14 3.8l8.5 3.4v6c0 5.3-3.5 9.1-8.5 11-5-1.9-8.5-5.7-8.5-11v-6z" fill="currentColor" fill-opacity="0.12"/><path d="M7.5 12h13M11.5 8v4M16.5 12v4.2M9.5 16.2h9"/></svg>`,
  server: `<svg viewBox="0 0 28 28" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="4.5" y="4.5" width="19" height="8" rx="3" fill="currentColor" fill-opacity="0.12"/><rect x="4.5" y="15.5" width="19" height="8" rx="3" fill="currentColor" fill-opacity="0.12"/><circle cx="8.5" cy="8.5" r="1.1" fill="currentColor" stroke="none"/><circle cx="8.5" cy="19.5" r="1.1" fill="currentColor" stroke="none"/><path d="M13 8.5h6.5M13 19.5h6.5"/></svg>`,
  nas: `<svg viewBox="0 0 28 28" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="5" y="4.5" width="18" height="19" rx="4" fill="currentColor" fill-opacity="0.12"/><path d="M10.5 8.5v11M14.5 8.5v11M18.5 8.5v7"/><circle cx="18.5" cy="19" r="1.2" fill="currentColor" stroke="none"/></svg>`,
  pc: `<svg viewBox="0 0 28 28" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="4" y="5" width="20" height="13.5" rx="3.5" fill="currentColor" fill-opacity="0.12"/><path d="M10.5 22.5h7M14 18.5v4"/></svg>`,
  ap: `<svg viewBox="0 0 28 28" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="14" cy="18.5" r="2.2" fill="currentColor" fill-opacity="0.2"/><path d="M9.6 15a6.2 6.2 0 0 1 8.8 0M6.4 11.8a10.8 10.8 0 0 1 15.2 0M11.5 22.5h5"/></svg>`,
  modem: `<svg viewBox="0 0 28 28" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="4.5" y="10" width="19" height="11" rx="4" fill="currentColor" fill-opacity="0.12"/><path d="M9.5 10V6.5a2 2 0 0 1 2-2h5"/><circle cx="9.2" cy="15.5" r="1.2" fill="currentColor" stroke="none"/><circle cx="13.2" cy="15.5" r="1.2" fill="currentColor" stroke="none"/><path d="M17 15.5h3"/></svg>`,
  cloud: `<svg viewBox="0 0 28 28" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M8.5 20.5h11.2a4.3 4.3 0 0 0 .8-8.5A6.2 6.2 0 0 0 8.8 9.6a4.8 4.8 0 0 0-.3 10.9z" fill="currentColor" fill-opacity="0.12"/></svg>`,
  iot: `<svg viewBox="0 0 28 28" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="8" y="8" width="12" height="12" rx="3.5" fill="currentColor" fill-opacity="0.12"/><circle cx="14" cy="14" r="2.2"/><path d="M11 4.5v3.5M17 4.5v3.5M11 20v3.5M17 20v3.5M4.5 11H8M4.5 17H8M20 11h3.5M20 17h3.5"/></svg>`,
  printer: `<svg viewBox="0 0 28 28" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M8.5 10V5.5a1.5 1.5 0 0 1 1.5-1.5h8a1.5 1.5 0 0 1 1.5 1.5V10"/><rect x="4.5" y="10" width="19" height="9.5" rx="3.5" fill="currentColor" fill-opacity="0.12"/><rect x="8.5" y="16" width="11" height="7.5" rx="2" fill="var(--bg-surface, #FCFBF8)"/><circle cx="19" cy="13.2" r="1" fill="currentColor" stroke="none"/></svg>`,
};

export const DEVICE_LABELS = {
  router: '路由器',
  switch: '交换机',
  firewall: '防火墙',
  server: '服务器',
  nas: 'NAS 存储',
  pc: '电脑终端',
  ap: '无线 AP',
  modem: '光猫 / ONT',
  cloud: '云 / ISP',
  iot: 'IoT 设备',
  printer: '打印机',
};

export const MODE_META = {
  text: { label: '图文笔记', icon: 'text' },
  sketch: { label: '涂鸦画板', icon: 'sketch' },
  mindmap: { label: '思维导图', icon: 'mindmap' },
  topology: { label: '网络拓扑', icon: 'topology' },
};

export const icons = {
  UI_ICONS,
  DEVICE_ICONS,
  DEVICE_LABELS,
  PALETTE,
  getPaletteColor,
  ui(name, size) {
    const svg = UI_ICONS[name] || UI_ICONS.sparkle;
    if (!size) return svg;
    return svg.replace('<svg ', `<svg width="${size}" height="${size}" `);
  },
  device(type, size) {
    const svg = DEVICE_ICONS[type] || DEVICE_ICONS.server;
    if (!size) return svg;
    return svg.replace('<svg ', `<svg width="${size}" height="${size}" `);
  },
  modeIcon(type, size) {
    return this.ui(MODE_META[type]?.icon || 'text', size);
  },
};

export default icons;
