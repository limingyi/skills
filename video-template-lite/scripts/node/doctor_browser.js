'use strict';
/* doctor_browser.js — 检测可用浏览器链（chrome → msedge → 缓存 chromium），只测不下载。
 * 输出: 最后一行 JSON {"ok":bool, "used":str, "hint":str}，供 vtl.py doctor 解析。 */
(async () => {
  const { chromium } = require('playwright');
  const baseArgs = { headless: true, args: ['--hide-scrollbars'] };
  for (const channel of ['chrome', 'msedge']) {
    try {
      const b = await chromium.launch(Object.assign({ channel }, baseArgs));
      await b.close();
      console.log(JSON.stringify({ ok: true, used: channel + ' (system)' }));
      return;
    } catch (e) { /* 下一个 */ }
  }
  try {
    const b = await chromium.launch(baseArgs);
    await b.close();
    console.log(JSON.stringify({ ok: true, used: 'bundled chromium (cached)' }));
    return;
  } catch (e) { /* 全部不可用 */ }
  console.log(JSON.stringify({
    ok: false, used: '',
    hint: '无系统 Chrome/Edge 且无缓存 Chromium；首次渲染会自动下载 (~170MB)，或先安装系统浏览器',
  }));
})().catch(e => { console.log(JSON.stringify({ ok: false, used: '', hint: String(e.message || e).split('\n')[0] })); });
