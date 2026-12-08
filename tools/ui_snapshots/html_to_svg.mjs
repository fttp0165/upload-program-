// T172:把 docs/ui-snapshots/<頁>/index.html 轉成可編輯的 SVG 線框(page.svg)與比對用截圖(preview.png)。
//
// 為什麼不手繪:手繪的線框跟網站會漂移。這裡用 Chromium 實際排版,讀出每個可見元素的
// 位置、大小、背景、框線、圓角、文字、字級與顏色,轉成獨立的 <rect> / <text> 元素,
// 並依頁面結構(header / nav / main / section / form …)分組 —— 在 Figma / Illustrator
// 裡每一塊都能個別選取、搬動、改色。
//
// 不是截圖:SVG 裡沒有嵌入整頁點陣圖;只有網站本身就是點陣的 logo 以 <image> 引用,
// 頁面內嵌的向量圖示(側欄圖示、教學頁流程圖)原樣保留為向量。
//
// 用法(🖥️ WSL · 工作目錄 ~/upload-program-;需要 Node 與 Playwright + Chromium):
//   node tools/ui_snapshots/html_to_svg.mjs              # 轉全部頁面
//   node tools/ui_snapshots/html_to_svg.mjs 08-upload    # 只轉指定頁
//
// 輸出寬度固定 1440 px(桌機版);另以 390 px 產一份手機版 page-mobile.svg。

import { createRequire } from 'node:module';
import { existsSync, readdirSync, writeFileSync } from 'node:fs';
import { join, resolve, dirname } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

// 用 require 而不是 import:Playwright 常是全域安裝,ESM 的 import 不會到全域路徑找套件。
const { chromium } = createRequire(import.meta.url)('playwright');

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..', '..');
const OUT = join(ROOT, 'docs', 'ui-snapshots');
const VIEWPORTS = [
  { name: 'page', width: 1440, height: 900 },
  { name: 'page-mobile', width: 390, height: 844 },
];

// 在頁面內執行:把 ::before / ::after 變成真的 <span>(帶上計算後的全部樣式),
// 讓下面的走訪看得到它們 —— 麵包屑的「/」、上傳卡片頂端的色條、下拉箭頭都是偽元素。
// 原本的偽元素以樣式表關掉,版面不變(同一個位置換成一個長得一樣的真元素)。
function materializePseudo() {
  const style = document.createElement('style');
  style.textContent = '[data-ui-pb]::before{content:none!important}[data-ui-pa]::after{content:none!important}';
  const jobs = [];
  for (const el of document.querySelectorAll('body *')) {
    if (el instanceof SVGElement || ['INPUT', 'TEXTAREA', 'SELECT', 'IMG', 'BR'].includes(el.tagName)) continue;
    for (const which of ['before', 'after']) {
      const cs = getComputedStyle(el, '::' + which);
      const c = cs.content;
      if (!c || c === 'none' || c === 'normal') continue;
      const m = c.match(/^"((?:[^"\\]|\\.)*)"$/);
      const span = document.createElement('span');
      for (let i = 0; i < cs.length; i++) {
        const prop = cs[i];
        if (prop === 'content') continue;
        span.style.setProperty(prop, cs.getPropertyValue(prop));
      }
      span.textContent = m ? m[1].replace(/\\(.)/g, '$1') : '';
      span.setAttribute('data-ui-pseudo', which);
      jobs.push([el, which, span]);
    }
  }
  for (const [el, which, span] of jobs) {
    if (which === 'before') { el.setAttribute('data-ui-pb', ''); el.insertBefore(span, el.firstChild); }
    else { el.setAttribute('data-ui-pa', ''); el.appendChild(span); }
  }
  document.head.appendChild(style);
  return jobs.length;
}

// 在頁面內執行:把 <img> 縮成實際顯示大小的 2 倍並內嵌(Figma 與 <img> 都不會載外部圖片)。
async function inlineImages() {
  for (const img of document.querySelectorAll('img')) {
    const r = img.getBoundingClientRect();
    if (!r.width || !img.complete) continue;
    const c = document.createElement('canvas');
    c.width = Math.round(r.width * 2); c.height = Math.round(r.height * 2);
    c.getContext('2d').drawImage(img, 0, 0, c.width, c.height);
    img.setAttribute('data-ui-inline', c.toDataURL('image/png'));
  }
}

