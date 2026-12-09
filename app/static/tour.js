/*
 * T175:畫面上的逐步教學導覽(每頁各自導覽)。
 *
 * 有導覽的頁面右下角出現「這頁怎麼用」,按下去依序框出這一頁的重點並說明;最後一步
 * 告訴使用者「接下來到哪一頁、按哪裡」,把「找專案與下載」與「發布自己的程式」兩條流程串起來。
 *
 * 🔴 不存任何進度、不使用任何瀏覽器儲存空間:SSO 契約 §4.10 的守門測試禁止前端碰
 *    瀏覽器儲存(同源之下全平台可讀)。所以導覽**不自動跨頁接續**,每一頁獨立
 *    (計畫書 T175 v1.1,Benny 裁示)。
 * 🔴 導覽**不替使用者按任何按鈕、不送出任何表單**:它只指路。
 * 🔴 CSP default-src 'self':本檔是外部檔;定位用 CSSOM(el.style.top = …),
 *    不寫 HTML 的 style 屬性(那才會被擋)。文字一律 textContent(不把任何字串當成 HTML 解析)。
 *
 * 頁面以 data-tour-page="…" 辨識,目標以 data-tour="…" 標記 —— 不靠 CSS class,改樣式不會
 * 讓導覽靜默失效(tests/test_tour.py 檢查這裡用到的每個標記都存在於模板)。
 */
