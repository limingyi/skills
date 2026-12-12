'use strict';
/* engine.js — Canvas 时间线引擎（逐帧确定性渲染）。
 * 依赖 vtl-core.js。renderFrame(f) 为纯函数: 任意帧可独立 seek。
 * 所有元素: 先求合法 Box(vtl-core 布局安全) → 采样动画增量(enter/exit/emphasis 叠加) → 绘制。
 */
const SPEC = __SPEC_JSON__;
const T = VTL.resolveTheme(SPEC);
const F = SPEC.fps || 30, W = SPEC.canvas.width, H = SPEC.canvas.height;
const cv = document.getElementById('stage'); cv.width = W; cv.height = H;
const ctx = cv.getContext('2d');
const scenes = SPEC.scenes;
const TRANS = SPEC.transitions || {}, defT = TRANS.default || { type: 'fade', duration: 0.4 };
const transAt = i => ((TRANS.overrides || {})[String(i)] || defT);
const starts = [0];
for (let i = 0; i < scenes.length - 1; i++) starts.push(starts[i] + scenes[i].duration - transAt(i).duration);
const totalDur = starts[starts.length - 1] + scenes[scenes.length - 1].duration;
const TOTAL_FRAMES = Math.round(totalDur * F);

const IMG = {};
function load(src) { return new Promise(res => { const im = new Image(); im.onload = () => { IMG[src] = im; res(); }; im.onerror = () => { IMG[src] = null; res(); }; im.src = src; }); }
async function preload() {
  const jobs = [];
  for (const s of scenes) {
    if (s.background && s.background.src) jobs.push(load(s.background.src));
    for (const e of s.elements || []) if ((e.type === 'screenshot' || e.type === 'image') && e.src) jobs.push(load(e.src));
    if (s.caption && s.caption.src) jobs.push(load(s.caption.src));
  }
  await Promise.all(jobs);
  try { await document.fonts.ready; } catch (e) {}
}
function rr(c, x, y, w, h, r) { r = Math.min(r, w / 2, h / 2); c.beginPath(); c.roundRect(x, y, w, h, r); }
function fontStr(weight, size, family) { return `${weight || 700} ${size}px ${family || T.text.font}`; }

/* ---------- 采样动画增量 ---------- */
function sampleAnim(el, tl, sceneDur, geomW) {
  const out = { alpha: 1, dx: 0, dy: 0, scale: 1, scaleX: 1, rot: 0, blur: 0, clipR: 1, chars: 1, glow: 0, tint: 0, ring: 0, ringAlpha: 0, underline: 0, bgAlpha: 0 };
  const a = el.anim || el.enter || {};
  const type = a.type || 'fade';
  const delay = a.delay || 0;
  if (type === 'zoom-in' || type === 'kenburns') {           // 环境 Ken Burns: 入场 0.3s 淡入 + 慢速缩放
    out.alpha = VTL.prog(tl, delay, 0.3);
    out.scale = Math.min(1.10, 1 + (el.zoomSpeed || 0.0009) * Math.max(0, tl - delay) * F);
  } else {
    const fn = VTL.ENTRANCES[type] || VTL.ENTRANCES.fade;
    Object.assign(out, fn(VTL.prog(tl, delay, a.duration || VTL.ENTRANCE_DUR)));
    if (type === 'typewriter') out.chars = Math.max(0, Math.min(1, out.chars));
  }
  const ex = el.exit;
  if (ex && ex.type && ex.type !== 'none') {
    const ef = VTL.EXITS[ex.type] || VTL.EXITS.fade;
    const pe = VTL.prog(tl, sceneDur - (ex.duration || VTL.EXIT_DUR) - (ex.lead || 0), ex.duration || VTL.EXIT_DUR);
    if (pe > 0) {
      const e = ef(pe);
      out.alpha *= e.alpha == null ? 1 : e.alpha;
      out.dx += e.dx || 0; out.dy += e.dy || 0; out.blur += e.blur || 0;
      if (e.scale != null) out.scale *= e.scale;
    }
  }
  const em = el.emphasis;
  if (em && em.type) {
    const fnE = VTL.EMPHASIS[em.type] || VTL.EMPHASIS.pulse;
    const d = em.duration || 0.6;
    let pe = VTL.prog(tl, em.at || 0.6, d);
    if (em.repeat) { const period = d + (em.gap || 0.3); pe = (tl >= (em.at || 0.6)) ? VTL.prog(tl % period, 0, d) : 0; }
    if (pe > 0 && pe < 1) { const v = fnE(pe); out.scale *= v.scale || 1; out.dx += v.dx || 0; out.dy += v.dy || 0; out.rot += v.rot || 0; out.glow = Math.max(out.glow, v.glow || 0); out.tint = Math.max(out.tint, v.tint || 0); out.ring = Math.max(out.ring, v.ring || 0); out.ringAlpha = Math.max(out.ringAlpha, v.ringAlpha || 0); out.underline = Math.max(out.underline, v.underline || 0); out.bgAlpha = Math.max(out.bgAlpha, v.bgAlpha || 0); }
  }
  return out;
}
function withTransform(c, box, v, drawFn) {
  const cx = box.x + box.w / 2 + v.dx, cy = box.y + box.h / 2 + v.dy;
  c.save();
  c.globalAlpha *= Math.max(0, Math.min(1, v.alpha));
  if (v.blur > 0.3) c.filter = `blur(${v.blur.toFixed(1)}px)`;
  c.translate(cx, cy); c.rotate((v.rot || 0) * Math.PI / 180); c.scale(v.scale * (v.scaleX || 1), v.scale);
  if (v.clipR < 1) { c.beginPath(); c.rect(-box.w / 2, -box.h / 2, box.w * v.clipR, box.h); c.clip(); }
  c.translate(-cx, -cy);
  drawFn();
  c.restore();
}

