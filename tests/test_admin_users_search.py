"""T191:管理後台「使用者」頁的排序與搜尋。

Benny 2026-12-09:「做排序與搜尋」(60 個帳號只有一條依建立時間的長清單)。
🔴 紅線:**不得以信箱搜尋**(契約 §4.2a L1b:信箱不得作查詢鍵、不得顯示在任何頁面)。
"""

import re
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.models import PlatformRole, User, UserStatus
from tests.conftest import auth, make_user

BROWSER = {"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}


async def _seed(app):
    """造五個帳號:名字、登入時間、角色、狀態各不同。"""
    now = datetime.now(UTC)
    spec = [
        ("sub-aaa-111", "Anna Tang", now - timedelta(days=3), PlatformRole.member, UserStatus.active, "anna@example.test"),
        ("sub-bbb-222", "benny lin", now - timedelta(days=1), PlatformRole.member, UserStatus.active, None),
        ("sub-ccc-333", None, None, PlatformRole.member, UserStatus.active, None),
        ("sub-ddd-444", "Carl 100%", now - timedelta(days=5), PlatformRole.member, UserStatus.disabled, None),
        ("sub-eee-555", "Zed Admin", now - timedelta(days=10), PlatformRole.admin, UserStatus.active, None),
    ]
    for i, (sub, name, login, role, status, email) in enumerate(spec):
        await make_user(app, sub, status=status, admin=role is PlatformRole.admin)
        async with app.state.sessionmaker() as s:
            u = (await s.execute(select(User).where(User.sub == sub))).scalar_one()
            u.display_name_cache = name
            u.last_login_at = login
            u.notify_email = email
            u.created_at = now - timedelta(days=20 - i)  # 越後面建立越晚
            await s.commit()


async def _page(client, oidc, query=""):
    # ⚠ token 要帶 name:每次登入都以 token 覆寫名字快取(L1,含覆寫成 NULL),
    # 不帶的話這位管理員一開頁面,自己的名字就被清掉,排序測試會看到錯的資料。
    token = oidc.issue("sub-eee-555", name="Zed Admin")
    resp = await client.get(f"/admin/users{query}", headers={**BROWSER, **auth(token)})
    assert resp.status_code == 200, resp.text
    return resp.text


def _others(body):
    """「其他帳號」區裡依序出現的 sub。"""
    section = body.split("其他帳號", 1)[1]
    return [s for s in re.findall(r"sub-[a-e]{3}-\d{3}", section)]


def _uniq(seq):
    return list(dict.fromkeys(seq))


async def test_以名字搜尋_部分比對且不分大小寫(client, app, oidc):
    await _seed(app)
    assert _uniq(_others(await _page(client, oidc, "?q=BENNY"))) == ["sub-bbb-222"]


async def test_以sub搜尋(client, app, oidc):
    await _seed(app)
    assert _uniq(_others(await _page(client, oidc, "?q=ccc-3"))) == ["sub-ccc-333"]


async def test_百分號不當萬用字元(client, app, oidc):
    await _seed(app)
    assert _uniq(_others(await _page(client, oidc, "?q=%25"))) == ["sub-ddd-444"]  # 只有名字真的含 %
    assert _uniq(_others(await _page(client, oidc, "?q=_"))) == []


async def test_不能以信箱搜尋(client, app, oidc):
    """🔴 L1b:信箱不得作查詢鍵。"""
    await _seed(app)
    body = await _page(client, oidc, "?q=anna%40example")
    assert _uniq(_others(body)) == []
    assert "anna@example.test" not in body


async def test_排序_最後登入為預設_從未登入排最後(client, app, oidc):
    await _seed(app)
    expected = ["sub-bbb-222", "sub-aaa-111", "sub-ddd-444", "sub-eee-555", "sub-ccc-333"]
    assert _uniq(_others(await _page(client, oidc))) == expected
    assert _uniq(_others(await _page(client, oidc, "?sort=login"))) == expected


async def test_排序_名字_無名字排最後(client, app, oidc):
    await _seed(app)
    got = _uniq(_others(await _page(client, oidc, "?sort=name")))
    assert got == ["sub-aaa-111", "sub-bbb-222", "sub-ddd-444", "sub-eee-555", "sub-ccc-333"]


async def test_排序_建立時間新到舊(client, app, oidc):
    await _seed(app)
    got = _uniq(_others(await _page(client, oidc, "?sort=created")))
    assert got == ["sub-eee-555", "sub-ddd-444", "sub-ccc-333", "sub-bbb-222", "sub-aaa-111"]


async def test_排序_角色_管理員優先(client, app, oidc):
    await _seed(app)
    assert _uniq(_others(await _page(client, oidc, "?sort=role")))[0] == "sub-eee-555"


async def test_篩選狀態(client, app, oidc):
    await _seed(app)
    assert _uniq(_others(await _page(client, oidc, "?status=disabled"))) == ["sub-ddd-444"]
    assert _uniq(_others(await _page(client, oidc, "?status=admin"))) == ["sub-eee-555"]
    assert "sub-ddd-444" not in _others(await _page(client, oidc, "?status=active"))


async def test_不認得的參數退回預設(client, app, oidc):
    await _seed(app)
    default = _uniq(_others(await _page(client, oidc)))
    assert _uniq(_others(await _page(client, oidc, "?sort=evil&status=evil"))) == default


async def test_搜尋表單保留輸入值且逸出(client, app, oidc):
    await _seed(app)
    body = await _page(client, oidc, '?q=%3Cb%3Ebenny&sort=name&status=active')
    assert 'name="q"' in body and 'value="&lt;b&gt;benny"' in body
    assert '<option value="name" selected>' in body
    assert '<option value="active" selected>' in body
    assert "<b>benny" not in body


async def test_使用者搜尋字串不會跑進頁首的專案搜尋框(client, app, oidc):
    """實測截圖抓到:模板變數若叫 `q`,base.html 頁首的「搜尋專案」框會被一起填上。"""
    await _seed(app)
    body = await _page(client, oidc, "?q=benny")
    header = body.split("<main", 1)[0]
    assert 'value="benny"' not in header
