"""T184:靜態檔網址帶版本號。

v0.4.7 換版後 Benny 截圖:新的 HTML 配上瀏覽器快取裡的**舊 CSS**,版面整個散掉。
`/static/app.css` 網址每版都一樣,瀏覽器沒有理由重抓。網址帶 `?v=APP_VERSION`,
換版 = 網址變 = 一定重抓。
"""

import re

from app.version import APP_VERSION
from tests.conftest import auth

BROWSER = {"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}


async def test_每個靜態檔引用都帶版本號(client, active_user):
    _, token = active_user
    for path in ("/", "/help", "/projects/new"):
        body = (await client.get(path, headers={**BROWSER, **auth(token)})).text
        refs = re.findall(r'(?:href|src)="(/upload/static/[^"]+)"', body)
        assert refs, path
        for ref in refs:
            assert ref.endswith(f"?v={APP_VERSION}"), f"{path}: {ref} 沒帶版本號,換版後瀏覽器會沿用舊檔"


async def test_帶查詢字串仍取得到靜態檔(client):
    resp = await client.get(f"/static/app.css?v={APP_VERSION}")
    assert resp.status_code == 200
    assert "T181" in resp.text
