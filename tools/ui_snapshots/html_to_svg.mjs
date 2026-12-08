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
// 輸出寬度固定 1440 px(桌機版)。

import { createRequire } from 'node:module';
import { existsSync, readdirSync, writeFileSync } from 'node:fs';
import { join, resolve, dirname } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

// 用 require 而不是 import:Playwright 常是全域安裝,ESM 的 import 不會到全域路徑找套件。
const { chromium } = createRequire(import.meta.url)('playwright');

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..', '..');
const OUT = join(ROOT, 'docs', 'ui-snapshots');
// 只產桌機版(Benny 12-08:「不用手機板」)。
const VIEWPORTS = [{ name: 'page', width: 1440, height: 900 }];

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
//
// 逐頁視覺比對(2026-12-08,20 頁 × 桌機 / 手機)抓到的 12 類轉換錯誤,各自對應的處理標在
// 程式旁(A–L),回歸檢查在 check_svg.mjs。
function extractSvg() {
  const BLOCKS = new Set(['HEADER', 'NAV', 'ASIDE', 'MAIN', 'FOOTER', 'SECTION', 'ARTICLE', 'FORM',
    'DETAILS', 'TABLE', 'UL', 'OL', 'FIGURE', 'FIELDSET', 'DL']);
  const FIELDS = new Set(['INPUT', 'TEXTAREA', 'SELECT']);
  const esc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  const transparent = (c) => !c || c === 'transparent' || /rgba\([^)]*,\s*0\)$/.test(c);
  const num = (v) => Math.round(parseFloat(v) * 10) / 10 || 0;
  const px = (v) => parseFloat(v) || 0;
  const sx = () => window.scrollX, sy = () => window.scrollY;
  const W = Math.max(document.documentElement.scrollWidth, document.body.scrollWidth);
  const H = Math.max(document.documentElement.scrollHeight, document.body.scrollHeight);

  const defs = [];
  let defCounter = 0;
  const gradCache = new Map();
  const blurCache = new Map();
  const textFill = new Map(); // I:background-clip:text 的元素 → 漸層填色

  // K:輸出統一經過 push();有 opacity 的元素用「sink」把自己與子孫的輸出收齊,整組包一個
  // <g opacity>。原本每個圖形各自乘透明度,重疊處(陰影 + 底色)會比瀏覽器深很多。
  let sink = null;
  const push = (target, item) => (sink ? sink.push(item) : target.items.push(item));
  function collect(fn) {
    const prev = sink;
    sink = [];
    try { fn(); return sink; } finally { sink = prev; }
  }
  function clipRect(x, y, w, h, rx = 0) {
    const id = `clip-${++defCounter}`;
    defs.push(`<clipPath id="${id}"><rect x="${num(x)}" y="${num(y)}" width="${num(w)}" height="${num(h)}"${rx ? ` rx="${num(rx)}"` : ''}/></clipPath>`);
    return id;
  }

  // H:CSS linear-gradient → <linearGradient>;色標可能是 % 或 px(px 依漸層方向上的盒長換算)。
  function gradientFill(bgi, w, h) {
    const m = bgi.match(/^linear-gradient\((.*)\)$/);
    if (!m) return null;
    const key = `${bgi}|${/px/.test(bgi) ? `${Math.round(w)}x${Math.round(h)}` : ''}`;
    if (gradCache.has(key)) return gradCache.get(key);
    const parts = m[1].split(/,(?![^(]*\))/).map((x) => x.trim());
    let angle = 180;
    if (/deg$/.test(parts[0])) angle = parseFloat(parts.shift());
    else if (/^to /.test(parts[0])) {
      angle = { 'to top': 0, 'to right': 90, 'to bottom': 180, 'to left': 270 }[parts.shift()] ?? 180;
    }
    const rad = (angle * Math.PI) / 180;
    const s = Math.sin(rad), c = Math.cos(rad);
    const len = Math.abs(w * s) + Math.abs(h * c) || 1;
    const stops = parts.map((p, i) => {
      const mm = p.match(/^(.*?)(?:\s+(-?[\d.]+)(%|px))?$/);
      let off = Math.round((i / Math.max(parts.length - 1, 1)) * 100);
      if (mm[2] !== undefined) off = mm[3] === '%' ? parseFloat(mm[2]) : (parseFloat(mm[2]) / len) * 100;
      return `<stop offset="${num(Math.max(0, Math.min(100, off)))}%" stop-color="${mm[1]}"/>`;
    });
    const id = `grad-${++defCounter}`;
    defs.push(`<linearGradient id="${id}" x1="${num(0.5 - s / 2)}" y1="${num(0.5 + c / 2)}" x2="${num(0.5 + s / 2)}" y2="${num(0.5 - c / 2)}">${stops.join('')}</linearGradient>`);
    gradCache.set(key, `url(#${id})`);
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
      const id = `blur-${++defCounter}`;
      defs.push(`<filter id="${id}" x="-50%" y="-50%" width="200%" height="200%"><feGaussianBlur stdDeviation="${num(key / 2)}"/></filter>`);
      blurCache.set(key, id);
    }
    return blurCache.get(key);
  }

  // 分組:每個元素歸到「最近的區塊祖先」;區塊本身形成巢狀 <g>,名稱取 tag + class + 標題。
  let counter = 0;
  const nodes = new Map();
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

  // E:收合中的 <details> 內容不是 display:none(Chromium 用 content-visibility 藏起來),
  // 光看 display / visibility 會把它畫出來疊在卡片上。
  function visible(el, cs) {
    if (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity) <= 0.01) return false;
    if (el.checkVisibility && !el.checkVisibility({ contentVisibilityAuto: true })) return false;
    const closed = el.parentElement && el.parentElement.closest('details:not([open])');
    if (closed && !el.closest('summary')) return false;
    return true;
  }

  function emitBox(el, cs, r) {
    const target = BLOCKS.has(el.tagName) ? nodeFor(el) : nodeFor(blockFor(el));
    const x = num(r.left + sx()), y = num(r.top + sy()), w = num(r.width), h = num(r.height);
    const field = FIELDS.has(el.tagName) && cs.appearance !== 'none';
    // CSS 的 999px 圓角在 SVG 會變橢圓:限制在短邊的一半(膠囊形)。原生欄位給 2px 小圓角(C)。
    let rx = Math.min(num(cs.borderTopLeftRadius), num(Math.min(w, h) / 2));
    if (field && !rx) rx = 2;
    const rxa = rx ? ` rx="${rx}"` : '';
    // CSS 的 box-shadow 只畫在元素**外圍**,底下不填色。元素有底色時整塊畫(會被底色蓋住);
    // 透明底(例如停用的「送審」鈕)只畫一圈模糊的外框,否則陰影色會整塊露出來。
    const solidBg = !transparent(cs.backgroundColor) || (cs.backgroundImage && cs.backgroundImage !== 'none');
    for (const sh of shadows(cs)) {
      const geo = `x="${num(x + sh.ox - sh.spread)}" y="${num(y + sh.oy - sh.spread)}" width="${num(w + sh.spread * 2)}" height="${num(h + sh.spread * 2)}"${rxa}`;
      const blur = sh.blur ? ` filter="url(#${blurFilter(sh.blur)})"` : '';
      push(target, solidBg
        ? `<rect ${geo} fill="${sh.color}"${blur} data-role="shadow"/>`
        : `<rect ${geo} fill="none" stroke="${sh.color}" stroke-width="${num(Math.max(1, sh.blur / 2))}"${blur} data-role="shadow"/>`);
    }
    const clipText = cs.backgroundClip === 'text' || cs.webkitBackgroundClip === 'text';
    const grad = cs.backgroundImage && cs.backgroundImage !== 'none' ? gradientFill(cs.backgroundImage, w, h) : null;
    if (clipText) {
      // I:漸層字 —— 背景只出現在字形裡。不畫色塊,改讓底下的文字用漸層填色。
      if (grad) textFill.set(el, grad);
    } else {
      if (!transparent(cs.backgroundColor)) push(target, `<rect x="${x}" y="${y}" width="${w}" height="${h}"${rxa} fill="${cs.backgroundColor}"/>`);
      if (grad) push(target, `<rect x="${x}" y="${y}" width="${w}" height="${h}"${rxa} fill="${grad}"/>`);
    }
    const sides = ['Top', 'Right', 'Bottom', 'Left'].map((s) => {
      let bw = px(cs[`border${s}Width`]), st = cs[`border${s}Style`];
      // C:原生欄位的 UA 預設是 2px inset,Chromium 實際畫成約 1px 的細框
      if (st === 'inset' || st === 'outset') { st = 'solid'; bw = Math.min(bw, 1); }
      return { s, w: bw, c: cs[`border${s}Color`], st };
    });
    const drawn = sides.filter((b) => b.w > 0 && b.st !== 'none' && b.st !== 'hidden' && !transparent(b.c));
    const dash = (b) => (b.st === 'dashed' ? ' stroke-dasharray="4 3"' : b.st === 'dotted' ? ' stroke-dasharray="1 2"' : '');
    if (drawn.length === 4 && drawn.every((b) => b.w === drawn[0].w && b.c === drawn[0].c && b.st === drawn[0].st)) {
      const bw = drawn[0].w;
      push(target, `<rect x="${num(x + bw / 2)}" y="${num(y + bw / 2)}" width="${num(w - bw)}" height="${num(h - bw)}"${rxa} fill="none" stroke="${drawn[0].c}" stroke-width="${bw}"${dash(drawn[0])}/>`);
    } else if (drawn.length) {
      // L:各邊不同(例如警示框的左側粗邊):每邊畫成填色矩形,有圓角時整組裁進圓角外框。
      const parts = drawn.map((b) => {
        if (b.st === 'dashed' || b.st === 'dotted') {
          // 虛線 / 點線用線段 + dasharray(填色矩形畫不出虛線)
          const o = b.w / 2;
          const [x1, y1, x2, y2] = {
            Top: [x, y + o, x + w, y + o], Bottom: [x, y + h - o, x + w, y + h - o],
            Left: [x + o, y, x + o, y + h], Right: [x + w - o, y, x + w - o, y + h],
          }[b.s];
          return `<line x1="${num(x1)}" y1="${num(y1)}" x2="${num(x2)}" y2="${num(y2)}" stroke="${b.c}" stroke-width="${b.w}"${dash(b)}/>`;
        }
        const [bx, by, bw2, bh] = {
          Top: [x, y, w, b.w], Bottom: [x, y + h - b.w, w, b.w], Left: [x, y, b.w, h], Right: [x + w - b.w, y, b.w, h],
        }[b.s];
        return `<rect x="${num(bx)}" y="${num(by)}" width="${num(bw2)}" height="${num(bh)}" fill="${b.c}"/>`;
      }).join('');
      push(target, rx ? `<g clip-path="url(#${clipRect(x, y, w, h, rx)})">${parts}</g>` : parts);
    }
    return target;
  }

  // A:文字逐字取位置、依行合併。行首空白**保留**(x 用的就是那個空白的位置),
  // 原本 trim 掉會讓行內元素之後的字往左貼(「KB · 0」變「KB· 0」)。
  function emitText(textNode, cs, target, el) {
    const text = textNode.textContent;
    if (!text.trim()) return;
    const range = document.createRange();
    // J:漢堡鈕「☰」是字元,算圖端字型不同時粗細差很多 → 畫成三條線,不依賴字型。
    if (text.trim() === '☰') {
      const i = text.indexOf('☰');
      range.setStart(textNode, i); range.setEnd(textNode, i + 1);
      const rc = range.getBoundingClientRect();
      const bh = Math.max(2, rc.height * 0.09);
      for (const f of [0.28, 0.48, 0.68]) {
        push(target, `<rect x="${num(rc.left + sx() + rc.width * 0.08)}" y="${num(rc.top + sy() + rc.height * f - bh / 2)}" width="${num(rc.width * 0.84)}" height="${num(bh)}" rx="1" fill="${cs.color}" data-role="menu-icon"/>`);
      }
      return;
    }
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
    let fill = cs.color;
    if (transparent(cs.webkitTextFillColor)) {
      for (let a = el; a; a = a.parentElement) if (textFill.has(a)) { fill = textFill.get(a); break; }
    }
    const deco = cs.textDecorationLine && cs.textDecorationLine !== 'none' ? ` text-decoration="${cs.textDecorationLine}"` : '';
    for (const ln of lines) {
      const s = ln.s.replace(/\s+/g, ' ').trimEnd();
      if (!s.trim()) continue;
      const baseline = ln.top + sy() + (ln.h + size * 0.72) / 2;
      push(target, `<text x="${num(ln.left + sx())}" y="${num(baseline)}" font-family="${esc(cs.fontFamily)}" font-size="${size}" font-weight="${cs.fontWeight}"${cs.fontStyle === 'italic' ? ' font-style="italic"' : ''} fill="${fill}"${deco} xml:space="preserve">${esc(s)}</text>`);
    }
  }

  // B:表單欄位的字不是 DOM 文字節點。放一個與欄位同位置、同字型與內距的「鏡像」div,
  // 讓瀏覽器自己排版(textarea 換行、input 垂直置中),再沿用 emitText 取逐行座標;
  // 整組裁在欄位內框裡(長字串不會穿出框外)。
  function fieldText(el, cs, r, target, value, color, extraLeft = 0, reserveRight = 0) {
    if (!value) return;
    const m = document.createElement('div');
    const st = m.style;
    st.position = 'absolute';
    st.left = `${r.left + sx() + extraLeft}px`; st.top = `${r.top + sy()}px`;
    st.width = `${Math.max(0, r.width - extraLeft - reserveRight)}px`; st.height = `${r.height}px`;
    st.boxSizing = 'border-box'; st.margin = '0'; st.overflow = 'hidden';
    for (const p of ['fontFamily', 'fontSize', 'fontWeight', 'fontStyle', 'lineHeight', 'letterSpacing',
      'paddingTop', 'paddingRight', 'paddingBottom', 'paddingLeft', 'textAlign']) st[p] = cs[p];
    for (const s of ['Top', 'Right', 'Bottom', 'Left']) { st[`border${s}Width`] = cs[`border${s}Width`]; st[`border${s}Style`] = 'solid'; st[`border${s}Color`] = 'transparent'; }
    if (el.tagName === 'TEXTAREA') { st.whiteSpace = 'pre-wrap'; st.overflowWrap = 'break-word'; }
    else { st.whiteSpace = 'pre'; st.display = 'flex'; st.alignItems = 'center'; }
    st.color = color;
    m.textContent = value;
    document.body.appendChild(m);
    const mcs = getComputedStyle(m);
    const bl = px(cs.borderLeftWidth), bt = px(cs.borderTopWidth);
    const clip = clipRect(r.left + sx() + bl, r.top + sy() + bt, r.width - bl - px(cs.borderRightWidth) - reserveRight, r.height - bt - px(cs.borderBottomWidth));
    const buf = collect(() => emitText(m.firstChild, mcs, target, m));
    m.remove();
    if (buf.length) push(target, `<g clip-path="url(#${clip})">${buf.join('')}</g>`);
  }

  // D:檔案欄位 —— 按鈕樣式取自 ::file-selector-button,字寬實際量測,文字依瀏覽器語系。
  function fileField(el, cs, r, target) {
    const bcs = getComputedStyle(el, '::file-selector-button');
    const zh = /^zh/i.test(navigator.language);
    const label = zh ? '選擇檔案' : 'Choose File';
    const none = el.files && el.files.length ? el.files[0].name : (zh ? '未選擇任何檔案' : 'No file chosen');
    const ctx = document.createElement('canvas').getContext('2d');
    ctx.font = `${bcs.fontWeight} ${bcs.fontSize} ${bcs.fontFamily}`;
    const tw = ctx.measureText(label).width;
    const bw = tw + px(bcs.paddingLeft) + px(bcs.paddingRight) + px(bcs.borderLeftWidth) + px(bcs.borderRightWidth);
    // 按鈕高度:Chromium 讓原生按鈕撐滿欄位內框(扣掉上下各約 2px),推算值會偏扁
    const inner = r.height - px(cs.borderTopWidth) - px(cs.borderBottomWidth) - px(cs.paddingTop) - px(cs.paddingBottom);
    const bh = Math.max(px(bcs.fontSize) * 1.15 + px(bcs.paddingTop) + px(bcs.paddingBottom) + 2, inner - 4);
    const x0 = r.left + sx() + px(cs.borderLeftWidth) + px(cs.paddingLeft);
    const y0 = r.top + sy() + (r.height - bh) / 2;
    const bg = transparent(bcs.backgroundColor) ? '#efefef' : bcs.backgroundColor;
    // ::file-selector-button 的 computed 框色常是 rgb(0,0,0),Chromium 實際畫的是灰色原生框
    const stroke = transparent(bcs.borderTopColor) || bcs.borderTopColor === 'rgb(0, 0, 0)' ? '#767676' : bcs.borderTopColor;
    push(target, `<rect x="${num(x0)}" y="${num(y0)}" width="${num(bw)}" height="${num(bh)}" rx="${num(px(bcs.borderTopLeftRadius) || 2)}" fill="${bg}" stroke="${stroke}" stroke-width="1" data-role="file-button"/>`);
    const base = y0 + bh / 2 + px(bcs.fontSize) * 0.36;
    push(target, `<text x="${num(x0 + px(bcs.paddingLeft) + px(bcs.borderLeftWidth))}" y="${num(base)}" font-family="${esc(bcs.fontFamily)}" font-size="${num(bcs.fontSize)}" fill="${bcs.color}">${esc(label)}</text>`);
    const tx = x0 + bw + (px(bcs.marginRight) || 4);
    const clip = clipRect(tx, r.top + sy(), Math.max(0, r.left + sx() + r.width - tx), r.height);
    push(target, `<g clip-path="url(#${clip})"><text x="${num(tx)}" y="${num(base)}" font-family="${esc(cs.fontFamily)}" font-size="${num(cs.fontSize)}" fill="${cs.color}">${esc(none)}</text></g>`);
  }

  // F:清單項目符號(::marker 不是 ::before / ::after,要自己畫)
  function listMarker(el, cs, r, target) {
    if (el.tagName !== 'LI' || cs.display !== 'list-item' || cs.listStyleType === 'none') return;
    const parent = el.parentElement;
    let text;
    const type = cs.listStyleType;
    if (type === 'decimal' && parent && parent.tagName === 'OL') {
      const items = [...parent.children].filter((c) => c.tagName === 'LI');
      const n = (el.value || 0) > 0 ? el.value : (parent.start || 1) + items.indexOf(el);
      text = `${n}.`;
    } else {
      text = { disc: '•', circle: '◦', square: '▪' }[type] || '•';
    }
    const mcs = getComputedStyle(el, '::marker');
    const size = px(mcs.fontSize) || px(cs.fontSize);
    const lh = px(cs.lineHeight) || px(cs.fontSize) * 1.5;
    const xr = r.left + sx() + px(cs.borderLeftWidth) + px(cs.paddingLeft) - size * 0.35;
    const y = r.top + sy() + px(cs.borderTopWidth) + px(cs.paddingTop) + lh / 2 + px(cs.fontSize) * 0.36;
    push(target, `<text x="${num(xr)}" y="${num(y)}" text-anchor="end" font-family="${esc(mcs.fontFamily || cs.fontFamily)}" font-size="${num(size)}" fill="${mcs.color || cs.color}" data-role="list-marker">${esc(text)}</text>`);
  }

  // G:內嵌 <svg>(圖示、教學流程圖)原樣保留為向量。複製時把計算後的顏色與字型寫成屬性:
  // 獨立的 SVG 裡 `currentColor` 會退回黑色、CSS class 上的字型與填色也會消失。
  function inlineSvg(el, cs, r) {
    const target = emitBox(el, cs, r);
    const pl = px(cs.paddingLeft) + px(cs.borderLeftWidth), pr = px(cs.paddingRight) + px(cs.borderRightWidth);
    const pt = px(cs.paddingTop) + px(cs.borderTopWidth), pb = px(cs.paddingBottom) + px(cs.borderBottomWidth);
    const clone = el.cloneNode(true);
    const src = [el, ...el.querySelectorAll('*')];
    const dst = [clone, ...clone.querySelectorAll('*')];
    src.forEach((s, i) => {
      const d = dst[i];
      const c = getComputedStyle(s);
      if (['path', 'rect', 'circle', 'ellipse', 'line', 'polyline', 'polygon', 'text', 'tspan', 'g', 'svg'].includes(s.tagName)) {
        d.setAttribute('fill', c.fill);
        d.setAttribute('stroke', c.stroke);
        if (c.stroke !== 'none') d.setAttribute('stroke-width', c.strokeWidth);
      }
      if (s.tagName === 'text' || s.tagName === 'tspan' || s.tagName === 'svg') {
        d.setAttribute('font-family', c.fontFamily);
        d.setAttribute('font-size', c.fontSize);
        d.setAttribute('font-weight', c.fontWeight);
      }
      d.removeAttribute('class');
      d.removeAttribute('style');
    });
    clone.setAttribute('color', cs.color);
    clone.setAttribute('x', num(r.left + sx() + pl));
    clone.setAttribute('y', num(r.top + sy() + pt));
    clone.setAttribute('width', num(r.width - pl - pr));
    clone.setAttribute('height', num(r.height - pt - pb));
    push(target, new XMLSerializer().serializeToString(clone));
  }

  function walk(el) {
    const cs = getComputedStyle(el);
    if (!visible(el, cs)) return;
    const r = el.getBoundingClientRect();
    const op = parseFloat(cs.opacity);
    if (op < 0.999) {
      // K:先把自己與子孫的輸出收齊,再整組包進 <g opacity>
      const outer = nodeFor(blockFor(el));
      const buf = collect(() => walkInner(el, cs, r));
      if (buf.length) push(outer, `<g opacity="${Math.round(op * 100) / 100}">${buf.join('')}</g>`);
      return;
    }
    walkInner(el, cs, r);
  }

  function walkInner(el, cs, r) {
    if (el instanceof SVGSVGElement) {
      if (r.width > 0 && r.height > 0) inlineSvg(el, cs, r);
      return;
    }
    let target = nodeFor(blockFor(el));
    if (r.width > 0 && r.height > 0) target = emitBox(el, cs, r);
    listMarker(el, cs, r, target);
    if (el.tagName === 'IMG' && r.width > 0) {
      const data = el.getAttribute('data-ui-inline');
      push(target, `<image x="${num(r.left + sx())}" y="${num(r.top + sy())}" width="${num(r.width)}" height="${num(r.height)}" href="${esc(data || el.getAttribute('src') || '')}"/>`);
      return;
    }
    if (el.tagName === 'SELECT') {
      const opt = el.options[el.selectedIndex];
      if (opt && r.width > 0) {
        // C:原生下拉的箭頭不在 computed style 裡,補一個 V 形;文字裁在箭頭左邊。
        const native = cs.appearance !== 'none';
        fieldText(el, cs, r, target, opt.textContent.trim(), cs.color, native ? 4 : 0, Math.max(28, px(cs.paddingRight) + 8));
        const ax = r.left + sx() + r.width - px(cs.borderRightWidth) - 12, ay = r.top + sy() + r.height / 2;
        push(target, `<path d="M ${num(ax - 4)} ${num(ay - 2)} L ${num(ax)} ${num(ay + 2)} L ${num(ax + 4)} ${num(ay - 2)}" fill="none" stroke="${cs.color}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" data-role="select-arrow"/>`);
      }
      return;
    }
    if ((el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') && r.width > 0) {
      if (el.type === 'file') { fileField(el, cs, r, target); return; }
      if (['hidden', 'checkbox', 'radio', 'submit', 'button', 'range', 'color'].includes(el.type)) return;
      const color = el.value ? cs.color : getComputedStyle(el, '::placeholder').color;
      fieldText(el, cs, r, target, el.value || el.getAttribute('placeholder') || '', color);
      if (el.tagName === 'TEXTAREA' && cs.resize !== 'none') {
        // C:原生的右下角拖拉把手
        const R = r.left + sx() + r.width - px(cs.borderRightWidth) - 2, B = r.top + sy() + r.height - px(cs.borderBottomWidth) - 2;
        push(target, `<g data-role="resize-grip" stroke="#9aa0ac" stroke-width="1"><line x1="${num(R - 8)}" y1="${num(B)}" x2="${num(R)}" y2="${num(B - 8)}"/><line x1="${num(R - 4)}" y1="${num(B)}" x2="${num(R)}" y2="${num(B - 4)}"/></g>`);
      }
      return;
    }
    for (const child of el.childNodes) {
      if (child.nodeType === Node.TEXT_NODE) emitText(child, cs, target, el);
      else if (child.nodeType === Node.ELEMENT_NODE) walk(child);
    }
  }

  // H:頁面底色 + body 的背景漸層(body 不經過 emitBox,要自己畫)
  const bodyCs = getComputedStyle(document.body);
  const htmlCs = getComputedStyle(document.documentElement);
  const base = !transparent(bodyCs.backgroundColor) ? bodyCs.backgroundColor : !transparent(htmlCs.backgroundColor) ? htmlCs.backgroundColor : '#ffffff';
  root.items.push(`<rect x="0" y="0" width="${W}" height="${H}" fill="${base}"/>`);
  const bodyGrad = bodyCs.backgroundImage && bodyCs.backgroundImage !== 'none' ? gradientFill(bodyCs.backgroundImage, W, H) : null;
  if (bodyGrad) root.items.push(`<rect x="0" y="0" width="${W}" height="${H}" fill="${bodyGrad}"/>`);
  for (const child of [...document.body.children]) walk(child);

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
    // locale 與公司同仁的瀏覽器一致(檔案欄位的「選擇檔案」等原生文字依語系而定)
    const ctx = await browser.newContext({ viewport: { width: vp.width, height: vp.height }, deviceScaleFactor: 1, locale: 'zh-TW' });
    const page = await ctx.newPage();
    for (const name of pages) {
      await page.goto(pathToFileURL(join(OUT, name, 'index.html')).href, { waitUntil: 'load' });
      // 展開所有 <details>?不:保留頁面原本的展開狀態,線框才與使用者第一眼看到的一致。
      await page.evaluate(materializePseudo);
      await page.evaluate(inlineImages);
      const svg = await page.evaluate(extractSvg);
      writeFileSync(join(OUT, name, `${vp.name}.svg`), svg);
      // 比對基準截圖(不進版控,見 .gitignore;只放進 zip 給人對照)
      await page.screenshot({ path: join(OUT, name, 'preview.png'), fullPage: true });
      console.log(`✅ ${name.padEnd(22)} ${vp.name}.svg (${Math.round(svg.length / 1024)} KB)`);
    }
    await ctx.close();
  }
} finally {
  await browser.close();
}