/* ---------- 布局: 所有区域均在安全区内，底部为字幕预留 captionBand ----------
 * 数值为"安全区内的相对比例"(0..1)，由 relZone() 映射到安全区像素；caption 存在时底部再裁掉字幕条。 */
const LAYOUTS = {
  'title-top-shot-center': { title: [0, 0, 1, 0.24], zone: [0.08, 0.30, 0.84, 0.70], align: 'center', titleSize: 58 },
  'versus-duo':            { title: [0, 0, 1, 0.22], zone: [0.04, 0.28, 0.92, 0.48], align: 'center', titleSize: 52, duo: true, badgeCenter: [0.5, 0.28 + 0.48 / 2], tagBelow: 0.04 },
  'title-left-shot-right': { title: [0, 0.12, 0.30, 0.76], zone: [0.36, 0.0, 0.64, 0.86], align: 'left', titleSize: 60 },
  'title-top-card-center': { title: [0, 0, 1, 0.22], zone: [0.16, 0.30, 0.68, 0.64], align: 'center', titleSize: 58 },
  'cover-center':          { title: [0.06, 0.18, 0.88, 0.28], subtitle: [0.06, 0.52, 0.88, 0.16], zone: [0.30, 0.74, 0.40, 0.18], align: 'center', titleSize: 70 },
  'bullets-center':        { title: [0.04, 0, 0.92, 0.18], zone: [0.10, 0.26, 0.80, 0.68], align: 'center', titleSize: 52 },
  'end-reveal':            { title: [0, 0.10, 1, 0.18], zone: [0.10, 0.40, 0.80, 0.26], align: 'center', titleSize: 42 },
  'free':                  {},   // 自由布局: 每个元素必须带 zone:[x,y,w,h]（相对可用区比例）；也支持任意布局的元素级 zone 覆盖
};
const SA = VTL.safeArea(W, H, T);
function captionBandH(scene) {
  const cap = scene.caption;
  if (!cap || !(cap.text || (cap.segments && cap.segments.length))) return 0;
  const CP = Object.assign({}, T.caption, cap.style || {});
  return Math.round(H * CP.bottomOffset + CP.size * CP.lineHeight * (CP.maxLines || 2) + CP.size * CP.padY * 2);
}
function zoneRect(L, scene) {           // 安全区 → 去掉字幕条 → 可用区
  const band = captionBandH(scene);
  return { x: SA.x, y: SA.y, w: SA.w, h: SA.h - band };
}
function relZone(b, usable) { return { x: Math.round(usable.x + b[0] * usable.w), y: Math.round(usable.y + b[1] * usable.h), w: Math.round(b[2] * usable.w), h: Math.round(b[3] * usable.h) }; }
function rel2px(b) { return { x: Math.round(b[0] * W), y: Math.round(b[1] * H), w: Math.round(b[2] * W), h: Math.round(b[3] * H) }; }
function elementBox(el, L, shotsIndex, shotsCount, scene) {
  const U = zoneRect(L, scene);
  if (el.zone) return relZone(el.zone, U);   // 元素级 zone 覆盖（free 布局必填）：按 zone 精确放置，跳过自动调整
  let box;
  if (el.type === 'screenshot' || el.type === 'image') {
    if (L.duo && shotsCount >= 2) { const z = relZone(L.zone, U); const gut = Math.round(W * T.gutter); const half = (z.w - gut) / 2; const i = Math.min(shotsIndex, 1); box = { x: z.x + i * (half + gut), y: z.y, w: half, h: z.h }; }
    else box = relZone(L.zone, U);
  } else if (el.type === 'endcard') box = { x: Math.round(U.x + U.w * 0.08), y: relZone(L.zone, U).y, w: Math.round(U.w * 0.84), h: Math.min(110, relZone(L.zone, U).h) };
  else if (el.type === 'badge') {
    const s = el.size || T.text.bodySize; const w = Math.round(s * (String(el.text).length * 1.05 + 1.6)), h = Math.round(s * 2.0);
    let cx = W / 2, y;
    if (el.text === 'VS' && L.badgeCenter) { cx = L.badgeCenter[0] * W; y = U.y + L.badgeCenter[1] * U.h - h / 2; }
    else if (L.tagBelow != null) { const z = relZone(L.zone, U); y = z.y + z.h + Math.round(U.h * L.tagBelow); }   // 卡区正下方、字幕条之上
    else y = U.y + (L.tagY || 0.86) * U.h - h;
    y = Math.max(U.y, Math.min(y, U.y + U.h - h));               // 夹在可用区内
    box = { x: Math.round(cx - w / 2), y: Math.round(y), w, h };
  } else if (el.type === 'bullets') box = relZone(L.zone, U);
  else box = relZone(L.title, U);
  return box;
}

