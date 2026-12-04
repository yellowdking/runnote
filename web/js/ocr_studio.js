const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
let studioEpoch = 0;
if (typeof window !== 'undefined') {
 window.addEventListener('runnote:close-modals', () => {
  studioEpoch++;
 });
 window.addEventListener('runnote:note-switched', () => {
  studioEpoch++;
 });
}
function escapeHtml(str = '') {
 return String(str)
  .replace(/&/g, '&amp;')
  .replace(/</g, '&lt;')
  .replace(/>/g, '&gt;')
  .replace(/"/g, '&quot;');
}
export function defaultInsetQuad() {
 return [
  { x: 0.06, y: 0.06 },
  { x: 0.94, y: 0.06 },
  { x: 0.94, y: 0.94 },
  { x: 0.06, y: 0.94 },
 ];
}
export function orderQuadClockwise(pts) {
 const cx = (pts[0].x + pts[1].x + pts[2].x + pts[3].x) * 0.25;
 const cy = (pts[0].y + pts[1].y + pts[2].y + pts[3].y) * 0.25;
 const sorted = [...pts].sort((a, b) => Math.atan2(a.y - cy, a.x - cx) - Math.atan2(b.y - cy, b.x - cx));
 let tlIdx = 0;
 let bestSum = Infinity;
 for (let i = 0; i < 4; i++) {
  const s = sorted[i].x + sorted[i].y;
  if (s < bestSum) {
   bestSum = s;
   tlIdx = i;
  }
 }
 return [sorted[tlIdx], sorted[(tlIdx + 1) % 4], sorted[(tlIdx + 2) % 4], sorted[(tlIdx + 3) % 4]];
}
export function ensureClockwiseQuad(pts) {
 let signed = 0;
 for (let i = 0; i < 4; i++) {
  const a = pts[i];
  const b = pts[(i + 1) % 4];
  signed += a.x * b.y - b.x * a.y;
 }
 return signed >= 0 ? pts.map((p) => ({ ...p })) : [pts[0], pts[3], pts[2], pts[1]].map((p) => ({ ...p }));
}
export function isQuadConvex(pts, minDeg = 22, maxDeg = 164) {
 if (!Array.isArray(pts) || pts.length !== 4) return false;
 let sign = 0;
 for (let i = 0; i < 4; i++) {
  const p0 = pts[i];
  const p1 = pts[(i + 1) % 4];
  const p2 = pts[(i + 2) % 4];
  const vx1 = p1.x - p0.x;
  const vy1 = p1.y - p0.y;
  const vx2 = p2.x - p1.x;
  const vy2 = p2.y - p1.y;
  const l1 = Math.hypot(vx1, vy1);
  const l2 = Math.hypot(vx2, vy2);
  if (l1 < 0.02 || l2 < 0.02) return false;
  const cross = vx1 * vy2 - vy1 * vx2;
  if (Math.abs(cross) < 1e-6) return false;
  const curSign = cross > 0 ? 1 : -1;
  if (sign === 0) sign = curSign;
  else if (sign !== curSign) return false;
  const cosA = clamp((-vx1 * vx2 - vy1 * vy2) / (l1 * l2), -1, 1);
  const deg = (Math.acos(cosA) * 180) / Math.PI;
  if (deg < minDeg || deg > maxDeg) return false;
 }
 return true;
}
export function quadAreaNormalized(pts) {
 let s = 0;
 for (let i = 0; i < 4; i++) {
  const a = pts[i];
  const b = pts[(i + 1) % 4];
  s += a.x * b.y - b.x * a.y;
 }
 return Math.abs(s) * 0.5;
}
export function computeHeckbertHomography(quadPx) {
 const [p0, p1, p2, p3] = quadPx;
 const dx1 = p1.x - p2.x;
 const dx2 = p3.x - p2.x;
 const sx = p0.x - p1.x + p2.x - p3.x;
 const dy1 = p1.y - p2.y;
 const dy2 = p3.y - p2.y;
 const sy = p0.y - p1.y + p2.y - p3.y;
 const det = dx1 * dy2 - dx2 * dy1;
 let g = 0;
 let h = 0;
 if (Math.abs(det) >= 1e-9) {
  g = (sx * dy2 - sy * dx2) / det;
  h = (dx1 * sy - dy1 * sx) / det;
 }
 return {
  a: p1.x - p0.x + g * p1.x,
  b: p3.x - p0.x + h * p3.x,
  c: p0.x,
  d: p1.y - p0.y + g * p1.y,
  e: p3.y - p0.y + h * p3.y,
  f: p0.y,
  g,
  h,
 };
}
export function evalHomography(H, u, v) {
 const w = H.g * u + H.h * v + 1;
 return {
  x: (H.a * u + H.b * v + H.c) / w,
  y: (H.d * u + H.e * v + H.f) / w,
 };
}
export function recoverPhysicalAspectRatio(quadPx, imgW, imgH, preset = 'auto') {
 const [p0, p1, p2, p3] = quadPx;
 const topW = Math.hypot(p1.x - p0.x, p1.y - p0.y);
 const botW = Math.hypot(p2.x - p3.x, p2.y - p3.y);
 const leftH = Math.hypot(p3.x - p0.x, p3.y - p0.y);
 const rightH = Math.hypot(p2.x - p1.x, p2.y - p1.y);
 const euclid = Math.max(topW + botW, 1) / Math.max(leftH + rightH, 1);
 if (preset === '16:9') return 16 / 9;
 if (preset === '4:3') return 4 / 3;
 if (preset === 'a4') return euclid < 1 ? Math.SQRT1_2 : Math.SQRT2;
 const cx = imgW * 0.5;
 const cy = imgH * 0.5;
 const m1 = [p0.x - cx, p0.y - cy, 1];
 const m2 = [p1.x - cx, p1.y - cy, 1];
 const m3 = [p3.x - cx, p3.y - cy, 1];
 const m4 = [p2.x - cx, p2.y - cy, 1];
 const cross = (u, v) => [
  u[1] * v[2] - u[2] * v[1],
  u[2] * v[0] - u[0] * v[2],
  u[0] * v[1] - u[1] * v[0],
 ];
 const dot = (u, v) => u[0] * v[0] + u[1] * v[1] + u[2] * v[2];
 const den2 = dot(cross(m2, m4), m3);
 const den3 = dot(cross(m3, m4), m2);
 if (Math.abs(den2) < 1e-8 || Math.abs(den3) < 1e-8) return clamp(euclid, 0.2, 6.0);
 const k2 = dot(cross(m1, m4), m3) / den2;
 const k3 = dot(cross(m1, m4), m2) / den3;
 if (k2 <= 0.05 || k3 <= 0.05) return clamp(euclid, 0.2, 6.0);
 const n2 = [k2 * m2[0] - m1[0], k2 * m2[1] - m1[1], k2 * m2[2] - m1[2]];
 const n3 = [k3 * m3[0] - m1[0], k3 * m3[1] - m1[1], k3 * m3[2] - m1[2]];
 const diag = Math.hypot(imgW, imgH);
 const f0 = 0.78 * Math.max(imgW, imgH);
 let fSq = f0 * f0;
 if (Math.abs(n2[2] * n3[2]) > 1e-6) {
  const fCandSq = -(n2[0] * n3[0] + n2[1] * n3[1]) / (n2[2] * n3[2]);
  if (fCandSq > 0) {
   const fCand = Math.sqrt(fCandSq);
   if (fCand >= 0.45 * diag && fCand <= 2.8 * diag) fSq = fCandSq;
  }
 }
 const num = n2[0] * n2[0] + n2[1] * n2[1] + fSq * n2[2] * n2[2];
 const den = n3[0] * n3[0] + n3[1] * n3[1] + fSq * n3[2] * n3[2];
 if (num <= 1e-8 || den <= 1e-8) return clamp(euclid, 0.2, 6.0);
 const ratio = Math.sqrt(num / den);
 return Number.isFinite(ratio) ? clamp(ratio, 0.2, 6.0) : clamp(euclid, 0.2, 6.0);
}
function intersectLines(l1, l2) {
 const det = l1.a * l2.b - l2.a * l1.b;
 if (Math.abs(det) < 1e-7) return null;
 return {
  x: (l1.b * l2.c - l2.b * l1.c) / det,
  y: (l2.a * l1.c - l1.a * l2.c) / det,
 };
}
function fitTlsLine(pts) {
 if (pts.length < 6) return null;
 let mx = 0;
 let my = 0;
 let sw = 0;
 for (const p of pts) {
  mx += p.x * p.w;
  my += p.y * p.w;
  sw += p.w;
 }
 if (sw <= 0) return null;
 mx /= sw;
 my /= sw;
 let sxx = 0;
 let syy = 0;
 let sxy = 0;
 for (const p of pts) {
  const dx = p.x - mx;
  const dy = p.y - my;
  sxx += p.w * dx * dx;
  syy += p.w * dy * dy;
  sxy += p.w * dx * dy;
 }
 const theta = 0.5 * Math.atan2(2 * sxy, sxx - syy);
 const a = -Math.sin(theta);
 const b = Math.cos(theta);
 const c = -(a * mx + b * my);
 return { a, b, c };
}
export function detectDocumentQuad(imgEl) {
 try {
  const nw = imgEl.naturalWidth || imgEl.width;
  const nh = imgEl.naturalHeight || imgEl.height;
  if (!nw || !nh) return defaultInsetQuad();
  const scale = Math.min(1, 320 / Math.max(nw, nh));
  const w = Math.max(32, Math.round(nw * scale));
  const h = Math.max(32, Math.round(nh * scale));
  const cvs = document.createElement('canvas');
  cvs.width = w;
  cvs.height = h;
  const ctx = cvs.getContext('2d', { willReadFrequently: true });
  ctx.drawImage(imgEl, 0, 0, w, h);
  const rgba = ctx.getImageData(0, 0, w, h).data;
  cvs.width = 0;
  cvs.height = 0;
  const luma = new Float32Array(w * h);
  for (let i = 0, p = 0; i < luma.length; i++, p += 4) {
   luma[i] = 0.299 * rgba[p] + 0.587 * rgba[p + 1] + 0.114 * rgba[p + 2];
  }
  const blur = new Float32Array(w * h);
  for (let y = 1; y < h - 1; y++) {
   for (let x = 1; x < w - 1; x++) {
    const idx = y * w + x;
    blur[idx] =
     (luma[idx - w - 1] + 2 * luma[idx - w] + luma[idx - w + 1] +
      2 * luma[idx - 1] + 4 * luma[idx] + 2 * luma[idx + 1] +
      luma[idx + w - 1] + 2 * luma[idx + w] + luma[idx + w + 1]) / 16;
   }
  }
  const gxArr = new Float32Array(w * h);
  const gyArr = new Float32Array(w * h);
  const magArr = new Float32Array(w * h);
  const mags = [];
  for (let y = 2; y < h - 2; y++) {
   for (let x = 2; x < w - 2; x++) {
    const idx = y * w + x;
    const gx =
     -blur[idx - w - 1] + blur[idx - w + 1] -
     2 * blur[idx - 1] + 2 * blur[idx + 1] -
     blur[idx + w - 1] + blur[idx + w + 1];
    const gy =
     -blur[idx - w - 1] - 2 * blur[idx - w] - blur[idx - w + 1] +
     blur[idx + w - 1] + 2 * blur[idx + w] + blur[idx + w + 1];
    const m = Math.hypot(gx, gy);
    gxArr[idx] = gx;
    gyArr[idx] = gy;
    magArr[idx] = m;
    mags.push(m);
   }
  }
  mags.sort((a, b) => a - b);
  const magThresh = Math.max(24, mags[Math.floor(mags.length * 0.91)] || 36);
  const candidates = [];
  for (const pol of [1, -1]) {
   const topPts = [];
   const botPts = [];
   const leftPts = [];
   const rightPts = [];
   for (let x = Math.floor(w * 0.08); x < Math.ceil(w * 0.92); x += 2) {
    for (let y = 3; y < Math.floor(h * 0.46); y++) {
     const idx = y * w + x;
     if (magArr[idx] >= magThresh && gyArr[idx] * pol > Math.abs(gxArr[idx]) * 0.7) {
      topPts.push({ x, y, w: magArr[idx] });
      break;
     }
    }
    for (let y = h - 4; y > Math.ceil(h * 0.54); y--) {
     const idx = y * w + x;
     if (magArr[idx] >= magThresh && -gyArr[idx] * pol > Math.abs(gxArr[idx]) * 0.7) {
      botPts.push({ x, y, w: magArr[idx] });
      break;
     }
    }
   }
   for (let y = Math.floor(h * 0.08); y < Math.ceil(h * 0.92); y += 2) {
    for (let x = 3; x < Math.floor(w * 0.46); x++) {
     const idx = y * w + x;
     if (magArr[idx] >= magThresh && gxArr[idx] * pol > Math.abs(gyArr[idx]) * 0.7) {
      leftPts.push({ x, y, w: magArr[idx] });
      break;
     }
    }
    for (let x = w - 4; x > Math.ceil(w * 0.54); x--) {
     const idx = y * w + x;
     if (magArr[idx] >= magThresh && -gxArr[idx] * pol > Math.abs(gyArr[idx]) * 0.7) {
      rightPts.push({ x, y, w: magArr[idx] });
      break;
     }
    }
   }
   const lT = fitTlsLine(topPts);
   const lB = fitTlsLine(botPts);
   const lL = fitTlsLine(leftPts);
   const lR = fitTlsLine(rightPts);
   if (lT && lB && lL && lR) {
    const tl = intersectLines(lT, lL);
    const tr = intersectLines(lT, lR);
    const br = intersectLines(lB, lR);
    const bl = intersectLines(lB, lL);
    if (tl && tr && br && bl) {
     const norm = orderQuadClockwise([
      { x: tl.x / w, y: tl.y / h },
      { x: tr.x / w, y: tr.y / h },
      { x: br.x / w, y: br.y / h },
      { x: bl.x / w, y: bl.y / h },
     ]);
     candidates.push(norm);
    }
   }
  }
  const hist = new Int32Array(256);
  for (let i = 0; i < blur.length; i++) hist[clamp(Math.round(blur[i]), 0, 255)]++;
  let sumAll = 0;
  for (let t = 0; t < 256; t++) sumAll += t * hist[t];
  let sumB = 0;
  let wB = 0;
  let maxVar = -1;
  let otsu = 128;
  const totalPx = blur.length;
  for (let t = 0; t < 256; t++) {
   wB += hist[t];
   if (wB === 0) continue;
   const wF = totalPx - wB;
   if (wF === 0) break;
   sumB += t * hist[t];
   const mB = sumB / wB;
   const mF = (sumAll - sumB) / wF;
   const between = wB * wF * (mB - mF) * (mB - mF);
   if (between > maxVar) {
    maxVar = between;
    otsu = t;
   }
  }
  for (const brightFg of [true, false]) {
   let cTL = null, cTR = null, cBR = null, cBL = null;
   let vTL = Infinity, vTR = -Infinity, vBR = -Infinity, vBL = Infinity;
   let fgCount = 0;
   for (let y = 3; y < h - 3; y++) {
    for (let x = 3; x < w - 3; x++) {
     const v = blur[y * w + x];
     const isFg = brightFg ? v > otsu + 8 : v < otsu - 8;
     if (!isFg) continue;
     fgCount++;
     if (x + y < vTL) { vTL = x + y; cTL = { x: x / w, y: y / h }; }
     if (x - y > vTR) { vTR = x - y; cTR = { x: x / w, y: y / h }; }
     if (x + y > vBR) { vBR = x + y; cBR = { x: x / w, y: y / h }; }
     if (x - y < vBL) { vBL = x - y; cBL = { x: x / w, y: y / h }; }
    }
   }
   const ratioFg = fgCount / totalPx;
   if (cTL && cTR && cBR && cBL && ratioFg >= 0.12 && ratioFg <= 0.88) {
    candidates.push(orderQuadClockwise([cTL, cTR, cBR, cBL]));
   }
  }
  let bestQuad = null;
  let bestScore = 0;
  for (const q of candidates) {
   if (!q.every((p) => p.x >= -0.02 && p.x <= 1.02 && p.y >= -0.02 && p.y <= 1.02)) continue;
   const clamped = q.map((p) => ({ x: clamp(p.x, 0.01, 0.99), y: clamp(p.y, 0.01, 0.99) }));
   if (!isQuadConvex(clamped, 36, 144)) continue;
   const area = quadAreaNormalized(clamped);
   if (area < 0.12 || area > 0.94) continue;
   let edgeSum = 0;
   let samples = 0;
   for (let e = 0; e < 4; e++) {
    const a = clamped[e];
    const b = clamped[(e + 1) % 4];
    for (let s = 1; s < 24; s++) {
     const t = s / 24;
     const sx = clamp(Math.round((a.x + (b.x - a.x) * t) * w), 1, w - 2);
     const sy = clamp(Math.round((a.y + (b.y - a.y) * t) * h), 1, h - 2);
     edgeSum += magArr[sy * w + sx];
     samples++;
    }
   }
   const meanEdge = samples ? edgeSum / samples : 0;
   const score = meanEdge * (0.65 + 0.35 * Math.sqrt(area));
   if (score > bestScore && meanEdge >= magThresh * 0.48) {
    bestScore = score;
    bestQuad = clamped;
   }
  }
  return bestQuad || defaultInsetQuad();
 } catch {
  return defaultInsetQuad();
 }
}
function applyContinuousEnhancement(ctx2d, w, h) {
 const imgData = ctx2d.getImageData(0, 0, w, h);
 const d = imgData.data;
 const sw = Math.max(8, Math.round(w / 16));
 const sh = Math.max(8, Math.round(h / 16));
 const bg = new Float32Array(sw * sh);
 const samples = [];
 for (let sy = 0; sy < sh; sy++) {
  const py = Math.min(h - 1, Math.round(((sy + 0.5) * h) / sh));
  for (let sx = 0; sx < sw; sx++) {
   const px = Math.min(w - 1, Math.round(((sx + 0.5) * w) / sw));
   const off = (py * w + px) * 4;
   const yVal = 0.299 * d[off] + 0.587 * d[off + 1] + 0.114 * d[off + 2];
   bg[sy * sw + sx] = yVal;
   samples.push(yVal);
  }
 }
 const bgBlur = new Float32Array(sw * sh);
 for (let sy = 0; sy < sh; sy++) {
  for (let sx = 0; sx < sw; sx++) {
   let acc = 0;
   let cnt = 0;
   for (let dy = -2; dy <= 2; dy++) {
    const ny = sy + dy;
    if (ny < 0 || ny >= sh) continue;
    for (let dx = -2; dx <= 2; dx++) {
     const nx = sx + dx;
     if (nx < 0 || nx >= sw) continue;
     acc += bg[ny * sw + nx];
     cnt++;
    }
   }
   bgBlur[sy * sw + sx] = acc / Math.max(1, cnt);
  }
 }
 samples.sort((a, b) => a - b);
 const medBg = samples[samples.length >> 1] ?? 160;
 const isDarkBoard = medBg < 125;
 for (let y = 0; y < h; y++) {
  const by = clamp(Math.floor((y * sh) / h), 0, sh - 1);
  for (let x = 0; x < w; x++) {
   const bx = clamp(Math.floor((x * sw) / w), 0, sw - 1);
   const localBg = bgBlur[by * sw + bx];
   const off = (y * w + x) * 4;
   const r = d[off];
   const g = d[off + 1];
   const b = d[off + 2];
   if (!isDarkBoard) {
    const denom = Math.max(38, localBg);
    const gain = 244 / denom;
    d[off] = clamp(Math.round(((r * gain - 128) * 1.12) + 128), 0, 255);
    d[off + 1] = clamp(Math.round(((g * gain - 128) * 1.12) + 128), 0, 255);
    d[off + 2] = clamp(Math.round(((b * gain - 128) * 1.12) + 128), 0, 255);
   } else {
    let lum = 0.299 * r + 0.587 * g + 0.114 * b;
    if (lum > 242 && localBg > 170) lum = localBg;
    const delta = clamp((lum - localBg) * 1.45, -180, 220);
    const outY = clamp(Math.round(245 - Math.max(0, delta) * 1.25 + Math.min(0, delta) * 0.25), 18, 252);
    d[off] = outY;
    d[off + 1] = outY;
    d[off + 2] = outY;
   }
  }
 }
 ctx2d.putImageData(imgData, 0, 0);
}
function warpWebGLTo2d(srcCanvas, ctxOut, H) {
 const glCanvas = document.createElement('canvas');
 glCanvas.width = ctxOut.canvas.width;
 glCanvas.height = ctxOut.canvas.height;
 const gl = glCanvas.getContext('webgl', { preserveDrawingBuffer: true, antialias: false });
 if (!gl || gl.isContextLost()) return false;
 let vs = null, fs = null, prog = null, buf = null, tex = null;
 try {
  const maxTex = gl.getParameter(gl.MAX_TEXTURE_SIZE) || 2048;
  if (
   srcCanvas.width > maxTex ||
   srcCanvas.height > maxTex ||
   glCanvas.width > maxTex ||
   glCanvas.height > maxTex
  ) {
   return false;
  }
  const vsSrc = `attribute vec2 a_pos;varying vec2 v_uv;void main(){v_uv=vec2(a_pos.x*0.5+0.5,0.5-a_pos.y*0.5);gl_Position=vec4(a_pos,0.0,1.0);}`;
  const fsSrc = `precision highp float;varying vec2 v_uv;uniform sampler2D u_tex;uniform vec2 u_srcSize;uniform vec3 u_hx;uniform vec3 u_hy;uniform vec2 u_hw;void main(){float w=u_hw.x*v_uv.x+u_hw.y*v_uv.y+1.0;float sx=(u_hx.x*v_uv.x+u_hx.y*v_uv.y+u_hx.z)/w;float sy=(u_hy.x*v_uv.x+u_hy.y*v_uv.y+u_hy.z)/w;gl_FragColor=texture2D(u_tex,vec2(sx/u_srcSize.x,sy/u_srcSize.y));}`;
  const compile = (type, src) => {
   const s = gl.createShader(type);
   gl.shaderSource(s, src);
   gl.compileShader(s);
   if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) {
    gl.deleteShader(s);
    return null;
   }
   return s;
  };
  vs = compile(gl.VERTEX_SHADER, vsSrc);
  fs = compile(gl.FRAGMENT_SHADER, fsSrc);
  if (!vs || !fs) return false;
  prog = gl.createProgram();
  gl.attachShader(prog, vs);
  gl.attachShader(prog, fs);
  gl.linkProgram(prog);
  if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) return false;
  gl.useProgram(prog);
  buf = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, buf);
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
  const aPos = gl.getAttribLocation(prog, 'a_pos');
  gl.enableVertexAttribArray(aPos);
  gl.vertexAttribPointer(aPos, 2, gl.FLOAT, false, 0, 0);
  tex = gl.createTexture();
  gl.bindTexture(gl.TEXTURE_2D, tex);
  gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, srcCanvas);
  gl.uniform2f(gl.getUniformLocation(prog, 'u_srcSize'), srcCanvas.width, srcCanvas.height);
  gl.uniform3f(gl.getUniformLocation(prog, 'u_hx'), H.a, H.b, H.c);
  gl.uniform3f(gl.getUniformLocation(prog, 'u_hy'), H.d, H.e, H.f);
  gl.uniform2f(gl.getUniformLocation(prog, 'u_hw'), H.g, H.h);
  gl.viewport(0, 0, glCanvas.width, glCanvas.height);
  gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
  gl.finish();
  if (gl.isContextLost() || gl.getError() !== gl.NO_ERROR) return false;
  ctxOut.drawImage(glCanvas, 0, 0);
  return true;
 } finally {
  if (tex) gl.deleteTexture(tex);
  if (buf) gl.deleteBuffer(buf);
  if (prog) gl.deleteProgram(prog);
  if (vs) gl.deleteShader(vs);
  if (fs) gl.deleteShader(fs);
  gl.getExtension('WEBGL_lose_context')?.loseContext();
 }
}
function warpCpuBilinear(srcCanvas, ctxOut, outW, outH, H) {
 const sw = srcCanvas.width;
 const sh = srcCanvas.height;
 const srcData = srcCanvas.getContext('2d', { willReadFrequently: true }).getImageData(0, 0, sw, sh).data;
 const outImg = ctxOut.createImageData(outW, outH);
 const dst = outImg.data;
 const invW = 1 / outW;
 const invH = 1 / outH;
 const stepX_num = H.a * invW;
 const stepY_num = H.d * invW;
 const stepW_den = H.g * invW;
 let dstOff = 0;
 for (let j = 0; j < outH; j++) {
  const v = (j + 0.5) * invH;
  let xNum = H.a * (0.5 * invW) + H.b * v + H.c;
  let yNum = H.d * (0.5 * invW) + H.e * v + H.f;
  let wDen = H.g * (0.5 * invW) + H.h * v + 1.0;
  for (let i = 0; i < outW; i++) {
   const sx = clamp(xNum / wDen - 0.5, 0, sw - 1.001);
   const sy = clamp(yNum / wDen - 0.5, 0, sh - 1.001);
   const x0 = sx | 0;
   const y0 = sy | 0;
   const fx = sx - x0;
   const fy = sy - y0;
   const w00 = (1 - fx) * (1 - fy);
   const w10 = fx * (1 - fy);
   const w01 = (1 - fx) * fy;
   const w11 = fx * fy;
   const o00 = (y0 * sw + x0) * 4;
   const o10 = o00 + 4;
   const o01 = o00 + sw * 4;
   const o11 = o01 + 4;
   dst[dstOff] = srcData[o00] * w00 + srcData[o10] * w10 + srcData[o01] * w01 + srcData[o11] * w11;
   dst[dstOff + 1] = srcData[o00 + 1] * w00 + srcData[o10 + 1] * w10 + srcData[o01 + 1] * w01 + srcData[o11 + 1] * w11;
   dst[dstOff + 2] = srcData[o00 + 2] * w00 + srcData[o10 + 2] * w10 + srcData[o01 + 2] * w01 + srcData[o11 + 2] * w11;
   dst[dstOff + 3] = 255;
   dstOff += 4;
   xNum += stepX_num;
   yNum += stepY_num;
   wDen += stepW_den;
  }
 }
 ctxOut.putImageData(outImg, 0, 0);
}
function renderRotatedCanvas(imgEl, maxEdge, quarterTurns) {
 const rawW = imgEl.naturalWidth || imgEl.width;
 const rawH = imgEl.naturalHeight || imgEl.height;
 const scale = Math.min(1, maxEdge / Math.max(rawW, rawH, 1));
 const bw = Math.max(16, Math.round(rawW * scale));
 const bh = Math.max(16, Math.round(rawH * scale));
 const t = ((quarterTurns % 4) + 4) % 4;
 const cvs = document.createElement('canvas');
 cvs.width = t % 2 === 1 ? bh : bw;
 cvs.height = t % 2 === 1 ? bw : bh;
 const c = cvs.getContext('2d');
 c.save();
 if (t === 1) { c.translate(bh, 0); c.rotate(Math.PI * 0.5); }
 else if (t === 2) { c.translate(bw, bh); c.rotate(Math.PI); }
 else if (t === 3) { c.translate(0, bw); c.rotate(-Math.PI * 0.5); }
 c.drawImage(imgEl, 0, 0, bw, bh);
 c.restore();
 return { canvas: cvs, scale };
}
export function warpPerspectiveToDataUrl(
 imgEl,
 normQuad,
 { quarterTurns = 0, aspectPreset = 'auto', enhance = false, maxOutputEdge = 3808 } = {}
) {
 const { canvas: srcCanvas, scale: capScale } = renderRotatedCanvas(imgEl, 4096, quarterTurns);
 const sw = srcCanvas.width;
 const sh = srcCanvas.height;
 const quadPx = normQuad.map((p) => ({ x: p.x * sw, y: p.y * sh }));
 const ratio = recoverPhysicalAspectRatio(quadPx, sw, sh, aspectPreset);
 const maxQuadEdge =
  Math.max(
   Math.hypot(quadPx[1].x - quadPx[0].x, quadPx[1].y - quadPx[0].y),
   Math.hypot(quadPx[2].x - quadPx[3].x, quadPx[2].y - quadPx[3].y),
   Math.hypot(quadPx[3].x - quadPx[0].x, quadPx[3].y - quadPx[0].y),
   Math.hypot(quadPx[2].x - quadPx[1].x, quadPx[2].y - quadPx[1].y)
  ) / capScale;
 const longEdge = clamp(Math.round(maxQuadEdge), 960, maxOutputEdge);
 const outW = ratio >= 1 ? longEdge : Math.max(120, Math.round(longEdge * ratio));
 const outH = ratio >= 1 ? Math.max(120, Math.round(longEdge / ratio)) : longEdge;
 const H = computeHeckbertHomography(quadPx);
 const finalCanvas = document.createElement('canvas');
 finalCanvas.width = outW;
 finalCanvas.height = outH;
 const fctx = finalCanvas.getContext('2d', { willReadFrequently: enhance });
 if (!warpWebGLTo2d(srcCanvas, fctx, H)) warpCpuBilinear(srcCanvas, fctx, outW, outH, H);
 if (enhance) applyContinuousEnhancement(fctx, outW, outH);
 try {
  return finalCanvas.toDataURL('image/jpeg', 0.9);
 } finally {
  srcCanvas.width = 0;
  srcCanvas.height = 0;
  finalCanvas.width = 0;
  finalCanvas.height = 0;
 }
}
function loadImageElement(dataUrl) {
 return new Promise((resolve, reject) => {
  const img = new Image();
  img.onload = () => resolve(img);
  img.onerror = () => reject(new Error('图片加载失败'));
  img.src = dataUrl;
 });
}
export async function openPerspectiveCropModal({
 dataUrl,
 canReplaceAsset = false,
 onConfirm,
 onNotify,
} = {}) {
 if (!dataUrl) return;
 const openEpoch = studioEpoch;
 let baseImg;
 try {
  baseImg = await loadImageElement(dataUrl);
 } catch {
  onNotify?.('图片读取失败', 'error');
  return;
 }
 if (openEpoch !== studioEpoch) return;
 let quarterTurns = 0;
 let aspectPreset = 'auto';
 let enhance = false;
 let replaceOriginal = false;
 let hasManualEdit = false;
 let isClosed = false;
 let quad = defaultInsetQuad();
 let stageImgCanvas = document.createElement('canvas');
 const rebuildStagePreview = (runAutoDetect = true) => {
  if (stageImgCanvas) {
   stageImgCanvas.width = 0;
   stageImgCanvas.height = 0;
  }
  stageImgCanvas = renderRotatedCanvas(baseImg, 1600, quarterTurns).canvas;
  if (runAutoDetect) quad = detectDocumentQuad(stageImgCanvas);
 };
 rebuildStagePreview(true);
 const backdrop = document.createElement('div');
 backdrop.className = 'ocr-studio-backdrop';
 backdrop.innerHTML = `<div class="ocr-crop-dialog"><div class="ocr-crop-topbar"><button type="button" class="btn btn-soft btn-sm ocr-dark-btn" data-crop-act="cancel">取消</button><span class="ocr-crop-title">区域矫正</span><div style="display:flex;align-items:center;gap:6px;"><button type="button" class="btn btn-soft btn-sm ocr-dark-btn" data-crop-act="rotate">旋转</button><button type="button" class="btn btn-soft btn-sm ocr-dark-btn" data-crop-act="enhance">增强</button></div></div><div class="ocr-crop-stage" data-crop-stage><div class="ocr-crop-canvas-box" data-crop-box><img class="ocr-crop-img" data-crop-img alt="" draggable="false" /><svg class="ocr-crop-svg" data-crop-svg viewBox="0 0 1000 1000" preserveAspectRatio="none"><path class="ocr-crop-dim" data-crop-dim fill-rule="evenodd"></path><g class="ocr-crop-grid" data-crop-grid></g><polygon class="ocr-crop-poly" data-crop-poly></polygon></svg><div class="ocr-crop-handles" data-crop-handles></div><canvas class="ocr-crop-loupe hidden" data-crop-loupe width="112" height="112"></canvas></div></div><div class="ocr-crop-aspect-bar"><div class="ocr-fmt-tabs ocr-dark-tabs"><button type="button" class="ocr-fmt-btn active" data-aspect="auto">自动</button><button type="button" class="ocr-fmt-btn" data-aspect="16:9">16:9</button><button type="button" class="ocr-fmt-btn" data-aspect="4:3">4:3</button><button type="button" class="ocr-fmt-btn" data-aspect="a4">A4</button></div></div><div class="ocr-crop-bottombar"><div style="display:flex;align-items:center;gap:8px;"><button type="button" class="btn btn-soft btn-sm ocr-dark-btn" data-crop-act="reset">重置</button><button type="button" class="btn btn-soft btn-sm ocr-dark-btn" data-crop-act="full">铺满</button></div><div style="display:flex;align-items:center;gap:12px;">${canReplaceAsset ? `<label class="ocr-crop-chk"><input type="checkbox" data-crop-replace /><span>替换原图</span></label>` : ''}<button type="button" class="btn btn-primary btn-sm" data-crop-act="confirm">确认</button></div></div></div>`;
 document.body.appendChild(backdrop);
 const stageEl = backdrop.querySelector('[data-crop-stage]');
 const boxEl = backdrop.querySelector('[data-crop-box]');
 const imgView = backdrop.querySelector('[data-crop-img]');
 const dimPath = backdrop.querySelector('[data-crop-dim]');
 const gridGroup = backdrop.querySelector('[data-crop-grid]');
 const polyEl = backdrop.querySelector('[data-crop-poly]');
 const handlesWrap = backdrop.querySelector('[data-crop-handles]');
 const loupeCvs = backdrop.querySelector('[data-crop-loupe]');
 const confirmBtn = backdrop.querySelector('[data-crop-act="confirm"]');
 const enhanceBtn = backdrop.querySelector('[data-crop-act="enhance"]');
 const handleEls = [];
 for (let i = 0; i < 4; i++) {
  const h = document.createElement('div');
  h.className = 'ocr-handle-corner';
  h.dataset.kind = 'corner';
  h.dataset.idx = String(i);
  handlesWrap.appendChild(h);
  handleEls.push(h);
 }
 const edgeEls = [];
 for (let i = 0; i < 4; i++) {
  const ed = document.createElement('div');
  ed.className = 'ocr-handle-edge';
  ed.dataset.kind = 'edge';
  ed.dataset.idx = String(i);
  handlesWrap.appendChild(ed);
  edgeEls.push(ed);
 }
 let dragging = null;
 const layoutStageBox = () => {
  const sw = stageEl.clientWidth - 28;
  const sh = stageEl.clientHeight - 24;
  if (sw <= 20 || sh <= 20) return;
  const iw = stageImgCanvas.width;
  const ih = stageImgCanvas.height;
  const fit = Math.min(sw / iw, sh / ih);
  boxEl.style.width = `${Math.round(iw * fit)}px`;
  boxEl.style.height = `${Math.round(ih * fit)}px`;
 };
 const refreshStageImage = () => {
  imgView.src = stageImgCanvas.toDataURL('image/jpeg', 0.88);
  layoutStageBox();
  renderQuadOverlay();
 };
 const renderQuadOverlay = () => {
  const valid = isQuadConvex(quad);
  polyEl.classList.toggle('invalid', !valid);
  confirmBtn.disabled = !valid;
  const pts1000 = quad.map((p) => `${(p.x * 1000).toFixed(1)},${(p.y * 1000).toFixed(1)}`);
  polyEl.setAttribute('points', pts1000.join(' '));
  dimPath.setAttribute('d', `M0,0 H1000 V1000 H0 Z M${pts1000.join(' L')} Z`);
  if (dragging && valid) {
   const H = computeHeckbertHomography(quad.map((p) => ({ x: p.x * 1000, y: p.y * 1000 })));
   const lines = [];
   for (const t of [1 / 3, 2 / 3]) {
    const a = evalHomography(H, t, 0);
    const b = evalHomography(H, t, 1);
    const c = evalHomography(H, 0, t);
    const d = evalHomography(H, 1, t);
    lines.push(`<line x1="${a.x.toFixed(1)}" y1="${a.y.toFixed(1)}" x2="${b.x.toFixed(1)}" y2="${b.y.toFixed(1)}" />`);
    lines.push(`<line x1="${c.x.toFixed(1)}" y1="${c.y.toFixed(1)}" x2="${d.x.toFixed(1)}" y2="${d.y.toFixed(1)}" />`);
   }
   gridGroup.innerHTML = lines.join('');
  } else {
   gridGroup.innerHTML = '';
  }
  for (let i = 0; i < 4; i++) {
   handleEls[i].style.left = `${quad[i].x * 100}%`;
   handleEls[i].style.top = `${quad[i].y * 100}%`;
   const pNext = quad[(i + 1) % 4];
   const mx = (quad[i].x + pNext.x) * 0.5;
   const my = (quad[i].y + pNext.y) * 0.5;
   const ang = (Math.atan2(pNext.y - quad[i].y, pNext.x - quad[i].x) * 180) / Math.PI;
   edgeEls[i].style.left = `${mx * 100}%`;
   edgeEls[i].style.top = `${my * 100}%`;
   edgeEls[i].style.transform = `translate(-50%, -50%) rotate(${ang.toFixed(1)}deg)`;
  }
 };
 const renderLoupe = (normX, normY) => {
  const rect = boxEl.getBoundingClientRect();
  const lw = 112;
  const lctx = loupeCvs.getContext('2d');
  lctx.clearRect(0, 0, lw, lw);
  const sx = normX * stageImgCanvas.width;
  const sy = normY * stageImgCanvas.height;
  const patch = Math.max(18, Math.round(Math.min(stageImgCanvas.width, stageImgCanvas.height) * 0.06));
  lctx.fillStyle = '#121615';
  lctx.fillRect(0, 0, lw, lw);
  lctx.drawImage(stageImgCanvas, sx - patch, sy - patch, patch * 2, patch * 2, 0, 0, lw, lw);
  lctx.strokeStyle = 'rgba(75, 139, 120, 0.95)';
  lctx.lineWidth = 1.5;
  lctx.beginPath();
  lctx.moveTo(lw / 2, 0);
  lctx.lineTo(lw / 2, lw);
  lctx.moveTo(0, lw / 2);
  lctx.lineTo(lw, lw / 2);
  lctx.stroke();
  const px = normX * rect.width;
  const py = normY * rect.height;
  loupeCvs.classList.remove('hidden');
  const left = clamp(px - lw / 2, 4, Math.max(4, rect.width - lw - 4));
  const top = py < 118 ? Math.min(rect.height - lw - 6, py + 28) : py - lw - 24;
  loupeCvs.style.left = `${left}px`;
  loupeCvs.style.top = `${top}px`;
 };
 const onPointerMove = (e) => {
  if (!dragging) return;
  const rect = boxEl.getBoundingClientRect();
  if (!rect.width || !rect.height) return;
  const nx = clamp((e.clientX - rect.left) / rect.width, 0, 1);
  const ny = clamp((e.clientY - rect.top) / rect.height, 0, 1);
  hasManualEdit = true;
  if (dragging.kind === 'corner') {
   quad[dragging.idx] = { x: nx, y: ny };
   renderLoupe(nx, ny);
  } else {
   const dx = nx - dragging.startX;
   const dy = ny - dragging.startY;
   const i0 = dragging.idx;
   const i1 = (i0 + 1) % 4;
   quad[i0] = { x: clamp(dragging.p0.x + dx, 0, 1), y: clamp(dragging.p0.y + dy, 0, 1) };
   quad[i1] = { x: clamp(dragging.p1.x + dx, 0, 1), y: clamp(dragging.p1.y + dy, 0, 1) };
   renderLoupe((quad[i0].x + quad[i1].x) * 0.5, (quad[i0].y + quad[i1].y) * 0.5);
  }
  renderQuadOverlay();
 };
 const onPointerUp = () => {
  if (!dragging) return;
  dragging = null;
  loupeCvs.classList.add('hidden');
  renderQuadOverlay();
 };
 handlesWrap.addEventListener('pointerdown', (e) => {
  const target = e.target.closest('[data-kind]');
  if (!target) return;
  e.preventDefault();
  const rect = boxEl.getBoundingClientRect();
  const idx = Number(target.dataset.idx);
  dragging = {
   kind: target.dataset.kind,
   idx,
   startX: clamp((e.clientX - rect.left) / rect.width, 0, 1),
   startY: clamp((e.clientY - rect.top) / rect.height, 0, 1),
   p0: { ...quad[idx] },
   p1: { ...quad[(idx + 1) % 4] },
  };
  if (dragging.kind === 'corner') renderLoupe(quad[idx].x, quad[idx].y);
  renderQuadOverlay();
 });
 const onResize = () => {
  layoutStageBox();
  renderQuadOverlay();
 };
 const onKey = (e) => {
  if (e.isComposing || e.keyCode === 229) return;
  if (e.key === 'Escape') closeModal();
 };
 window.addEventListener('pointermove', onPointerMove);
 window.addEventListener('pointerup', onPointerUp);
 window.addEventListener('pointercancel', onPointerUp);
 window.addEventListener('blur', onPointerUp);
 window.addEventListener('resize', onResize);
 window.addEventListener('runnote:close-modals', closeModal);
 window.addEventListener('runnote:note-switched', closeModal);
 document.addEventListener('keydown', onKey);
 function closeModal() {
  if (isClosed) return;
  isClosed = true;
  window.removeEventListener('pointermove', onPointerMove);
  window.removeEventListener('pointerup', onPointerUp);
  window.removeEventListener('pointercancel', onPointerUp);
  window.removeEventListener('blur', onPointerUp);
  window.removeEventListener('resize', onResize);
  window.removeEventListener('runnote:close-modals', closeModal);
  window.removeEventListener('runnote:note-switched', closeModal);
  document.removeEventListener('keydown', onKey);
  if (stageImgCanvas) {
   stageImgCanvas.width = 0;
   stageImgCanvas.height = 0;
  }
  backdrop.remove();
 }
 backdrop.addEventListener('change', (e) => {
  if (e.target.matches('[data-crop-replace]')) {
   replaceOriginal = Boolean(e.target.checked);
  }
 });
 backdrop.addEventListener('click', async (e) => {
  const aspBtn = e.target.closest('[data-aspect]');
  if (aspBtn) {
   aspectPreset = aspBtn.dataset.aspect;
   backdrop.querySelectorAll('[data-aspect]').forEach((b) => b.classList.toggle('active', b === aspBtn));
   return;
  }
  const act = e.target.closest('[data-crop-act]')?.dataset.cropAct;
  if (!act) return;
  if (act === 'cancel') {
   closeModal();
  } else if (act === 'rotate') {
   quarterTurns = (quarterTurns + 1) % 4;
   if (hasManualEdit) {
    const r = quad.map((p) => ({ x: clamp(1 - p.y, 0, 1), y: clamp(p.x, 0, 1) }));
    quad = [r[3], r[0], r[1], r[2]];
    rebuildStagePreview(false);
   } else {
    rebuildStagePreview(true);
   }
   refreshStageImage();
  } else if (act === 'enhance') {
   enhance = !enhance;
   enhanceBtn.classList.toggle('active', enhance);
  } else if (act === 'reset') {
   hasManualEdit = false;
   quad = detectDocumentQuad(stageImgCanvas);
   renderQuadOverlay();
  } else if (act === 'full') {
   hasManualEdit = true;
   quad = [
    { x: 0.01, y: 0.01 },
    { x: 0.99, y: 0.01 },
    { x: 0.99, y: 0.99 },
    { x: 0.01, y: 0.99 },
   ];
   renderQuadOverlay();
  } else if (act === 'confirm') {
   if (!isQuadConvex(quad)) return;
   confirmBtn.disabled = true;
   confirmBtn.textContent = '处理中…';
   try {
    const ordered = hasManualEdit ? ensureClockwiseQuad(quad) : orderQuadClockwise(quad);
    const warpedDataUrl = warpPerspectiveToDataUrl(baseImg, ordered, {
     quarterTurns,
     aspectPreset,
     enhance,
     maxOutputEdge: 3808,
    });
    if (isClosed) return;
    closeModal();
    await onConfirm?.({ dataUrl: warpedDataUrl, replaceOriginal });
   } catch {
    confirmBtn.disabled = false;
    confirmBtn.textContent = '确认';
    onNotify?.('处理失败', 'error');
   }
  }
 });
 requestAnimationFrame(refreshStageImage);
}
const ZONE_META = {
 main: { label: '正文', color: '#4B8B78', defaultRect: { x: 0.05, y: 0.09, w: 0.9, h: 0.81 } },
 header: { label: '页眉', color: '#C88A36', defaultRect: { x: 0.05, y: 0.02, w: 0.9, h: 0.07 } },
 footer: { label: '页脚', color: '#5B7FA6', defaultRect: { x: 0.05, y: 0.9, w: 0.9, h: 0.08 } },
};
export function openPdfZoneModal({
 sessionInfo,
 api,
 noteId = null,
 onResult,
 onNotify,
} = {}) {
 if (!sessionInfo?.sessionId) return;
 const sessionId = sessionInfo.sessionId;
 const totalPages = Math.max(1, Number(sessionInfo.pageCount) || 1);
 let currentPage = 1;
 let mirrorEven = false;
 let runningJobId = '';
 let pollTimer = null;
 let isClosed = false;
 const pageCache = new Map();
 if (sessionInfo.firstPage?.dataUrl) {
  pageCache.set(1, sessionInfo.firstPage);
 }
 const enabled = { main: true, header: false, footer: false };
 const oddBoxes = {
  main: { ...ZONE_META.main.defaultRect },
  header: { ...ZONE_META.header.defaultRect },
  footer: { ...ZONE_META.footer.defaultRect },
 };
 const shouldMirrorPage = () =>
  mirrorEven &&
  currentPage % 2 === 0 &&
  (imgEl?.naturalWidth || 0) <= (imgEl?.naturalHeight || 0) * 1.05;
 const getViewBox = (key) => {
  const b = oddBoxes[key];
  if (shouldMirrorPage()) {
   return { x: clamp(1 - b.x - b.w, 0, 1 - b.w), y: b.y, w: b.w, h: b.h };
  }
  return { ...b };
 };
 const setFromViewBox = (key, vb) => {
  const w = clamp(vb.w, 0.05, 1);
  const h = clamp(vb.h, 0.03, 1);
  const vx = clamp(vb.x, 0, 1 - w);
  const vy = clamp(vb.y, 0, 1 - h);
  const ox = shouldMirrorPage() ? clamp(1 - vx - w, 0, 1 - w) : vx;
  oddBoxes[key] = { x: ox, y: vy, w, h };
 };
 const defaultRange = totalPages <= 20 ? (totalPages === 1 ? '1' : `1-${totalPages}`) : '1-20';
 const backdrop = document.createElement('div');
 backdrop.className = 'modal-backdrop';
 backdrop.style.zIndex = '240';
 backdrop.innerHTML = `<div class="modal-card pdf-zone-dialog"><div class="modal-header"><div style="display:flex;align-items:center;gap:8px;min-width:0;"><h2 class="modal-title" style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${escapeHtml(sessionInfo.fileName || 'PDF 识图')}</h2></div><button type="button" class="icon-btn" data-pdf-act="close">×</button></div><div class="pdf-zone-body"><div class="pdf-zone-stage-col"><div class="pdf-zone-stage" data-pdf-stage><div class="pdf-zone-page-wrap" data-pdf-wrap><img class="pdf-zone-img" data-pdf-img alt="" draggable="false" /><div class="pdf-zone-overlay" data-pdf-overlay></div></div></div><div class="pdf-zone-scrubber"><button type="button" class="btn btn-soft btn-sm" data-pdf-act="prev">‹</button><span class="pdf-zone-page-indicator" data-pdf-indicator>第 1 / ${totalPages} 页</span><button type="button" class="btn btn-soft btn-sm" data-pdf-act="next">›</button></div></div><div class="pdf-zone-side-col"><div class="pdf-zone-group"><div class="pdf-zone-label">识图区域</div><div class="pdf-zone-toggles"><button type="button" class="pdf-zone-chip active" data-zone-toggle="main" style="--z-color:#4B8B78;">正文</button><button type="button" class="pdf-zone-chip" data-zone-toggle="header" style="--z-color:#C88A36;">页眉</button><button type="button" class="pdf-zone-chip" data-zone-toggle="footer" style="--z-color:#5B7FA6;">页脚</button></div></div><div class="pdf-zone-group"><div class="pdf-zone-label">页码</div><input type="text" class="run-input" style="height:34px;font-size:13px;" data-pdf-range value="${escapeHtml(defaultRange)}" placeholder="1-${totalPages}" /><div style="display:flex;gap:6px;margin-top:6px;"><button type="button" class="btn btn-soft btn-sm" style="flex:1;height:28px;font-size:12px;" data-pdf-act="cur-page">当前页</button><button type="button" class="btn btn-soft btn-sm" style="flex:1;height:28px;font-size:12px;" data-pdf-act="all-pages">全部</button></div></div><label class="pdf-zone-mirror-row"><span>奇偶镜像</span><input type="checkbox" data-pdf-mirror /></label><div style="flex:1;"></div><div style="display:flex;gap:8px;justify-content:flex-end;"><button type="button" class="btn btn-soft btn-sm" data-pdf-act="cancel">取消</button><button type="button" class="btn btn-primary btn-sm" data-pdf-act="run">开始识图</button></div></div></div></div>`;
 document.body.appendChild(backdrop);
 const stageEl = backdrop.querySelector('[data-pdf-stage]');
 const wrapEl = backdrop.querySelector('[data-pdf-wrap]');
 const imgEl = backdrop.querySelector('[data-pdf-img]');
 const overlayEl = backdrop.querySelector('[data-pdf-overlay]');
 const indicatorEl = backdrop.querySelector('[data-pdf-indicator]');
 const rangeInput = backdrop.querySelector('[data-pdf-range]');
 const runBtn = backdrop.querySelector('[data-pdf-act="run"]');
 const prevBtn = backdrop.querySelector('[data-pdf-act="prev"]');
 const nextBtn = backdrop.querySelector('[data-pdf-act="next"]');
 const zoneEls = {};
 for (const key of ['header', 'main', 'footer']) {
  const meta = ZONE_META[key];
  const el = document.createElement('div');
  el.className = 'pdf-zone-box';
  el.dataset.zoneKey = key;
  el.style.setProperty('--z-color', meta.color);
  el.innerHTML =
   `<span class="pdf-zone-tag">${meta.label}</span>` +
   ['nw', 'n', 'ne', 'e', 'se', 's', 'sw', 'w']
    .map((d) => `<span class="pdf-zone-grip" data-dir="${d}"></span>`)
    .join('');
  overlayEl.appendChild(el);
  zoneEls[key] = el;
 }
 const renderZones = () => {
  for (const key of ['main', 'header', 'footer']) {
   const el = zoneEls[key];
   el.classList.toggle('hidden', !enabled[key]);
   if (!enabled[key]) continue;
   const vb = getViewBox(key);
   el.style.left = `${vb.x * 100}%`;
   el.style.top = `${vb.y * 100}%`;
   el.style.width = `${vb.w * 100}%`;
   el.style.height = `${vb.h * 100}%`;
  }
  backdrop.querySelectorAll('[data-zone-toggle]').forEach((b) => {
   b.classList.toggle('active', enabled[b.dataset.zoneToggle]);
  });
 };
 const fitPageBox = () => {
  const nw = imgEl.naturalWidth || 600;
  const nh = imgEl.naturalHeight || 800;
  const sw = Math.max(120, stageEl.clientWidth - 20);
  const sh = Math.max(120, stageEl.clientHeight - 20);
  const sc = Math.min(sw / nw, sh / nh);
  wrapEl.style.width = `${Math.round(nw * sc)}px`;
  wrapEl.style.height = `${Math.round(nh * sc)}px`;
 };
 const showPage = async (p) => {
  currentPage = clamp(p, 1, totalPages);
  indicatorEl.textContent = `第 ${currentPage} / ${totalPages} 页`;
  prevBtn.disabled = currentPage <= 1 || Boolean(runningJobId);
  nextBtn.disabled = currentPage >= totalPages || Boolean(runningJobId);
  let info = pageCache.get(currentPage);
  if (!info && api?.pdf_render_page) {
   const res = await api.pdf_render_page(sessionId, currentPage, 1200);
   if (isClosed) return;
   if (res?.ok && res.dataUrl) {
    info = res;
    if (pageCache.size >= 8) {
     const oldest = pageCache.keys().next().value;
     pageCache.delete(oldest);
    }
    pageCache.set(currentPage, info);
   }
  }
  if (info?.dataUrl) {
   imgEl.onload = () => {
    fitPageBox();
    renderZones();
   };
   imgEl.src = info.dataUrl;
  } else {
   renderZones();
  }
 };
 let dragZone = null;
 const onPointerMove = (e) => {
  if (!dragZone) return;
  const rect = overlayEl.getBoundingClientRect();
  if (!rect.width || !rect.height) return;
  const dx = (e.clientX - dragZone.startX) / rect.width;
  const dy = (e.clientY - dragZone.startY) / rect.height;
  let { x, y, w, h } = dragZone.orig;
  const dir = dragZone.dir;
  if (dir === 'move') {
   x = clamp(x + dx, 0, 1 - w);
   y = clamp(y + dy, 0, 1 - h);
  } else {
   if (dir.includes('w')) {
    const nx = clamp(x + dx, 0, x + w - 0.06);
    w = x + w - nx;
    x = nx;
   }
   if (dir.includes('e')) {
    w = clamp(w + dx, 0.06, 1 - x);
   }
   if (dir.includes('n')) {
    const ny = clamp(y + dy, 0, y + h - 0.03);
    h = y + h - ny;
    y = ny;
   }
   if (dir.includes('s')) {
    h = clamp(h + dy, 0.03, 1 - y);
   }
  }
  setFromViewBox(dragZone.key, { x, y, w, h });
  renderZones();
 };
 const onPointerUp = () => {
  dragZone = null;
 };
 overlayEl.addEventListener('pointerdown', (e) => {
  if (runningJobId) return;
  const box = e.target.closest('.pdf-zone-box');
  if (!box) return;
  e.preventDefault();
  const key = box.dataset.zoneKey;
  const grip = e.target.closest('.pdf-zone-grip');
  dragZone = {
   key,
   dir: grip ? grip.dataset.dir : 'move',
   startX: e.clientX,
   startY: e.clientY,
   orig: getViewBox(key),
  };
 });
 const stopPoll = () => {
  if (pollTimer) {
   clearInterval(pollTimer);
   pollTimer = null;
  }
 };
 const onForceClose = () => {
  closeDialog();
 };
 const closeDialog = async () => {
  if (isClosed) return;
  isClosed = true;
  stopPoll();
  if (runningJobId && api?.pdf_cancel_job) {
   api.pdf_cancel_job(runningJobId).catch(() => {});
   runningJobId = '';
  }
  window.removeEventListener('pointermove', onPointerMove);
  window.removeEventListener('pointerup', onPointerUp);
  window.removeEventListener('pointercancel', onPointerUp);
  window.removeEventListener('blur', onPointerUp);
  window.removeEventListener('resize', fitPageBox);
  window.removeEventListener('runnote:close-modals', onForceClose);
  window.removeEventListener('runnote:note-switched', onForceClose);
  document.removeEventListener('keydown', onKey);
  backdrop.remove();
  api?.pdf_close_session?.(sessionId).catch(() => {});
 };
 const onKey = (e) => {
  if (e.isComposing || e.keyCode === 229) return;
  if (e.key === 'Escape') closeDialog();
  else if (!runningJobId && document.activeElement !== rangeInput) {
   if (e.key === 'ArrowLeft' && currentPage > 1) showPage(currentPage - 1);
   else if (e.key === 'ArrowRight' && currentPage < totalPages) showPage(currentPage + 1);
  }
 };
 window.addEventListener('pointermove', onPointerMove);
 window.addEventListener('pointerup', onPointerUp);
 window.addEventListener('pointercancel', onPointerUp);
 window.addEventListener('blur', onPointerUp);
 window.addEventListener('resize', fitPageBox);
 window.addEventListener('runnote:close-modals', onForceClose);
 window.addEventListener('runnote:note-switched', onForceClose);
 document.addEventListener('keydown', onKey);
 backdrop.querySelector('[data-pdf-mirror]').addEventListener('change', (e) => {
  mirrorEven = Boolean(e.target.checked);
  renderZones();
 });
 backdrop.addEventListener('click', async (e) => {
  const zBtn = e.target.closest('[data-zone-toggle]');
  if (zBtn && !runningJobId) {
   const k = zBtn.dataset.zoneToggle;
   const nextVal = !enabled[k];
   if (!nextVal && !Object.entries(enabled).some(([ek, ev]) => ek !== k && ev)) {
    onNotify?.('请至少保留一个区域', 'warn');
    return;
   }
   enabled[k] = nextVal;
   renderZones();
   return;
  }
  const act = e.target.closest('[data-pdf-act]')?.dataset.pdfAct;
  if (!act) return;
  if (act === 'close' || act === 'cancel') {
   if (runningJobId && act === 'cancel') {
    await api?.pdf_cancel_job?.(runningJobId);
    return;
   }
   await closeDialog();
  } else if (act === 'prev' && currentPage > 1) {
   await showPage(currentPage - 1);
  } else if (act === 'next' && currentPage < totalPages) {
   await showPage(currentPage + 1);
  } else if (act === 'cur-page') {
   rangeInput.value = String(currentPage);
  } else if (act === 'all-pages') {
   rangeInput.value = totalPages === 1 ? '1' : `1-${totalPages}`;
  } else if (act === 'run' && !runningJobId) {
   runningJobId = 'pdfjob-' + Date.now().toString(36);
   runBtn.disabled = true;
   runBtn.textContent = '识别中…';
   prevBtn.disabled = true;
   nextBtn.disabled = true;
   stopPoll();
   pollTimer = setInterval(async () => {
    if (!runningJobId || !api?.pdf_get_job_progress) return;
    const pr = await api.pdf_get_job_progress(runningJobId);
    if (pr?.ok && pr.totalPages > 0) {
     runBtn.textContent = `识别中 ${pr.donePages}/${pr.totalPages}`;
    }
   }, 350);
   try {
    const res = await api.pdf_recognize_zones(
     sessionId,
     {
      main: enabled.main ? oddBoxes.main : null,
      header: enabled.header ? oddBoxes.header : null,
      footer: enabled.footer ? oddBoxes.footer : null,
      mirrorEven,
      pageRange: rangeInput.value.trim(),
     },
     noteId,
     runningJobId
    );
    stopPoll();
    runningJobId = '';
    if (isClosed) return;
    if (!res?.ok) {
     runBtn.disabled = false;
     runBtn.textContent = '开始识图';
     prevBtn.disabled = currentPage <= 1;
     nextBtn.disabled = currentPage >= totalPages;
     if (!res?.cancelled) onNotify?.(res?.error || '识别失败', 'error');
     return;
    }
    const activeKeys = ['main', 'header', 'footer'].filter((k) => enabled[k]);
    await closeDialog();
    onResult?.({ ...res, activeZones: activeKeys });
   } catch {
    stopPoll();
    runningJobId = '';
    runBtn.disabled = false;
    runBtn.textContent = '开始识图';
    onNotify?.('识别失败', 'error');
   }
  }
 });
 showPage(1);
}