// 在頁面內執行:走訪可見元素,回傳 SVG 字串。
// 🔴 這段函式會被序列化送進瀏覽器執行,不能引用外部變數。
function extractSvg() {
  const BLOCKS = new Set(['HEADER', 'NAV', 'ASIDE', 'MAIN', 'FOOTER', 'SECTION', 'ARTICLE', 'FORM',
    'DETAILS', 'TABLE', 'UL', 'OL', 'FIGURE', 'FIELDSET', 'DL']);
  const esc = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  const transparent = (c) => !c || c === 'transparent' || /rgba\([^)]*,\s*0\)$/.test(c);
  const num = (v) => Math.round(parseFloat(v) * 10) / 10 || 0;
  const defs = [];
  const gradCache = new Map();
  const blurCache = new Map();
  // 透明度要乘上所有祖先的(停用按鈕是 opacity .45);SVG 上直接寫在每個圖形的 opacity。
  const opCache = new Map();
  const opacityOf = (el) => {
    if (!el || el === document.documentElement) return 1;
    if (opCache.has(el)) return opCache.get(el);
    const v = parseFloat(getComputedStyle(el).opacity) * opacityOf(el.parentElement);
    opCache.set(el, v);
    return v;
  };
  const opAttr = (el) => { const o = opacityOf(el); return o < 0.999 ? ` opacity="${Math.round(o * 100) / 100}"` : ''; };
  // CSS linear-gradient → <linearGradient>(相同漸層共用一個定義)
  function gradientFill(bgi) {
    const m = bgi.match(/^linear-gradient\((.*)\)$/);
    if (!m) return null;
    if (gradCache.has(bgi)) return gradCache.get(bgi);
    const parts = m[1].split(/,(?![^(]*\))/).map((x) => x.trim());
    let angle = 180;
    if (/deg$/.test(parts[0])) angle = parseFloat(parts.shift());
    else if (/^to /.test(parts[0])) {
      angle = { 'to top': 0, 'to right': 90, 'to bottom': 180, 'to left': 270 }[parts.shift()] ?? 180;
    }
    const rad = (angle * Math.PI) / 180;
    const sx = Math.sin(rad), cy = Math.cos(rad);
    const stops = parts.map((p, i) => {
      const mm = p.match(/^(.*?)(?:\s+([\d.]+)%)?$/);
      const off = mm[2] !== undefined ? mm[2] : Math.round((i / Math.max(parts.length - 1, 1)) * 100);
      return `<stop offset="${off}%" stop-color="${mm[1]}"/>`;
    });
    const id = `grad-${gradCache.size + 1}`;
    defs.push(`<linearGradient id="${id}" x1="${num(0.5 - sx / 2)}" y1="${num(0.5 + cy / 2)}" x2="${num(0.5 + sx / 2)}" y2="${num(0.5 - cy / 2)}">${stops.join('')}</linearGradient>`);
    gradCache.set(bgi, `url(#${id})`);
    return `url(#${id})`;
  }
  // box-shadow → 模糊的圓角矩形(Figma 匯入成帶 layer blur 的獨立圖層,可調可刪)
  function shadows(cs) {
    if (!cs.boxShadow || cs.boxShadow === 'none') return [];
    return cs.boxShadow.split(/,(?![^(]*\))/).map((sh) => {
      if (/inset/.test(sh)) return null;
      const color = (sh.match(/rgba?\([^)]*\)|#[0-9a-f]+/i) || [])[0];
      const nums = sh.replace(/rgba?\([^)]*\)/, '').trim().split(/\s+/).map(parseFloat).filter((n) => !isNaN(n));
      const [ox = 0, oy = 0, blur = 0, spread = 0] = nums;
      return color ? { color, ox, oy, blur, spread } : null;
    }).filter(Boolean);
  }
  function blurFilter(blur) {
    const key = Math.round(blur * 10) / 10;
    if (!blurCache.has(key)) {
      const id = `blur-${blurCache.size + 1}`;
      defs.push(`<filter id="${id}" x="-50%" y="-50%" width="200%" height="200%"><feGaussianBlur stdDeviation="${num(key / 2)}"/></filter>`);
      blurCache.set(key, id);
    }
    return blurCache.get(key);
  }
  const W = document.documentElement.scrollWidth;
  const H = document.documentElement.scrollHeight;

  // 分組:每個元素歸到「最近的區塊祖先」;區塊本身形成巢狀 <g>,名稱取 tag + class + 標題。
  const groupOf = new Map();
  let counter = 0;
  const nodes = new Map(); // block element -> {id, label, parent, items: [], children: []}
  const root = { id: 'page', label: document.title, items: [], children: [] };
  function blockFor(el) {
    let cur = el.parentElement;
    while (cur && cur !== document.body) {
      if (BLOCKS.has(cur.tagName)) return cur;
      cur = cur.parentElement;
    }
    return null;
  }
  function nodeFor(block) {
    if (!block) return root;
    if (nodes.has(block)) return nodes.get(block);
    const parent = nodeFor(blockFor(block));
    const cls = (block.className && typeof block.className === 'string') ? block.className.trim().split(/\s+/)[0] : '';
    const heading = block.querySelector('h1,h2,h3,legend,summary,caption');
    const name = [block.tagName.toLowerCase() + (cls ? '.' + cls : ''),
      heading ? heading.textContent.trim().slice(0, 24) : ''].filter(Boolean).join(' ');
    const n = { id: `${block.tagName.toLowerCase()}-${++counter}`, label: name, items: [], children: [] };
    nodes.set(block, n);
    parent.children.push(n);
    return n;
  }

  const visible = (el, cs) => cs.display !== 'none' && cs.visibility !== 'hidden' && parseFloat(cs.opacity) > 0.01;

  function emitBox(el, cs, r) {
    const target = BLOCKS.has(el.tagName) ? nodeFor(el) : nodeFor(blockFor(el));
    const x = num(r.left + window.scrollX), y = num(r.top + window.scrollY), w = num(r.width), h = num(r.height);
    // CSS 的 999px 圓角在 SVG 會變橢圓:限制在短邊的一半(膠囊形)。
    const rx = Math.min(num(cs.borderTopLeftRadius), num(Math.min(w, h) / 2));
    const op = opAttr(el);
    for (const sh of shadows(cs)) {
      const sw = w + sh.spread * 2, shh = h + sh.spread * 2;
      target.items.push(`<rect x="${num(x + sh.ox - sh.spread)}" y="${num(y + sh.oy - sh.spread)}" width="${num(sw)}" height="${num(shh)}"${rx ? ` rx="${rx}"` : ''} fill="${sh.color}"${sh.blur ? ` filter="url(#${blurFilter(sh.blur)})"` : ''}${op} data-role="shadow"/>`);
    }
    if (!transparent(cs.backgroundColor)) {
      target.items.push(`<rect x="${x}" y="${y}" width="${w}" height="${h}"${rx ? ` rx="${rx}"` : ''} fill="${cs.backgroundColor}"${op}/>`);
    }
    const grad = cs.backgroundImage && cs.backgroundImage !== 'none' ? gradientFill(cs.backgroundImage) : null;
    if (grad) {
      target.items.push(`<rect x="${x}" y="${y}" width="${w}" height="${h}"${rx ? ` rx="${rx}"` : ''} fill="${grad}"${op}/>`);
    }
    const sides = ['Top', 'Right', 'Bottom', 'Left'].map((s) => ({
      s, w: parseFloat(cs[`border${s}Width`]), c: cs[`border${s}Color`], st: cs[`border${s}Style`],
    }));
    const drawn = sides.filter((b) => b.w > 0 && b.st !== 'none' && !transparent(b.c));
    if (drawn.length === 4 && drawn.every((b) => b.w === drawn[0].w && b.c === drawn[0].c)) {
      const bw = drawn[0].w;
      target.items.push(`<rect x="${num(x + bw / 2)}" y="${num(y + bw / 2)}" width="${num(w - bw)}" height="${num(h - bw)}"${rx ? ` rx="${rx}"` : ''} fill="none" stroke="${drawn[0].c}" stroke-width="${bw}"${drawn[0].st === 'dashed' ? ' stroke-dasharray="4 3"' : ''}${op}/>`);
    } else {
      for (const b of drawn) {
        const o = b.w / 2;
        const [x1, y1, x2, y2] = {
          Top: [x, y + o, x + w, y + o], Bottom: [x, y + h - o, x + w, y + h - o],
          Left: [x + o, y, x + o, y + h], Right: [x + w - o, y, x + w - o, y + h],
        }[b.s];
        target.items.push(`<line x1="${num(x1)}" y1="${num(y1)}" x2="${num(x2)}" y2="${num(y2)}" stroke="${b.c}" stroke-width="${b.w}"${b.st === 'dashed' ? ' stroke-dasharray="4 3"' : ''}${op}/>`);
      }
    }
    return target;
  }

  function emitText(textNode, cs, target, op = '') {
    const text = textNode.textContent;
    if (!text.trim()) return;
    // 逐字取位置,依「同一行」(top 相同)合併:換行的段落會變成多個 <text>,位置與畫面一致。
    const range = document.createRange();
    const lines = [];
    let cur = null;
    for (let i = 0; i < text.length; i++) {
      range.setStart(textNode, i);
      range.setEnd(textNode, i + 1);
      const rects = range.getClientRects();
      if (!rects.length) continue;
      const rc = rects[0];
      if (rc.width === 0 && /\s/.test(text[i])) { if (cur) cur.s += ' '; continue; }
      if (!cur || Math.abs(rc.top - cur.top) > 2) {
        cur = { s: '', left: rc.left, top: rc.top, h: rc.height };
        lines.push(cur);
      }
      cur.s += text[i];
    }
    const size = num(cs.fontSize);
    for (const ln of lines) {
      const s = ln.s.replace(/\s+/g, ' ').trimEnd();
      if (!s.trim()) continue;
      const lead = ln.s.length - ln.s.trimStart().length;
      const baseline = ln.top + window.scrollY + (ln.h + size * 0.72) / 2;
      const deco = cs.textDecorationLine && cs.textDecorationLine !== 'none' ? ` text-decoration="${cs.textDecorationLine}"` : '';
      target.items.push(`<text x="${num(ln.left + window.scrollX)}" y="${num(baseline)}" font-family="${esc(cs.fontFamily)}" font-size="${size}" font-weight="${cs.fontWeight}"${cs.fontStyle === 'italic' ? ' font-style="italic"' : ''} fill="${cs.color}"${deco}${op} xml:space="preserve">${esc(s.trimStart() && lead ? s.trimStart() : s.trim())}</text>`);
    }
  }

  function walk(el) {
    const cs = getComputedStyle(el);
    if (!visible(el, cs)) return;
    const r = el.getBoundingClientRect();
    if (el.tagName === 'svg' || el instanceof SVGSVGElement) {
      // 頁面內嵌的向量圖(圖示、教學流程圖):原樣巢狀保留,仍是向量、仍可編輯。
      if (r.width > 0 && r.height > 0) {
        const target = nodeFor(blockFor(el));
        const clone = el.cloneNode(true);
        clone.setAttribute('x', num(r.left + window.scrollX));
        clone.setAttribute('y', num(r.top + window.scrollY));
        clone.setAttribute('width', num(r.width));
        clone.setAttribute('height', num(r.height));
        clone.removeAttribute('class');
        target.items.push(new XMLSerializer().serializeToString(clone));
      }
      return;
    }
    let target = nodeFor(blockFor(el));
    if (r.width > 0 && r.height > 0) target = emitBox(el, cs, r);
    if (el.tagName === 'IMG' && r.width > 0) {
      const src = el.getAttribute('src') || '';
      const data = el.getAttribute('data-ui-inline');
      target.items.push(`<image x="${num(r.left + window.scrollX)}" y="${num(r.top + window.scrollY)}" width="${num(r.width)}" height="${num(r.height)}" href="${esc(data || src)}"/>`);
      return;
    }
    if (el.tagName === 'SELECT') {
      const opt = el.options[el.selectedIndex];
      if (opt && r.width > 0) {
        const pad = parseFloat(cs.paddingLeft) + parseFloat(cs.borderLeftWidth);
        target.items.push(`<text x="${num(r.left + window.scrollX + pad)}" y="${num(r.top + window.scrollY + r.height / 2 + num(cs.fontSize) * 0.36)}" font-family="${esc(cs.fontFamily)}" font-size="${num(cs.fontSize)}" fill="${cs.color}">${esc(opt.textContent.trim())}</text>`);
      }
      return;
    }
    if ((el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') && r.width > 0) {
      // 表單欄位的字(值或 placeholder)不是 DOM 文字節點,另外畫;placeholder 用淡色。
      const val = el.value || el.getAttribute('placeholder') || '';
      if (val && !['hidden', 'checkbox', 'radio', 'file'].includes(el.type)) {
        const color = el.value ? cs.color : '#8a90a0';
        const pad = parseFloat(cs.paddingLeft) + parseFloat(cs.borderLeftWidth);
        const size = num(cs.fontSize);
        target.items.push(`<text x="${num(r.left + window.scrollX + pad)}" y="${num(r.top + window.scrollY + parseFloat(cs.paddingTop) + parseFloat(cs.borderTopWidth) + size)}" font-family="${esc(cs.fontFamily)}" font-size="${size}" fill="${color}">${esc(val.split('\n')[0].slice(0, 80))}</text>`);
      }
      if (el.type === 'file') {
        const fs2 = num(cs.fontSize);
        target.items.push(`<rect x="${num(r.left + window.scrollX)}" y="${num(r.top + window.scrollY)}" width="${num(fs2 * 4 + 16)}" height="${num(r.height)}" rx="3" fill="#efefef" stroke="#767676" stroke-width="1"/>`);
        target.items.push(`<text x="${num(r.left + window.scrollX + 4)}" y="${num(r.top + window.scrollY + r.height / 2 + 5)}" font-family="${esc(cs.fontFamily)}" font-size="${num(cs.fontSize)}" fill="${cs.color}">選擇檔案  未選擇任何檔案</text>`);
      }
      return;
    }
    for (const child of el.childNodes) {
      if (child.nodeType === Node.TEXT_NODE) emitText(child, cs, target, opAttr(el));
      else if (child.nodeType === Node.ELEMENT_NODE) walk(child);
    }
  }

  const bodyCs = getComputedStyle(document.body);
  root.items.push(`<rect x="0" y="0" width="${W}" height="${H}" fill="${transparent(bodyCs.backgroundColor) ? '#ffffff' : bodyCs.backgroundColor}"/>`);
  for (const child of document.body.children) walk(child);

  const render = (n, depth) => {
    const pad = '  '.repeat(depth);
    const inner = [...n.items.map((i) => pad + '  ' + i), ...n.children.map((c) => render(c, depth + 1))].join('\n');
    if (n === root) return inner;
    return `${pad}<g id="${n.id}" data-name="${esc(n.label)}">\n${inner}\n${pad}</g>`;
  };
  return `<?xml version="1.0" encoding="UTF-8"?>
<!-- upload-program 介面線框(T172):由 tools/ui_snapshots/html_to_svg.mjs 依實際排版產生,請勿手改後再重產覆蓋。
     頁面:${esc(document.title)} · 寬 ${W}px · 每個區塊為一個 <g>(id 為圖層名,data-name 為區塊說明)。 -->
<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}">
<title>${esc(document.title)}</title>
<defs>${defs.join('')}</defs>
${render(root, 0)}
</svg>
`;
}

