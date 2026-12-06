/**
 * 润记 (RunNote) — 低于 60 秒视频前端离线转 GIF89a 动图编码器
 */

export const MAX_VIDEO_GIF_SECONDS = 60;

const VIDEO_EXT_RE = /\.(mp4|mov|webm|m4v|avi|mkv|ogv)$/i;

const BAYER_4X4 = [
  [-7, 1, -5, 3],
  [5, -3, 7, -1],
  [-4, 4, -6, 2],
  [8, 0, 6, -2],
];

export function isVideoFile(file) {
  if (!file) return false;
  const type = String(file.type || '').toLowerCase();
  if (type.startsWith('video/')) return true;
  return VIDEO_EXT_RE.test(String(file.name || ''));
}

export function computeAdaptiveGifPlan(width, height, durationSec) {
  const dur = Number(durationSec);
  if (!Number.isFinite(dur) || dur <= 0) {
    throw new Error('无法读取视频');
  }
  if (dur >= MAX_VIDEO_GIF_SECONDS) {
    throw new Error('仅支持低于 60 秒的视频');
  }
  let maxEdge = 360;
  let targetFps = 5;
  if (dur <= 10) {
    maxEdge = 480;
    targetFps = 10;
  } else if (dur <= 25) {
    maxEdge = 420;
    targetFps = 8;
  }
  const srcW = Math.max(2, Number(width) || 320);
  const srcH = Math.max(2, Number(height) || 240);
  const scale = Math.min(1, maxEdge / Math.max(srcW, srcH));
  const outW = Math.max(2, Math.round((srcW * scale) / 2) * 2);
  const outH = Math.max(2, Math.round((srcH * scale) / 2) * 2);
  const frameCount = Math.max(2, Math.min(240, Math.round(dur * targetFps)));
  const stepSec = dur / frameCount;
  const delayCs = Math.max(2, Math.round(stepSec * 100));
  return { outW, outH, frameCount, stepSec, delayCs };
}

function buildGlobalPalette768() {
  const pal = new Uint8Array(256 * 3);
  let idx = 0;
  // 0..239: 6 R x 8 G x 5 B perceptual cube
  for (let r = 0; r < 6; r++) {
    const rv = Math.round((r * 255) / 5);
    for (let g = 0; g < 8; g++) {
      const gv = Math.round((g * 255) / 7);
      for (let b = 0; b < 5; b++) {
        const bv = Math.round((b * 255) / 4);
        pal[idx * 3] = rv;
        pal[idx * 3 + 1] = gv;
        pal[idx * 3 + 2] = bv;
        idx++;
      }
    }
  }
  // 240..254: 15-step neutral gray ramp
  for (let i = 0; i < 15; i++) {
    const v = Math.round(((i + 1) * 255) / 16);
    pal[idx * 3] = v;
    pal[idx * 3 + 1] = v;
    pal[idx * 3 + 2] = v;
    idx++;
  }
  // 255: reserved transparent index
  pal[255 * 3] = 0;
  pal[255 * 3 + 1] = 0;
  pal[255 * 3 + 2] = 0;
  return pal;
}

const GLOBAL_PALETTE = buildGlobalPalette768();
const SHARED_LZW_TABLE = new Int32Array(4096 * 256);

function quantizePixelDithered(r, g, b, x, y) {
  const d = BAYER_4X4[y & 3][x & 3];
  const rc = Math.max(0, Math.min(255, r + d * 2));
  const gc = Math.max(0, Math.min(255, g + d * 2));
  const bc = Math.max(0, Math.min(255, b + d * 2));
  if (Math.abs(r - g) <= 4 && Math.abs(g - b) <= 4) {
    const gi = Math.round((gc * 16) / 255);
    if (gi <= 0) return 0;
    if (gi >= 16) return 239;
    return 239 + gi;
  }
  const ri = Math.round((rc * 5) / 255);
  const gi = Math.round((gc * 7) / 255);
  const bi = Math.round((bc * 4) / 255);
  return ri * 40 + gi * 5 + bi;
}