/* ---------- 绘制: 文字(描边在填充下方/阴影/自动缩字/居中) ---------- */
function drawText(c, text, box, opts, v) {
  const size0 = opts.size || T.text.titleSize;
  const minSize = Math.max(14, Math.round(size0 * 0.6));
  const padX = Math.round(size0 * 0.25), padY = opts.padY != null ? opts.padY : Math.round(size0 * 0.18);
  const inner = VTL.padBox(box, padX, padY);
  const lhK = opts.lineHeight || 1.0;
  const fit = VTL.fitText(c, String(text), '{w} {s}px ' + (opts.font || T.text.font), size0, minSize, inner.w, inner.h, lhK);
  const align = opts.align || 'center', valign = opts.valign || 'middle';
  const tb = VTL.fitBox(inner, fit.width + 4, fit.height, align, valign);
  const lh = fit.lineH;
  withTransform(c, tb, v, () => {
    c.font = fit.font; c.textBaseline = 'alphabetic'; c.textAlign = align === 'left' ? 'left' : align === 'right' ? 'right' : 'center';
    const ax = align === 'left' ? tb.x : align === 'right' ? tb.x + tb.w : tb.x + tb.w / 2;
    const baseY = tb.y + (lh - (fit.lineH)) / 2 + fit.lineH * 0.78;
    let shown = fit.lines;
    if (v.chars < 1) { const total = fit.lines.join('').length; let n = Math.ceil(total * v.chars); shown = []; for (const ln of fit.lines) { if (n <= 0) { shown.push(''); continue; } shown.push(ln.slice(0, n)); n -= ln.length; } }
    if (opts.shadow) { c.shadowColor = opts.shadow.color || 'rgba(0,0,0,0.35)'; c.shadowBlur = (opts.shadow.blur || 10) * (1 + v.glow * 2); c.shadowOffsetY = opts.shadow.offsetY || 4; }
    else if (v.glow > 0) { c.shadowColor = opts.glowColor || '#FBE055'; c.shadowBlur = 24 * v.glow; }
    if (opts.stroke) { c.lineJoin = 'round'; c.miterLimit = 2; c.lineWidth = Math.max(2, fit.size * (opts.strokeWidth || 0.12)) + v.glow * fit.size * 0.06; c.strokeStyle = opts.stroke; shown.forEach((ln, i) => c.strokeText(ln, ax, baseY + i * lh)); }
    c.shadowColor = 'transparent'; c.shadowBlur = 0; c.shadowOffsetY = 0;
    c.fillStyle = v.tint > 0 ? blend(opts.color || T.text.color, opts.emphasisColor || '#FBE055', v.tint) : (opts.color || T.text.color);
    shown.forEach((ln, i) => c.fillText(ln, ax, baseY + i * lh));
    if (v.underline > 0) { const uw = Math.min(tb.w, fit.width) * v.underline; c.fillStyle = opts.underlineColor || opts.color || T.text.color; c.fillRect(ax - (align === 'left' ? 0 : align === 'right' ? -uw : uw / 2), baseY + (shown.length - 1) * lh + fit.size * 0.18, uw, Math.max(3, fit.size * 0.06)); }
    if (v.ringAlpha > 0) { c.strokeStyle = opts.ringColor || '#FBE055'; c.lineWidth = 3; c.globalAlpha *= v.ringAlpha; rr(c, tb.x - 10 - 30 * v.ring, tb.y - 8 - 20 * v.ring, tb.w + 20 + 60 * v.ring, tb.h + 16 + 40 * v.ring, 12); c.stroke(); }
  });
  return tb;
}
function blend(a, b, t) { const pa = hex(a), pb = hex(b); const r = pa.map((v, i) => Math.round(v + (pb[i] - v) * t)); return `rgb(${r[0]},${r[1]},${r[2]})`; }
function hex(h) { h = String(h).replace('#', ''); if (h.length === 3) h = h.split('').map(c => c + c).join(''); return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)]; }

