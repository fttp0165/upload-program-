// T175:教學導覽(每頁各自導覽)的瀏覽器實測 —— 以 T172 的頁面快照 + app/static/tour.js 在 Chromium 實跑。
//
// 快照產生時會拿掉 <script>,這裡逐頁把 tour.js 注入回去。失敗時以非 0 結束。
//
// 用法(🖥️ WSL · 工作目錄 ~/upload-program-;需要 Node 與 Playwright + Chromium):
//   python tools/ui_snapshots/export_html.py && node tools/ui_snapshots/check_tour.mjs

import { createRequire } from 'node:module';
import { join, resolve, dirname } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const { chromium } = createRequire(import.meta.url)('playwright');
const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..', '..');
const SNAP = join(ROOT, 'docs', 'ui-snapshots');
const TOUR = join(ROOT, 'app', 'static', 'tour.js');

const browser = await chromium.launch();
// reducedMotion:框的移動動畫關掉(app.css 的 prefers-reduced-motion),位置檢查才不會量到半路上
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: 'zh-TW', reducedMotion: 'reduce' });
const results = [];
const errors = [];

async function open(folder) {
  const p = await ctx.newPage();
  p.on('pageerror', (e) => errors.push(`${folder}: ${e.message}`));
  await p.goto(pathToFileURL(join(SNAP, folder, 'index.html')).href);
  await p.addScriptTag({ path: TOUR });
  await p.waitForTimeout(150);
  return p;
}
const title = (p) => p.locator('#tour-title').textContent();
const ringAround = (p, name) => p.evaluate((n) => {
  const ring = document.querySelector('.tour-ring');
  const el = [...document.querySelectorAll(`[data-tour="${n}"]`)].find((x) => x.getClientRects().length);
  if (!ring || ring.hidden || !el) return false;
  const a = ring.getBoundingClientRect(), b = el.getBoundingClientRect();
  return a.left <= b.left && a.top <= b.top && a.right >= b.right && a.bottom >= b.bottom;
}, name);
// 點擊失敗不中斷整支檢查:記一筆失敗,後面照跑(才看得出是哪一步開始走偏)
async function click(locator, name) {
  try { await locator.click({ timeout: 3000 }); } catch (e) { results.push([false, `點擊:${name}`, e.message.split('\n')[0]]); }
}
async function check(name, fn) {
  let ok = false, detail = '';
  try { ok = await fn(); } catch (e) { detail = e.message.split('\n')[0]; }
  results.push([ok, name, detail]);
}
const launch = (p) => p.locator('.tour-launch');
const next = (p) => p.locator('.tour-box button', { hasText: /^(下一步|完成)$/ });

// 走完一頁:每一步檢查標題與框,最後一步要有「接下來」提示並寫「完成」
async function walk(folder, expected) {
  const p = await open(folder);
  await check(`${folder}:右下角「這頁怎麼用」在 JS 載入後出現`, () => launch(p).isVisible());
  await click(launch(p), `${folder} 啟動`);
  for (let i = 0; i < expected.length; i++) {
    const [want, target] = expected[i];
    await check(`${folder} 第 ${i + 1}/${expected.length} 步:${want}`, async () => (await title(p)) === want && ringAround(p, target));
    if (i === expected.length - 1) {
      await check(`${folder}:最後一步有「接下來」提示、按鈕寫「完成」`, async () =>
        (await p.locator('.tour-next').isVisible()) && (await p.locator('.tour-next').textContent()).startsWith('接下來:')
        && (await next(p).textContent()) === '完成');
    } else {
      await check(`${folder} 第 ${i + 1} 步沒有「接下來」提示`, () => p.locator('.tour-next').isHidden());
    }
    await click(next(p), `${folder} ${want}`);
  }
  await check(`${folder}:完成後泡泡與框都關閉、焦點回到入口`, async () =>
    (await p.locator('.tour-box').isHidden()) && (await p.locator('.tour-ring').isHidden())
    && (await p.evaluate(() => document.activeElement && document.activeElement.classList.contains('tour-launch'))));
  await p.close();
}

await walk('01-home', [['搜尋專案', 'search'], ['專案清單', 'project-list'], ['標籤', 'tags'], ['建立專案', 'new-project']]);
await walk('21-project-outsider', [['最新版本', 'latest'], ['下載', 'download'], ['SHA-256 校驗碼', 'hash'], ['程式碼下載申請', 'access-request'], ['版本歷史', 'release-history']]);
// 擁有者:沒有申請區(自動略過),有「建立新版本」
await walk('02-project', [['最新版本', 'latest'], ['下載', 'download'], ['SHA-256 校驗碼', 'hash'], ['版本歷史', 'release-history'], ['建立新版本', 'new-release']]);
await walk('04-project-new', [['填寫專案資料', 'project-form']]);
await walk('07-release-new', [['填寫版本號與說明', 'release-form']]);
await walk('08-upload', [['上傳三類檔案', 'upload-cards'], ['送審', 'submit-review']]);

// 首頁橫幅的入口啟動的是同一個導覽
let p = await open('01-home');
await click(p.locator('.overview-hero [data-tour-launch]'), '首頁橫幅入口');
await check('首頁橫幅「開始導覽」啟動首頁導覽', async () => (await title(p)) === '搜尋專案');
await click(next(p), '下一步');
await click(p.locator('.tour-box button', { hasText: '上一步' }), '上一步');
await check('上一步回到第 1 步,第 1 步沒有「上一步」', async () =>
  (await title(p)) === '搜尋專案' && (await p.locator('.tour-box button', { hasText: '上一步' }).isHidden()));
await check('泡泡有對話框語意且取得焦點', () => p.evaluate(() => {
  const b = document.querySelector('.tour-box');
  return b.getAttribute('role') === 'dialog' && b.getAttribute('aria-labelledby') === 'tour-title'
    && b.getAttribute('aria-describedby') === 'tour-text' && document.activeElement === b;
}));
await p.keyboard.press('Escape');
await check('Esc 結束導覽', () => p.locator('.tour-box').isHidden());
await check('全程沒有寫入任何瀏覽器儲存', () => p.evaluate(() => sessionStorage.length === 0 && localStorage.length === 0));
await p.close();

// 沒有導覽的頁面:入口不出現
for (const folder of ['10-help', '12-issues', '15-admin']) {
  p = await open(folder);
  await check(`${folder}:沒有導覽的頁面不出現「這頁怎麼用」`, () => launch(p).isHidden());
  await p.close();
}

await browser.close();
let failed = 0;
for (const [ok, name, detail] of results) {
  console.log(`${ok ? '✅' : '❌'} ${name}${ok || !detail ? '' : `  (${detail})`}`);
  if (!ok) failed++;
}
for (const e of errors) { console.log(`❌ 頁面錯誤:${e}`); failed++; }
console.log(`\n${results.length - failed}/${results.length} 通過`);
process.exit(failed ? 1 : 0);
