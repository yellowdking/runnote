/**
 * 润记 (RunNote) — 图文内嵌视频附件卡片：关键帧封面 / 打点跳转 / 离线提取字幕 (`web/js/editors/text/video-embed.js`)
 */

import { formatMmSs } from '../voice/markers.js';
import { readFileAsDataUrl } from './image-layout.js';

export const VIDEO_ICON_SVG =
  '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><rect x="2.5" y="5" width="14.5" height="14" rx="2.5"/><polygon points="17 10 21.5 7.5 21.5 16.5 17 14"/></svg>';

function esc(s = '') {
  return String(s ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function dataUrlToObjectUrl(dataUrl) {
  try {
    const comma = dataUrl.indexOf(',');
    if (comma < 0) return dataUrl;
    const header = dataUrl.slice(0, comma);
    const mimeMatch = header.match(/data:([^;]+)/i);
    const mime = mimeMatch ? mimeMatch[1] : 'video/mp4';
    const bin = atob(dataUrl.slice(comma + 1));
    const arr = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
    return URL.createObjectURL(new Blob([arr], { type: mime }));
  } catch {
    return dataUrl;
  }
}

export async function importVideoFromBrowserFile(file, ctx) {
  const dataUrl = await readFileAsDataUrl(file);
  if (ctx.api?.import_video_attachment) {
    return await ctx.api.import_video_attachment(dataUrl, '', file.name || '视频.mp4');
  }
  const saved = await ctx.onSaveAsset(dataUrl, file.type || 'video/mp4');
  if (!saved?.ok) return saved;
  return {
    ok: true,
    id: 'vid-' + Date.now().toString(36),
    assetId: saved.assetId,
    posterAssetId: '',
    fileName: file.name || '视频.mp4',
    mime: saved.mime || file.type || 'video/mp4',
    sizeBytes: file.size || 0,
    durationMs: 0,
    markers: [],
    transcript: '',
    segments: [],
  };
}

export function mountVideoBlockController({ hostEl, videoData, ctx, readOnly = false, onMutate, onDeleteVideo }) {
  let state = {
    id: videoData.id,
    assetId: videoData.assetId || '',
    posterAssetId: videoData.posterAssetId || '',
    fileName: videoData.fileName || '视频.mp4',
    mime: videoData.mime || 'video/mp4',
    sizeBytes: Number(videoData.sizeBytes) || 0,
    durationMs: Number(videoData.durationMs) || 0,
    markers: Array.isArray(videoData.markers) ? structuredClone(videoData.markers) : [],
    transcript: String(videoData.transcript || ''),
    segments: Array.isArray(videoData.segments) ? structuredClone(videoData.segments) : [],
  };

  let destroyed = false;
  let videoObjUrl = '';
  let posterUrl = '';
  let addingMarker = false;
  let pendingMarkerMs = 0;
  let extractingSubs = false;
  let subsCollapsed = false;
  let speakerFilter = 'all';

  const emit = () => {
    onMutate?.(structuredClone(state));
  };

  function seekVideoToMs(ms) {
    const vidEl = hostEl.querySelector('video');
    if (!vidEl) return;
    const sec = Math.max(0, Number(ms || 0) / 1000);
    try {
      vidEl.currentTime = sec;
      vidEl.play().catch(() => {});
    } catch {}
  }

  function render() {
    if (destroyed) return;
    const sortedMarkers = [...state.markers].sort((a, b) => (a.timestampMs || 0) - (b.timestampMs || 0));
    const speakers = [...new Set(state.segments.map((s) => s?.speaker).filter(Boolean))];
    const filteredSegs =
      speakerFilter === 'all' ? state.segments : state.segments.filter((s) => s?.speaker === speakerFilter);

    const markersHtml = sortedMarkers.length
      ? `<div class="rn-video-markers">
          ${sortedMarkers
            .map(
              (m) => `<span class="rn-video-marker-chip">
                <button type="button" class="voice-ts-pill" data-vid-seek="${m.timestampMs || 0}">${formatMmSs(m.timestampMs)}</button>
                <span class="rn-video-marker-text">${esc(m.text)}</span>
                ${readOnly ? '' : `<button type="button" class="rn-video-marker-del" data-vid-del-mk="${esc(m.id)}">×</button>`}
              </span>`
            )
            .join('')}
        </div>`
      : '';

    const markerFormHtml =
      addingMarker && !readOnly
        ? `<div class="voice-ann-form" style="margin-top:6px;">
            <span class="voice-ts-pill">${formatMmSs(pendingMarkerMs)}</span>
            <input type="text" class="run-input" style="height:28px;font-size:12.5px;flex:1;" data-vid-mk-input placeholder="输入打点内容，回车保存" autocomplete="off" />
            <button type="button" class="btn btn-primary btn-sm" data-vid-act="save-mk">保存</button>
            <button type="button" class="btn btn-ghost btn-sm" data-vid-act="cancel-mk">取消</button>
          </div>`
        : '';

    const hasSubs = Boolean(state.segments.length || state.transcript);
    const subsHtml = hasSubs
      ? `<div class="rn-video-subs">
          <div class="rn-video-subs-head">
            <button type="button" class="rn-backlinks-toggle" data-vid-act="toggle-subs">
              <span>字幕</span>
              ${state.segments.length ? `<span class="rn-backlinks-count">${state.segments.length}</span>` : ''}
            </button>
            ${
              !subsCollapsed && speakers.length >= 2
                ? `<div class="voice-lang-pills">
                    <button type="button" class="voice-lang-pill${speakerFilter === 'all' ? ' active' : ''}" data-vid-spk="all">全部</button>
                    ${speakers
                      .map(
                        (sp) =>
                          `<button type="button" class="voice-lang-pill${speakerFilter === sp ? ' active' : ''}" data-vid-spk="${esc(sp)}">${esc(sp)}</button>`
                      )
                      .join('')}
                  </div>`
                : ''
            }
          </div>
          ${
            subsCollapsed
              ? ''
              : filteredSegs.length
              ? `<div class="voice-seg-list">
                  ${filteredSegs
                    .map(
                      (s) => `<div class="voice-seg-row">
                        <button type="button" class="voice-ts-pill" data-vid-seek="${s.startMs || 0}">${formatMmSs(s.startMs)}</button>
                        ${s.speaker ? `<span class="voice-speaker-badge">${esc(s.speaker)}</span>` : ''}
                        <span>${esc(s.text)}</span>
                      </div>`
                    )
                    .join('')}
                </div>`
              : `<div class="rn-video-sub-plain">${esc(state.transcript)}</div>`
          }
        </div>`
      : '';

    hostEl.innerHTML = `
      <div class="rn-video-card" contenteditable="false">
        <div class="rn-video-head">
          <div class="rn-video-meta">
            <span class="rn-video-badge">${VIDEO_ICON_SVG}<span>视频</span></span>
            <span class="rn-video-title">${esc(state.fileName)}</span>
            ${state.durationMs > 0 ? `<span class="rn-video-dur">${formatMmSs(state.durationMs)}</span>` : ''}
          </div>
          <div class="rn-video-actions">
            ${
              readOnly
                ? ''
                : `<button type="button" class="btn btn-soft btn-sm" data-vid-act="add-mk">+ 打点</button>
                   <button type="button" class="btn btn-soft btn-sm" data-vid-act="subs" ${extractingSubs ? 'disabled' : ''}>${extractingSubs ? '提取中…' : '提取字幕'}</button>
                   <button type="button" class="text-tool-btn danger-text" data-vid-act="delete">删除</button>`
            }
          </div>
        </div>
        <div class="rn-video-stage">
          <video class="rn-video-player" controls preload="metadata" ${posterUrl ? `poster="${posterUrl}"` : ''} ${videoObjUrl ? `src="${videoObjUrl}"` : ''}></video>
        </div>
        ${markerFormHtml}
        ${markersHtml}
        ${subsHtml}
      </div>
    `;

    const vidEl = hostEl.querySelector('video');
    vidEl?.addEventListener('loadedmetadata', () => {
      if (Number.isFinite(vidEl.duration) && vidEl.duration > 0 && !state.durationMs) {
        state.durationMs = Math.round(vidEl.duration * 1000);
        const durSpan = hostEl.querySelector('.rn-video-dur');
        if (durSpan) durSpan.textContent = formatMmSs(state.durationMs);
        emit();
      }
    });

    const mkInp = hostEl.querySelector('[data-vid-mk-input]');
    if (mkInp) {
      setTimeout(() => mkInp.focus(), 20);
      mkInp.addEventListener('keydown', (e) => {
        if (e.isComposing || e.keyCode === 229) return;
        if (e.key === 'Enter') {
          e.preventDefault();
          commitPendingMarker(mkInp.value);
        } else if (e.key === 'Escape') {
          e.stopPropagation();
          addingMarker = false;
          render();
        }
      });
    }
  }

  function commitPendingMarker(rawText) {
    const clean = String(rawText || '').trim();
    addingMarker = false;
    if (!clean) {
      render();
      return;
    }
    state.markers.push({
      id: 'vmk-' + Date.now().toString(36) + Math.random().toString(36).slice(2, 5),
      timestampMs: pendingMarkerMs,
      text: clean,
    });
    emit();
    render();
  }

  async function hydrateAssets() {
    if (state.posterAssetId && ctx.getAssetUrl) {
      const pUrl = await ctx.getAssetUrl(state.posterAssetId);
      if (destroyed) return;
      if (pUrl) posterUrl = pUrl;
    }
    if (state.assetId && ctx.getAssetUrl) {
      const vDataUrl = await ctx.getAssetUrl(state.assetId);
      if (destroyed) return;
      if (vDataUrl) {
        videoObjUrl = vDataUrl.startsWith('data:') ? dataUrlToObjectUrl(vDataUrl) : vDataUrl;
      }
    }
    render();
  }

  hostEl.addEventListener('click', async (e) => {
    const seekBtn = e.target.closest('[data-vid-seek]');
    if (seekBtn) {
      e.stopPropagation();
      seekVideoToMs(Number(seekBtn.dataset.vidSeek || 0));
      return;
    }
    const delMk = e.target.closest('[data-vid-del-mk]');
    if (delMk && !readOnly) {
      e.stopPropagation();
      state.markers = state.markers.filter((m) => m.id !== delMk.dataset.vidDelMk);
      emit();
      render();
      return;
    }
    const spkBtn = e.target.closest('[data-vid-spk]');
    if (spkBtn) {
      e.stopPropagation();
      speakerFilter = spkBtn.dataset.vidSpk || 'all';
      render();
      return;
    }
    const act = e.target.closest('[data-vid-act]')?.dataset.vidAct;
    if (!act) return;
    e.stopPropagation();
    if (act === 'add-mk' && !readOnly) {
      const vidEl = hostEl.querySelector('video');
      pendingMarkerMs = Math.max(0, Math.round((vidEl?.currentTime || 0) * 1000));
      addingMarker = true;
      render();
    } else if (act === 'save-mk') {
      commitPendingMarker(hostEl.querySelector('[data-vid-mk-input]')?.value);
    } else if (act === 'cancel-mk') {
      addingMarker = false;
      render();
    } else if (act === 'toggle-subs') {
      subsCollapsed = !subsCollapsed;
      render();
    } else if (act === 'subs' && !readOnly && !extractingSubs) {
      const fn = ctx.api?.extractVideoSubtitles || ctx.api?.extract_video_subtitles;
      if (!fn) {
        ctx.onNotify?.('当前环境不支持提取字幕', 'error');
        return;
      }
      extractingSubs = true;
      render();
      const res = await fn(state.assetId, true);
      extractingSubs = false;
      if (destroyed) return;
      if (!res?.ok) {
        render();
        ctx.onNotify?.(res?.error || '提取字幕失败', 'error');
        return;
      }
      state.transcript = String(res.transcript || '');
      state.segments = Array.isArray(res.segments) ? res.segments : [];
      subsCollapsed = false;
      speakerFilter = 'all';
      emit();
      render();
      ctx.onNotify?.(state.transcript || state.segments.length ? '已提取字幕' : '未识别到语音', 'info');
    } else if (act === 'delete' && !readOnly) {
      onDeleteVideo?.();
    }
  });

  render();
  hydrateAssets();

  return {
    destroy() {
      if (destroyed) return;
      destroyed = true;
      if (videoObjUrl && videoObjUrl.startsWith('blob:')) {
        URL.revokeObjectURL(videoObjUrl);
      }
    },
  };
}
