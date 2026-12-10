"""T197:首頁專案清單在專案代號右邊顯示開發者(擁有者)名稱。

Benny 2026-12-10:「開發者英文名稱放在綠框位置」。
`name` claim 即英文顯示名稱(中文在 `name_zh`,本服務不收),沿用 T132 的名字快取。
🔴 仍不進 API 回應;沒名字退回 sub 前 8 碼;一次查完,不逐列查。
"""

from sqlalchemy import event

from tests.conftest import auth, make_listed, make_user

BROWSER = {"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}


async def _project(client, token, slug):
    resp = await client.post(
        "/v1/projects",
        json={"slug": slug, "name": slug, "summary": "x", "visibility": "internal"},
        headers=auth(token),
    )
    assert resp.status_code == 201, resp.text
    await make_listed(client, token, slug)


async def test_首頁顯示擁有者名字(client, app, oidc):
    await make_user(app, "sub-t197-owner-aaaa")
    owner = oidc.issue("sub-t197-owner-aaaa", name="Benny Lin")
    await _project(client, owner, "t197-tool")

    await make_user(app, "sub-t197-viewer")
    viewer = oidc.issue("sub-t197-viewer", name="Viewer")
    body = (await client.get("/", headers={**BROWSER, **auth(viewer)})).text
    row = body.split("t197-tool</code>", 1)[1].split("</li>", 1)[0]
    assert "Benny Lin" in row
    assert 'class="project-owner"' in row


async def test_沒名字退回sub前8碼(client, app, oidc):
    await make_user(app, "sub-t197-noname-bbbb")
    owner = oidc.issue("sub-t197-noname-bbbb")  # 沒有 name claim
    await _project(client, owner, "t197-anon")

    body = (await client.get("/", headers={**BROWSER, **auth(owner)})).text
    row = body.split("t197-anon</code>", 1)[1].split("</li>", 1)[0]
    assert "sub-t197…" in row


async def test_查詢次數與專案數無關(client, app, oidc):
    await make_user(app, "sub-t197-many")
    owner = oidc.issue("sub-t197-many", name="Many")

    async def count_queries():
        n = 0

        def _count(*_a, **_k):
            nonlocal n
            n += 1

        engine = app.state.engine.sync_engine
        event.listen(engine, "before_cursor_execute", _count)
        try:
            await client.get("/", headers={**BROWSER, **auth(owner)})
        finally:
            event.remove(engine, "before_cursor_execute", _count)
        return n

    await _project(client, owner, "t197-p1")
    one = await count_queries()
    for i in range(2, 5):
        await _project(client, owner, f"t197-p{i}")
    assert await count_queries() == one


async def test_API不出現名字(client, app, oidc):
    await make_user(app, "sub-t197-api")
    owner = oidc.issue("sub-t197-api", name="Secret Name")
    await _project(client, owner, "t197-api")
    resp = await client.get("/v1/projects", headers=auth(owner))
    assert resp.status_code == 200
    assert "Secret Name" not in resp.text