(() => {
  'use strict';

  const PAGES = {
    home: {
      title: '首頁',
      next: '點專案名稱可以看詳情與下載;要發布自己的程式,按「建立專案」。每一頁右下角都有「這頁怎麼用」。',
      steps: [
        { target: 'search', title: '搜尋專案', text: '輸入名稱、代號或簡介裡的關鍵字,按 Enter 搜尋。' },
        { target: 'project-list', title: '專案清單', text: '每一列是一個專案,點專案名稱進入專案頁。' },
        { target: 'tags', title: '標籤', text: '點標籤可以只看同一類的專案。' },
        { target: 'new-project', title: '建立專案', text: '要分享自己的程式,從這裡建立專案(一支程式一個專案)。' },
      ],
    },
    project: {
      title: '專案頁',
      next: '想看舊版到「版本歷史」;你若有編輯權限,按「建立新版本」發布新的一版。',
      steps: [
        { target: 'latest', title: '最新版本', text: '最上方是最新發布的版本與這一版的說明。' },
        { target: 'download', title: '下載', text: '每一版都有執行檔、說明文件與程式碼三類(依這個順序排列),按「下載」取得檔案。' },
        { target: 'hash', title: 'SHA-256 校驗碼', text: '點「檔案資訊」可以看到 SHA-256 校驗碼與固定連結。下載後用校驗碼確認檔案完整、沒被換掉;點一下就會全選,方便複製。' },
        { target: 'access-request', title: '程式碼下載申請', text: '原始碼要作者同意才能下載。在這裡說明用途送出申請,或查看申請的處理狀態;作者核准後就能下載。' },
        { target: 'release-history', title: '版本歷史', text: '這個專案的所有版本都在這裡。' },
        { target: 'new-release', title: '建立新版本', text: '每次要發布都建立一個新版本。' },
      ],
    },
    'project-new': {
      title: '建立專案',
      next: '按「建立」後會進到專案頁,再按「建立新版本」繼續。',
      steps: [
        { target: 'project-form', title: '填寫專案資料', text: '填代號(網址用,建立後不能改)、名稱、簡介與可見性。' },
      ],
    },
    'release-new': {
      title: '建立版本',
      next: '按「建立」後會進到上傳頁,在那裡上傳檔案並送審。',
      steps: [
        { target: 'release-form', title: '填寫版本號與說明', text: '填版本號(例:v1.0.0)與這一版改了什麼。' },
      ],
    },
    upload: {
      title: '上傳頁',
      next: '送審後管理員核准,其他人才下載得到;被退回時,這一頁會顯示理由,修正後再送一次。',
      steps: [
        { target: 'upload-cards', title: '上傳三類檔案', text: '說明文件、程式碼、執行檔各上傳至少一個;每一格選好檔案後按上傳。' },
        { target: 'submit-review', title: '送審', text: '三類齊了,這個按鈕才會亮起。' },
      ],
    },
  };

  const pageEl = document.querySelector('[data-tour-page]');
  const page = pageEl && PAGES[pageEl.dataset.tourPage];
  if (!page) return;

  // 只認畫面上看得到的目標(窄螢幕收起來的、收合的、沒有權限而沒畫出來的都不算)
  const find = (name) => [...document.querySelectorAll(`[data-tour="${name}"]`)].find((el) => el.getClientRects().length > 0);
  const steps = page.steps.filter((s) => find(s.target));
  if (!steps.length) return;

  let index = -1;
  let returnFocus = null;
  const ui = {};

  function button(label, cls, onClick) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = cls;
    b.textContent = label;
    b.addEventListener('click', onClick);
    return b;
  }

  function build() {
    if (ui.box) return;
    ui.ring = document.createElement('div');
    ui.ring.className = 'tour-ring';
    ui.ring.setAttribute('aria-hidden', 'true');

    ui.box = document.createElement('div');
    ui.box.className = 'tour-box';
    ui.box.setAttribute('role', 'dialog');
    ui.box.setAttribute('aria-modal', 'false');
    ui.box.setAttribute('aria-labelledby', 'tour-title');
    ui.box.setAttribute('aria-describedby', 'tour-text');
    ui.box.tabIndex = -1;

    ui.meta = document.createElement('p');
    ui.meta.className = 'tour-meta';
    ui.title = document.createElement('h2');
    ui.title.id = 'tour-title';
    ui.title.className = 'tour-title';
    ui.text = document.createElement('p');
    ui.text.id = 'tour-text';
    ui.text.className = 'tour-text';
    ui.nextHint = document.createElement('p');
    ui.nextHint.className = 'tour-next';

    const row = document.createElement('div');
    row.className = 'tour-actions';
    ui.prev = button('上一步', 'btn btn-quiet btn-sm', () => show(index - 1));
    ui.next = button('下一步', 'btn btn-sm', () => (index >= steps.length - 1 ? stop() : show(index + 1)));
    ui.end = button('結束導覽', 'tour-end', () => stop());
    row.append(ui.prev, ui.next, ui.end);

    ui.box.append(ui.meta, ui.title, ui.text, ui.nextHint, row);
    document.body.append(ui.ring, ui.box);
    window.addEventListener('resize', place);
    window.addEventListener('scroll', place, { passive: true });
  }

  function show(i) {
    build();
    index = Math.max(0, Math.min(i, steps.length - 1));
    const step = steps[index];
    const last = index === steps.length - 1;
    ui.meta.textContent = `${page.title}導覽 · 第 ${index + 1} / ${steps.length} 步`;
    ui.title.textContent = step.title;
    ui.text.textContent = step.text;
    // 最後一步告訴使用者接下來去哪 —— 導覽不跨頁,流程靠這一句串起來
    ui.nextHint.textContent = last ? `接下來:${page.next}` : '';
    ui.nextHint.hidden = !last;
    ui.prev.hidden = index === 0;
    ui.next.textContent = last ? '完成' : '下一步';
    ui.ring.hidden = false;
    ui.box.hidden = false;
    find(step.target).scrollIntoView({ block: 'center' });
    place();
    ui.box.focus({ preventScroll: true });
  }

  function place() {
    if (!ui.box || ui.box.hidden || index < 0) return;
    const target = find(steps[index].target);
    if (!target) return;
    const pad = 6, gap = 14;
    const r = target.getBoundingClientRect();
    ui.ring.style.top = `${r.top + window.scrollY - pad}px`;
    ui.ring.style.left = `${r.left + window.scrollX - pad}px`;
    ui.ring.style.width = `${r.width + pad * 2}px`;
    ui.ring.style.height = `${r.height + pad * 2}px`;
    // 泡泡放在目標下方;放不下就放上方;左右不超出視窗
    const bw = ui.box.offsetWidth, bh = ui.box.offsetHeight;
    let top = r.bottom + gap;
    if (top + bh > window.innerHeight && r.top - gap - bh > 0) top = r.top - gap - bh;
    top = Math.max(8, Math.min(top, window.innerHeight - bh - 8));
    const left = Math.max(8, Math.min(r.left, window.innerWidth - bw - 8));
    ui.box.style.top = `${top + window.scrollY}px`;
    ui.box.style.left = `${left + window.scrollX}px`;
  }

  function start(e) {
    returnFocus = e && e.currentTarget;
    show(0);
  }

  function stop() {
    index = -1;
    if (ui.box) { ui.box.hidden = true; ui.ring.hidden = true; }
    if (returnFocus && document.contains(returnFocus)) returnFocus.focus();
  }

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && index >= 0) stop();
  });

  // 入口按鈕預設 hidden:這頁有可框的目標、JS 也載入成功才顯示 —— 不出現按了沒反應的按鈕
  for (const b of document.querySelectorAll('[data-tour-launch]')) {
    b.hidden = false;
    b.addEventListener('click', start);
  }
})();
