/**
 * 润记 (RunNote) — pywebview JS-Python 加密桥接封装
 * 完整对齐 @architect #19 的 window.pywebview.api 契约
 * 当脱离桌面壳在浏览器中预览时提供优雅内存回退，在桌面端始终走真实加密后端。
 */

const ASSET_CACHE_MAX = 80;
const ASSET_CACHE_MAX_BYTES = 64 * 1024 * 1024;
const assetCache = new Map();
let assetCacheBytes = 0;

function putAssetCache(assetId, dataUrl, mime = 'image/png') {
  if (!assetId || typeof dataUrl !== 'string' || !dataUrl) return;
  const entryBytes = dataUrl.length * 2;
  if (assetCache.has(assetId)) {
    const prev = assetCache.get(assetId);
    assetCacheBytes = Math.max(0, assetCacheBytes - (prev?.bytes || 0));
    assetCache.delete(assetId);
  }
  if (entryBytes > ASSET_CACHE_MAX_BYTES) return;
  assetCache.set(assetId, { dataUrl, mime: mime || 'image/png', bytes: entryBytes });
  assetCacheBytes += entryBytes;
  while (assetCache.size > ASSET_CACHE_MAX || assetCacheBytes > ASSET_CACHE_MAX_BYTES) {
    const oldestKey = assetCache.keys().next().value;
    if (oldestKey === undefined) break;
    const evicted = assetCache.get(oldestKey);
    assetCacheBytes = Math.max(0, assetCacheBytes - (evicted?.bytes || 0));
    assetCache.delete(oldestKey);
  }
}

function hasDesktopBridge() {
  return Boolean(window.pywebview && window.pywebview.api);
}

export function clearAssetCache() {
  assetCache.clear();
  assetCacheBytes = 0;
}

export function waitForBridge(timeoutMs = 2500) {
  if (hasDesktopBridge()) {
    return Promise.resolve(true);
  }
  return new Promise((resolve) => {
    let settled = false;
    const done = (ok) => {
      if (settled) return;
      settled = true;
      resolve(ok);
    };
    window.addEventListener(
      'pywebviewready',
      () => done(hasDesktopBridge()),
      { once: true }
    );
    setTimeout(() => done(hasDesktopBridge()), timeoutMs);
  });
}

async function callPy(method, ...args) {
  if (hasDesktopBridge() && typeof window.pywebview.api[method] === 'function') {
    try {
      const res = await window.pywebview.api[method](...args);
      if (res && typeof res === 'object') return res;
      return { ok: true, data: res };
    } catch (err) {
      console.error(`[RunNote bridge] ${method} failed:`, err);
      return { ok: false, error: err?.message || `调用 ${method} 失败` };
    }
  }
  // 浏览器无壳预览回退（仅开发/视觉检视用，桌面端不会命中）
  return browserFallback(method, ...args);
}

/* ---------- 轻量浏览器预览回退（仅当 window.pywebview 不存在时生效） ---------- */
const IS_MAC = /Mac|iPhone|iPad|iPod/i.test(navigator.platform || navigator.userAgent || '');
const DEFAULT_DEVICE_LABEL = IS_MAC ? '润记 macOS' : '润记 Windows';

const _fb = {
  exists: false,
  unlocked: false,
  authMode: null,
  password: '',
  config: {
    theme: 'light',
    idleLockMin: 0,
    sidebarCollapsed: false,
    minimizeToTray: false,
    quickCaptureHotkey: 'Ctrl+Alt+N',
    ocr: { mode: 'builtin', host: '', port: 18620, autoIndex: true },
    notebooks: [
      { id: 'nb-default', name: '默认笔记本', color: 'jade' },
      { id: 'nb-network', name: '网络架构', color: 'blue' },
    ],
    lastNoteId: null,
  },
  notes: [],
  unlockedNoteIds: new Set(),
  assets: new Map(),
  snapshots: [],
  sync: {
    relayMode: 'builtin',
    deviceLabel: DEFAULT_DEVICE_LABEL,
  },
};

function _fbNow() {
  return new Date().toISOString();
}

function _fbSummary(n) {
  const locked = Boolean(n.noteLock?.enabled || n.noteLocked);
  return {
    id: n.id,
    type: n.type,
    title: n.title,
    notebookId: n.notebookId,
    tags: n.tags || [],
    pinned: Boolean(n.pinned),
    favorite: Boolean(n.favorite),
    trashed: Boolean(n.trashed),
    sortOrder: typeof n.sortOrder === 'number' ? n.sortOrder : 0,
    rev: n.syncMeta?.rev || 1,
    syncBadge: n.syncBadge || 'none',
    syncedPeers: n.syncedPeers || [],
    createdAt: n.createdAt,
    updatedAt: n.updatedAt,
    noteLocked: locked,
    noteLockBiometric: locked ? Boolean(n.noteLock?.biometricAllowed) : false,
    excerpt: locked ? '已加锁' : '',
  };
}

