/**
 * 润记 (RunNote) — 统一中继状态文案、7 连击计时器与口令验证弹窗
 */

import icons from '../icons.js';

let lastImeEndTs = 0;
if (typeof window !== 'undefined') {
  window.addEventListener(
    'compositionend',
    () => {
      lastImeEndTs = Date.now();
    },
    true
  );
}

const isImeEnter = (e) => e.isComposing || e.keyCode === 229 || Date.now() - lastImeEndTs < 35;

export function createSevenTapTracker(onThreshold = null, windowMs = 2500, requiredTaps = 7) {
  let tapCount = 0;
  let lastTapAt = 0;
  const maxGap = Math.max(200, Number(windowMs) || 2500);
  const target = Math.max(2, Number(requiredTaps) || 7);

  return {
    tap(now = Date.now()) {
      tapCount = now - lastTapAt <= maxGap ? tapCount + 1 : 1;
      lastTapAt = now;
      if (tapCount >= target) {
        tapCount = 0;
        onThreshold?.();
        return true;
      }
      return false;
    },
    reset() {
      tapCount = 0;
      lastTapAt = 0;
    },
    count() {
      return tapCount;
    },
  };
}

export function resolveRelayStatusLabel(mode = 'builtin', { customConfigured = false, customTarget = '' } = {}) {
  const norm = String(mode || 'builtin').trim().toLowerCase();
  if (norm === 'offline') return '本地离线';
  if (norm === 'builtin_cn') return '真·官方中继';
  if (norm === 'custom') {
    const cleanTarget = String(customTarget || '').trim();
    if (cleanTarget) return `自定义中继: ${cleanTarget}`;
    return customConfigured ? '自定义中继' : '未配置自定义中继';
  }
  return '官方中继';
}

export function promptRelayPasscodeModal() {
  return new Promise((resolve) => {
    const overlay = document.createElement('div');
    overlay.className = 'modal-backdrop';
    overlay.style.zIndex = '2200';
    overlay.innerHTML = `
      <div class="modal-card" style="width:min(340px,92vw);" role="dialog" aria-modal="true" aria-label="口令验证">
        <div class="modal-header">
          <span class="modal-title">口令验证</span>
          <button class="icon-btn" type="button" data-cn-close="1">${icons.ui('close', 16)}</button>
        </div>
        <div class="modal-body" style="gap:12px;">
          <input id="cn-relay-pass-input" class="run-input" type="password" placeholder="输入验证口令" autocomplete="off" />
          <div style="display:flex;justify-content:flex-end;gap:8px;">
            <button class="btn btn-ghost btn-sm" type="button" data-cn-close="1">取消</button>
            <button id="btn-cn-relay-confirm" class="btn btn-primary btn-sm" type="button">确认</button>
          </div>
        </div>
      </div>
    `;
    let done = false;
    const onForceClose = () => finish(null);
    const onKey = (e) => {
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopImmediatePropagation();
        finish(null);
      }
    };
    const finish = (val) => {
      if (done) return;
      done = true;
      window.removeEventListener('runnote:close-modals', onForceClose);
      window.removeEventListener('keydown', onKey, true);
      overlay.remove();
      resolve(val);
    };
    window.addEventListener('runnote:close-modals', onForceClose);
    window.addEventListener('keydown', onKey, true);
    overlay.addEventListener('click', (e) => {
      if (e.target === overlay || e.target.closest('[data-cn-close]')) finish(null);
    });
    const inp = overlay.querySelector('#cn-relay-pass-input');
    overlay.querySelector('#btn-cn-relay-confirm')?.addEventListener('click', () => {
      finish((inp?.value || '').trim());
    });
    inp?.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        if (isImeEnter(e)) return;
        e.preventDefault();
        finish((inp.value || '').trim());
      }
    });
    document.body.appendChild(overlay);
    setTimeout(() => inp?.focus(), 20);
  });
}

export const openCnRelayPasscodePrompt = promptRelayPasscodeModal;
