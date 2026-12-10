"""T199:專案可見性「限指定營運處」。

Benny 2026-12-10(Q-20261210-1348):「專案新增功能 可以設定開放營運處」;
裁示「A 契約登記例外」(cats-portal 契約 v4.26,L2 第 9 條另案核可)、「第三種:限指定營運處」。

契約五條件在這裡逐條有守門:
① 只讀當次 token 的 `groups`,不讀 `org_units_cache` —— test_判斷不讀單位快取 / test_快取有處但token沒有_看不到
② 分段比對 —— test_分段比對_HY不等於HYX
③ 只放寬讀取 —— test_處內同仁不能改專案
⑤ 沒有 /org 者不屬任何處 —— test_沒有groups看不到
"""

import ast
import pathlib

from sqlalchemy import select

from app.models import User
from tests.conftest import auth, make_listed, make_user

BROWSER = {"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}
ROOT = pathlib.Path(__file__).resolve().parents[1]


def _tok(oidc, sub, *units, extra=()):
    """發一張 token,`units` 是營運處代碼(會變成 /org/<處>/eng 這種路徑)。"""
    groups = [f"/org/{u}/eng" for u in units] + list(extra)
    return oidc.issue(sub, groups=groups)


async def _org_project(client, app, oidc, slug, scope=("HY",)):
    """擁有者(屬 HY)建一個「限營運處」專案並上架。回傳擁有者 token。"""
    await make_user(app, f"{slug}-owner")
    owner = _tok(oidc, f"{slug}-owner", "HY")
    resp = await client.post(
        "/v1/projects",
        json={"slug": slug, "name": slug, "visibility": "org", "org_scope": list(scope)},
        headers=auth(owner),
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["visibility"] == "org"
    assert resp.json()["org_scope"] == sorted(scope)
    await make_listed(client, owner, slug)
    return owner


async def _viewer(app, oidc, sub, *units, extra=()):
    await make_user(app, sub)
    return _tok(oidc, sub, *units, extra=extra)


# ── 單一專案:看得到 / 看不到 ─────────────────────────────────


async def test_處內同仁看得到(client, app, oidc):
    await _org_project(client, app, oidc, "org-a")
    t = await _viewer(app, oidc, "v-hy", "HY")
    assert (await client.get("/v1/projects/org-a", headers=auth(t))).status_code == 200
    assert (await client.get("/projects/org-a", headers={**BROWSER, **auth(t)})).status_code == 200


async def test_處外同仁404(client, app, oidc):
    await _org_project(client, app, oidc, "org-b")
    t = await _viewer(app, oidc, "v-hq", "HQ")
    assert (await client.get("/v1/projects/org-b", headers=auth(t))).status_code == 404
    assert (await client.get("/projects/org-b", headers={**BROWSER, **auth(t)})).status_code == 404


async def test_多個處任一符合即可(client, app, oidc):
    await _org_project(client, app, oidc, "org-c", scope=("HY", "HQ"))
    t = await _viewer(app, oidc, "v-hq2", "HQ")
    assert (await client.get("/v1/projects/org-c", headers=auth(t))).status_code == 200


async def test_分段比對_HY不等於HYX(client, app, oidc):
    await _org_project(client, app, oidc, "org-d")
    t = await _viewer(app, oidc, "v-hyx", "HYX")
    assert (await client.get("/v1/projects/org-d", headers=auth(t))).status_code == 404


async def test_沒有groups看不到(client, app, oidc):
    await _org_project(client, app, oidc, "org-e")
    await make_user(app, "v-none")
    t = oidc.issue("v-none")
    assert (await client.get("/v1/projects/org-e", headers=auth(t))).status_code == 404


async def test_svc與mgr不算處(client, app, oidc):
    await _org_project(client, app, oidc, "org-f")
    t = await _viewer(app, oidc, "v-svc", extra=["/svc/upload", "/mgr/HY"])
    assert (await client.get("/v1/projects/org-f", headers=auth(t))).status_code == 404


async def test_快取有處但token沒有_看不到(client, app, oidc):
    """① 判斷只看當次 token:快取是過期資料,轉調後的人不能靠它繼續看。"""
    await _org_project(client, app, oidc, "org-g")
    await make_user(app, "v-moved")
    async with app.state.sessionmaker() as s:
        u = (await s.execute(select(User).where(User.sub == "v-moved"))).scalar_one()
        u.org_units_cache = "HY/eng"
        await s.commit()
    t = _tok(oidc, "v-moved", "HQ")
    assert (await client.get("/v1/projects/org-g", headers=auth(t))).status_code == 404


async def test_成員與管理員照舊看得到(client, app, oidc):
    owner = await _org_project(client, app, oidc, "org-h")
    member = await make_user(app, "v-member")
    r = await client.put(
        "/v1/projects/org-h/members",
        json={"user_id": str(member.id), "role": "viewer"},
        headers=auth(owner),
    )
    assert r.status_code in (200, 201), r.text
    t = _tok(oidc, "v-member", "HQ")
    assert (await client.get("/v1/projects/org-h", headers=auth(t))).status_code == 200

    await make_user(app, "v-admin", admin=True)
    a = _tok(oidc, "v-admin", "HQ")
    assert (await client.get("/v1/projects/org-h", headers=auth(a))).status_code == 200


async def test_處內同仁不能改專案(client, app, oidc):
    """③ 只放寬讀取。"""
    await _org_project(client, app, oidc, "org-i")
    t = await _viewer(app, oidc, "v-hy-edit", "HY")
    r = await client.patch("/v1/projects/org-i", json={"name": "x"}, headers=auth(t))
    assert r.status_code in (403, 404)


async def test_未上架仍照T193_處內非成員404(client, app, oidc):
    await make_user(app, "org-j-owner")
    owner = _tok(oidc, "org-j-owner", "HY")
    r = await client.post(
        "/v1/projects",
        json={"slug": "org-j", "name": "org-j", "visibility": "org", "org_scope": ["HY"]},
        headers=auth(owner),
    )
    assert r.status_code == 201
    t = await _viewer(app, oidc, "v-hy-j", "HY")
    assert (await client.get("/v1/projects/org-j", headers=auth(t))).status_code == 404


# ── 清單:首頁 / API / 搜尋一致 ───────────────────────────────


async def test_清單處內有處外沒有(client, app, oidc):
    await _org_project(client, app, oidc, "org-list")
    hy = await _viewer(app, oidc, "v-l-hy", "HY")
    hq = await _viewer(app, oidc, "v-l-hq", "HQ")

    def slugs(resp):
        return {p["slug"] for p in resp.json()["items"]}

    assert "org-list" in slugs(await client.get("/v1/projects", headers=auth(hy)))
    assert "org-list" not in slugs(await client.get("/v1/projects", headers=auth(hq)))
    assert "org-list" in slugs(await client.get("/v1/search?q=org-list", headers=auth(hy)))
    assert "org-list" not in slugs(await client.get("/v1/search?q=org-list", headers=auth(hq)))
    assert "org-list" in (await client.get("/", headers={**BROWSER, **auth(hy)})).text
    assert "org-list" not in (await client.get("/", headers={**BROWSER, **auth(hq)})).text


# ── 設定 ──────────────────────────────────────────────────────


async def test_org沒有選處被擋(client, app, oidc):
    await make_user(app, "o-empty")
    t = _tok(oidc, "o-empty", "HY")
    r = await client.post(
        "/v1/projects", json={"slug": "org-empty", "name": "x", "visibility": "org"}, headers=auth(t)
    )
    assert r.status_code == 422


async def test_處代碼格式被驗證(client, app, oidc):
    await make_user(app, "o-bad")
    t = _tok(oidc, "o-bad", "HY")
    r = await client.post(
        "/v1/projects",
        json={"slug": "org-bad", "name": "x", "visibility": "org", "org_scope": ["HY/eng"]},
        headers=auth(t),
    )
    assert r.status_code == 422


async def test_切回internal清空開放清單(client, app, oidc):
    owner = await _org_project(client, app, oidc, "org-k")
    r = await client.patch("/v1/projects/org-k", json={"visibility": "internal"}, headers=auth(owner))
    assert r.status_code == 200, r.text
    assert r.json()["org_scope"] == []


async def test_maintainer改不了開放清單(client, app, oidc):
    owner = await _org_project(client, app, oidc, "org-m")
    m = await make_user(app, "o-maint")
    await client.put(
        "/v1/projects/org-m/members",
        json={"user_id": str(m.id), "role": "maintainer"},
        headers=auth(owner),
    )
    t = _tok(oidc, "o-maint", "HQ")
    r = await client.patch("/v1/projects/org-m", json={"org_scope": ["HQ"]}, headers=auth(t))
    assert r.status_code == 403


async def test_網頁設定限營運處(client, app, oidc):
    await make_user(app, "w-owner")
    owner = _tok(oidc, "w-owner", "HY")
    await client.post(
        "/v1/projects", json={"slug": "org-web", "name": "org-web"}, headers=auth(owner)
    )
    r = await client.post(
        "/projects/org-web/visibility",
        data={"visibility": "org", "org_scope": ["HY", "HQ"]},
        headers={**BROWSER, **auth(owner)},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    p = (await client.get("/v1/projects/org-web", headers=auth(owner))).json()
    assert p["visibility"] == "org" and p["org_scope"] == ["HQ", "HY"]

    page = (await client.get("/projects/org-web", headers={**BROWSER, **auth(owner)})).text
    assert "限指定營運處" in page
    assert 'value="HY"' in page


async def test_網頁選org沒勾處被擋(client, app, oidc):
    await make_user(app, "w-owner2")
    owner = _tok(oidc, "w-owner2", "HY")
    await client.post(
        "/v1/projects", json={"slug": "org-web2", "name": "org-web2"}, headers=auth(owner)
    )
    r = await client.post(
        "/projects/org-web2/visibility",
        data={"visibility": "org"},
        headers={**BROWSER, **auth(owner)},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert "error=" in r.headers["location"]
    p = (await client.get("/v1/projects/org-web2", headers=auth(owner))).json()
    assert p["visibility"] == "internal"


async def test_網頁建立專案可選限營運處(client, app, oidc):
    await make_user(app, "w-new")
    owner = _tok(oidc, "w-new", "HY")
    page = (await client.get("/projects/new", headers={**BROWSER, **auth(owner)})).text
    assert 'value="org"' in page and 'value="HY"' in page
    r = await client.post(
        "/projects/new",
        data={"name": "營運處工具", "summary": "", "visibility": "org", "org_scope": "HY"},
        headers={**BROWSER, **auth(owner)},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text


# ── ① 判斷不讀快取(AST)──────────────────────────────────────


def test_判斷不讀單位快取():
    for rel in ("app/security.py", "app/queries.py", "app/routers/search.py", "app/routers/projects.py"):
        tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
        for fn in ast.walk(tree):
            if isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef) and fn.name != "upsert_user":
                used = any(
                    isinstance(n, ast.Attribute) and n.attr == "org_units_cache" for n in ast.walk(fn)
                )
                assert not used, f"{rel}:{fn.name} 讀了 org_units_cache"
