'use strict';
/* qc_layout.js — 布局质检。
 * 加载与渲染完全相同的引擎（engine.js + 同一 spec），读取 window.layoutReport() 的真实几何，
 * 检测: 越画布 / 越安全区 / 文字截断 / 元素重叠 / 字幕遮挡 / 字幕超行。
 * 用法: node qc_layout.js --spec <video-spec.json> [--out report.json]
 * 退出码: 0 无 ERROR / 1 有 ERROR / 2 环境错误
 */
const fs = require('fs');
const path = require('path');
const { chromium } = require('playwright');
const VTL = require(path.join(__dirname, '..', 'lib_html', 'vtl-core.js'));   // Node 侧同一份几何库

function arg(n, d) { const i = process.argv.indexOf('--' + n); return i >= 0 ? process.argv[i + 1] : d; }

(async () => {
  const specPath = path.resolve(arg('spec'));
  const spec = JSON.parse(fs.readFileSync(specPath, 'utf8').replace(/^\uFEFF/, ''));   // 兼容带 BOM
  const base = path.dirname(specPath);
  const core = fs.readFileSync(path.join(__dirname, '..', 'lib_html', 'vtl-core.js'), 'utf8');
  const engine = fs.readFileSync(path.join(__dirname, '..', 'lib_html', 'engine.js'), 'utf8').replace('__SPEC_JSON__', JSON.stringify(spec));
  const W = spec.canvas.width, H = spec.canvas.height;

  let browser;
  for (const channel of ['chrome', 'msedge']) { try { browser = await chromium.launch({ channel, headless: true }); break; } catch (e) { /* 下一个 */ } }
  if (!browser) browser = await chromium.launch({ headless: true });
  const page = await browser.newPage({ viewport: { width: W, height: H } });
  const html = `<!doctype html><meta charset='utf-8'><base href='file:///${base.replace(/\\/g, '/')}/'><style>html,body{margin:0}</style><canvas id='stage'></canvas><script>${core}</script><script>${engine}</script>`;
  await page.setContent(html, { waitUntil: 'load' });
  await page.waitForFunction('window.ready === true', null, { timeout: 30000 });
  const rep = await page.evaluate(() => window.layoutReport());
  await browser.close();

  const issues = [];
  const W_ = rep.canvas.W, H_ = rep.canvas.H, sa = rep.safe;
  for (const sc of rep.scenes) {
    const textBottomLimit = sc.hasCaption ? sc.usable.y + sc.usable.h : H_;
    for (const it of sc.items) {
      const b = it.box, label = it.text ? `「${String(it.text).slice(0, 18)}」` : '';
      if (b.x < 0 || b.y < 0 || b.x + b.w > W_ || b.y + b.h > H_) issues.push({ level: 'ERROR', scene: sc.scene, el: it.type, msg: '元素越出画布', text: it.text });
      else if ((b.x < sa.x - 1 || b.y < sa.y - 1 || b.x + b.w > sa.x + sa.w + 1) && it.type !== 'eyebrow') issues.push({ level: 'WARN', scene: sc.scene, el: it.type, msg: '元素超出安全区', text: it.text });
      if (it.truncated) issues.push({ level: 'ERROR', scene: sc.scene, el: it.type, msg: `文字截断(最小字号仍放不下): 需 ${Math.round(it.fit.height)}px 有 ${it.fit.innerH}px`, text: it.text });
      if (it.autoShrunk && !it.truncated) issues.push({ level: 'INFO', scene: sc.scene, el: it.type, msg: `文字自动缩号 ${it.fit.size}px`, text: it.text });
      if (sc.hasCaption && ['screenshot', 'image', 'endcard', 'bullets'].includes(it.type) && b.y + b.h > textBottomLimit + 1)
        issues.push({ level: 'WARN', scene: sc.scene, el: it.type, msg: '元素与字幕区重叠', text: it.text, bottom: b.y + b.h, captionTop: textBottomLimit });
    }
    for (let i = 0; i < sc.items.length; i++) for (let j = i + 1; j < sc.items.length; j++) {
      const a = sc.items[i], b = sc.items[j];
      // 设计意图重叠: VS 徽章居中压在双卡间隙(在上层)、标题/正文与副标题上下相邻、shape 为装饰性背景(文字压卡)
      const vsBadge = (a.type === 'badge' && a.text === 'VS' && (b.type === 'screenshot' || b.type === 'image')) || (b.type === 'badge' && b.text === 'VS' && (a.type === 'screenshot' || a.type === 'image'));
      const design = (a.type === 'title' && b.type === 'eyebrow') || (a.type === 'eyebrow' && b.type === 'title') || vsBadge || ((a.type === 'title' || a.type === 'body') && b.type === 'subtitle') || a.type === 'shape' || b.type === 'shape';
      if (!design && VTL.overlaps(a.box, b.box, -4)) issues.push({ level: 'WARN', scene: sc.scene, el: `${a.type}×${b.type}`, msg: '元素重叠', a: a.text, b: b.text });
    }
  }
  // 字幕行数
  const capIssues = await (async () => {
    const b2 = await chromium.launch({ channel: 'chrome', headless: true }).catch(() => chromium.launch({ headless: true }));
    const p2 = await b2.newPage();
    const r = await p2.evaluate(({ spec, core }) => {
      new Function(core.replace('root.VTL = VTL;', 'globalThis.VTL = VTL;').replace("typeof module !== 'undefined' && module.exports", 'false'))();
      const T = VTL.resolveTheme(spec); const c = document.createElement('canvas').getContext('2d'); const out = [];
      (spec.scenes || []).forEach((s, i) => {
        const cap = s.caption; if (!cap) return;
        const CP = Object.assign({}, T.caption, cap.style || {});
        const segs = cap.segments && cap.segments.length ? cap.segments : (cap.text ? [{ text: cap.text }] : []);
        c.font = `700 ${CP.size}px ${CP.font || T.text.font}`;
        for (const sg of segs) { const m = VTL.measureText(c, sg.text, c.font, Math.round(spec.canvas.width * CP.maxWidth) - Math.round(CP.size * CP.padX) * 2); if (m.lines.length > CP.maxLines) out.push({ level: 'WARN', scene: i + 1, el: 'caption', msg: `字幕超过 ${CP.maxLines} 行将截断`, text: sg.text }); }
      });
      return out;
    }, { spec, core });
    await b2.close(); return r;
  })();
  issues.push(...capIssues);
  const summary = { errors: issues.filter(i => i.level === 'ERROR').length, warnings: issues.filter(i => i.level === 'WARN').length, info: issues.filter(i => i.level === 'INFO').length };
  const result = { ok: summary.errors === 0, summary, issues, scenes: rep.scenes.map(s => ({ scene: s.scene, layout: s.layout, captionBand: s.captionBand, items: s.items.map(i => ({ type: i.type, box: i.box, size: i.fit && i.fit.size, truncated: i.truncated })) })) };
  if (arg('out')) fs.writeFileSync(path.resolve(arg('out')), JSON.stringify(result, null, 2));
  console.log(JSON.stringify(summary));
  for (const i of issues) if (i.level !== 'INFO') console.log(`[${i.level}] S${i.scene} ${i.el} ${i.msg}${i.text ? ' 「' + String(i.text).slice(0, 20) + '」' : ''}`);
  process.exit(summary.errors ? 1 : 0);
})().catch(e => { console.error(e.message || e); process.exit(2); });