function drawShot(c, im, box, el, v) {
  const fr = Object.assign({}, T.card, el.frame || {});
  if (!im) { c.fillStyle = '#ddd'; c.fillRect(box.x, box.y, box.w, box.h); return; }
  const sz = VTL.contain(im.width, im.height, box.w, box.h);
  const b = VTL.fitBox(box, sz.w, sz.h, 'center', 'middle');
  withTransform(c, b, v, () => {
    if (fr.shadow) { c.shadowColor = fr.shadow.color; c.shadowBlur = fr.shadow.blur; c.shadowOffsetY = fr.shadow.offsetY; c.fillStyle = '#fff'; rr(c, b.x, b.y, b.w, b.h, fr.radius); c.fill(); c.shadowColor = 'transparent'; c.shadowBlur = 0; c.shadowOffsetY = 0; }
    c.save(); rr(c, b.x, b.y, b.w, b.h, fr.radius); c.clip(); c.drawImage(im, b.x, b.y, b.w, b.h); c.restore();
    if (fr.border) { c.lineWidth = fr.borderWidth || 3; c.strokeStyle = fr.border; rr(c, b.x + 1.5, b.y + 1.5, b.w - 3, b.h - 3, Math.max(2, fr.radius - 1)); c.stroke(); }
  });
}
function drawBadge(c, el, box, v) {
  const s = el.size || T.text.bodySize;
  withTransform(c, box, v, () => {
    if (el.tiltDeg) { c.translate(box.x + box.w / 2, box.y + box.h / 2); c.rotate(el.tiltDeg * Math.PI / 180); c.translate(-(box.x + box.w / 2), -(box.y + box.h / 2)); }
    c.shadowColor = 'rgba(0,0,0,0.25)'; c.shadowBlur = 8; c.shadowOffsetY = 5;
    c.fillStyle = el.bg || '#FFF9E8'; rr(c, box.x, box.y, box.w, box.h, el.shape === 'tag' ? Math.min(14, box.h / 2) : box.h / 2); c.fill();
    c.shadowColor = 'transparent'; c.shadowBlur = 0; c.shadowOffsetY = 0;
    if (el.border) { c.strokeStyle = el.border; c.lineWidth = 2; rr(c, box.x + 1, box.y + 1, box.w - 2, box.h - 2, el.shape === 'tag' ? 13 : box.h / 2); c.stroke(); }
    c.font = fontStr(T.text.weight, s, T.text.font); c.textBaseline = 'middle'; c.textAlign = 'center';
    c.fillStyle = el.color || T.text.color; c.fillText(el.text, box.x + box.w / 2, box.y + box.h / 2 + 1);
  });
}

function drawShape(c, el, box, v) {   // v1.1: shape 补上实际绘制（此前仅有占位类型不渲染）
  withTransform(c, box, v, () => {
    const kind = el.kind || 'rect';
    if (kind === 'line') {
      const th = el.thickness || Math.max(3, Math.min(box.h, 8));
      const y = box.y + box.h / 2 - th / 2;
      c.fillStyle = el.fill || el.color || T.text.color;
      rr(c, box.x, y, box.w, th, el.radius != null ? el.radius : th / 2); c.fill();
    } else if (kind === 'ellipse') {
      c.beginPath(); c.ellipse(box.x + box.w / 2, box.y + box.h / 2, box.w / 2, box.h / 2, 0, 0, Math.PI * 2);
      if (el.fill) { c.fillStyle = el.fill; c.fill(); }
      if (el.border) { c.lineWidth = el.borderWidth || 3; c.strokeStyle = el.border; c.stroke(); }
    } else {
      const r = el.radius != null ? el.radius : 10;
      if (el.fill) { c.fillStyle = el.fill; rr(c, box.x, box.y, box.w, box.h, r); c.fill(); }
      if (el.border) { c.lineWidth = el.borderWidth || 3; c.strokeStyle = el.border; rr(c, box.x + 1.5, box.y + 1.5, box.w - 3, box.h - 3, Math.max(2, r - 1)); c.stroke(); }
    }
  });
}