const only = process.argv.slice(2);
const pages = readdirSync(OUT, { withFileTypes: true })
  .filter((d) => d.isDirectory() && d.name !== 'assets' && existsSync(join(OUT, d.name, 'index.html')))
  .map((d) => d.name)
  .filter((n) => !only.length || only.includes(n))
  .sort();

// --allow-file-access-from-files:讓 file:// 頁面內的圖片可以畫進 canvas 內嵌(否則被視為跨來源)。
const browser = await chromium.launch({ args: ['--allow-file-access-from-files'] });
try {
  for (const vp of VIEWPORTS) {
    const ctx = await browser.newContext({ viewport: { width: vp.width, height: vp.height }, deviceScaleFactor: 1 });
    const page = await ctx.newPage();
    for (const name of pages) {
      await page.goto(pathToFileURL(join(OUT, name, 'index.html')).href, { waitUntil: 'load' });
      // 展開所有 <details>?不:保留頁面原本的展開狀態,線框才與使用者第一眼看到的一致。
      await page.evaluate(materializePseudo);
      await page.evaluate(inlineImages);
      const svg = await page.evaluate(extractSvg);
      writeFileSync(join(OUT, name, `${vp.name}.svg`), svg);
      // 比對基準截圖(不進版控,見 .gitignore;只放進 zip 給人對照)
      await page.screenshot({ path: join(OUT, name, vp.name === 'page' ? 'preview.png' : 'preview-mobile.png'), fullPage: true });
      console.log(`✅ ${name.padEnd(22)} ${vp.name}.svg (${Math.round(svg.length / 1024)} KB)`);
    }
    await ctx.close();
  }
} finally {
  await browser.close();
}
