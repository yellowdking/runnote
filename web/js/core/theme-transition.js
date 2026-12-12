/**
 * 润记 (RunNote) — 单帧原子主题切换（同步冻结全树 CSS 过渡，消除外框/内层与上下渐进错拍）
 */

let _raf1 = 0;
let _raf2 = 0;
let _initialized = false;
let _persistTimer = null;

export function runAtomicThemeSwitch(commitDom) {
  const root = document.documentElement;
  if (_raf1) cancelAnimationFrame(_raf1);
  if (_raf2) cancelAnimationFrame(_raf2);
  _raf1 = 0;
  _raf2 = 0;

  root.classList.add('theme-switching');
  try {
    commitDom();
  } finally {
    // 强制全树在冻结态一次性完成样式重算与同步绘制
    void root.offsetHeight;
    _raf1 = requestAnimationFrame(() => {
      _raf1 = 0;
      _raf2 = requestAnimationFrame(() => {
        _raf2 = 0;
        root.classList.remove('theme-switching');
      });
    });
  }
}

export function applyWorkspaceTheme(theme, { persist = false, onNativeSync, onCommitDom, onSave } = {}) {
  const next = theme === 'dark' ? 'dark' : 'light';
  const root = document.documentElement;
  const unchanged = _initialized && root.getAttribute('data-theme') === next;
  _initialized = true;
  if (!unchanged) {
    onNativeSync?.(next);
    runAtomicThemeSwitch(() => {
      root.setAttribute('data-theme', next);
      onCommitDom?.(next);
    });
  } else {
    onCommitDom?.(next, true);
  }
  if (persist && onSave) {
    clearTimeout(_persistTimer);
    _persistTimer = setTimeout(() => onSave(next), 180);
  }
  return next;
}