/* ---------- 字幕: 无原片字幕时默认白字深色描边；样式继承 theme.caption ----------
 * 支持 caption.text（整场一段）或 caption.segments[{text,start,end}]（分段，与旁白对齐）。 */
function drawCaption(c, cap, tl, sceneDur) {
  const segs = Array.isArray(cap.segments) && cap.segments.length ? cap.segments : (cap.text ? [{ text: cap.text, start: cap.start || 0, end: cap.end == null ? sceneDur : cap.end }] : null);
  if (!segs) return;
  for (const seg of segs) {
    if (!seg.text) continue;
    const t0 = seg.start || 0, t1 = seg.end == null ? sceneDur : seg.end;
    const a = VTL.prog(tl, t0, 0.18) * (1 - VTL.prog(tl, t1 - 0.18, 0.18));
    if (a <= 0) continue;
    drawCaptionLine(c, cap, seg.text, a);
  }
}
function drawCaptionLine(c, cap, text, a) {
  const CP = Object.assign({}, T.caption, cap.style || {});
  if (CP.font == null) CP.font = T.text.font;
  const maxW = Math.round(W * CP.maxWidth);
  const padX = Math.round(CP.size * CP.padX);
  c.save();
  // 先按目标字号测量；超 maxLines 行则逐步缩字号（下限 0.75 倍）以保持行数
  let size = CP.size;
  let f, m;
  for (;;) {
    f = fontStr(T.text.weight, size, CP.font);
    m = VTL.measureText(c, text, f, maxW - padX * 2);
    if (m.lines.length <= CP.maxLines || size <= Math.round(CP.size * 0.75)) break;
    size -= 2;
  }
  const padY2 = Math.round(size * CP.padY);
  const lh = m.lineH * CP.lineHeight;
  const lines = m.lines.slice(0, CP.maxLines);
  const tw = Math.max(...lines.map(l => c.measureText(l).width));
  const bw = Math.ceil(tw + padX * 2), bh = Math.ceil(lines.length * lh + padY2 * 2);
  const sa = VTL.safeArea(W, H, T);
  const bx = Math.round(W / 2 - bw / 2), by = Math.round(sa.y + sa.h - bh - H * CP.bottomOffset);
  const sw = Math.max(2, size * CP.strokeWidth);
  c.globalAlpha = a;
  if (CP.bg) { c.globalAlpha = a * (CP.bgAlpha || 0.6); c.fillStyle = CP.bg; rr(c, bx, by, bw, bh, CP.radius); c.fill(); c.globalAlpha = a; }
  c.font = f; c.textAlign = CP.align === 'left' ? 'left' : 'center'; c.textBaseline = 'alphabetic';
  const ax = CP.align === 'left' ? bx + padX : bx + bw / 2;
  lines.forEach((ln, i) => {
    const y = by + padY2 + m.lineH * 0.78 + i * lh;
    if (CP.stroke) { c.lineJoin = 'round'; c.lineWidth = sw; c.strokeStyle = CP.stroke; c.strokeText(ln, ax, y); }
    c.fillStyle = CP.color; c.fillText(ln, ax, y);
  });
  c.restore();
}

