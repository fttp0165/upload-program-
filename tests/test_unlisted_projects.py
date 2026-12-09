"""T193:沒有已發布版本的專案,不對一般使用者顯示。

Benny 2026-12-09:「沒有發布成功、還在草稿階段,不讓一般使用者看到專案,系統管理員可以透過分頁看到」。
「上架」= 至少一個 published 版本。
"""

from tests.conftest import approve_as_admin, auth, make_user
from tests.test_release_review import BROWSER, _ready_release


async def _make(client, app, oidc):
    """owner 建兩個專案:pub(已核准)與 wip(只有草稿);另有 viewer(wip 的成員)、outsider、admin。"""
    owner = await make_user(app, "ul-owner")
    t = oidc.issue("ul-owner")
    for slug, name in (("ul-pub", "已上架工具"), ("ul-wip", "施工中工具")):
        r = await client.post("/v1/projects", json={"slug": slug, "name": name}, headers=auth(t))
        assert r.status_code == 201, r.text
    rid = await _ready_release(client, t, "ul-pub")
    await client.post(f"/v1/releases/{rid}/publish", headers=auth(t))
    await approve_as_admin(client, rid)
    await _ready_release(client, t, "ul-wip")  # 草稿,沒送審

    viewer = await make_user(app, "ul-viewer")
    r = await client.put("/v1/projects/ul-wip/members", json={"user_id": str(viewer.id), "role": "viewer"}, headers=auth(t))
    assert r.status_code in (200, 201)
    await make_user(app, "ul-outsider")
    await make_user(app, "ul-admin", admin=True)
    _ = owner
    return {k: oidc.issue(f"ul-{k}") for k in ("owner", "viewer", "outsider", "admin")}


async def _home(client, token, query=""):
    r = await client.get(f"/{query}", headers={**BROWSER, **auth(token)})
    assert r.status_code == 200, r.text
    return r.text


async def test_一般使用者首頁與API看不到未上架專案(client, app, oidc, storage):
    t = await _make(client, app, oidc)
    body = await _home(client, t["outsider"])
    assert "已上架工具" in body and "施工中工具" not in body
    api = await client.get("/v1/projects", headers=auth(t["outsider"]))
    assert [p["slug"] for p in api.json()["items"]] == ["ul-pub"]
    # 搜尋也一樣
    assert "施工中工具" not in await _home(client, t["outsider"], "?q=施工")


async def test_一般使用者直接開未上架專案頁回404(client, app, oidc, storage):
    t = await _make(client, app, oidc)
    r = await client.get("/projects/ul-wip", headers={**BROWSER, **auth(t["outsider"])})
    assert r.status_code == 404
    r = await client.get("/v1/projects/ul-wip", headers=auth(t["outsider"]))
    assert r.status_code == 404
    assert (await client.get("/projects/ul-pub", headers={**BROWSER, **auth(t["outsider"])})).status_code == 200


async def test_成員看得到自己的未上架專案並標示尚未發布(client, app, oidc, storage):
    t = await _make(client, app, oidc)
    for who in ("owner", "viewer"):
        body = await _home(client, t[who])
        assert "施工中工具" in body, who
        wip = body.split("施工中工具", 1)[1].split("</li>", 1)[0]
        assert "尚未發布" in wip, who
        pub = body.split("已上架工具", 1)[1].split("</li>", 1)[0]
        assert "尚未發布" not in pub
        assert (await client.get("/projects/ul-wip", headers={**BROWSER, **auth(t[who])})).status_code == 200


async def test_管理員分頁_預設已發布_未發布分頁另列(client, app, oidc, storage):
    t = await _make(client, app, oidc)
    default = await _home(client, t["admin"])
    assert "已上架工具" in default and "施工中工具" not in default
    assert "未發布(1)" in default, "分頁標籤要有數字"
    unpub = await _home(client, t["admin"], "?view=unpublished")
    assert "施工中工具" in unpub and "已上架工具" not in unpub
    assert (await client.get("/projects/ul-wip", headers={**BROWSER, **auth(t["admin"])})).status_code == 200


async def test_非管理員帶view參數無效(client, app, oidc, storage):
    t = await _make(client, app, oidc)
    body = await _home(client, t["outsider"], "?view=unpublished")
    assert "已上架工具" in body and "施工中工具" not in body
    assert "未發布(" not in body
