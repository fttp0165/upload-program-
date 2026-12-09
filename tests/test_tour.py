"""T175:畫面上的逐步教學導覽(每頁各自導覽)—— 伺服器端守得住的部分。

導覽本身是瀏覽器裡的 JS(行為在 tools/ui_snapshots/check_tour.mjs 以 Chromium 實跑);
這裡釘住:
1. 以**外部檔**載入(CSP `default-src 'self'` 會擋 inline script)
2. 「這頁怎麼用」與首頁入口預設隱藏(沒有 JS 時不出現「按了沒反應」的按鈕)
3. 🔴 tour.js 用到的每一個 `data-tour` / `data-tour-page` 標記都真的存在於模板 ——
   有人改模板拿掉標記,導覽會**靜默地**少一步或整頁消失,沒有任何錯誤訊息
4. tour.js 不用 innerHTML / eval(使用者可控內容不得被當成 HTML);
   不碰瀏覽器儲存由 test_sso_contract.py 的 §4.10 守門負責(v1.0 正是被它擋下才改成每頁導覽)
"""

import re
from pathlib import Path

from tests.conftest import auth

ROOT = Path(__file__).resolve().parent.parent
BROWSER = {"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}
PREFIX = "/upload"
TOUR_JS = ROOT / "app" / "static" / "tour.js"


def _tour_targets() -> set[str]:
    return set(re.findall(r"target:\s*'([a-z-]+)'", TOUR_JS.read_text(encoding="utf-8")))


def _tour_pages() -> set[str]:
    src = TOUR_JS.read_text(encoding="utf-8")
    block = src[src.index("const PAGES = {"):src.index("const pageEl")]
    return set(re.findall(r"^    '?([a-z-]+)'?: \{$", block, re.MULTILINE))


def _template_attr(attr: str) -> set[str]:
    found = set()
    for tpl in (ROOT / "app" / "templates").glob("*.html"):
        found |= set(re.findall(rf'{attr}="([a-z-]+)"', tpl.read_text(encoding="utf-8")))
    return found


async def test_每一頁以外部檔載入tour_js(client, active_user):
    _, token = active_user
    body = (await client.get("/", headers={**BROWSER, **auth(token)})).text
    # T184:網址帶 ?v=<版本>(換版後瀏覽器才會重抓)
    assert re.search(rf'<script src="{PREFIX}/static/tour\.js\?v=[^"]+" defer></script>', body)


async def test_tour_js可取得(client):
    resp = await client.get("/static/tour.js")
    assert resp.status_code == 200
    assert "javascript" in resp.headers["content-type"]


async def test_這頁怎麼用與首頁入口預設隱藏(client, active_user):
    _, token = active_user
    body = (await client.get("/", headers={**BROWSER, **auth(token)})).text
    launches = re.findall(r"<button[^>]*data-tour-launch[^>]*>", body)
    assert len(launches) == 2, "右下角「這頁怎麼用」+ 首頁橫幅「開始導覽」"
    for tag in launches:
        assert " hidden" in tag, "沒有 JS 時不該出現按了沒反應的按鈕"
    hero = re.search(r'<header class="overview-hero"[^>]*>(.*?)</header>', body, re.DOTALL).group(1)
    assert "data-tour-launch" in hero


async def test_教學頁說明入口在每頁右下角(client, active_user):
    _, token = active_user
    body = (await client.get("/help", headers={**BROWSER, **auth(token)})).text
    assert "這頁怎麼用" in body


def test_tour_js用到的每個標記都存在於模板():
    used = _tour_targets()
    assert len(used) >= 10, f"至少十個目標,實得 {sorted(used)}"
    missing = sorted(used - _template_attr("data-tour"))
    assert not missing, f"tour.js 指向模板裡不存在的 data-tour:{missing}"


def test_tour_js的每個頁面都有模板標記():
    pages = _tour_pages()
    assert pages == {"home", "project", "project-new", "release-new", "upload"}, pages
    missing = sorted(pages - _template_attr("data-tour-page"))
    assert not missing, f"tour.js 的頁面在模板裡沒有 data-tour-page:{missing}"


def test_tour_js不把字串當HTML_不用eval():
    src = TOUR_JS.read_text(encoding="utf-8")
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "eval(", "new Function", "document.write"):
        assert banned not in src, f"tour.js 不得使用 {banned}"