function drawScene(c, si, tl) {
  const s = scenes[si]; const L = LAYOUTS[s.layout] || LAYOUTS['title-top-shot-center'];
  const sd = s.duration;
  if (s.background && s.background.src && IMG[s.background.src]) c.drawImage(IMG[s.background.src], 0, 0, W, H);
  else if (s.background && s.background.color) { c.fillStyle = s.background.color; c.fillRect(0, 0, W, H); }
  else if (s.background && s.background.gradient) { const g = s.background.gradient; const gr = c.createLinearGradient(0, 0, W, H); g.forEach((col, i) => gr.addColorStop(i / (g.length - 1), col)); c.fillStyle = gr; c.fillRect(0, 0, W, H); }
  else { c.fillStyle = '#EEE'; c.fillRect(0, 0, W, H); }
  const shots = (s.elements || []).filter(e => e.type === 'screenshot' || e.type === 'image');
  let si2 = 0;
  const order = ['screenshot', 'image', 'endcard', 'badge', 'shape', 'title', 'eyebrow', 'subtitle', 'body', 'bullets'];
  const els = (s.elements || []).slice().sort((a, b) => order.indexOf(a.type) - order.indexOf(b.type));
  const hasEyebrow = els.some(e => e.type === 'eyebrow');
  for (const el of els) {
    const isShot = el.type === 'screenshot' || el.type === 'image';
    const box = elementBox(el, L, isShot ? si2++ : 0, shots.length, s);
    const v = sampleAnim(el, tl, sd);
    if (v.alpha <= 0.001) continue;
    if (isShot) drawShot(c, IMG[el.src], box, el, v);
    else if (el.type === 'badge') drawBadge(c, el, box, v);
    else if (el.type === 'shape') drawShape(c, el, box, v);
    else if (el.type === 'endcard') {
      withTransform(c, box, v, () => {
        c.shadowColor = 'rgba(0,0,0,0.25)'; c.shadowBlur = 14; c.shadowOffsetY = 9; c.fillStyle = el.bg || '#FFF9E8'; rr(c, box.x, box.y, box.w, box.h, 22); c.fill();
        c.shadowColor = 'transparent'; c.shadowBlur = 0; c.shadowOffsetY = 0;
        if (el.border) { c.strokeStyle = el.border; c.lineWidth = 4; rr(c, box.x + 2, box.y + 2, box.w - 4, box.h - 4, 20); c.stroke(); }
        drawText(c, el.text, box, { size: el.size || 40, color: el.color || T.text.color, align: 'center', valign: 'middle' }, { alpha: 1, dx: 0, dy: 0, scale: 1, scaleX: 1, rot: 0, blur: 0, clipR: 1, chars: 1, glow: 0, tint: 0, ring: 0, ringAlpha: 0, underline: 0, bgAlpha: 0 });
      });
    } else if (['title', 'eyebrow', 'subtitle', 'body'].includes(el.type)) {
      let b = box;
      const eyebrowH = Math.round(H * 0.05);
      if (!el.zone) {   // 带 zone 的元素精确放置，跳过 eyebrow/subtitle 自动调整
        if (el.type === 'eyebrow') b = { x: SA.x, y: SA.y, w: SA.w, h: eyebrowH };
        else if (el.type === 'subtitle') b = { x: box.x, y: box.y + box.h + Math.round(H * 0.015), w: box.w, h: Math.round(H * 0.10) };
        else if (hasEyebrow) b = { x: box.x, y: box.y + eyebrowH + Math.round(H * 0.01), w: box.w, h: Math.max(box.h - eyebrowH - Math.round(H * 0.01), Math.round((L.titleSize || T.text.titleSize) * 1.5)) };
      }
      const sz = el.size || (el.type === 'eyebrow' ? Math.round(T.text.bodySize * 0.8) : L.titleSize || T.text.titleSize);
      const padY = el.type === 'eyebrow' ? Math.round(sz * 0.12) : Math.round(sz * 0.3);
      drawText(c, el.text, b, { size: sz, color: el.color || T.text.color, stroke: el.stroke || null, strokeWidth: 0.1, shadow: el.shadow || null, align: el.align || L.align, valign: 'middle', emphasisColor: el.emphasisColor, padY }, v);
    } else if (el.type === 'bullets') {
      const items = el.items || (el.text ? [].concat(el.text) : []);
      const n = items.length; const rowH = box.h / Math.max(1, n); const stag = (el.anim && el.anim.stagger) || 0.18;
      items.forEach((t, i) => {
        const sub = Object.assign({}, el, { anim: Object.assign({}, el.anim || {}, { type: (el.anim && el.anim.type) || 'fade-up', delay: (el.anim && el.anim.delay || 0) + i * stag }) });
        const vv = sampleAnim(sub, tl, sd);
        if (vv.alpha <= 0.001) return;
        const rb = { x: box.x, y: Math.round(box.y + i * rowH), w: box.w, h: Math.round(rowH) };
        const sz = el.size || T.text.bodySize;
        const bAlign = el.align || L.align || 'center';   // free 布局 L.align 缺省 → 居中
        // bullet 点
        const dot = { x: rb.x, y: rb.y + rb.h / 2 - sz * 0.12, w: sz * 0.24, h: sz * 0.24 };
        if (bAlign !== 'center') { withTransform(c, dot, vv, () => { c.fillStyle = el.bulletColor || el.color || T.text.color; c.beginPath(); c.arc(dot.x + dot.w / 2, dot.y + dot.h / 2, dot.w / 2, 0, Math.PI * 2); c.fill(); }); drawText(c, t, { x: rb.x + sz * 0.5, y: rb.y, w: rb.w - sz * 0.5, h: rb.h }, { size: sz, color: el.color || T.text.color, align: 'left' }, vv); }
        else drawText(c, t, rb, { size: sz, color: el.color || T.text.color, align: 'center' }, vv);
      });
    }
  }
  if (s.caption && (s.caption.text || (s.caption.segments && s.caption.segments.length))) drawCaption(ctx, s.caption, tl, sd);
}

