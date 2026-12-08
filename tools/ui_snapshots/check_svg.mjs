// T172:SVG 線框的回歸檢查 —— 逐頁視覺比對抓到的每一類轉換錯誤,各有一條斷言釘住。
//
// 為什麼不放進 pytest:轉換器要 Chromium + Playwright,CI 容器沒有;這支在本機
// 重產快照之後跑(README 的重產步驟最後一步)。失敗時以非 0 結束。
//
// 用法(🖥️ WSL · 工作目錄 ~/upload-program-):node tools/ui_snapshots/check_svg.mjs

import { readFileSync } from 'node:fs';
import { join, resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const OUT = join(resolve(dirname(fileURLToPath(import.meta.url)), '..', '..'), 'docs', 'ui-snapshots');
const svg = (page, vp = 'page') => readFileSync(join(OUT, page, `${vp}.svg`), 'utf8');
const texts = (s) => [...s.matchAll(/<text\b[^>]*>([^<]*)<\/text>/g)].map((m) => m[1]);

const checks = [
  ['E 收合中的 <details> 內容不得畫出來(06 的 v1.0.0 說明)', () =>
    !svg('06-releases').includes('首版:批次轉檔與裁切')],
  ['F 有序清單要有編號(10 教學頁的「1.」)', () =>
    texts(svg('10-help')).some((t) => /^\s*1\.\s*$/.test(t))],
  ['F 無序清單要有圓點(10 教學頁)', () =>
    texts(svg('10-help')).some((t) => /^\s*•\s*$/.test(t))],
  // T173 改版後:選單選中項是綠色淡底 + 綠色圖示(原本是藏青底 + 白色圖示)
  ['G 內嵌圖示要帶顏色(04 作用中選單的綠色圖示)', () =>
    /<svg\b[^>]*\bcolor="rgb\(8, 116, 86\)"/.test(svg('04-project-new'))],
  ['G 內嵌圖的文字要帶字型(10 教學流程圖)', () =>
    /<svg\b[^>]*\bfont-family="/.test(svg('10-help'))],
  // T181 起專案頁的表單收在「專案管理」的收合裡,改驗全部展開的 22
  ['B 多行文字框要換行(22 專案簡介在欄位的裁切框內至少兩行)', () => {
    const fields = [...svg('22-project-manage').matchAll(/<g clip-path="url\(#clip-[^"]*\)"[^>]*>([\s\S]*?)<\/g>/g)].map((m) => m[1]);
    return fields.some((f) => texts(f).filter((t) => /批次轉檔|PNG|命令列|拖放/.test(t)).length >= 2);
  }],
  ['B 欄位文字要裁切在欄位內(22 有 clipPath)', () => /<clipPath id="clip-/.test(svg('22-project-manage'))],
  ['C 下拉選單要有箭頭(22、04)', () =>
    svg('22-project-manage').includes('data-role="select-arrow"') && svg('04-project-new').includes('data-role="select-arrow"')],
  ['D 檔案欄位不得寫死文字,要依瀏覽器語系(08)', () =>
    !svg('08-upload').includes('選擇檔案  未選擇任何檔案')],
  // T173 改版後:頁面背景改純色,漸層在首頁橫幅(.overview-hero)上
  ['H 漸層背景要畫出來(01 首頁橫幅)', () => /<rect [^>]*fill="url\(#grad-/.test(svg('01-home'))],
  ['H 漸層色標不得是無效色(單位 px 要換算)', () => !/stop-color="[^"]*px"/.test(svg('01-home'))],
  ['I 漸層字要用漸層填字,不是畫成色塊(20)', () =>
    /<text\b[^>]*fill="url\(#grad-[^"]*"[^>]*>404/.test(svg('20-error-404'))],
  ['A 行內元素之間的空白要保留(03「 · 0 次下載」)', () =>
    texts(svg('03-project-viewer')).some((t) => t.startsWith(' · ') && t.includes('次下載'))],
  ['K 透明度要整組套用,不是每個圖形各自套(08 停用的送審鈕)', () =>
    /<g opacity="0\.45"/.test(svg('08-upload'))],
  // T173 改版後按鈕沒有陰影;這條改成「停用鈕的群組裡不得有整塊填色的陰影」
  ['K 透明底元素的陰影不得整塊填色(08 停用的送審鈕)', () =>
    !/<g opacity="0\.45"><rect [^>]*fill="rgba?\([^"]*"[^>]*data-role="shadow"/.test(svg('08-upload'))],
  ['L 單邊虛線要畫成虛線(06 刪除區上方的分隔線)', () => /stroke-dasharray/.test(svg('06-releases'))],
];

let failed = 0;
for (const [name, fn] of checks) {
  let ok = false;
  try { ok = fn(); } catch (e) { ok = false; }
  console.log(`${ok ? '✅' : '❌'} ${name}`);
  if (!ok) failed++;
}
console.log(`\n${checks.length - failed}/${checks.length} 通過`);
process.exit(failed ? 1 : 0);
