"""T173:依設計稿改版的首頁 —— 橫幅、快速入口、專案字首標記;上傳卡片的檔案欄位有可讀名稱。

既有首頁的行為(搜尋、標籤、空狀態、可見性、匿名與待開通畫面)由 test_web_home.py 釘住,
這裡只補新版面才有的東西。
"""

import re

from tests.conftest import auth

BROWSER = {"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}
PREFIX = "/upload"


async def _home(client, token):
    resp = await client.get("/", headers={**BROWSER, **auth(token)})
    assert resp.status_code == 200
    return resp.text


async def test_首頁有橫幅_標題說明與兩個主要動作(client, active_user):
    _, token = active_user
    body = await _home(client, token)
    hero = re.search(r'<header class="overview-hero"[^>]*>(.*?)</header>', body, re.DOTALL)
    assert hero, "已開通者的首頁要有 overview-hero 橫幅"
    assert "專案總覽" in hero.group(1)
    assert f'href="{PREFIX}/projects/new"' in hero.group(1)
    assert f'href="{PREFIX}/help"' in hero.group(1)


async def test_首頁快速入口是三個全站通用頁(client, active_user):
    _, token = active_user
    body = await _home(client, token)
    aside = re.search(r'<aside class="overview-shortcuts[^"]*"[^>]*>(.*?)</aside>', body, re.DOTALL)
    assert aside, "要有快速入口"
    links = re.findall(r'href="([^"]+)"', aside.group(1))
    assert links == [f"{PREFIX}/projects/new", f"{PREFIX}/help", f"{PREFIX}/issues/new"]


async def test_專案列以清單呈現_有字首標記與筆數(client, active_user):
    _, token = active_user
    resp = await client.post(
        "/v1/projects", json={"slug": "img-kit", "name": "影像工具", "summary": "批次處理"},
        headers=auth(token),
    )
    assert resp.status_code == 201, resp.text
    body = await _home(client, token)
    assert 'class="overview-project-list"' in body
    assert re.search(r'<div class="project-marker[^"]*" aria-hidden="true">影</div>', body), "字首標記取專案名第一個字"
    assert "1 個專案" in body


async def test_未開通者首頁沒有橫幅與快速入口(client, app, oidc):
    from app.models import UserStatus
    from tests.conftest import make_user

    await make_user(app, "redesign-pending", status=UserStatus.pending)
    # 未開通者會被導向待開通頁(302);若哪天改成直接顯示,也不得出現橫幅與快速入口
    resp = await client.get("/", headers={**BROWSER, **auth(oidc.issue("redesign-pending"))})
    assert resp.status_code in (200, 302)
    assert "overview-hero" not in resp.text
    assert "overview-shortcuts" not in resp.text


async def test_上傳卡片的檔案欄位有可讀名稱(client, active_user):
    _, token = active_user
    resp = await client.post("/v1/projects", json={"slug": "lbl", "name": "標籤測試"}, headers=auth(token))
    assert resp.status_code == 201
    rel = await client.post("/v1/projects/lbl/releases", json={"version": "v1"}, headers=auth(token))
    body = (await client.get(f"/releases/{rel.json()['id']}/upload", headers={**BROWSER, **auth(token)})).text
    labels = re.findall(r'<input type="file" class="upload-file"[^>]*aria-label="([^"]+)"', body)
    assert len(labels) == 3 and all(label.startswith("選擇") for label in labels), labels
