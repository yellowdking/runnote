/**
 * 润记 (RunNote) — 前端插件化注册中心 (NoteTypeRegistry & InlineBlockRegistry)
 * 负责笔记类型与图文内嵌块的分发、过滤器、新建标题及编辑器模块路径解析。
 */

export class NoteTypeRegistry {
  constructor() {
    this._items = new Map();
  }

  register(descriptor) {
    const id = String(descriptor?.id || '').trim().toLowerCase();
    if (!id) throw new Error('Note type id is required');
    this._items.set(id, {
      id,
      label: descriptor.label || id,
      newTitle: descriptor.newTitle || '新建笔记',
      modulePath: descriptor.modulePath || './editors/text-editor.js',
      iconKey: descriptor.iconKey || id,
      iconSvg: descriptor.iconSvg || '',
      builtin: Boolean(descriptor.builtin),
    });
    return this;
  }

  unregister(id) {
    const key = String(id || '').trim().toLowerCase();
    const cur = this._items.get(key);
    if (!cur || cur.builtin) return false;
    return this._items.delete(key);
  }

  get(id) {
    return this._items.get(String(id || '').trim().toLowerCase()) || null;
  }

  has(id) {
    return this._items.has(String(id || '').trim().toLowerCase());
  }

  resolveModulePath(id) {
    const desc = this.get(id) || this.get('text');
    return desc?.modulePath || './editors/text-editor.js';
  }

  resolveNewTitle(id) {
    return this.get(id)?.newTitle || '新建笔记';
  }

  listAll() {
    return [...this._items.values()];
  }

  listCustom() {
    return [...this._items.values()].filter((d) => !d.builtin);
  }
}

export class InlineBlockRegistry {
  constructor() {
    this._blocks = new Map();
  }

  register(descriptor) {
    const kind = String(descriptor?.kind || '').trim().toLowerCase();
    if (!kind) throw new Error('Inline block kind is required');
    this._blocks.set(kind, {
      kind,
      label: descriptor.label || kind,
      command: descriptor.command || '',
      selector: descriptor.selector || '',
      hydrate: typeof descriptor.hydrate === 'function' ? descriptor.hydrate : null,
      serializeMarkdown: typeof descriptor.serializeMarkdown === 'function' ? descriptor.serializeMarkdown : null,
      builtin: Boolean(descriptor.builtin),
    });
    return this;
  }

  unregister(kind) {
    const key = String(kind || '').trim().toLowerCase();
    const cur = this._blocks.get(key);
    if (!cur || cur.builtin) return false;
    return this._blocks.delete(key);
  }

  get(kind) {
    return this._blocks.get(String(kind || '').trim().toLowerCase()) || null;
  }

  listAll() {
    return [...this._blocks.values()];
  }
}

export const noteTypeRegistry = new NoteTypeRegistry();
export const inlineBlockRegistry = new InlineBlockRegistry();

noteTypeRegistry
  .register({ id: 'text', label: '图文', newTitle: '新建图文笔记', modulePath: './editors/text-editor.js', builtin: true })
  .register({ id: 'sketch', label: '涂鸦', newTitle: '新建涂鸦画板', modulePath: './editors/sketch-editor.js', builtin: true })
  .register({ id: 'mindmap', label: '导图', newTitle: '新建思维导图', modulePath: './editors/mindmap-editor.js', builtin: true })
  .register({ id: 'topology', label: '拓扑', newTitle: '新建网络拓扑图', modulePath: './editors/topology-editor.js', builtin: true })
  .register({ id: 'voice', label: '语音', newTitle: '新建语音笔记', modulePath: './editors/voice-editor.js', builtin: true });

inlineBlockRegistry
  .register({ kind: 'image', label: '图片', command: 'insert-image', selector: 'figure.rn-image-block', builtin: true })
  .register({ kind: 'gif', label: '动图', command: 'insert-image', selector: 'figure.rn-image-block', builtin: true })
  .register({ kind: 'doc', label: '文档', command: 'insert-doc', selector: '.rn-doc-block[data-doc-id]', builtin: true })
  .register({ kind: 'voice', label: '语音', command: 'insert-voice', selector: '.rn-voice-block[data-voice-id]', builtin: true })
  .register({ kind: 'table', label: '表格', command: 'table', selector: 'table', builtin: true });
