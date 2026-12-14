"""T195:管理後台「使用者」頁列出單位(組織代碼)。

Benny 2026-12-10:「列出單位」;裁示「先顯示代碼」與「同步契約 v4.0」(§4.2:組織歸屬得存、得顯示)。

本檔釘住:
1. 每次登入從 token `groups` 取 `/org/` 路徑 → 去前綴、去重、排序後快取(網頁 callback 與 Bearer 都算)
2. 每次登入覆寫,含覆寫成 NULL(claim 消失、或只剩非 `/org/` 群組)
3. 🔴 `/svc/`、`/mgr/` 不收 —— 那是權限不是單位
4. 畸形 claim(非 list、元素非字串)當作沒有,不拋錯
5. 使用者頁顯示單位、`q` 比對單位、可依單位排序
6. 🔴 授權程式碼不得讀 `org_units_cache`(AST 守門)
"""

import ast
import pathlib
import re

from sqlalchemy import select

from app.models import User
from app.security import org_units
from tests.conftest import auth, make_user

BROWSER = {"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}
ROOT = pathlib.Path(__file__).resolve().parents[1]


async def _cache(app, sub):
    async with app.state.sessionmaker() as s:
        return (await s.execute(select(User.org_units_cache).where(User.sub == sub))).scalar_one()


# ── 1~4:取值規則 ──────────────────────────────────────────────


def test_只收org前綴_去前綴_去重_排序():
    claims = {"groups": ["/svc/upload", "/org/HY/eng/pm", "/mgr/HY/eng", "/org/HY/eng/pm", "/org/HQ/it"]}
    assert org_units(claims) == "HQ/it\nHY/eng/pm"


def test_沒有org路徑就是None():
    assert org_units({"groups": ["/svc/upload", "/mgr/HY"]}) is None
    assert org_units({"groups": []}) is None
    assert org_units({}) is None


def test_畸形claim不拋錯():
    assert org_units({"groups": "/org/HY"}) is None  # 字串不是 list
    assert org_units({"groups": [1, None, {"x": 1}, "/org/HY/a"]}) == "HY/a"
    assert org_units({"groups": ["/org/", "/org"]}) is None  # 沒有實際單位


def test_數量與長度有上限():
    many = [f"/org/U{i:03d}" for i in range(50)] + ["/org/" + "x" * 500]
    lines = org_units({"groups": many}).split("\n")
    assert len(lines) <= 20
    assert all(len(x) <= 200 for x in lines)


async def test_Bearer登入寫入並每次覆寫_含覆寫成NULL(client, app, oidc):
    await make_user(app, "sub-org-1")
    t1 = oidc.issue("sub-org-1", groups=["/org/HY/eng/pm", "/svc/upload"])
    assert (await client.get("/v1/me", headers=auth(t1))).status_code == 200
    assert await _cache(app, "sub-org-1") == "HY/eng/pm"

    t2 = oidc.issue("sub-org-1", groups=["/org/HQ/it"])
    await client.get("/v1/me", headers=auth(t2))
    assert await _cache(app, "sub-org-1") == "HQ/it"

    # IdP 把人移出所有單位 → 快取不得留舊值
    t3 = oidc.issue("sub-org-1", groups=["/svc/upload"])
    await client.get("/v1/me", headers=auth(t3))
    assert await _cache(app, "sub-org-1") is None


async def test_網頁callback首登也寫入(client, app, oidc):
    """callback 與 Bearer 都走 upsert_user;這裡驗 callback 那條呼叫有帶上單位。"""
    src = (ROOT / "app/routers/auth.py").read_text(encoding="utf-8")
    call = src[src.index("user = await upsert_user(") :]
    call = call[: call.index(")\n")]
    assert "org_units=org_units(claims)" in call


# ── 5:畫面 ────────────────────────────────────────────────────


async def _seed(app):
    spec = [
        ("sub-u-aaa", "Anna", "HY/eng/pm"),
        ("sub-u-bbb", "Bob", "HQ/it\nHY/eng/qa"),
        ("sub-u-ccc", "Cid", None),
    ]
    for sub, name, units in spec:
        await make_user(app, sub)
        async with app.state.sessionmaker() as s:
            u = (await s.execute(select(User).where(User.sub == sub))).scalar_one()
            u.display_name_cache = name
            u.org_units_cache = units
            await s.commit()
    await make_user(app, "sub-u-admin", admin=True)


async def _page(client, oidc, query=""):
    token = oidc.issue("sub-u-admin", name="Admin", groups=["/org/HQ/admin"])
    resp = await client.get(f"/admin/users{query}", headers={**BROWSER, **auth(token)})
    assert resp.status_code == 200, resp.text
    return resp.text


def _others(body):
    section = body.split("其他帳號", 1)[1]
    return list(dict.fromkeys(re.findall(r"sub-u-[a-z]{3,5}", section)))


async def test_使用者頁顯示單位(client, app, oidc):
    await _seed(app)
    body = await _page(client, oidc)
    assert "HY/eng/pm" in body
    assert "HQ/it" in body and "HY/eng/qa" in body
    assert "無單位資料" in body


async def test_搜尋比對單位(client, app, oidc):
    await _seed(app)
    assert _others(await _page(client, oidc, "?q=eng%2Fqa")) == ["sub-u-bbb"]
    assert set(_others(await _page(client, oidc, "?q=hy%2Feng"))) == {"sub-u-aaa", "sub-u-bbb"}


async def test_依單位排序_無單位排最後(client, app, oidc):
    await _seed(app)
    order = _others(await _page(client, oidc, "?sort=unit"))
    # admin 本人登入時寫入 HQ/admin;HQ/admin < HQ/it(Bob)< HY/eng/pm(Anna)< 無(Cid)
    assert order == ["sub-u-admin", "sub-u-bbb", "sub-u-aaa", "sub-u-ccc"]
    assert 'value="unit"' in await _page(client, oidc)


# ── 6:不作授權依據 ──────────────────────────────────────────


def test_授權程式碼不讀單位快取():
    """授權判定(security / members / 各 router 的權限 helper)不得讀 org_units_cache。

    允許的讀者只有:models(定義)、security.upsert_user(寫入)、web 的使用者頁(顯示與搜尋)。
    """
    allowed = {"app/models.py", "app/security.py", "app/routers/web.py"}
    for path in (ROOT / "app").rglob("*.py"):
        rel = path.relative_to(ROOT).as_posix()
        names = {
            n.attr if isinstance(n, ast.Attribute) else n.id
            for n in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
            if isinstance(n, ast.Attribute | ast.Name)
        }
        if "org_units_cache" in names:
            assert rel in allowed, f"{rel} 讀了 org_units_cache"

    # security.py 只准在 upsert_user 裡碰它(寫入),權限 helper 不准讀。
    tree = ast.parse((ROOT / "app/security.py").read_text(encoding="utf-8"))
    for fn in ast.walk(tree):
        if isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef) and fn.name != "upsert_user":
            used = any(
                isinstance(n, ast.Attribute) and n.attr == "org_units_cache" for n in ast.walk(fn)
            )
            assert not used, f"security.{fn.name} 讀了 org_units_cache"

    # web.py 只准在使用者頁讀;T199 加 `_unit_choices`(只拿來列「限指定營運處」的勾選選項,
    # 誰看得到由 security.require_project_read 依當次 token 判斷 —— tests/test_org_visibility.py 釘住)。
    tree = ast.parse((ROOT / "app/routers/web.py").read_text(encoding="utf-8"))
    for fn in ast.walk(tree):
        if isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef) and fn.name not in (
            "admin_users_page",
            "_unit_choices",
            # T204:登入紀錄頁顯示與搜尋單位(稽核員看的是「誰登入」,單位只是辨識)。
            "audit_logins_page",
        ):
            used = any(
                isinstance(n, ast.Attribute) and n.attr == "org_units_cache" for n in ast.walk(fn)
            )
            assert not used, f"web.{fn.name} 讀了 org_units_cache"
