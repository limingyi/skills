'use strict';
/* capture_frames.js — Playwright 逐帧截屏（浏览器本地优先链）。
 * 顺序: 系统 Chrome → 系统 Edge → 本地缓存绑定 Chromium → （都无时）触发 npx playwright install chromium 下载。
 * 用法: node capture_frames.js --html <file> --out <dir> [--fps 30] [--quality 90] [--w 1280] [--h 720]
 *       [--list frame-list.json]   只截指定帧号数组（增量渲染）；缺省截全部 0..TOTAL-1
 */
const fs = require('fs');
const path = require('path');

function arg(name, def) {
  const i = process.argv.indexOf('--' + name);
  return i >= 0 ? process.argv[i + 1] : def;
}

(async () => {
  const html = path.resolve(arg('html'));
  const out = path.resolve(arg('out'));
  const fps = parseInt(arg('fps', '30'), 10);
  const quality = parseInt(arg('quality', '90'), 10);
  const W = parseInt(arg('w', '1280'), 10);
  const H = parseInt(arg('h', '720'), 10);
  const listPath = arg('list');
  let frameList = null;
  if (listPath) {
    frameList = JSON.parse(fs.readFileSync(path.resolve(listPath), 'utf8'));
    if (!Array.isArray(frameList) || !frameList.length) { console.log('[capture] empty frame list, nothing to do'); process.exit(0); }
  }

  const { chromium } = require('playwright');
  const baseArgs = {
    headless: true,
    args: ['--hide-scrollbars', '--force-device-scale-factor=1', '--disable-lcd-text'],
  };
  let browser = null, used = '';
  for (const channel of ['chrome', 'msedge']) {                       // 本地优先：系统浏览器
    try {
      browser = await chromium.launch(Object.assign({ channel }, baseArgs));
      used = channel + ' (system)';
      break;
    } catch (e) {
      console.log('[browser] channel ' + channel + ' unavailable: ' + String(e.message).split('\n')[0]);
    }
  }
  if (!browser) {
    try {                                                             // 其次：本地缓存的绑定 Chromium
      browser = await chromium.launch(baseArgs);
      used = 'bundled chromium (cached)';
    } catch (e) {                                                     // 最后：触发下载
      console.log('[browser] no local browser, downloading chromium (~170MB) …');
      const { execSync } = require('child_process');
      execSync('npx playwright install chromium', { stdio: 'inherit' });
      browser = await chromium.launch(baseArgs);
      used = 'chromium (downloaded)';
    }
  }
  console.log('[browser] using ' + used);

  const page = await browser.newPage({ viewport: { width: W, height: H }, deviceScaleFactor: 1 });
  await page.goto('file:///' + html.replace(/\\/g, '/'), { waitUntil: 'load', timeout: 60000 });
  await page.waitForFunction('window.ready === true', null, { timeout: 60000 });
  const total = await page.evaluate('window.TOTAL_FRAMES');
  const dur = await page.evaluate('window.TOTAL_DURATION');
  console.log('[capture] frames=' + total + ' duration=' + Number(dur).toFixed(2) + 's');
  fs.mkdirSync(out, { recursive: true });
  const indices = frameList ? frameList : Array.from({ length: total }, (_, i) => i);
  for (const f of indices) if (f < 0 || f >= total) { console.error('[capture] frame ' + f + ' out of range (total=' + total + ')'); process.exit(1); }
  if (frameList) console.log('[capture] incremental: ' + indices.length + '/' + total + ' frames');

  const t0 = Date.now();
  let done = 0;
  for (const i of indices) {
    await page.evaluate(f => window.renderFrame(f), i);
    await page.screenshot({
      path: path.join(out, 'f' + String(i).padStart(5, '0') + '.jpg'),
      type: 'jpeg', quality,
    });
    done++;
    if (done % 200 === 1 || done === indices.length) {
      const dt = (Date.now() - t0) / 1000;
      console.log('[capture] ' + done + '/' + indices.length + ' (' + dt.toFixed(0) + 's, ' + (dt / done * 1000).toFixed(0) + 'ms/f)');
    }
  }
  await browser.close();
  console.log('[capture] done, ' + indices.length + ' frames');
})().catch(e => { console.error(e); process.exit(1); });