/* ---------- 转场 ---------- */
function render(t) {
  ctx.setTransform(1, 0, 0, 1, 0, 0); ctx.globalAlpha = 1; ctx.filter = 'none';
  ctx.clearRect(0, 0, W, H);
  let si = 0; for (let i = 0; i < scenes.length; i++) if (t >= starts[i] - 1e-6) si = i;
  const prev = si - 1;
  const inTrans = prev >= 0 && t < starts[prev] + scenes[prev].duration;
  if (!inTrans) { drawScene(ctx, si, t - starts[si]); return; }
  const ov = transAt(prev), td = ov.duration, p = VTL.clamp((t - starts[si]) / td, 0, 1), e = VTL.E.outCubic(p);
  const A = () => drawScene(ctx, prev, t - starts[prev]), B = () => drawScene(ctx, si, t - starts[si]);
  switch (ov.type) {
    case 'slideleft': ctx.save(); ctx.translate(-W * e, 0); A(); ctx.restore(); ctx.save(); ctx.translate(W * (1 - e), 0); B(); ctx.restore(); break;
    case 'slideright': ctx.save(); ctx.translate(W * e, 0); A(); ctx.restore(); ctx.save(); ctx.translate(-W * (1 - e), 0); B(); ctx.restore(); break;
    case 'slideup': ctx.save(); ctx.translate(0, -H * e); A(); ctx.restore(); ctx.save(); ctx.translate(0, H * (1 - e)); B(); ctx.restore(); break;
    case 'slidedown': ctx.save(); ctx.translate(0, H * e); A(); ctx.restore(); ctx.save(); ctx.translate(0, -H * (1 - e)); B(); ctx.restore(); break;
    case 'circleopen': A(); ctx.save(); ctx.beginPath(); ctx.arc(W / 2, H / 2, Math.max(0.01, Math.hypot(W, H) / 2 * 1.02 * e), 0, Math.PI * 2); ctx.clip(); B(); ctx.restore(); break;
    case 'circleclose': B(); ctx.save(); ctx.beginPath(); ctx.arc(W / 2, H / 2, Math.max(0.01, Math.hypot(W, H) / 2 * 1.02 * (1 - e)), 0, Math.PI * 2); ctx.clip(); A(); ctx.restore(); break;
    case 'wipeleft': A(); ctx.save(); ctx.beginPath(); ctx.rect(W * e, 0, W, H); ctx.clip(); B(); ctx.restore(); break;
    case 'wiperight': A(); ctx.save(); ctx.beginPath(); ctx.rect(0, 0, W * e, H); ctx.clip(); B(); ctx.restore(); break;
    case 'wipeup': A(); ctx.save(); ctx.beginPath(); ctx.rect(0, H * e, W, H); ctx.clip(); B(); ctx.restore(); break;
    case 'wipedown': A(); ctx.save(); ctx.beginPath(); ctx.rect(0, 0, W, H * e); ctx.clip(); B(); ctx.restore(); break;
    case 'zoomin': ctx.save(); ctx.translate(W / 2, H / 2); ctx.scale(1 + 0.6 * e, 1 + 0.6 * e); ctx.globalAlpha = 1 - e; ctx.translate(-W / 2, -H / 2); A(); ctx.restore(); ctx.save(); ctx.globalAlpha = e; B(); ctx.restore(); break;
    case 'zoomout': ctx.save(); ctx.translate(W / 2, H / 2); ctx.scale(1.6 - 0.6 * e, 1.6 - 0.6 * e); ctx.globalAlpha = e; ctx.translate(-W / 2, -H / 2); B(); ctx.restore(); break;
    case 'blur': ctx.save(); ctx.globalAlpha = 1 - e; ctx.filter = `blur(${(14 * e).toFixed(1)}px)`; A(); ctx.restore(); ctx.save(); ctx.globalAlpha = e; B(); ctx.restore(); break;
    case 'flip': ctx.save(); ctx.translate(W / 2, H / 2); ctx.scale(Math.max(0.02, Math.cos(Math.PI * e)), 1); ctx.globalAlpha = 1 - e; ctx.translate(-W / 2, -H / 2); A(); ctx.restore(); ctx.save(); ctx.translate(W / 2, H / 2); ctx.scale(Math.max(0.02, Math.cos(Math.PI * (1 - e))), 1); ctx.globalAlpha = e; ctx.translate(-W / 2, -H / 2); B(); ctx.restore(); break;
    case 'pushleft': ctx.save(); ctx.translate(-W * e * 0.5, 0); ctx.globalAlpha = 1 - e; A(); ctx.restore(); ctx.save(); ctx.translate(W * (1 - e * 0.5), 0); ctx.globalAlpha = e; B(); ctx.restore(); break;
    case 'diag': ctx.save(); ctx.translate(-W * e, -H * e); A(); ctx.restore(); ctx.save(); ctx.translate(W * (1 - e), H * (1 - e)); B(); ctx.restore(); break;
    case 'cut': (p < 0.5 ? A : B)(); break;
    default: A(); ctx.save(); ctx.globalAlpha = e; B(); ctx.restore();
  }
}