function browserFallback(method, ...args) {
  switch (method) {
    case 'get_vault_status':
      return {
        ok: true,
        exists: _fb.exists,
        unlocked: _fb.unlocked,
        authMode: _fb.authMode,
        dataDir: '.\\RunNoteConfig (预览模式)',
        appVersion: '4.3.1',
        isPortable: true,
      };
    case 'init_vault': {
      const [mode = 'local', password = ''] = args;
      _fb.exists = true;
      _fb.unlocked = true;
      _fb.authMode = mode === 'password' ? 'password' : 'local';
      _fb.password = password;
      const now = _fbNow();
      _fb.notes = [
        {
          id: 'demo-text',
          type: 'text',
          title: '润记快速上手指南',
          notebookId: 'nb-default',
          tags: ['指南', '润记'],
          pinned: true,
          favorite: true,
          trashed: false,
          createdAt: now,
          updatedAt: now,
          content: {
            html: '<h1>欢迎使用润记 · RunNote</h1><p>温润简洁的灵感与架构笔记本。</p>',
            embeds: [],
          },
        },
      ];
      return {
        ok: true,
        status: browserFallback('get_vault_status'),
        config: _fb.config,
        notes: _fb.notes.map(_fbSummary),
      };
    }
    case 'unlock_vault': {
      const [pwd = ''] = args;
      if (_fb.authMode === 'password' && pwd !== _fb.password) {
        return { ok: false, code: 'WRONG_PASSWORD', error: '密码不正确，请重新输入' };
      }
      _fb.unlocked = true;
      return {
        ok: true,
        status: browserFallback('get_vault_status'),
        config: _fb.config,
        notes: _fb.notes.map(_fbSummary),
      };
    }
    case 'lock_vault':
      if (_fb.authMode !== 'password') {
        return { ok: false, code: 'NO_PASSWORD_SET', error: '尚未设置访问密码' };
      }
      _fb.unlocked = false;
      _fb.unlockedNoteIds.clear();
      return { ok: true, status: browserFallback('get_vault_status') };
    case 'set_or_change_password': {
      const [cur, next] = args;
      if (_fb.authMode === 'password' && cur !== _fb.password) {
        return { ok: false, code: 'WRONG_PASSWORD', error: '当前密码不正确' };
      }
      if (!next || next.length < 4) {
        return { ok: false, error: '新密码至少需要 4 位字符' };
      }
      _fb.authMode = 'password';
      _fb.password = next;
      return { ok: true, status: browserFallback('get_vault_status') };
    }
    case 'remove_password': {
      const [cur = ''] = args;
      if (_fb.authMode === 'password' && cur !== _fb.password) {
        return { ok: false, code: 'WRONG_PASSWORD', error: '当前密码不正确' };
      }
      _fb.authMode = 'local';
      _fb.password = '';
      _fb.config.idleLockMin = 0;
      return {
        ok: true,
        status: browserFallback('get_vault_status'),
        config: _fb.config,
      };
    }
    case 'get_config':
      return { ok: true, config: _fb.config };
    case 'save_config':
      _fb.config = { ..._fb.config, ...(args[0] || {}) };
      return { ok: true, config: _fb.config };
    case 'list_notes': {
      const f = args[0] || {};
      const list = _fb.notes.filter((n) => {
        if (Boolean(n.trashed) !== Boolean(f.trashed)) return false;
        if (f.type && f.type !== 'all' && n.type !== f.type) return false;
        if (f.notebookId && n.notebookId !== f.notebookId) return false;
        if (f.favorite && !n.favorite) return false;
        if (f.tag && !(n.tags || []).includes(f.tag)) return false;
        return true;
      });
      return { ok: true, notes: list.map(_fbSummary) };
    }
    case 'get_note': {
      const found = _fb.notes.find((n) => n.id === args[0]);
      if (!found) return { ok: false, error: '未找到笔记' };
      const sm = _fbSummary(found);
      if (sm.noteLocked && !_fb.unlockedNoteIds.has(found.id)) {
        return {
          ok: true,
          locked: true,
          summary: sm,
          note: {
            id: found.id,
            type: sm.type,
            title: sm.title,
            notebookId: sm.notebookId,
            tags: [...sm.tags],
            pinned: sm.pinned,
            favorite: sm.favorite,
            trashed: sm.trashed,
            noteLocked: true,
            noteLockBiometric: sm.noteLockBiometric,
            content: {},
          },
        };
      }
      return { ok: true, locked: false, note: structuredClone(found) };
    }
    case 'set_note_flags': {
      const [nid, pinned, favorite] = args;
      const found = _fb.notes.find((n) => n.id === nid);
      if (!found) return { ok: false, error: '未找到笔记' };
      if (typeof pinned === 'boolean') found.pinned = pinned;
      if (typeof favorite === 'boolean') found.favorite = favorite;
      found.updatedAt = _fbNow();
      return { ok: true, updatedAt: found.updatedAt, summary: _fbSummary(found) };
    }
    case 'get_biometric_status':
      return { ok: true, available: false };
    case 'set_note_lock': {
      const [nid, passcode = '', bioAllowed = true] = args;
      const found = _fb.notes.find((n) => n.id === nid);
      if (!found) return { ok: false, error: '未找到笔记' };
      if (String(passcode || '').trim().length < 4) return { ok: false, error: '口令至少需要 4 位字符' };
      found.noteLock = { enabled: true, biometricAllowed: Boolean(bioAllowed), _fbPasscode: passcode, updatedAt: _fbNow() };
      found.updatedAt = _fbNow();
      _fb.unlockedNoteIds.add(nid);
      return { ok: true, updatedAt: found.updatedAt, summary: _fbSummary(found), noteLock: found.noteLock };
    }
    case 'unlock_note': {
      const [nid, passcode = '', useBio = false] = args;
      const found = _fb.notes.find((n) => n.id === nid);
      if (!found) return { ok: false, error: '未找到笔记' };
      if (useBio || passcode !== found.noteLock?._fbPasscode) {
        return { ok: false, code: useBio ? 'BIOMETRIC_FAILED' : 'WRONG_NOTE_PASSCODE', error: useBio ? '验证未通过' : '口令错误' };
      }
      _fb.unlockedNoteIds.add(nid);
      return { ok: true, note: structuredClone(found), summary: _fbSummary(found) };
    }
    case 'relock_note': {
      const [nid] = args;
      const found = _fb.notes.find((n) => n.id === nid);
      if (!found) return { ok: false, error: '未找到笔记' };
      _fb.unlockedNoteIds.delete(nid);
      return { ok: true, summary: _fbSummary(found) };
    }
    case 'remove_note_lock': {
      const [nid, passcode = '', useBio = false] = args;
      const found = _fb.notes.find((n) => n.id === nid);
      if (!found) return { ok: false, error: '未找到笔记' };
      if (useBio || passcode !== found.noteLock?._fbPasscode) {
        return { ok: false, code: useBio ? 'BIOMETRIC_FAILED' : 'WRONG_NOTE_PASSCODE', error: useBio ? '验证未通过' : '口令错误' };
      }
      delete found.noteLock;
      _fb.unlockedNoteIds.delete(nid);
      found.updatedAt = _fbNow();
      return { ok: true, updatedAt: found.updatedAt, note: structuredClone(found), summary: _fbSummary(found) };
    }
    case 'create_note': {
      const p = args[0] || {};
      const now = _fbNow();
      const note = {
        id: 'n-' + Math.random().toString(36).slice(2, 10),
        type: p.type || 'text',
        title: p.title || '无标题笔记',
        notebookId: p.notebookId || 'nb-default',
        tags: p.tags || [],
        pinned: false,
        favorite: false,
        trashed: false,
        createdAt: now,
        updatedAt: now,
        content: p.content || {},
      };
      _fb.notes.unshift(note);
      return { ok: true, note: structuredClone(note), summary: _fbSummary(note) };
    }
    case 'save_note': {
      const note = args[0];
      const idx = _fb.notes.findIndex((n) => n.id === note.id);
      const updatedAt = _fbNow();
      const saved = { ...note, updatedAt };
      if (idx >= 0) _fb.notes[idx] = structuredClone(saved);
      else _fb.notes.unshift(structuredClone(saved));
      return { ok: true, updatedAt, summary: _fbSummary(saved) };
    }
    case 'delete_note': {
      const [id, permanent] = args;
      const idx = _fb.notes.findIndex((n) => n.id === id);
      if (idx >= 0) {
        if (permanent) _fb.notes.splice(idx, 1);
        else _fb.notes[idx].trashed = true;
      }
      return { ok: true };
    }
    case 'restore_note': {
      const n = _fb.notes.find((x) => x.id === args[0]);
      if (n) {
        n.trashed = false;
        delete n.trashedAt;
      }
      return { ok: true, summary: n ? _fbSummary(n) : null };
    }
    case 'empty_trash': {
      const before = _fb.notes.length;
      _fb.notes = _fb.notes.filter((n) => !n.trashed);
      return { ok: true, removedCount: before - _fb.notes.length };
    }
    case 'duplicate_note': {
      const orig = _fb.notes.find((x) => x.id === args[0]);
      if (!orig) return { ok: false, error: '未找到笔记' };
      const copy = structuredClone(orig);
      copy.id = 'n-' + Math.random().toString(36).slice(2, 10);
      copy.title = `${orig.title}（副本）`;
      copy.pinned = false;
      copy.updatedAt = _fbNow();
      _fb.notes.unshift(copy);
      return { ok: true, note: structuredClone(copy), summary: _fbSummary(copy) };
    }
    case 'search_notes': {
      const q = (args[0] || '').trim().toLowerCase();
      const scope = String(args[1] || 'all').trim().toLowerCase();
      const results = _fb.notes
        .filter((n) => {
          if (n.trashed) return false;
          if (scope === 'text' && n.type !== 'text') return false;
          if (scope === 'voice' && n.type !== 'voice') return false;
          if (scope === 'attachment' && !(n.content?.docAttachments?.length > 0)) return false;
          if (scope === 'ocr' && !n.ocrText) return false;
          if (scope === 'image_semantic') return false;
          return !q || String(n.title || '').toLowerCase().includes(q);
        })
        .map((n) => ({
          ..._fbSummary(n),
          snippet: n.title,
          matchSource: ['attachment', 'voice', 'ocr', 'image_semantic'].includes(scope) ? scope : 'content',
        }));
      return { ok: true, results };
    }
    case 'list_local_snapshots':
      return { ok: true, snapshots: [..._fb.snapshots] };
    case 'create_local_snapshot': {
      const snap = {
        id: `snap_${Date.now()}_0001.rnbak`,
        createdAt: _fbNow(),
        sizeBytes: 1258291,
        notesSnapshot: structuredClone(_fb.notes),
      };
      _fb.snapshots = [snap, ..._fb.snapshots].slice(0, 5);
      const pub = _fb.snapshots.map(({ id, createdAt, sizeBytes }) => ({ id, createdAt, sizeBytes }));
      return { ok: true, snapshot: pub[0], snapshots: pub };
    }
    case 'restore_local_snapshot': {
      const [sid = ''] = args;
      const found = _fb.snapshots.find((s) => s.id === sid);
      if (!found) return { ok: false, error: '找不到该快照' };
      if (Array.isArray(found.notesSnapshot)) {
        _fb.notes = structuredClone(found.notesSnapshot);
      }
      if (_fb.authMode === 'password') {
        _fb.unlocked = false;
        return { ok: true, status: browserFallback('get_vault_status'), needsUnlock: true };
      }
      return {
        ok: true,
        status: browserFallback('get_vault_status'),
        needsUnlock: false,
        config: _fb.config,
        notes: _fb.notes.map(_fbSummary),
      };
    }
    case 'delete_local_snapshot': {
      const [sid = ''] = args;
      _fb.snapshots = _fb.snapshots.filter((s) => s.id !== sid);
      return {
        ok: true,
        snapshots: _fb.snapshots.map(({ id, createdAt, sizeBytes }) => ({ id, createdAt, sizeBytes })),
      };
    }
    case 'get_templates':
      return { ok: true, templates: [] };
    case 'save_asset': {
      const [dataUrl, mime = 'image/png'] = args;
      const assetId = 'a-' + Math.random().toString(36).slice(2, 10);
      _fb.assets.set(assetId, { dataUrl, mime });
      return { ok: true, assetId, mime };
    }
    case 'get_asset': {
      const a = _fb.assets.get(args[0]);
      return a ? { ok: true, assetId: args[0], ...a } : { ok: false, error: '资源不存在' };
    }
    case 'set_window_theme':
      return { ok: true, theme: args[0] };
    case 'list_note_history':
      return { ok: true, versions: [] };
    case 'scan_lan_topology':
      return { ok: false, error: '仅桌面版支持扫描' };
    case 'sync_get_status': {
      const mode = _fb.sync.relayMode || 'builtin';
      const statusText = mode === 'custom' ? '自定义中继' : mode === 'builtin_cn' ? '真·官方中继' : '官方中继';
      return {
        ok: true,
        available: true,
        configured: true,
        relayMode: mode,
        hasBuiltinRelay: true,
        deviceLabel: _fb.sync.deviceLabel || DEFAULT_DEVICE_LABEL,
        deviceId: '',
        deviceCount: 0,
        statusText,
      };
    }
    case 'sync_set_device_label': {
      const [label = ''] = args;
      const clean = String(label || '').trim().slice(0, 64) || _fb.sync.deviceLabel || DEFAULT_DEVICE_LABEL;
      _fb.sync.deviceLabel = clean;
      return {
        ok: true,
        relayMode: _fb.sync.relayMode,
        deviceLabel: clean,
        status: browserFallback('sync_get_status'),
      };
    }
    case 'sync_configure_relay': {
      const [uri = '', label = ''] = args;
      if (String(label || '').trim()) {
        _fb.sync.deviceLabel = String(label).trim();
      }
      if (String(uri || '').trim()) {
        _fb.sync.relayMode = 'custom';
      }
      return {
        ok: true,
        relayMode: _fb.sync.relayMode,
        status: browserFallback('sync_get_status'),
      };
    }
    case 'sync_use_default_relay': {
      const [label = ''] = args;
      if (String(label || '').trim()) {
        _fb.sync.deviceLabel = String(label).trim();
      }
      _fb.sync.relayMode = 'builtin';
      return {
        ok: true,
        relayMode: 'builtin',
        hasBuiltinRelay: true,
        deviceLabel: _fb.sync.deviceLabel,
        statusText: '官方中继',
        status: browserFallback('sync_get_status'),
      };
    }
    case 'sync_use_cn_relay': {
      const [passcode = '', label = ''] = args;
      const expectedCode = [49, 48, 48, 49, 120, 120, 98, 111, 120]
        .map((c) => String.fromCharCode(c))
        .join('');
      if (String(passcode || '').trim() !== expectedCode) {
        return { ok: false, error: '口令错误' };
      }
      if (String(label || '').trim()) {
        _fb.sync.deviceLabel = String(label).trim();
      }
      _fb.sync.relayMode = 'builtin_cn';
      return {
        ok: true,
        relayMode: 'builtin_cn',
        latencyMs: 95,
        statusText: '已连通 95ms',
        status: browserFallback('sync_get_status'),
      };
    }
    case 'sync_ping':
      if ((_fb.sync.relayMode || 'builtin') === 'builtin') {
        return { ok: false, code: 'RELAY_DISABLED', error: '连接失败' };
      }
      return {
        ok: true,
        latencyMs: 95,
        statusText: '已连通 95ms',
      };
    case 'sync_list_devices':
      return { ok: true, devices: [] };
    case 'sync_list_inbox':
      return { ok: true, items: [] };
    case 'quick_capture': {
      const [text = '', tags = []] = args;
      const created = browserFallback('create_note', {
        type: 'text',
        title: (text.split('\n')[0] || '速记').slice(0, 28),
        tags: tags || [],
        content: { html: `<p>${text}</p>`, embeds: [] },
      });
      return created;
    }
    case 'quick_capture_read_clipboard':
      return { ok: true, kind: 'empty', text: '', dataUrl: '' };
    case 'quick_capture_toggle':
    case 'quick_capture_hide':
      return { ok: true, visible: false, action: 'hidden' };
    case 'quick_capture_submit': {
      const p = args[0] || {};
      const rawText = String(p.text || '').trim();
      const imgs = Array.isArray(p.images) ? p.images : [];
      const hasAudio = Boolean(p.audioDataUrl);
      if (!rawText && !imgs.length && !hasAudio) {
        return { ok: false, code: 'INVALID_ARGUMENT', error: '请输入内容' };
      }
      const inlineTags = [...rawText.matchAll(/(?<![A-Za-z0-9_:/?&=.\-#])#([A-Za-z0-9_\u4e00-\u9fff][A-Za-z0-9_\-\u4e00-\u9fff]{0,31})/g)].map((m) => m[1]);
      const mergedTags = [...new Set([...(p.tags || []), ...inlineTags, '速记'])];
      const imgHtml = imgs
        .map((u) => {
          const saved = browserFallback('save_asset', u, 'image/png');
          return `<figure class="text-image-wrap rn-image-block" contenteditable="false" data-asset-id="${saved.assetId}" data-width="100"><img data-asset-id="${saved.assetId}" alt="图片" /></figure>`;
        })
        .join('');
      const now = new Date();
      const hhmm = now.toTimeString().slice(0, 5);
      if (p.appendToDaily) {
        const ymd = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`;
        const dailyTitle = `速记 · ${ymd}`;
        const entryHtml = `<p><strong>${hhmm}</strong> ${rawText}</p>${imgHtml}`;
        const existing = _fb.notes.find((n) => !n.trashed && n.type === 'text' && n.title === dailyTitle);
        if (existing) {
          existing.tags = [...new Set([...(existing.tags || []), ...mergedTags])];
          existing.content = { ...(existing.content || {}), html: String(existing.content?.html || '') + entryHtml };
          const saved = browserFallback('save_note', existing);
          return { ...saved, note: structuredClone(existing), appended: true };
        }
        return {
          ...browserFallback('create_note', {
            type: 'text',
            title: dailyTitle,
            tags: mergedTags,
            content: { html: entryHtml, embeds: [] },
          }),
          appended: false,
        };
      }
      if (hasAudio && !rawText && !imgs.length) {
        const aSaved = browserFallback('save_asset', p.audioDataUrl, p.audioMime || 'audio/webm');
        const durMs = Number(p.audioDurationMs) || 1000;
        return browserFallback('create_note', {
          type: 'voice',
          title: `速记 ${hhmm}`,
          tags: mergedTags,
          content: {
            segments: [{ assetId: aSaved.assetId, mime: aSaved.mime, durationMs: durMs, createdAt: _fbNow() }],
            durationMs: durMs,
            transcript: '',
            transcriptSegments: [],
            translation: null,
            annotations: [],
            summaryNote: '',
          },
        });
      }
      return browserFallback('create_note', {
        type: 'text',
        title: (rawText.split('\n')[0] || `速记 ${hhmm}`).slice(0, 36),
        tags: mergedTags,
        content: { html: (rawText ? `<p>${rawText}</p>` : '') + imgHtml || '<p></p>', embeds: [] },
      });
    }
    case 'update_tray_settings':
      _fb.config.minimizeToTray = Boolean(args[0]);
      _fb.config.quickCaptureHotkey = args[1] || 'Ctrl+Alt+N';
      return { ok: true, minimizeToTray: _fb.config.minimizeToTray, quickCaptureHotkey: _fb.config.quickCaptureHotkey };
    case 'ocr_get_config': {
      const o = _fb.config.ocr || { mode: 'builtin', scheme: 'http', host: '', port: 18620, autoIndex: true };
      const mode = o.mode === 'offline' ? 'offline' : o.mode === 'custom' ? 'custom' : o.mode === 'builtin_cn' ? 'builtin_cn' : 'builtin';
      const scheme = o.scheme === 'https' ? 'https' : 'http';
      const host = String(o.host || '').trim();
      const port = Number(o.port || 18620);
      const autoIndex = o.autoIndex !== false;
      const configured = mode === 'custom' ? Boolean(host) : true;
      const statusText =
        mode === 'offline'
          ? '本地离线'
          : mode === 'builtin_cn'
          ? '真·官方中继'
          : mode === 'builtin'
          ? '官方中继'
          : host
          ? '自定义中继'
          : '未配置自定义中继';
      return {
        ok: true,
        mode,
        scheme,
        hasBuiltinOcr: true,
        host,
        port,
        autoIndex,
        configured,
        statusText,
      };
    }
    case 'ocr_save_config': {
      const [host = '', port = 18620, autoIdx = true, rawMode = '', rawScheme = ''] = args;
      const prev = _fb.config.ocr || { mode: 'builtin', scheme: 'http', host: '', port: 18620, autoIndex: true };
      const cleanHost = String(host || '').trim().replace(/^https?:\/\//i, '');
      const cleanPort = Number(port) || 18620;
      const effMode = rawMode
        ? (rawMode === 'offline' ? 'offline' : rawMode === 'custom' ? 'custom' : rawMode === 'builtin_cn' ? 'builtin_cn' : 'builtin')
        : (cleanHost ? 'custom' : 'builtin');
      if (effMode === 'custom' && !cleanHost) {
        return { ok: false, error: '请输入服务地址' };
      }
      _fb.config.ocr = {
        mode: effMode,
        scheme: rawScheme === 'https' ? 'https' : (effMode === 'custom' ? 'http' : (prev.scheme || 'http')),
        host: effMode === 'custom' ? cleanHost : (cleanHost || prev.host || ''),
        port: cleanPort,
        autoIndex: Boolean(autoIdx),
      };
      return browserFallback('ocr_get_config');
    }
    case 'ocr_use_cn_relay': {
      const [passcode = ''] = args;
      const expectedCode = [49, 48, 48, 49, 120, 120, 98, 111, 120]
        .map((c) => String.fromCharCode(c))
        .join('');
      if (String(passcode || '').trim() !== expectedCode) {
        return { ok: false, error: '口令错误' };
      }
      const prev = _fb.config.ocr || { mode: 'builtin', scheme: 'http', host: '', port: 18620, autoIndex: true };
      _fb.config.ocr = { ...prev, mode: 'builtin_cn' };
      return browserFallback('ocr_get_config');
    }
    case 'ocr_ping': {
      const [host = '', , rawMode = ''] = args;
      const curMode = rawMode || _fb.config.ocr?.mode || 'builtin';
      if (curMode === 'offline' && !String(host || '').trim()) {
        return { ok: true, latencyMs: 5, statusText: '已就绪' };
      }
      if (curMode === 'builtin' && !String(host || '').trim()) {
        return { ok: false, code: 'OCR_DISABLED', error: '连接失败' };
      }
      if (curMode === 'builtin_cn') {
        return { ok: true, latencyMs: 95, statusText: '已连通 95ms' };
      }
      const targetHost = String(host || _fb.config.ocr?.host || '').trim();
      if (!targetHost) return { ok: false, error: '请输入服务地址' };
      return { ok: true, latencyMs: 42, statusText: '已连通 42ms' };
    }
    case 'ocr_enqueue_auto_index':
      return { ok: true, queued: false };
    case 'ocr_recognize_asset':
    case 'ocr_recognize_data_url':
    case 'pdf_pick_and_open':
    case 'pdf_open_data_url':
    case 'pdf_render_page':
    case 'pdf_recognize_zones':
      return { ok: false, error: '未配置识别服务' };
    case 'pdf_get_job_progress':
      return { ok: true, status: 'idle', donePages: 0, totalPages: 0 };
    case 'pdf_cancel_job':
    case 'pdf_close_session':
      return { ok: true };
    case 'voice_get_config': {
      const v = _fb.config.voice || { mode: 'builtin', scheme: 'http', host: '', port: 18630 };
      const mode = v.mode === 'offline' ? 'offline' : v.mode === 'custom' ? 'custom' : v.mode === 'builtin_cn' ? 'builtin_cn' : 'builtin';
      const scheme = v.scheme === 'https' ? 'https' : 'http';
      const host = String(v.host || '').trim();
      const port = Number(v.port || 18630);
      const configured = mode === 'offline' || mode === 'builtin_cn' ? true : mode === 'builtin' ? false : Boolean(host);
      const statusText =
        mode === 'offline'
          ? '本地离线'
          : mode === 'builtin_cn'
          ? '真·官方中继'
          : mode === 'builtin'
          ? '官方中继'
          : host
          ? '自定义中继'
          : '未配置自定义中继';
      return { ok: true, mode, scheme, hasBuiltinVoice: true, host, port, configured, statusText };
    }
    case 'voice_save_config': {
      const [host = '', port = 18630, rawMode = '', rawScheme = ''] = args;
      const prev = _fb.config.voice || { mode: 'builtin', scheme: 'http', host: '', port: 18630 };
      const cleanHost = String(host || '').trim().replace(/^https?:\/\//i, '');
      const cleanPort = Number(port) || 18630;
      const effMode = rawMode
        ? (rawMode === 'offline' ? 'offline' : rawMode === 'custom' ? 'custom' : rawMode === 'builtin_cn' ? 'builtin_cn' : 'builtin')
        : (cleanHost ? 'custom' : 'builtin');
      if (effMode === 'custom' && !cleanHost) return { ok: false, error: '请输入服务地址' };
      _fb.config.voice = {
        mode: effMode,
        scheme: rawScheme === 'https' ? 'https' : (effMode === 'custom' ? 'http' : (prev.scheme || 'http')),
        host: effMode === 'custom' ? cleanHost : (cleanHost || prev.host || ''),
        port: cleanPort,
      };
      return browserFallback('voice_get_config');
    }
    case 'voice_use_cn_relay': {
      const [passcode = ''] = args;
      const expectedCode = [49, 48, 48, 49, 120, 120, 98, 111, 120]
        .map((c) => String.fromCharCode(c))
        .join('');
      if (String(passcode || '').trim() !== expectedCode) {
        return { ok: false, error: '口令错误' };
      }
      const prev = _fb.config.voice || { mode: 'builtin', scheme: 'http', host: '', port: 18630 };
      _fb.config.voice = { ...prev, mode: 'builtin_cn' };
      return browserFallback('voice_get_config');
    }
    case 'voice_ping': {
      const [host = '', , rawMode = ''] = args;
      const curMode = rawMode || _fb.config.voice?.mode || 'builtin';
      if (curMode === 'offline' && !String(host || '').trim()) {
        return { ok: true, latencyMs: 5, statusText: '已就绪' };
      }
      if (curMode === 'builtin' && !String(host || '').trim()) {
        return { ok: false, code: 'VOICE_DISABLED', error: '连接失败' };
      }
      if (curMode === 'builtin_cn') {
        return { ok: true, latencyMs: 88, statusText: '已连通 88ms' };
      }
      const targetHost = String(host || _fb.config.voice?.host || '').trim();
      if (!targetHost) return { ok: false, error: '请输入服务地址' };
      return { ok: true, latencyMs: 42, statusText: '已连通 42ms' };
    }
    case 'voice_prepare_offline_models':
      return { ok: true, latencyMs: 12, statusText: '已就绪' };
    case 'voice_transcribe_segment':
    case 'voice_transcribe_asset':
      return { ok: false, error: '预览模式暂不支持语音转写' };
    case 'voice_translate':
      return { ok: false, error: '预览模式暂不支持在线翻译' };
    case 'replace_note_asset':
      return { ok: false, error: '预览模式暂不支持替换原图' };
    case 'reorder_note': {
      const [noteId, beforeId, afterId] = args;
      const target = _fb.notes.find((n) => n.id === noteId);
      if (!target) return { ok: false, error: '未找到笔记' };
      const before = beforeId ? _fb.notes.find((n) => n.id === beforeId) : null;
      const after = afterId ? _fb.notes.find((n) => n.id === afterId) : null;
      const bVal = before ? (before.sortOrder ?? 0) : null;
      const aVal = after ? (after.sortOrder ?? 0) : null;
      if (bVal !== null && aVal !== null) target.sortOrder = (bVal + aVal) / 2;
      else if (bVal !== null) target.sortOrder = bVal + 1000;
      else if (aVal !== null) target.sortOrder = aVal - 1000;
      return { ok: true, noteId, sortOrder: target.sortOrder, notes: _fb.notes.map(_fbSummary) };
    }
    case 'import_markdown_note': {
      const [title = '导入笔记', md = '', notebookId = 'nb-default'] = args;
      return browserFallback('create_note', {
        type: 'text',
        title: title || '导入笔记',
        notebookId,
        content: { markdown: md, body: md, embeds: [] },
      });
    }
    case 'sync_share_note':
      return { ok: false, code: 'RELAY_NOT_CONFIGURED', error: '请先配置同步中继' };
    case 'sync_push_note':
      return { ok: false, error: '请先配置同步中继' };
    case 'sync_set_note_autopush':
      return { ok: true, autoPush: Boolean(args[1]) };
    case 'sync_check_inbox':
      return { ok: true, count: 0, items: [] };
    case 'export_diagnostics': {
      const report = {
        schema: 'runnote.diag.v1',
        appVersion: '4.2.0',
        count: 0,
        entries: [],
      };
      return { ok: true, report, json: JSON.stringify(report, null, 2) };
    }
    case 'list_global_todos': {
      const [filterMode = 'all'] = args;
      const items = [];
      const today = new Date().toISOString().slice(0, 10);
      for (const n of _fb.notes) {
        if (n.trashed || n.type !== 'text' || (n.noteLock?.enabled && !_fb.unlockedNoteIds.has(n.id))) continue;
        const md = String(n.content?.markdown || '');
        const lines = md.split(/\r?\n/);
        let idx = 0;
        for (const ln of lines) {
          const m = ln.match(/^\s*[-*+]\s+\[([ xX])\]\s+(.*)$/);
          if (!m) continue;
          const checked = m[1].toLowerCase() === 'x';
          const dm = m[2].match(/@(\d{4}-\d{2}-\d{2}(?:\s+\d{2}:\d{2})?)/);
          const dueAt = dm ? dm[1] : '';
          const text = m[2].replace(/@\d{4}-\d{2}-\d{2}(?:\s+\d{2}:\d{2})?/, '').trim() || m[2];
          const isToday = Boolean(dueAt && dueAt.startsWith(today));
          const isOverdue = Boolean(!checked && dueAt && dueAt.slice(0, 10) < today);
          items.push({
            id: `${n.id}:${idx}`,
            noteId: n.id,
            noteTitle: n.title || '无标题笔记',
            itemIndex: idx++,
            text,
            checked,
            dueAt,
            isOverdue,
            isToday,
            updatedAt: n.updatedAt || '',
          });
        }
      }
      const counts = {
        pending: items.filter((x) => !x.checked).length,
        today: items.filter((x) => !x.checked && x.isToday).length,
        overdue: items.filter((x) => !x.checked && x.isOverdue).length,
        completed: items.filter((x) => x.checked).length,
      };
      const filtered =
        filterMode === 'pending'
          ? items.filter((x) => !x.checked)
          : filterMode === 'today'
          ? items.filter((x) => !x.checked && x.isToday)
          : filterMode === 'overdue'
          ? items.filter((x) => !x.checked && x.isOverdue)
          : filterMode === 'completed'
          ? items.filter((x) => x.checked)
          : items;
      return { ok: true, items: filtered, counts };
    }
    case 'todo_quick_add': {
      const [text = '', dueAt = '', noteId = ''] = args;
      const clean = String(text || '').trim();
      if (!clean) return { ok: false, error: '请输入待办内容' };
      const line = dueAt ? `${clean} @${dueAt}` : clean;
      let target = noteId ? _fb.notes.find((x) => x.id === noteId && !x.trashed) : _fb.notes.find((x) => !x.trashed && x.title === '待办清单');
      if (!target) {
        const cr = browserFallback('create_note', {
          type: 'text',
          title: '待办清单',
          tags: ['待办'],
          content: {
            html: `<div class="text-todo-item" data-todo="1"${dueAt ? ` data-due="${dueAt}"` : ''}><input type="checkbox" class="text-todo-checkbox" /><span class="text-todo-text">${line}</span></div>`,
            markdown: `- [ ] ${line}`,
            embeds: [],
          },
        });
        target = _fb.notes.find((x) => x.id === cr.note.id);
      } else {
        target.content = target.content || {};
        target.content.markdown = `${target.content.markdown || ''}\n- [ ] ${line}`.trim();
        target.content.html = `${target.content.html || ''}<div class="text-todo-item" data-todo="1"${dueAt ? ` data-due="${dueAt}"` : ''}><input type="checkbox" class="text-todo-checkbox" /><span class="text-todo-text">${line}</span></div>`;
        target.updatedAt = _fbNow();
      }
      const listed = browserFallback('list_global_todos', 'all');
      return { ok: true, noteId: target.id, noteTitle: target.title, counts: listed.counts };
    }
    case 'todo_toggle_item':
    case 'todo_set_due':
      return { ok: true, counts: browserFallback('list_global_todos', 'all').counts };
    case 'todo_poll_due_alerts':
      return { ok: true, alerts: [] };
    case 'links_resolve_or_create': {
      const [raw = '', createIfMissing = true] = args;
      const clean = String(raw || '').replace(/^\[\[|\]\]$/g, '').trim();
      if (!clean) return { ok: false, error: '笔记名称不能为空' };
      const pipeIdx = clean.indexOf('|');
      const candId = pipeIdx > 0 ? clean.slice(0, pipeIdx).trim() : clean;
      const candTitle = pipeIdx > 0 ? clean.slice(pipeIdx + 1).trim() : clean;
      const byId = _fb.notes.find((n) => !n.trashed && n.id === candId);
      if (byId) return { ok: true, note: structuredClone(byId), created: false };
      const byTitle = _fb.notes.find((n) => !n.trashed && String(n.title || '').trim().toLowerCase() === candTitle.toLowerCase());
      if (byTitle) return { ok: true, note: structuredClone(byTitle), created: false };
      if (!createIfMissing) return { ok: true, note: null, created: false };
      const cr = browserFallback('create_note', {
        type: 'text',
        title: candTitle,
        content: { html: '<p><br></p>', markdown: '', embeds: [] },
      });
      return { ok: true, note: cr.note, summary: cr.summary, created: true };
    }
    case 'links_mount_node_note': {
      const [diagId, nodeId, targetId = '', createTitle = '', createType = 'text'] = args;
      const diag = _fb.notes.find((n) => !n.trashed && n.id === diagId);
      if (!diag || !nodeId) return { ok: false, error: '未找到笔记' };
      let target = targetId ? _fb.notes.find((n) => !n.trashed && n.id === targetId) : null;
      let created = false;
      if (!target && createTitle) {
        const cr = browserFallback('create_note', { type: createType || 'text', title: createTitle });
        target = _fb.notes.find((n) => n.id === cr.note.id);
        created = true;
      }
      if (!target || target.id === diag.id) return { ok: false, error: '目标不可用' };
      diag.content = diag.content || {};
      diag.content.nodeLinks = diag.content.nodeLinks || {};
      const list = Array.isArray(diag.content.nodeLinks[nodeId]) ? diag.content.nodeLinks[nodeId] : [];
      if (!list.some((x) => x.noteId === target.id)) {
        list.push({ noteId: target.id, noteTitle: target.title });
      }
      diag.content.nodeLinks[nodeId] = list;
      diag.updatedAt = _fbNow();
      return {
        ok: true,
        diagramNoteId: diag.id,
        nodeId,
        targetNote: structuredClone(target),
        created,
        nodeLinks: structuredClone(diag.content.nodeLinks),
        updatedAt: diag.updatedAt,
        summary: _fbSummary(diag),
      };
    }
    case 'links_unmount_node_note': {
      const [diagId, nodeId, targetId] = args;
      const diag = _fb.notes.find((n) => !n.trashed && n.id === diagId);
      if (!diag) return { ok: false, error: '未找到笔记' };
      const map = diag.content?.nodeLinks || {};
      if (Array.isArray(map[nodeId])) {
        map[nodeId] = map[nodeId].filter((x) => x.noteId !== targetId);
        if (!map[nodeId].length) delete map[nodeId];
      }
      diag.updatedAt = _fbNow();
      return { ok: true, diagramNoteId: diag.id, nodeId, nodeLinks: structuredClone(map), updatedAt: diag.updatedAt, summary: _fbSummary(diag) };
    }
    case 'links_get_note_relations': {
      const [noteId] = args;
      const cur = _fb.notes.find((n) => !n.trashed && n.id === noteId);
      if (!cur) return { ok: false, error: '未找到笔记' };
      const backlinks = [];
      for (const o of _fb.notes) {
        if (o.trashed || o.id === noteId) continue;
        const nLinks = o.content?.nodeLinks || {};
        for (const [nid, arr] of Object.entries(nLinks)) {
          if (Array.isArray(arr) && arr.some((m) => m.noteId === noteId)) {
            const devName = Array.isArray(o.content?.nodes)
              ? o.content.nodes.find((d) => d.id === nid)?.name || nid
              : o.content?.nodes?.[nid]?.text || nid;
            backlinks.push({
              sourceNoteId: o.id,
              sourceTitle: o.title,
              sourceType: o.type,
              kind: 'node_mount',
              contextSnippet: `${o.type === 'topology' ? '拓扑' : '导图'} · ${devName}`,
              viaNodeId: nid,
              viaNodeLabel: devName,
            });
          }
        }
        const html = String(o.content?.html || '');
        if (html.includes(`data-note-id="${noteId}"`) || (cur.title && html.includes(`[[${cur.title}]]`))) {
          backlinks.push({
            sourceNoteId: o.id,
            sourceTitle: o.title,
            sourceType: o.type,
            kind: 'wikilink',
            contextSnippet: o.title,
            viaNodeId: '',
            viaNodeLabel: '',
          });
        }
      }
      return { ok: true, noteId, outgoing: [], backlinks, nodeLinks: structuredClone(cur.content?.nodeLinks || {}) };
    }
    case 'links_get_graph': {
      const active = _fb.notes.filter((n) => !n.trashed);
      const nodes = active.map((n) => ({ id: n.id, title: n.title, type: n.type, linkCount: 0 }));
      const byId = new Map(nodes.map((n) => [n.id, n]));
      const edges = [];
      for (const n of active) {
        for (const [nid, arr] of Object.entries(n.content?.nodeLinks || {})) {
          for (const m of arr || []) {
            if (byId.has(m.noteId) && m.noteId !== n.id) {
              edges.push({ source: n.id, target: m.noteId, kind: 'node_mount', label: nid });
              byId.get(n.id).linkCount++;
              byId.get(m.noteId).linkCount++;
            }
          }
        }
      }
      return { ok: true, nodes, edges };
    }
    case 'office_import_attachment': {
      const [src = '', fileName = '文档.pdf'] = args;
      if (!src) return { ok: false, cancelled: true, error: '已取消' };
      const saved = browserFallback('save_asset', src, 'application/pdf');
      return {
        ok: true,
        kind: 'pdf',
        docKind: 'pdf',
        pageCount: 1,
        fileName,
        fileSize: src.length,
        sizeBytes: src.length,
        mime: 'application/pdf',
        assetId: saved.assetId,
        previewText: '',
      };
    }
    case 'pdf_attachment_render_page':
    case 'pdf_attachment_export_annotated':
    case 'export_note_pdf':
      return { ok: false, error: '仅桌面版支持 PDF 渲染与导出' };
    case 'export_note_long_image': {
      const [, dataUrl = ''] = args;
      if (!dataUrl) return { ok: false, error: '仅桌面版支持导出长图' };
      const a = document.createElement('a');
      a.href = dataUrl;
      a.download = '润记长图.png';
      a.click();
      return { ok: true };
    }
    case 'get_related_notes':
      return { ok: true, related: [] };
    case 'beautify_sketch_strokes':
      return { ok: true, strokes: structuredClone(args[0] || []), convertedCount: 0 };
    default:
      return { ok: false, error: `预览模式暂不支持 ${method}` };
  }
}

/* ---------- 对外统一 API 门面 ---------- */
export const api = {
  ready: waitForBridge,
  isDesktop: hasDesktopBridge,

  get_vault_status: () => callPy('get_vault_status'),
  init_vault: (mode = 'local', password = '') => callPy('init_vault', mode, password),
  unlock_vault: (password = '') => callPy('unlock_vault', password),
  lock_vault: () => callPy('lock_vault'),
  set_or_change_password: (currentPassword, newPassword) =>
    callPy('set_or_change_password', currentPassword, newPassword),
  remove_password: (currentPassword = '') => callPy('remove_password', currentPassword),

  get_config: () => callPy('get_config'),
  save_config: (cfg) => callPy('save_config', cfg),

  list_notes: (filters = null) => callPy('list_notes', filters),
  get_note: (noteId) => callPy('get_note', noteId),
  create_note: (payload) => callPy('create_note', payload),
  save_note: (note) => callPy('save_note', note),
  set_note_flags: (noteId, pinned = null, favorite = null) => callPy('set_note_flags', noteId, pinned, favorite),
  setNoteFlags: (noteId, pinned = null, favorite = null) => callPy('set_note_flags', noteId, pinned, favorite),
  delete_note: (noteId, permanent = false) => callPy('delete_note', noteId, permanent),
  empty_trash: () => callPy('empty_trash'),
  restore_note: (noteId) => callPy('restore_note', noteId),
  duplicate_note: (noteId) => callPy('duplicate_note', noteId),
  export_note_markdown: (noteId) => callPy('export_note_markdown', noteId),
  exportNoteMarkdown: (noteId) => callPy('export_note_markdown', noteId),
  export_note_image: (noteId, renderedPngDataUrl = '') => callPy('export_note_image', noteId, renderedPngDataUrl),
  exportNoteImage: (noteId, renderedPngDataUrl = '') => callPy('export_note_image', noteId, renderedPngDataUrl),
  search_notes: (query = '', scope = 'all') => callPy('search_notes', query, scope),
  searchNotes: (query = '', scope = 'all') => callPy('search_notes', query, scope),

  get_templates: () => callPy('get_templates'),
  create_from_template: (templateId, notebookId = null) =>
    callPy('create_from_template', templateId, notebookId),

  async save_asset(dataUrl, mime = 'image/png', noteId = null) {
    const res = await callPy('save_asset', dataUrl, mime, noteId);
    if (res.ok && res.assetId) {
      putAssetCache(res.assetId, dataUrl, res.mime || mime || 'image/png');
    }
    return res;
  },

  async replace_note_asset(noteId, oldAssetId, dataUrl, mime = 'image/jpeg') {
    const res = await callPy('replace_note_asset', noteId, oldAssetId, dataUrl, mime);
    if (res.ok && res.newAssetId) {
      putAssetCache(res.newAssetId, dataUrl, res.mime || mime || 'image/jpeg');
    }
    return res;
  },

  async get_asset(assetId) {
    if (!assetId) return { ok: false, error: '无效资源 ID' };
    if (assetCache.has(assetId)) {
      const cached = assetCache.get(assetId);
      return { ok: true, assetId, dataUrl: cached.dataUrl, mime: cached.mime || 'image/png' };
    }
    const res = await callPy('get_asset', assetId);
    if (res.ok && res.dataUrl) {
      putAssetCache(assetId, res.dataUrl, res.mime || 'image/png');
    }
    return res;
  },

  async getAssetUrl(assetId) {
    const res = await this.get_asset(assetId);
    return res.ok ? res.dataUrl : '';
  },

  export_file: (defaultName, contentOrDataUrl, isBase64 = false) =>
    callPy('export_file', defaultName, contentOrDataUrl, isBase64),
  export_backup: () => callPy('export_backup'),
  restore_backup: () => callPy('restore_backup'),
  list_local_snapshots: () => callPy('list_local_snapshots'),
  listLocalSnapshots: () => callPy('list_local_snapshots'),
  create_local_snapshot: () => callPy('create_local_snapshot'),
  createLocalSnapshot: () => callPy('create_local_snapshot'),
  restore_local_snapshot: (snapshotId) => callPy('restore_local_snapshot', snapshotId),
  restoreLocalSnapshot: (snapshotId) => callPy('restore_local_snapshot', snapshotId),
  delete_local_snapshot: (snapshotId) => callPy('delete_local_snapshot', snapshotId),
  deleteLocalSnapshot: (snapshotId) => callPy('delete_local_snapshot', snapshotId),
  open_data_dir: () => callPy('open_data_dir'),
  export_diagnostics: () => callPy('export_diagnostics'),
  exportDiagnostics: () => callPy('export_diagnostics'),
  set_window_theme: (theme) => callPy('set_window_theme', theme),

  /* ---------- v2 历史版本 ---------- */
  list_note_history: (noteId) => callPy('list_note_history', noteId),
  get_note_version: (noteId, versionId) => callPy('get_note_version', noteId, versionId),
  create_note_snapshot: (noteId, label = '') => callPy('create_note_snapshot', noteId, label),
  restore_note_version: (noteId, versionId) => callPy('restore_note_version', noteId, versionId),

  /* ---------- v2 局域网扫描 ---------- */
  scan_lan_topology: (cidr = null) => callPy('scan_lan_topology', cidr),

  /* ---------- v2 多端同步 ---------- */
  sync_get_status: () => callPy('sync_get_status'),
  sync_set_device_label: (label = '') => callPy('sync_set_device_label', label),
  sync_configure_relay: (uri = '', label = DEFAULT_DEVICE_LABEL) => callPy('sync_configure_relay', uri, label),
  sync_use_default_relay: (label = '') => callPy('sync_use_default_relay', label),
  sync_use_cn_relay: (passcode = '', label = '') => callPy('sync_use_cn_relay', passcode, label),
  sync_ping: () => callPy('sync_ping'),
  sync_pair_offer: (mode = 'qr') => callPy('sync_pair_offer', mode),
  sync_pair_accept: (uriOrCode, label = '') => callPy('sync_pair_accept', uriOrCode, label),
  sync_pair_poll: (sessionId) => callPy('sync_pair_poll', sessionId),
  sync_confirm_sas: (sessionId, sas) => callPy('sync_confirm_sas', sessionId, sas),
  sync_pair_cancel: (sessionId) => callPy('sync_pair_cancel', sessionId),
  sync_list_devices: () => callPy('sync_list_devices'),
  sync_revoke_device: (deviceId) => callPy('sync_revoke_device', deviceId),
  sync_send_note: (deviceId, noteId) => callPy('sync_send_note', deviceId, noteId),
  sync_send_oneshot: (noteId, mode = 'qr') => callPy('sync_send_oneshot', noteId, mode),
  sync_recv_oneshot: (uriOrCode = '') => callPy('sync_recv_oneshot', uriOrCode),
  sync_list_inbox: () => callPy('sync_list_inbox'),
  sync_pull_inbox: (itemId = null) => callPy('sync_pull_inbox', itemId),

  /* ---------- v2 托盘与速记 ---------- */
  quick_capture: (text, tags = null) => callPy('quick_capture', text, tags),
  quick_capture_submit: (payload) => callPy('quick_capture_submit', payload),
  quick_capture_read_clipboard: () => callPy('quick_capture_read_clipboard'),
  quick_capture_toggle: () => callPy('quick_capture_toggle'),
  quick_capture_hide: (reset = false) => callPy('quick_capture_hide', reset),
  update_tray_settings: (minimizeToTray, hotkey = 'Ctrl+Alt+N') =>
    callPy('update_tray_settings', minimizeToTray, hotkey),

  /* ---------- v1.2 排序、导入与指定笔记双向同步 ---------- */
  reorder_note: (noteId, beforeId = null, afterId = null) =>
    callPy('reorder_note', noteId, beforeId, afterId),
  import_markdown_note: (title = '', markdownText = '', notebookId = null) =>
    callPy('import_markdown_note', title, markdownText, notebookId),
  sync_share_note: (noteId, deviceId = '', mode = 'qr') =>
    callPy('sync_share_note', noteId, deviceId, mode),
  sync_push_note: (noteId, deviceId = '') => callPy('sync_push_note', noteId, deviceId),
  sync_set_note_autopush: (noteId, enabled = true) =>
    callPy('sync_set_note_autopush', noteId, enabled),
  sync_check_inbox: () => callPy('sync_check_inbox'),

  /* ---------- 文字识别与 PDF 多选区工作台 ---------- */
  ocr_get_config: () => callPy('ocr_get_config'),
  ocr_save_config: (host = '', port = 18620, autoIndex = true, mode = '', scheme = '') =>
    callPy('ocr_save_config', host, port, autoIndex, mode, scheme),
  ocr_use_cn_relay: (passcode = '') => callPy('ocr_use_cn_relay', passcode),
  ocr_ping: (host = '', port = 0, mode = '', scheme = '') =>
    callPy('ocr_ping', host, port, mode, scheme),
  ocr_enqueue_auto_index: (assetId, noteId) => callPy('ocr_enqueue_auto_index', assetId, noteId),
  ocr_recognize_asset: (assetId, noteId = null, updateIndex = true, fmt = 'text') =>
    callPy('ocr_recognize_asset', assetId, noteId, updateIndex, fmt),
  ocr_recognize_data_url: (dataUrl, noteId = null, updateIndex = false, fmt = 'text') =>
    callPy('ocr_recognize_data_url', dataUrl, noteId, updateIndex, fmt),
  pdf_pick_and_open: () => callPy('pdf_pick_and_open'),
  pdf_open_data_url: (dataUrl, fileName = '文档.pdf') => callPy('pdf_open_data_url', dataUrl, fileName),
  pdf_render_page: (sessionId, pageNumber = 1, maxSide = 1280) =>
    callPy('pdf_render_page', sessionId, pageNumber, maxSide),
  pdf_recognize_zones: (sessionId, config = null, noteId = null, jobId = '') =>
    callPy('pdf_recognize_zones', sessionId, config, noteId, jobId),
  pdf_get_job_progress: (jobId) => callPy('pdf_get_job_progress', jobId),
  pdf_cancel_job: (jobId) => callPy('pdf_cancel_job', jobId),
  pdf_close_session: (sessionId) => callPy('pdf_close_session', sessionId),

  /* ---------- 语音转文字与多语种翻译 ---------- */
  voice_get_config: () => callPy('voice_get_config'),
  voice_save_config: (host = '', port = 18630, mode = '', scheme = '') =>
    callPy('voice_save_config', host, port, mode, scheme),
  voice_use_cn_relay: (passcode = '') => callPy('voice_use_cn_relay', passcode),
  voice_ping: (host = '', port = 0, mode = '', scheme = '') =>
    callPy('voice_ping', host, port, mode, scheme),
  voice_prepare_offline_models: () => callPy('voice_prepare_offline_models'),
  voice_transcribe_asset: (assetId, noteId = null, offsetMs = 0, lang = 'zh') =>
    callPy('voice_transcribe_asset', assetId, noteId, offsetMs, lang),
  voice_transcribe_segment: (assetOrData, noteId = null, offsetMs = 0, lang = 'zh') =>
    callPy('voice_transcribe_segment', assetOrData, noteId, offsetMs, lang),
  voice_translate: (text, targetLang = 'en', sourceLang = 'auto') =>
    callPy('voice_translate', text, targetLang, sourceLang),

  /* ---------- 内嵌文档 / 表格 / 演示 / PDF 批注与长图导出 ---------- */
  office_pick_file: (noteId = null) => callPy('office_pick_file', noteId),
  office_import_attachment: (filePathOrDataUrl = '', fileName = '', noteId = null) =>
    callPy('office_import_attachment', filePathOrDataUrl, fileName, noteId),
  officeImportAttachment: (filePathOrDataUrl = '', fileName = '', noteId = null) =>
    callPy('office_import_attachment', filePathOrDataUrl, fileName, noteId),
  office_create_blank: (kind = 'doc') => callPy('office_create_blank', kind),
  office_parse_asset: (assetId, fileName = '', mime = '') =>
    callPy('office_parse_asset', assetId, fileName, mime),
  office_save_edited: (payload, fileName = '', mime = '') =>
    callPy('office_save_edited', payload, fileName, mime),
  office_export_asset: (assetId, fileName = '') => callPy('office_export_asset', assetId, fileName),
  office_open_external: (assetId, fileName = '') => callPy('office_open_external', assetId, fileName),
  pdf_attachment_render_page: (assetId, pageIndex = 0, scale = 1.8) =>
    callPy('pdf_attachment_render_page', assetId, pageIndex, scale),
  pdfAttachmentRenderPage: (assetId, pageIndex = 0, scale = 1.8) =>
    callPy('pdf_attachment_render_page', assetId, pageIndex, scale),
  pdf_attachment_export_annotated: (assetId, pageAnnotations = {}, outputFilename = '') =>
    callPy('pdf_attachment_export_annotated', assetId, pageAnnotations, outputFilename),
  pdfAttachmentExportAnnotated: (assetId, pageAnnotations = {}, outputFilename = '') =>
    callPy('pdf_attachment_export_annotated', assetId, pageAnnotations, outputFilename),
  export_note_long_image: (noteId, renderedPngDataUrl = '') =>
    callPy('export_note_long_image', noteId, renderedPngDataUrl),
  exportNoteLongImage: (noteId, renderedPngDataUrl = '') =>
    callPy('export_note_long_image', noteId, renderedPngDataUrl),
  export_note_pdf: (noteId, renderedPngDataUrl = '') =>
    callPy('export_note_pdf', noteId, renderedPngDataUrl),
  exportNotePdf: (noteId, renderedPngDataUrl = '') =>
    callPy('export_note_pdf', noteId, renderedPngDataUrl),
  insert_video_as_gif: (gifDataUrl, noteId = null) => callPy('insert_video_as_gif', gifDataUrl, noteId),

  /* ---------- v3.9 全局待办看板、日历与本地提醒 ---------- */
  list_global_todos: (filterMode = 'all') => callPy('list_global_todos', filterMode),
  listGlobalTodos: (filterMode = 'all') => callPy('list_global_todos', filterMode),
  todo_toggle_item: (noteId, itemIndex, checked) => callPy('todo_toggle_item', noteId, itemIndex, checked),
  todoToggleItem: (noteId, itemIndex, checked) => callPy('todo_toggle_item', noteId, itemIndex, checked),
  todo_set_due: (noteId, itemIndex, dueAt = '') => callPy('todo_set_due', noteId, itemIndex, dueAt),
  todoSetDue: (noteId, itemIndex, dueAt = '') => callPy('todo_set_due', noteId, itemIndex, dueAt),
  todo_quick_add: (text, dueAt = '', noteId = '') => callPy('todo_quick_add', text, dueAt, noteId),
  todoQuickAdd: (text, dueAt = '', noteId = '') => callPy('todo_quick_add', text, dueAt, noteId),
  todo_poll_due_alerts: () => callPy('todo_poll_due_alerts'),
  todoPollDueAlerts: () => callPy('todo_poll_due_alerts'),

  /* ---------- v4.0 双向链接、节点挂载与关系图谱 ---------- */
  links_get_note_relations: (noteId) => callPy('links_get_note_relations', noteId),
  linksGetNoteRelations: (noteId) => callPy('links_get_note_relations', noteId),
  links_mount_node_note: (diagramNoteId, nodeId, targetNoteId = '', createTitle = '', createType = 'text') =>
    callPy('links_mount_node_note', diagramNoteId, nodeId, targetNoteId, createTitle, createType),
  linksMountNodeNote: (diagramNoteId, nodeId, targetNoteId = '', createTitle = '', createType = 'text') =>
    callPy('links_mount_node_note', diagramNoteId, nodeId, targetNoteId, createTitle, createType),
  links_unmount_node_note: (diagramNoteId, nodeId, targetNoteId) =>
    callPy('links_unmount_node_note', diagramNoteId, nodeId, targetNoteId),
  linksUnmountNodeNote: (diagramNoteId, nodeId, targetNoteId) =>
    callPy('links_unmount_node_note', diagramNoteId, nodeId, targetNoteId),
  links_resolve_or_create: (titleOrId, createIfMissing = true) =>
    callPy('links_resolve_or_create', titleOrId, createIfMissing),
  linksResolveOrCreate: (titleOrId, createIfMissing = true) =>
    callPy('links_resolve_or_create', titleOrId, createIfMissing),
  links_get_graph: () => callPy('links_get_graph'),
  linksGetGraph: () => callPy('links_get_graph'),

  /* ---------- v4.2 单篇笔记二级隐私锁 ---------- */
  get_biometric_status: () => callPy('get_biometric_status'),
  getBiometricStatus: () => callPy('get_biometric_status'),
  set_note_lock: (noteId, passcode, biometricAllowed = true, currentPasscode = '') =>
    callPy('set_note_lock', noteId, passcode, biometricAllowed, currentPasscode),
  setNoteLock: (noteId, passcode, biometricAllowed = true, currentPasscode = '') =>
    callPy('set_note_lock', noteId, passcode, biometricAllowed, currentPasscode),
  unlock_note: (noteId, passcode = '', useBiometrics = false) =>
    callPy('unlock_note', noteId, passcode, useBiometrics),
  unlockNote: (noteId, passcode = '', useBiometrics = false) =>
    callPy('unlock_note', noteId, passcode, useBiometrics),
  relock_note: (noteId) => callPy('relock_note', noteId),
  relockNote: (noteId) => callPy('relock_note', noteId),
  remove_note_lock: (noteId, passcode = '', useBiometrics = false) =>
    callPy('remove_note_lock', noteId, passcode, useBiometrics),
  removeNoteLock: (noteId, passcode = '', useBiometrics = false) =>
    callPy('remove_note_lock', noteId, passcode, useBiometrics),

  /* ---------- v4.3 离线声纹降噪、版面识表公式、自然朗读、搜图推荐、涂鸦规整与内嵌视频 ---------- */
  denoise_voice_asset: (assetId) => callPy('denoise_voice_asset', assetId),
  denoiseVoiceAsset: (assetId) => callPy('denoise_voice_asset', assetId),
  ocr_recognize_structured: (assetId = '', dataUrl = '') =>
    callPy('ocr_recognize_structured', assetId, dataUrl),
  ocrRecognizeStructured: (assetId = '', dataUrl = '') =>
    callPy('ocr_recognize_structured', assetId, dataUrl),
  tts_speak_text: (text, speed = 1.0, sid = 18) => callPy('tts_speak_text', text, speed, sid),
  ttsSpeakText: (text, speed = 1.0, sid = 18) => callPy('tts_speak_text', text, speed, sid),
  get_related_notes: (noteId, limit = 4) => callPy('get_related_notes', noteId, limit),
  getRelatedNotes: (noteId, limit = 4) => callPy('get_related_notes', noteId, limit),
  beautify_sketch_strokes: (strokes = []) => callPy('beautify_sketch_strokes', strokes),
  beautifySketchStrokes: (strokes = []) => callPy('beautify_sketch_strokes', strokes),
  recognize_sketch_handwriting: (noteId = '', strokes = null, dataUrl = '') =>
    callPy('recognize_sketch_handwriting', noteId, strokes, dataUrl),
  recognizeSketchHandwriting: (noteId = '', strokes = null, dataUrl = '') =>
    callPy('recognize_sketch_handwriting', noteId, strokes, dataUrl),
  import_video_attachment: (dataUrl = '', filePath = '', fileName = '') =>
    callPy('import_video_attachment', dataUrl, filePath, fileName),
  importVideoAttachment: (dataUrl = '', filePath = '', fileName = '') =>
    callPy('import_video_attachment', dataUrl, filePath, fileName),
  extract_video_subtitles: (assetId, diarize = true) =>
    callPy('extract_video_subtitles', assetId, diarize),
  extractVideoSubtitles: (assetId, diarize = true) =>
    callPy('extract_video_subtitles', assetId, diarize),
};

export function exportDiagnostics() {
  return api.export_diagnostics();
}

export default api;
