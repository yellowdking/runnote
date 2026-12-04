const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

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
 return [
  { x: sorted[tlIdx].x, y: sorted[tlIdx].y },
  { x: sorted[(tlIdx + 1) % 4].x, y: sorted[(tlIdx + 1) % 4].y },
  { x: sorted[(tlIdx + 2) % 4].x, y: sorted[(tlIdx + 2) % 4].y },
  { x: sorted[(tlIdx + 3) % 4].x, y: sorted[(tlIdx + 3) % 4].y },
 ];
}

export function isQuadConvex(pts, minDeg = 22, maxDeg = 164) {
 if (!Array.isArray(pts) || pts.length !== 4) return false;
 let sign = 0;
 for (let i = 0; i < 4; i++) {
  const p0 = pts[i];
  const p1 = pts[(i + 1) % 4];
  const p2 = pts[(i + 2) % 4];
  if (!Number.isFinite(p0.x) || !Number.isFinite(p0.y)) return false;
  if (p0.x < -0.02 || p0.x > 1.02 || p0.y < -0.02 || p0.y > 1.02) return false;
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

function computeOtsuThreshold(values) {
 const hist = new Int32Array(256);
 for (let i = 0; i < values.length; i++) {
  hist[clamp(values[i] | 0, 0, 255)]++;
 }
 const total = values.length;
 let sumAll = 0;
 for (let i = 0; i < 256; i++) sumAll += i * hist[i];
 let sumB = 0;
 let wB = 0;
 let maxVar = -1;
 let bestT = 128;
 for (let t = 0; t < 256; t++) {
  wB += hist[t];
  if (wB <= 0) continue;
  const wF = total - wB;
  if (wF <= 0) break;
  sumB += t * hist[t];
  const mB = sumB / wB;
  const mF = (sumAll - sumB) / wF;
  const between = wB * wF * (mB - mF) * (mB - mF);
  if (between > maxVar) {
   maxVar = between;
   bestT = t;
  }
 }
 return bestT;
}

function morphClose3x3(mask, lw, lh) {
 const total = lw * lh;
 const dil = new Uint8Array(total);
 for (let y = 0; y < lh; y++) {
  const y0 = Math.max(0, y - 1);
  const y1 = Math.min(lh - 1, y + 1);
  for (let x = 0; x < lw; x++) {
   const x0 = Math.max(0, x - 1);
   const x1 = Math.min(lw - 1, x + 1);
   let on = 0;
   for (let ny = y0; ny <= y1 && !on; ny++) {
    const row = ny * lw;
    for (let nx = x0; nx <= x1; nx++) {
     if (mask[row + nx]) {
      on = 1;
      break;
     }
    }
   }
   dil[y * lw + x] = on;
  }
 }
 const ero = new Uint8Array(total);
 for (let y = 0; y < lh; y++) {
  if (y === 0 || y === lh - 1) {
   for (let x = 0; x < lw; x++) ero[y * lw + x] = dil[y * lw + x];
   continue;
  }
  for (let x = 0; x < lw; x++) {
   if (x === 0 || x === lw - 1) {
    ero[y * lw + x] = dil[y * lw + x];
    continue;
   }
   let allOn = 1;
   for (let dy = -1; dy <= 1 && allOn; dy++) {
    const row = (y + dy) * lw;
    for (let dx = -1; dx <= 1; dx++) {
     if (!dil[row + x + dx]) {
      allOn = 0;
      break;
     }
    }
   }
   ero[y * lw + x] = allOn;
  }
 }
 return ero;
}

function convexHull2D(pts) {
 const sorted = [...pts].sort((a, b) => (a.x !== b.x ? a.x - b.x : a.y - b.y));
 const cross = (o, a, b) => (a.x - o.x) * (b.y - o.y) - (a.y - o.y) * (b.x - o.x);
 const lower = [];
 for (const p of sorted) {
  while (lower.length >= 2 && cross(lower[lower.length - 2], lower[lower.length - 1], p) <= 0) {
   lower.pop();
  }
  lower.push(p);
 }
 const upper = [];
 for (let i = sorted.length - 1; i >= 0; i--) {
  const p = sorted[i];
  while (upper.length >= 2 && cross(upper[upper.length - 2], upper[upper.length - 1], p) <= 0) {
   upper.pop();
  }
  upper.push(p);
 }
 lower.pop();
 upper.pop();
 return lower.concat(upper);
}

function fitMaxAreaQuadOnHull(hull) {
 if (hull.length < 4) return null;
 const step = Math.max(1, Math.floor(hull.length / 40));
 const sub = [];
 for (let i = 0; i < hull.length; i += step) sub.push(hull[i]);
 if (sub.length < 4) return null;
 const m = sub.length;
 let bestArea = -1;
 let bestQuad = null;
 for (let i = 0; i < m - 3; i++) {
  for (let j = i + 1; j < m - 2; j++) {
   for (let k = j + 1; k < m - 1; k++) {
    let bestL = k + 1;
    let maxTri = -1;
    const dxKI = sub[k].x - sub[i].x;
    const dyKI = sub[k].y - sub[i].y;
    for (let l = k + 1; l < m; l++) {
     const tri = Math.abs(dxKI * (sub[l].y - sub[i].y) - dyKI * (sub[l].x - sub[i].x));
     if (tri > maxTri) {
      maxTri = tri;
      bestL = l;
     }
    }
    const cand = orderQuadClockwise([sub[i], sub[j], sub[k], sub[bestL]]);
    const a = quadAreaNormalized(cand);
    if (a > bestArea && isQuadConvex(cand, 22, 162)) {
     bestArea = a;
     bestQuad = cand;
    }
   }
  }
 }
 return bestQuad;
}

function extractQuadsFromMask(rawMask, lw, lh) {
 const mask = morphClose3x3(rawMask, lw, lh);
 const total = lw * lh;
 const visited = new Uint8Array(total);
 const queue = new Int32Array(total);
 const perim = 2 * (lw + lh);
 const comps = [];

 for (let start = 0; start < total; start++) {
  if (visited[start]) continue;
  if (!mask[start]) {
   visited[start] = 1;
   continue;
  }
  let head = 0;
  let tail = 0;
  queue[tail++] = start;
  visited[start] = 1;
  let borderTouches = 0;
  while (head < tail) {
   const cur = queue[head++];
   const cy = (cur / lw) | 0;
   const cx = cur - cy * lw;
   if (cx === 0 || cx === lw - 1 || cy === 0 || cy === lh - 1) borderTouches++;
   if (cx + 1 < lw && !visited[cur + 1] && mask[cur + 1]) {
    visited[cur + 1] = 1;
    queue[tail++] = cur + 1;
   }
   if (cx - 1 >= 0 && !visited[cur - 1] && mask[cur - 1]) {
    visited[cur - 1] = 1;
    queue[tail++] = cur - 1;
   }
   if (cy + 1 < lh && !visited[cur + lw] && mask[cur + lw]) {
    visited[cur + lw] = 1;
    queue[tail++] = cur + lw;
   }
   if (cy - 1 >= 0 && !visited[cur - lw] && mask[cur - lw]) {
    visited[cur - lw] = 1;
    queue[tail++] = cur - lw;
   }
  }
  const frac = tail / total;
  if (frac >= 0.08 && frac <= 0.95 && borderTouches < perim * 0.72) {
   comps.push({ pixels: queue.slice(0, tail), count: tail });
  }
 }

 comps.sort((a, b) => b.count - a.count);
 const out = [];
 const wDen = Math.max(1, lw - 1);
 const hDen = Math.max(1, lh - 1);

 for (let cIdx = 0; cIdx < Math.min(2, comps.length); cIdx++) {
  const comp = comps[cIdx].pixels;
  const inComp = new Uint8Array(total);
  for (let i = 0; i < comp.length; i++) inComp[comp[i]] = 1;
  const boundary = [];
  for (let i = 0; i < comp.length; i++) {
   const idx = comp[i];
   const cy = (idx / lw) | 0;
   const cx = idx - cy * lw;
   const isBnd =
    cx === 0 ||
    cx === lw - 1 ||
    cy === 0 ||
    cy === lh - 1 ||
    !inComp[idx - 1] ||
    !inComp[idx + 1] ||
    !inComp[idx - lw] ||
    !inComp[idx + lw];
   if (isBnd) {
    boundary.push({ x: cx / wDen, y: cy / hDen });
   }
  }
  if (boundary.length < 12) continue;
  const hull = convexHull2D(boundary);
  const q = fitMaxAreaQuadOnHull(hull);
  if (q) out.push(q);
 }
 return out;
}

function intersectLines(l1, l2) {
 const det = l1.a * l2.b - l2.a * l1.b;
 if (Math.abs(det) < 1e-5) return null;
 const x = (l1.b * l2.c - l2.b * l1.c) / det;
 const y = (l2.a * l1.c - l1.a * l2.c) / det;
 if (x < -0.03 || x > 1.03 || y < -0.03 || y > 1.03) return null;
 return { x: clamp(x, 0, 1), y: clamp(y, 0, 1) };
}

function fitTlsLine(pts) {
 if (pts.length < 8) return null;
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

function detectHoughBorderQuads(gxArr, gyArr, magArr, lw, lh) {
 const sortedMag = Float32Array.from(magArr).sort();
 const magThresh = Math.max(28, sortedMag[Math.min(sortedMag.length - 1, Math.floor(sortedMag.length * 0.91))]);
 const thetaBins = 65;
 const rhoBins = 84;
 const wDen = Math.max(1, lw - 1);
 const hDen = Math.max(1, lh - 1);

 const cosTabH = new Float64Array(thetaBins);
 const sinTabH = new Float64Array(thetaBins);
 const cosTabV = new Float64Array(thetaBins);
 const sinTabV = new Float64Array(thetaBins);
 for (let tb = 0; tb < thetaBins; tb++) {
  const deg = (tb - 32) * (40 / 32);
  const rad = (deg * Math.PI) / 180;
  const thH = Math.PI * 0.5 + rad;
  cosTabH[tb] = Math.cos(thH);
  sinTabH[tb] = Math.sin(thH);
  cosTabV[tb] = Math.cos(rad);
  sinTabV[tb] = Math.sin(rad);
 }

 const findTopLines = (isHorizontal, firstHalf, positivePolarity) => {
  const votes = new Float32Array(thetaBins * rhoBins);
  const cosTab = isHorizontal ? cosTabH : cosTabV;
  const sinTab = isHorizontal ? sinTabH : sinTabV;
  const xStart = !isHorizontal ? (firstHalf ? 2 : Math.floor(lw * 0.48)) : 2;
  const xEnd = !isHorizontal ? (firstHalf ? Math.ceil(lw * 0.52) : lw - 2) : lw - 2;
  const yStart = isHorizontal ? (firstHalf ? 2 : Math.floor(lh * 0.48)) : 2;
  const yEnd = isHorizontal ? (firstHalf ? Math.ceil(lh * 0.52) : lh - 2) : lh - 2;

  for (let y = yStart; y < yEnd; y++) {
   const row = y * lw;
   const ny = y / hDen;
   for (let x = xStart; x < xEnd; x++) {
    const idx = row + x;
    const m = magArr[idx];
    if (m < magThresh) continue;
    const gx = gxArr[idx];
    const gy = gyArr[idx];
    if (isHorizontal) {
     if (Math.abs(gy) < Math.abs(gx) * 0.62) continue;
     if (positivePolarity ? gy < 0 : gy > 0) continue;
    } else {
     if (Math.abs(gx) < Math.abs(gy) * 0.62) continue;
     if (positivePolarity ? gx < 0 : gx > 0) continue;
    }
    const nx = x / wDen;
    for (let tb = 0; tb < thetaBins; tb++) {
     const rho = nx * cosTab[tb] + ny * sinTab[tb];
     const rb = Math.round(((rho + 0.8) / 2.3) * (rhoBins - 1));
     if (rb >= 0 && rb < rhoBins) {
      votes[tb * rhoBins + rb] += m;
     }
    }
   }
  }

  const peaks = [];
  for (let pass = 0; pass < 2; pass++) {
   let bestIdx = -1;
   let bestV = 0;
   for (let i = 0; i < votes.length; i++) {
    if (votes[i] > bestV) {
     bestV = votes[i];
     bestIdx = i;
    }
   }
   if (bestIdx < 0 || bestV < magThresh * 7.5) break;
   const tb = (bestIdx / rhoBins) | 0;
   const rb = bestIdx - tb * rhoBins;
   const rho = (rb / (rhoBins - 1)) * 2.3 - 0.8;
   peaks.push({ a: cosTab[tb], b: sinTab[tb], c: -rho });
   // Suppress neighborhood around found peak so pass 2 finds distinct secondary border
   for (let dt = -5; dt <= 5; dt++) {
    const ntb = tb + dt;
    if (ntb < 0 || ntb >= thetaBins) continue;
    for (let dr = -6; dr <= 6; dr++) {
     const nrb = rb + dr;
     if (nrb >= 0 && nrb < rhoBins) votes[ntb * rhoBins + nrb] = 0;
    }
   }
  }
  return peaks;
 };

 const candidates = [];
 for (const brightIn of [true, false]) {
  const tops = findTopLines(true, true, brightIn);
  const bots = findTopLines(true, false, !brightIn);
  const lefts = findTopLines(false, true, brightIn);
  const rights = findTopLines(false, false, !brightIn);
  if (!tops.length || !bots.length || !lefts.length || !rights.length) continue;
  for (const tL of tops) {
   for (const bL of bots) {
    for (const lL of lefts) {
     for (const rL of rights) {
      const tl = intersectLines(tL, lL);
      const tr = intersectLines(tL, rL);
      const br = intersectLines(bL, rL);
      const bl = intersectLines(bL, lL);
      if (!tl || !tr || !br || !bl) continue;
      const q = orderQuadClockwise([tl, tr, br, bl]);
      if (isQuadConvex(q, 22, 162)) {
       const area = quadAreaNormalized(q);
       if (area >= 0.08 && area <= 0.96) candidates.push(q);
      }
     }
    }
   }
  }
 }
 return candidates;
}

function refineQuadWithLocalEdges(quad, gxArr, gyArr, magArr, lw, lh, magFloor) {
 const wDen = Math.max(1, lw - 1);
 const hDen = Math.max(1, lh - 1);
 const fitted = [];

 for (let e = 0; e < 4; e++) {
  const p0 = quad[e];
  const p1 = quad[(e + 1) % 4];
  const ex = (p1.x - p0.x) * wDen;
  const ey = (p1.y - p0.y) * hDen;
  const len = Math.hypot(ex, ey);
  if (len < 12) return null;
  const nx = -ey / len;
  const ny = ex / len;
  const steps = Math.max(16, Math.round(len * 0.75));
  const edgePts = [];

  for (let s = 2; s < steps - 1; s++) {
   const t = s / steps;
   if (t < 0.1 || t > 0.9) continue;
   const bx = p0.x * wDen + ex * t;
   const by = p0.y * hDen + ey * t;
   let bestM = 0;
   let bestPx = bx;
   let bestPy = by;
   for (let d = -4; d <= 4; d++) {
    const sx = clamp(Math.round(bx + nx * d), 1, lw - 2);
    const sy = clamp(Math.round(by + ny * d), 1, lh - 2);
    const idx = sy * lw + sx;
    const m = magArr[idx];
    if (m < magFloor) continue;
    const align = Math.abs(gxArr[idx] * nx + gyArr[idx] * ny);
    if (align >= m * 0.68 && m > bestM) {
     bestM = m;
     bestPx = sx;
     bestPy = sy;
    }
   }
   if (bestM > 0) {
    edgePts.push({ x: bestPx / wDen, y: bestPy / hDen, w: bestM });
   }
  }
  const line = fitTlsLine(edgePts);
  if (!line) return null;
  fitted.push(line);
 }

 const tl = intersectLines(fitted[0], fitted[3]);
 const tr = intersectLines(fitted[0], fitted[1]);
 const br = intersectLines(fitted[1], fitted[2]);
 const bl = intersectLines(fitted[2], fitted[3]);
 if (!tl || !tr || !br || !bl) return null;
 const refined = orderQuadClockwise([tl, tr, br, bl]);
 return isQuadConvex(refined, 22, 162) ? refined : null;
}

/**
 * Pure RGBA smart quadrilateral detector matching Android DocumentCropEngine + classroom slide enhancements:
 * 1. Downsamples to <= 340px and applies separable 5x5 Gaussian smoothing on luma + chroma.
 * 2. Generates candidates from Otsu bright/dark largest connected-component convex-hull 4-gons,
 *    center-region-seeded surface segmentation (ideal for classroom slides & desks),
 *    and polarity-split gradient-weighted Hough border line intersections.
 * 3. Scores candidates by along-edge Sobel gradient + inward/outward normal contrast + edge support,
 *    refines corners via local TLS line fitting, and falls back cleanly to defaultInsetQuad().
 */
export function detectQuadFromRgba(rgba, width, height) {
 if (!rgba || width < 24 || height < 24 || rgba.length < width * height * 4) {
  return defaultInsetQuad();
 }
 const scale = Math.min(1, 340 / Math.max(width, height));
 const lw = Math.max(24, Math.round(width * scale));
 const lh = Math.max(24, Math.round(height * scale));
 const total = lw * lh;
 const rawY = new Int32Array(total);
 const rawC = new Int32Array(total);

 for (let y = 0; y < lh; y++) {
  const sy = Math.min(height - 1, Math.floor((y * height) / lh));
  const dstRow = y * lw;
  for (let x = 0; x < lw; x++) {
   const sx = Math.min(width - 1, Math.floor((x * width) / lw));
   const off = (sy * width + sx) * 4;
   const r = rgba[off];
   const g = rgba[off + 1];
   const b = rgba[off + 2];
   rawY[dstRow + x] = (77 * r + 150 * g + 29 * b) >> 8;
   rawC[dstRow + x] = Math.max(r, g, b) - Math.min(r, g, b);
  }
 }

 const blurChannel = (src) => {
  const tmp = new Int32Array(total);
  const out = new Int32Array(total);
  const k = [1, 4, 6, 4, 1];
  for (let y = 0; y < lh; y++) {
   const row = y * lw;
   for (let x = 0; x < lw; x++) {
    let s = 0;
    for (let d = -2; d <= 2; d++) s += src[row + clamp(x + d, 0, lw - 1)] * k[d + 2];
    tmp[row + x] = s >> 4;
   }
  }
  for (let y = 0; y < lh; y++) {
   for (let x = 0; x < lw; x++) {
    let s = 0;
    for (let d = -2; d <= 2; d++) s += tmp[clamp(y + d, 0, lh - 1) * lw + x] * k[d + 2];
    out[y * lw + x] = s >> 4;
   }
  }
  return out;
 };

 const blurY = blurChannel(rawY);
 const blurC = blurChannel(rawC);

 const gxArr = new Float32Array(total);
 const gyArr = new Float32Array(total);
 const magArr = new Float32Array(total);
 for (let y = 1; y < lh - 1; y++) {
  for (let x = 1; x < lw - 1; x++) {
   const idx = y * lw + x;
   const tl = blurY[idx - lw - 1], tc = blurY[idx - lw], tr = blurY[idx - lw + 1];
   const ml = blurY[idx - 1],                            mr = blurY[idx + 1];
   const bl = blurY[idx + lw - 1], bc = blurY[idx + lw], br = blurY[idx + lw + 1];
   const gxY = tr + 2 * mr + br - (tl + 2 * ml + bl);
   const gyY = bl + 2 * bc + br - (tl + 2 * tc + tr);

   const ctl = blurC[idx - lw - 1], ctc = blurC[idx - lw], ctr = blurC[idx - lw + 1];
   const cml = blurC[idx - 1],                             cmr = blurC[idx + 1];
   const cbl = blurC[idx + lw - 1], cbc = blurC[idx + lw], cbr = blurC[idx + lw + 1];
   const gxC = ctr + 2 * cmr + cbr - (ctl + 2 * cml + cbl);
   const gyC = cbl + 2 * cbc + cbr - (ctl + 2 * ctc + ctr);

   const useChroma = Math.hypot(gxC, gyC) * 0.45 > Math.hypot(gxY, gyY);
   const gx = useChroma ? gxY + gxC * 0.45 : gxY;
   const gy = useChroma ? gyY + gyC * 0.45 : gyY;
   gxArr[idx] = gx;
   gyArr[idx] = gy;
   magArr[idx] = Math.hypot(gx, gy);
  }
 }

 const wDen = Math.max(1, lw - 1);
 const hDen = Math.max(1, lh - 1);

 const scoreQuad = (rawQ) => {
  const q = orderQuadClockwise(rawQ.map((p) => ({ x: clamp(p.x, 0, 1), y: clamp(p.y, 0, 1) })));
  if (!isQuadConvex(q, 22, 162)) return -1;
  const area = quadAreaNormalized(q);
  if (area < 0.08 || area > 0.96) return -1;

  let edgeGradSum = 0;
  let inOutContrast = 0;
  let samples = 0;
  let supportedEdges = 0;

  for (let e = 0; e < 4; e++) {
   const p0 = q[e];
   const p1 = q[(e + 1) % 4];
   const ex = (p1.x - p0.x) * wDen;
   const ey = (p1.y - p0.y) * hDen;
   const len = Math.hypot(ex, ey);
   if (len < 8) return -1;
   const nx = -ey / len;
   const ny = ex / len;
   const steps = Math.max(14, Math.floor(len * 0.55));
   let edgeHits = 0;
   let edgeCnt = 0;

   for (let s = 1; s < steps; s++) {
    const t = s / steps;
    const px = p0.x * wDen + ex * t;
    const py = p0.y * hDen + ey * t;
    let peakMag = 0;
    for (let d = -1; d <= 1; d++) {
     const ix = clamp(Math.round(px + nx * d), 1, lw - 2);
     const iy = clamp(Math.round(py + ny * d), 1, lh - 2);
     const m = magArr[iy * lw + ix];
     if (m > peakMag) peakMag = m;
    }
    const inX = clamp(Math.round(px + nx * 3), 0, lw - 1);
    const inY = clamp(Math.round(py + ny * 3), 0, lh - 1);
    const outX = clamp(Math.round(px - nx * 3), 0, lw - 1);
    const outY = clamp(Math.round(py - ny * 3), 0, lh - 1);
    const inIdx = inY * lw + inX;
    const outIdx = outY * lw + outX;
    const contrast =
     Math.abs(blurY[inIdx] - blurY[outIdx]) + 0.45 * Math.abs(blurC[inIdx] - blurC[outIdx]);

    edgeGradSum += peakMag;
    inOutContrast += contrast;
    samples++;
    edgeCnt++;
    if (peakMag >= 26 || contrast >= 14) edgeHits++;
   }
   const supportRatio = edgeCnt > 0 ? edgeHits / edgeCnt : 0;
   if (supportRatio < 0.15) return -1;
   if (supportRatio >= 0.35) supportedEdges++;
  }

  if (samples === 0 || supportedEdges < 3) return -1;
  const meanGrad = edgeGradSum / samples;
  const meanContrast = inOutContrast / samples;
  return meanGrad * (1 + 0.45 * (meanContrast / 64)) * (0.72 + 0.28 * Math.sqrt(area));
 };

 const candidates = [];

 // Cue 1: Otsu bright & dark foreground masks
 const otsuT = computeOtsuThreshold(blurY);
 for (const brightFg of [true, false]) {
  const mask = new Uint8Array(total);
  for (let i = 0; i < total; i++) {
   mask[i] = (brightFg ? blurY[i] > otsuT : blurY[i] < otsuT) ? 1 : 0;
  }
  candidates.push(...extractQuadsFromMask(mask, lw, lh));
 }

 // Cue 2: Center-region-seeded surface mask (captures classroom slides/boards/pages surrounded by clutter)
 const centerY = [];
 const centerC = [];
 const cx0 = Math.floor(lw * 0.28), cx1 = Math.ceil(lw * 0.72);
 const cy0 = Math.floor(lh * 0.28), cy1 = Math.ceil(lh * 0.72);
 for (let y = cy0; y < cy1; y += 2) {
  const row = y * lw;
  for (let x = cx0; x < cx1; x += 2) {
   centerY.push(blurY[row + x]);
   centerC.push(blurC[row + x]);
  }
 }
 if (centerY.length >= 16) {
  centerY.sort((a, b) => a - b);
  centerC.sort((a, b) => a - b);
  const p15 = centerY[Math.floor(centerY.length * 0.15)];
  const p85 = centerY[Math.floor(centerY.length * 0.85)];
  const medC = centerC[centerC.length >> 1];
  const tolY = clamp(Math.round((p85 - p15) * 0.75 + 14), 16, 48);
  const loY = p15 - tolY;
  const hiY = p85 + tolY;
  const centerMask = new Uint8Array(total);
  for (let i = 0; i < total; i++) {
   centerMask[i] = blurY[i] >= loY && blurY[i] <= hiY && Math.abs(blurC[i] - medC) <= 52 ? 1 : 0;
  }
  candidates.push(...extractQuadsFromMask(centerMask, lw, lh));
 }

 // Cue 3: Polarity-split gradient-weighted Hough border line intersections
 candidates.push(...detectHoughBorderQuads(gxArr, gyArr, magArr, lw, lh));

 let bestQuad = null;
 let bestScore = 34; // Minimum confidence floor before accepting non-default quad
 for (const cand of candidates) {
  const sc = scoreQuad(cand);
  if (sc > bestScore) {
   bestScore = sc;
   bestQuad = orderQuadClockwise(cand.map((p) => ({ x: clamp(p.x, 0, 1), y: clamp(p.y, 0, 1) })));
  }
 }

 if (!bestQuad) return defaultInsetQuad();

 const refined = refineQuadWithLocalEdges(bestQuad, gxArr, gyArr, magArr, lw, lh, 24);
 if (refined) {
  const refScore = scoreQuad(refined);
  if (refScore >= bestScore * 0.96) {
   bestQuad = refined;
  }
 }
 return bestQuad;
}

export function detectDocumentQuad(imgEl) {
 try {
  const nw = imgEl?.naturalWidth || imgEl?.width || 0;
  const nh = imgEl?.naturalHeight || imgEl?.height || 0;
  if (!nw || !nh) return defaultInsetQuad();
  const scale = Math.min(1, 340 / Math.max(nw, nh));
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
  return detectQuadFromRgba(rgba, w, h);
 } catch {
  return defaultInsetQuad();
 }
}