function lzwEncodeIndices(indices, outBytes) {
  const minCodeSize = 8;
  const clearCode = 256;
  const eoiCode = 257;
  outBytes.push(minCodeSize);

  const table = SHARED_LZW_TABLE;
  table.fill(-1);

  let codeSize = 9;
  let nextCode = 258;
  let bitBuf = 0;
  let bitCount = 0;
  const subBlock = new Uint8Array(255);
  let subLen = 0;

  const flushSubBlock = () => {
    if (subLen > 0) {
      outBytes.push(subLen);
      for (let i = 0; i < subLen; i++) outBytes.push(subBlock[i]);
      subLen = 0;
    }
  };

  const emitCode = (code) => {
    bitBuf |= code << bitCount;
    bitCount += codeSize;
    while (bitCount >= 8) {
      subBlock[subLen++] = bitBuf & 0xff;
      if (subLen === 255) flushSubBlock();
      bitBuf >>>= 8;
      bitCount -= 8;
    }
  };

  emitCode(clearCode);
  if (!indices.length) {
    emitCode(eoiCode);
    if (bitCount > 0) {
      subBlock[subLen++] = bitBuf & 0xff;
    }
    flushSubBlock();
    outBytes.push(0);
    return;
  }

  let prefix = indices[0];
  for (let i = 1; i < indices.length; i++) {
    const k = indices[i];
    const slot = (prefix << 8) | k;
    const hit = table[slot];
    if (hit !== -1) {
      prefix = hit;
    } else {
      emitCode(prefix);
      if (nextCode < 4096) {
        table[slot] = nextCode;
        if (nextCode === 1 << codeSize && codeSize < 12) {
          codeSize++;
        }
        nextCode++;
      } else {
        emitCode(clearCode);
        table.fill(-1);
        codeSize = 9;
        nextCode = 258;
      }
      prefix = k;
    }
  }

  emitCode(prefix);
  emitCode(eoiCode);
  if (bitCount > 0) {
    subBlock[subLen++] = bitBuf & 0xff;
  }
  flushSubBlock();
  outBytes.push(0);
}

export class Gif89aEncoder {
  constructor(width, height) {
    this.width = width;
    this.height = height;
    this.bytes = [];
    this.prevRgb = null;
    this.frameIdx = 0;
    this._writeHeader();
  }

  _writeU16(v) {
    this.bytes.push(v & 0xff, (v >> 8) & 0xff);
  }

  _writeHeader() {
    // GIF89a
    this.bytes.push(0x47, 0x49, 0x46, 0x38, 0x39, 0x61);
    this._writeU16(this.width);
    this._writeU16(this.height);
    this.bytes.push(0xf7, 0x00, 0x00);
    for (let i = 0; i < GLOBAL_PALETTE.length; i++) {
      this.bytes.push(GLOBAL_PALETTE[i]);
    }
    // NETSCAPE2.0 infinite loop
    this.bytes.push(
      0x21, 0xff, 0x0b,
      0x4e, 0x45, 0x54, 0x53, 0x43, 0x41, 0x50, 0x45, 0x32, 0x2e, 0x30,
      0x03, 0x01, 0x00, 0x00, 0x00
    );
  }

  addRgbaFrame(rgba, delayCs) {
    const w = this.width;
    const h = this.height;
    const total = w * h;
    const indices = new Uint8Array(total);
    const isFirst = this.frameIdx === 0 || !this.prevRgb;
    if (!this.prevRgb) {
      this.prevRgb = new Uint8Array(total * 3);
    }

    let p = 0;
    for (let y = 0; y < h; y++) {
      for (let x = 0; x < w; x++, p++) {
        const off4 = p * 4;
        const off3 = p * 3;
        const a = rgba[off4 + 3];
        const r = a < 128 ? 255 : rgba[off4];
        const g = a < 128 ? 255 : rgba[off4 + 1];
        const b = a < 128 ? 255 : rgba[off4 + 2];

        if (
          !isFirst &&
          Math.abs(r - this.prevRgb[off3]) <= 5 &&
          Math.abs(g - this.prevRgb[off3 + 1]) <= 5 &&
          Math.abs(b - this.prevRgb[off3 + 2]) <= 5
        ) {
          indices[p] = 255;
        } else {
          const q = quantizePixelDithered(r, g, b, x, y);
          indices[p] = q;
          this.prevRgb[off3] = GLOBAL_PALETTE[q * 3];
          this.prevRgb[off3 + 1] = GLOBAL_PALETTE[q * 3 + 1];
          this.prevRgb[off3 + 2] = GLOBAL_PALETTE[q * 3 + 2];
        }
      }
    }

    // Graphic Control Extension (disposal=1 keep canvas, transparent=255 after frame 0)
    const gcePacked = isFirst ? 0x04 : 0x05;
    const effDelay = Math.max(2, Math.min(65535, Math.round(delayCs)));
    this.bytes.push(0x21, 0xf9, 0x04, gcePacked);
    this._writeU16(effDelay);
    this.bytes.push(255, 0x00);

    // Image Descriptor
    this.bytes.push(0x2c);
    this._writeU16(0);
    this._writeU16(0);
    this._writeU16(w);
    this._writeU16(h);
    this.bytes.push(0x00);

    lzwEncodeIndices(indices, this.bytes);
    this.frameIdx++;
  }

