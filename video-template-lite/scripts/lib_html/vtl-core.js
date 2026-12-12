'use strict';
/* vtl-core.js — video-template-lite 共享核心（浏览器/Node 通用）。
 * 提供: 缓动库 / 动画词汇表(进入·退出·强调·转场) / 布局安全(盒模型+安全区+溢出保护) / 主题解析。
 * 被引擎(engine.js)与质检(qc_layout.js)共同引用，保证"渲染"与"校验"用同一套几何。
 */
(function (root) {
  const VTL = {};

  /* ---------- 缓动 ---------- */
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  const E = {
    linear: p => p,
    inCubic: p => p * p * p,
    outCubic: p => 1 - Math.pow(1 - p, 3),
    inOutCubic: p => (p < 0.5 ? 4 * p * p * p : 1 - Math.pow(-2 * p + 2, 3) / 2),
    outQuint: p => 1 - Math.pow(1 - p, 5),
    outExpo: p => (p >= 1 ? 1 : 1 - Math.pow(2, -10 * p)),
    outBack: p => { const c1 = 1.70158, c3 = c1 + 1; return 1 + c3 * Math.pow(p - 1, 3) + c1 * Math.pow(p - 1, 2); },
    outElastic: p => (p <= 0 ? 0 : p >= 1 ? 1 : Math.pow(2, -10 * p) * Math.sin((p * 10 - 0.75) * (2 * Math.PI) / 3) + 1),
    outBounce: p => { const n = 7.5625, d = 2.75; if (p < 1 / d) return n * p * p; if (p < 2 / d) return n * (p -= 1.5 / d) * p + 0.75; if (p < 2.5 / d) return n * (p -= 2.25 / d) * p + 0.9375; return n * (p -= 2.625 / d) * p + 0.984375; },
  };
  const prog = (t, delay, dur) => clamp((t - delay) / Math.max(dur, 0.01), 0, 1);

  /* ---------- 动画词汇表（闭集） ----------
   * enter:  tl∈[delay, delay+dur] 入场
   * exit:   tl∈[sceneDur-exitDur, sceneDur] 退场
   * emphasis: 在 at 时刻触发一次的强调脉冲
   * 每个 entry 返回 {alpha, dx, dy, scale, rot} 增量（叠加到静态几何上）
   */
  const ENTRANCE_DUR = 0.45;   // 入场统一上限
  const EXIT_DUR = 0.35;       // 退场统一时长
  const ENTRANCES = {
    fade:        (p) => ({ alpha: p }),
    'fade-up':   (p) => ({ alpha: Math.min(1, p * 2.2), dy: 28 * (1 - E.outCubic(p)) }),
    'fade-down': (p) => ({ alpha: Math.min(1, p * 2.2), dy: -28 * (1 - E.outCubic(p)) }),
    'slide-left':(p) => ({ alpha: Math.min(1, p * 2.2), dx: 80 * (1 - E.outQuint(p)) }),
    'slide-right':(p) => ({ alpha: Math.min(1, p * 2.2), dx: -80 * (1 - E.outQuint(p)) }),
    'slide-up':  (p) => ({ alpha: Math.min(1, p * 2.2), dy: 90 * (1 - E.outQuint(p)) }),
    'drop-back': (p) => ({ alpha: Math.min(1, p * 2.5), dy: 50 * (1 - E.outBack(p)) }),
    pop:         (p) => ({ alpha: Math.min(1, p * 3), scale: 0.55 + 0.45 * E.outBack(p) }),
    zoom:        (p) => ({ alpha: Math.min(1, p * 2.5), scale: 0.7 + 0.3 * E.outCubic(p) }),
    'zoom-out':  (p) => ({ alpha: Math.min(1, p * 2.5), scale: 1.35 - 0.35 * E.outCubic(p) }),
    bounce:      (p) => ({ alpha: Math.min(1, p * 3), dy: -40 * (1 - E.outBounce(p)) }),
    elastic:     (p) => ({ alpha: Math.min(1, p * 3), scale: 0.6 + 0.4 * E.outElastic(p) }),
    spin:        (p) => ({ alpha: Math.min(1, p * 3), scale: 0.5 + 0.5 * E.outBack(p), rot: -180 * (1 - E.outCubic(p)) }),
    flip:        (p) => ({ alpha: Math.min(1, p * 3), scaleX: 0.05 + 0.95 * E.outBack(p) }),
    wipe:        (p) => ({ alpha: 1, clipR: p }),
    blur:        (p) => ({ alpha: Math.min(1, p * 2.2), blur: 18 * (1 - E.outCubic(p)) }),
    typewriter:  (p) => ({ alpha: 1, chars: p }),
  };
  const EXITS = {
    fade:         (p) => ({ alpha: 1 - p }),
    'fade-up':    (p) => ({ alpha: 1 - p, dy: -28 * E.inCubic(p) }),
    'fade-down':  (p) => ({ alpha: 1 - p, dy: 28 * E.inCubic(p) }),
    'slide-left': (p) => ({ alpha: 1 - Math.min(1, p * 1.5), dx: -80 * E.inCubic(p) }),
    'slide-right':(p) => ({ alpha: 1 - Math.min(1, p * 1.5), dx: 80 * E.inCubic(p) }),
    'slide-up':   (p) => ({ alpha: 1 - Math.min(1, p * 1.5), dy: -90 * E.inCubic(p) }),
    shrink:       (p) => ({ alpha: 1 - p, scale: 1 - 0.3 * E.inCubic(p) }),
    zoom:         (p) => ({ alpha: 1 - p, scale: 1 + 0.4 * E.inCubic(p) }),
    blur:         (p) => ({ alpha: 1 - p, blur: 16 * p }),
  };
  /* 强调: at 触发，dur 内完成一次脉冲，之后回到静态 */
  const EMPHASIS = {
    pulse:      (p) => ({ scale: 1 + 0.08 * Math.sin(p * Math.PI) }),
    'pulse-lg': (p) => ({ scale: 1 + 0.16 * Math.sin(p * Math.PI) }),
    wiggle:     (p) => ({ rot: 4 * Math.sin(p * Math.PI * 4) * (1 - p) }),
    shake:      (p) => ({ dx: 6 * Math.sin(p * Math.PI * 8) * (1 - p) }),
    glow:       (p) => ({ glow: 1 * Math.sin(p * Math.PI) }),
    highlight:  (p) => ({ bgAlpha: Math.sin(p * Math.PI) }),
    underline:  (p) => ({ underline: E.outCubic(Math.min(1, p * 2)) }),
    'color-pop':(p) => ({ tint: Math.sin(p * Math.PI) }),
    bounce:     (p) => ({ dy: -18 * Math.sin(p * Math.PI) }),
    'ring':     (p) => ({ ring: E.outCubic(p), ringAlpha: 1 - p }),
  };
  const TRANSITIONS = ['cut', 'fade', 'slideleft', 'slideright', 'slideup', 'slidedown',
    'circleopen', 'circleclose', 'wipeleft', 'wiperight', 'wipeup', 'wipedown',
    'zoomin', 'zoomout', 'blur', 'flip', 'pushleft', 'diag'];

  /* ---------- 主题解析 ---------- */
  const DEFAULT_THEME = {
    safeMargin: { x: 0.06, y: 0.07 },         // 安全区：左右 6% 上下 7%
    gutter: 0.02,                              // 元素间距（占画布宽）
    text: { font: '"Microsoft YaHei", "PingFang SC", sans-serif', weight: 700, color: '#1F1F1F',
            titleSize: 60, bodySize: 34, shadow: null, stroke: null, letterSpacing: 0 },
    caption: { font: null, size: 34, color: '#FFFFFF', stroke: '#1F1F1F', strokeWidth: 0.12,
               bg: null, bgAlpha: 0, radius: 8, padX: 0.6, padY: 0.45, bottomOffset: 0.08,
               maxWidth: 0.82, align: 'center', maxLines: 2, lineHeight: 1.35 },
    card: { radius: 14, shadow: { color: 'rgba(0,0,0,0.30)', blur: 14, offsetY: 8 }, border: null },
  };
  function deepMerge(base, over) {
    const out = Array.isArray(base) ? base.slice() : Object.assign({}, base);
    if (!over) return out;
    for (const k of Object.keys(over)) {
      const v = over[k];
      if (v && typeof v === 'object' && !Array.isArray(v) && base && typeof base[k] === 'object' && !Array.isArray(base[k])) out[k] = deepMerge(base[k], v);
      else out[k] = v;
    }
    return out;
  }
  function resolveTheme(spec) { return deepMerge(DEFAULT_THEME, (spec && spec.theme) || {}); }

  /* ---------- 布局安全（盒模型） ---------- */
  /* Box = {x,y,w,h} 画布像素。所有元素都必须先得到一个合法 Box 再绘制。 */
  function safeArea(W, H, theme) {
    const mx = Math.round(W * theme.safeMargin.x), my = Math.round(H * theme.safeMargin.y);
    return { x: mx, y: my, w: W - mx * 2, h: H - my * 2 };
  }
  /* 文本测量：返回自动换行后的行数组与实际尺寸。ctx 可为 null（用估算）。 */
  function measureText(ctx, text, font, maxWidth) {
    const lines = [];
    const paras = String(text == null ? '' : text).split(/\r?\n/);
    let wMax = 0, lineH = 0;
    for (const para of paras) {
      if (para === '') { lines.push(''); continue; }
      let cur = '';
      for (const ch of para) {                 // 逐字符换行（中英混排安全）
        const test = cur + ch;
        const w = ctx ? ctx.measureText(test).width : test.length * parseInt(font) * 0.6 || 0;
        if (w > maxWidth && cur) { lines.push(cur); wMax = Math.max(wMax, ctx ? ctx.measureText(cur).width : cur.length * 10); cur = ch; }
        else cur = test;
      }
      if (cur) { lines.push(cur); wMax = Math.max(wMax, ctx ? ctx.measureText(cur).width : cur.length * 10); }
    }
    if (ctx) {
      const m = ctx.measureText('国Ag');
      // fontBoundingBox 已含字体的自然行距(≈1.3em)，lineHeightK 仅作 ≥1 的微调
      lineH = Math.round((m.fontBoundingBoxAscent || parseInt(font) * 1.1) + (m.fontBoundingBoxDescent || parseInt(font) * 0.3));
    } else lineH = Math.round(parseInt(font) * 1.3);
    return { lines, width: wMax, lineH, height: lines.length * lineH };
  }
  /* 把 contain 后的尺寸 + 对齐方式 → 绝对 Box（始终限制在 container 内） */
  function fitBox(container, w, h, align, valign) {
    w = Math.min(w, container.w); h = Math.min(h, container.h);
    let x = container.x, y = container.y;
    if (align === 'center') x += (container.w - w) / 2;
    else if (align === 'right') x += container.w - w;
    if (valign === 'middle') y += (container.h - h) / 2;
    else if (valign === 'bottom') y += container.h - h;
    return { x: Math.round(x), y: Math.round(y), w: Math.round(w), h: Math.round(h) };
  }
  /* 内边距盒：文字/内容永远不贴边 */
  function padBox(box, padX, padY) {
    return { x: box.x + padX, y: box.y + padY, w: Math.max(1, box.w - padX * 2), h: Math.max(1, box.h - padY * 2) };
  }
  /* 图片 contain */
  function contain(iw, ih, bw, bh) {
    const r = Math.min(bw / iw, bh / ih);
    return { w: Math.max(1, Math.round(iw * r)), h: Math.max(1, Math.round(ih * r)), r };
  }
  /* 自动缩字号直到文字放进盒（下限 minScale），返回最终字号与行布局 */
  function fitText(ctx, text, fontTmpl, size, minSize, maxWidth, maxHeight, lineHeightK) {
    let s = size;
    const k = Math.max(1, lineHeightK || 1.0);
    for (;;) {
      const f = fontTmpl.replace('{w}', '700').replace('{s}', String(s));   // {w}=weight 占位，未指定则 700
      if (ctx) ctx.font = f;
      const m = measureText(ctx, text, f, maxWidth);
      const lh = Math.round(m.lineH * k);
      if ((m.lines.length * lh <= maxHeight || s <= minSize) && s > 0) {
        return { size: s, font: f, lines: m.lines, lineH: lh, width: m.width, height: m.lines.length * lh };
      }
      s -= 2;
    }
  }
  /* 元素间碰撞检测（质检用） */
  function overlaps(a, b, tol) {
    tol = tol == null ? 0 : tol;
    return !(a.x + a.w <= b.x + tol || b.x + b.w <= a.x + tol || a.y + a.h <= b.y + tol || b.y + b.h <= a.y + tol);
  }
  function inside(inner, outer, tol) {
    tol = tol == null ? 0 : tol;
    return inner.x >= outer.x - tol && inner.y >= outer.y - tol && inner.x + inner.w <= outer.x + outer.w + tol && inner.y + inner.h <= outer.y + outer.h + tol;
  }

  VTL.E = E; VTL.prog = prog; VTL.clamp = clamp;
  VTL.ENTRANCES = ENTRANCES; VTL.EXITS = EXITS; VTL.EMPHASIS = EMPHASIS; VTL.TRANSITIONS = TRANSITIONS;
  VTL.ENTRANCE_DUR = ENTRANCE_DUR; VTL.EXIT_DUR = EXIT_DUR;
  VTL.DEFAULT_THEME = DEFAULT_THEME; VTL.resolveTheme = resolveTheme; VTL.deepMerge = deepMerge;
  VTL.safeArea = safeArea; VTL.measureText = measureText; VTL.fitBox = fitBox; VTL.padBox = padBox;
  VTL.contain = contain; VTL.fitText = fitText; VTL.overlaps = overlaps; VTL.inside = inside;
  root.VTL = VTL;
  if (typeof module !== 'undefined' && module.exports) module.exports = VTL;
})(typeof globalThis !== 'undefined' ? globalThis : window);
