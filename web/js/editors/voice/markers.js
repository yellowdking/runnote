/**
 * 润记 (RunNote) — 语音时间点打点批注、跨段偏移寻址与时间格式化模块
 */

export function formatMmSs(ms = 0) {
  const totalSec = Math.max(0, Math.round(Number(ms || 0) / 1000));
  const hrs = Math.floor(totalSec / 3600);
  const mins = Math.floor((totalSec % 3600) / 60);
  const secs = totalSec % 60;
  if (hrs > 0) {
    return `${String(hrs).padStart(2, '0')}:${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`;
  }
  return `${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`;
}

export function computeSegmentOffsets(segments = []) {
  const offs = [];
  let acc = 0;
  for (const s of segments) {
    offs.push(acc);
    acc += Math.max(0, Number(s?.durationMs || 0));
  }
  return offs;
}

export function resolveGlobalSeekTarget(segments = [], durationMs = 0, targetMs = 0) {
  const clamped = Math.max(0, Math.min(Number(durationMs) || 0, Number(targetMs) || 0));
  const offs = computeSegmentOffsets(segments);
  let segIndex = 0;
  for (let i = 0; i < segments.length; i++) {
    const dur = Math.max(0, Number(segments[i]?.durationMs || 0));
    if (clamped < offs[i] + dur || i === segments.length - 1) {
      segIndex = i;
      break;
    }
  }
  const localSec = Math.max(0, (clamped - (offs[segIndex] || 0)) / 1000);
  return { clampedMs: clamped, segIndex, localSec, offsets: offs };
}

export function sortVoiceAnnotations(annotations = []) {
  return [...(annotations || [])].sort((a, b) => (a.timestampMs || 0) - (b.timestampMs || 0));
}

export function createVoiceAnnotation(timestampMs, rawText) {
  const clean = String(rawText || '').trim();
  if (!clean) return null;
  return {
    id: 'ann-' + Date.now().toString(36) + Math.random().toString(36).slice(2, 6),
    timestampMs: Math.max(0, Math.round(Number(timestampMs) || 0)),
    text: clean,
    createdAt: new Date().toISOString(),
  };
}

export function updateVoiceAnnotationText(annotations = [], annId = '', rawText = '') {
  const clean = String(rawText || '').trim();
  if (!clean || !annId) return false;
  const target = annotations.find((a) => a && a.id === annId);
  if (!target) return false;
  target.text = clean;
  return true;
}

export function renderTimelineMarkerDotsHtml(sortedAnns = [], durationMs = 0, escapeHtml) {
  if (!(durationMs > 0) || !sortedAnns.length) return '';
  return sortedAnns
    .map((a) => {
      const pct = Math.max(0, Math.min(100, ((a.timestampMs || 0) / durationMs) * 100));
      return `<span class="voice-ann-dot" style="left:${pct.toFixed(2)}%;" data-v-seek="${a.timestampMs || 0}" title="${escapeHtml(formatMmSs(a.timestampMs))} ${escapeHtml(a.text)}"></span>`;
    })
    .join('');
}

export function renderAnnotationFormHtml(pendingAnnTsMs = 0) {
  return `
    <div class="voice-ann-form">
      <span class="voice-ts-pill">${formatMmSs(pendingAnnTsMs)}</span>
      <input type="text" class="run-input" style="height:30px;font-size:12.5px;flex:1;" data-v-ann-input placeholder="输入批注内容，回车保存" autocomplete="off" />
      <button type="button" class="btn btn-primary btn-sm" data-v-act="save-ann">保存</button>
      <button type="button" class="btn btn-ghost btn-sm" data-v-act="cancel-ann">取消</button>
    </div>
  `;
}

export function renderAnnotationListHtml(sortedAnns = [], editingAnnId = '', readOnly = false, escapeHtml) {
  if (!sortedAnns.length) return '';
  return `<div class="voice-ann-list">
    ${sortedAnns
      .map((a) =>
        a.id === editingAnnId && !readOnly
          ? `
            <div class="voice-ann-item">
              <span class="voice-ts-pill">${formatMmSs(a.timestampMs)}</span>
              <input type="text" class="run-input" style="height:28px;font-size:12.5px;flex:1;" data-v-edit-ann-input value="${escapeHtml(a.text)}" placeholder="修改批注" aria-label="修改批注" autocomplete="off" />
              <button type="button" class="btn btn-primary btn-sm" data-v-act="save-edit-ann">保存</button>
              <button type="button" class="btn btn-ghost btn-sm" data-v-act="cancel-edit-ann">取消</button>
            </div>
          `
          : `
            <div class="voice-ann-item">
              <button type="button" class="voice-ts-pill" data-v-seek="${a.timestampMs || 0}">${formatMmSs(a.timestampMs)}</button>
              <span class="voice-ann-text">${escapeHtml(a.text)}</span>
              ${
                readOnly
                  ? ''
                  : `<button type="button" class="icon-btn" style="width:22px;height:22px;" data-v-edit-ann="${escapeHtml(a.id)}" title="修改批注">✎</button>
                     <button type="button" class="icon-btn" style="width:22px;height:22px;" data-v-del-ann="${escapeHtml(a.id)}" title="删除">×</button>`
              }
            </div>
          `
      )
      .join('')}
  </div>`;
}

export function renderTranscriptSegmentsHtml(transcriptSegments = [], escapeHtml, activeSpeaker = 'all') {
  if (!transcriptSegments.length) return '';
  const speakers = [...new Set(transcriptSegments.map((s) => s?.speaker).filter(Boolean))];
  const filtered =
    activeSpeaker === 'all' ? transcriptSegments : transcriptSegments.filter((s) => s?.speaker === activeSpeaker);
  const filterBar =
    speakers.length >= 2
      ? `<div class="voice-speaker-pills">
          <button type="button" class="voice-lang-pill${activeSpeaker === 'all' ? ' active' : ''}" data-v-spk="all">全部</button>
          ${speakers
            .map(
              (sp) =>
                `<button type="button" class="voice-lang-pill${activeSpeaker === sp ? ' active' : ''}" data-v-spk="${escapeHtml(sp)}">${escapeHtml(sp)}</button>`
            )
            .join('')}
        </div>`
      : '';
  return `${filterBar}<div class="voice-seg-list">
    ${filtered
      .map(
        (s) => `
          <div class="voice-seg-row">
            <button type="button" class="voice-ts-pill" data-v-seek="${s.startMs || 0}">${formatMmSs(s.startMs)}</button>
            ${s.speaker ? `<span class="voice-speaker-badge">${escapeHtml(s.speaker)}</span>` : ''}
            <span>${escapeHtml(s.text)}</span>
          </div>
        `
      )
      .join('')}
  </div>`;
}