  finish() {
    this.bytes.push(0x3b);
    return new Uint8Array(this.bytes);
  }
}

function uint8ToBase64DataUrl(u8, mime = 'image/gif') {
  return new Promise((resolve, reject) => {
    const blob = new Blob([u8], { type: mime });
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ''));
    reader.onerror = () => reject(new Error('动图编码失败'));
    reader.readAsDataURL(blob);
  });
}

function seekVideoTo(video, timeSec) {
  if (timeSec === 0 && video.currentTime === 0 && video.readyState >= 2) {
    return Promise.resolve();
  }
  return new Promise((resolve, reject) => {
    let settled = false;
    const done = () => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      video.removeEventListener('seeked', done);
      video.removeEventListener('error', onErr);
      resolve();
    };
    const onErr = () => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      video.removeEventListener('seeked', done);
      video.removeEventListener('error', onErr);
      reject(new Error('视频解码失败'));
    };
    const timer = setTimeout(done, 2500);
    video.addEventListener('seeked', done, { once: true });
    video.addEventListener('error', onErr, { once: true });
    try {
      video.currentTime = timeSec;
    } catch (err) {
      onErr(err);
    }
  });
}

export async function convertVideoFileToGifDataUrl(file) {
  if (!file) throw new Error('无法读取视频');
  const objUrl = URL.createObjectURL(file);
  const video = document.createElement('video');
  video.muted = true;
  video.playsInline = true;
  video.preload = 'auto';

  try {
    await new Promise((resolve, reject) => {
      let settled = false;
      const timer = setTimeout(() => {
        if (settled) return;
        settled = true;
        cleanup();
        reject(new Error('无法读取视频'));
      }, 6000);
      const onLoaded = () => {
        if (settled) return;
        settled = true;
        cleanup();
        resolve();
      };
      const onErr = () => {
        if (settled) return;
        settled = true;
        cleanup();
        reject(new Error('无法读取视频'));
      };
      const cleanup = () => {
        clearTimeout(timer);
        video.removeEventListener('loadeddata', onLoaded);
        video.removeEventListener('error', onErr);
      };
      video.addEventListener('loadeddata', onLoaded, { once: true });
      video.addEventListener('error', onErr, { once: true });
      video.src = objUrl;
      video.load();
    });

    let duration = Number(video.duration);
    if (!Number.isFinite(duration) || duration <= 0) {
      await seekVideoTo(video, 1e6);
      duration = Number(video.duration);
      await seekVideoTo(video, 0);
    }

    const plan = computeAdaptiveGifPlan(video.videoWidth, video.videoHeight, duration);
    const canvas = document.createElement('canvas');
    canvas.width = plan.outW;
    canvas.height = plan.outH;
    const g = canvas.getContext('2d', { willReadFrequently: true });
    const encoder = new Gif89aEncoder(plan.outW, plan.outH);

    for (let i = 0; i < plan.frameCount; i++) {
      const targetT = Math.min(Math.max(0, duration - 0.02), i * plan.stepSec);
      await seekVideoTo(video, targetT);
      g.clearRect(0, 0, plan.outW, plan.outH);
      g.drawImage(video, 0, 0, plan.outW, plan.outH);
      const imgData = g.getImageData(0, 0, plan.outW, plan.outH);
      encoder.addRgbaFrame(imgData.data, plan.delayCs);
      if ((i & 3) === 3) {
        await new Promise((r) => setTimeout(r, 0));
      }
    }

    const gifBytes = encoder.finish();
    return await uint8ToBase64DataUrl(gifBytes, 'image/gif');
  } finally {
    try {
      video.pause();
      video.removeAttribute('src');
      video.load();
    } catch {}
    URL.revokeObjectURL(objUrl);
  }
}