window.ready = false;
(async () => { await preload(); window.TOTAL_FRAMES = TOTAL_FRAMES; window.TOTAL_DURATION = totalDur; window.renderFrame = f => render(f / F);
  /* 质检接口: 返回某场景所有元素的最终几何（与渲染同一套计算） */
  window.layoutReport = () => {
    const out = [];
    scenes.forEach((s, si) => {
      const L = LAYOUTS[s.layout] || LAYOUTS['title-top-shot-center'];
      const els = (s.elements || []).slice().sort((a, b) => ['screenshot','image','endcard','badge','shape','title','eyebrow','subtitle','body','bullets'].indexOf(a.type) - ['screenshot','image','endcard','badge','shape','title','eyebrow','subtitle','body','bullets'].indexOf(b.type));
      const shotCount = els.filter(e => e.type === 'screenshot' || e.type === 'image').length;
      const hasEyebrow = els.some(e => e.type === 'eyebrow');
      let k = 0; const items = [];
      for (const el of els) {
        const isShot = el.type === 'screenshot' || el.type === 'image';
        let box = elementBox(el, L, isShot ? k++ : 0, shotCount, s);
        const eyebrowH = Math.round(H * 0.05);
        if (!el.zone) {   // 与 drawScene 同源: zone 元素跳过自动调整
          if (el.type === 'eyebrow') box = { x: SA.x, y: SA.y, w: SA.w, h: eyebrowH };
          else if (el.type === 'subtitle') box = { x: box.x, y: box.y + box.h + Math.round(H * 0.015), w: box.w, h: Math.round(H * 0.10) };
          else if (['title','body'].includes(el.type) && hasEyebrow) box = { x: box.x, y: box.y + eyebrowH + Math.round(H * 0.01), w: box.w, h: Math.max(box.h - eyebrowH - Math.round(H * 0.01), Math.round((L.titleSize || T.text.titleSize) * 1.5)) };   // 标题区保证 ≥1.5 倍字号高
        }
        let fit = null, truncated = false, autoShrunk = false;
        if (el.text != null && el.type !== 'badge') {
          const size0 = el.size || (el.type === 'eyebrow' ? Math.round(T.text.bodySize * 0.8) : L.titleSize || T.text.titleSize);
          const padY = el.type === 'eyebrow' ? Math.round(size0 * 0.12) : Math.round(size0 * 0.18);
          const inner = VTL.padBox(box, Math.round(size0 * 0.25), padY);
          fit = VTL.fitText(ctx, String(el.text), '{w} {s}px ' + T.text.font, size0, Math.max(14, Math.round(size0 * 0.6)), inner.w, inner.h, 1.0);
          fit.innerH = inner.h; fit.innerW = inner.w;
          truncated = fit.height > inner.h + 1; autoShrunk = fit.size < size0;
        }
        items.push({ type: el.type, text: el.text || null, box, fit, truncated, autoShrunk });
      }
      out.push({ scene: si + 1, layout: s.layout, hasCaption: !!(s.caption && (s.caption.text || (s.caption.segments && s.caption.segments.length))), captionBand: captionBandH(s), usable: zoneRect(L, s), items });
    });
    return { canvas: { W, H }, safe: SA, scenes: out };
  };
  render(0); window.ready = true; })();
