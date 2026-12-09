"""T148:網頁「發布」必須走 T123 的送審,不得直接上架。

🐛 2026-12-08 盤點發現:`web.py` 的 `publish_release_form` 直接把狀態設成 `published`
並寫入 `published_at` —— 一般使用者從網頁按發布,**不經管理員核准就立刻可下載**,
也不留稽核。API 那條路徑在 T123 時改成送審了,網頁這條第二路徑沒有跟著改。

既有測試沒抓到,是因為它們**本身就靠那個繞過才綠**(網頁發布後立刻斷言看得到)。
所以這裡從使用者看得到的結果去斷言:狀態、專案頁、稽核、上傳頁。
"""

import ast
from pathlib import Path

from sqlalchemy import select

from app.models import AuditEvent
from tests.conftest import approve_as_admin, auth, complete_kinds, make_user

ELF = b"\x7fELF\x02\x01\x01\x00" + b"\x00" * 200
BROWSER = {"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}


async def _ready_release(client, token, slug):
    """建專案 + 一個三類齊備、可以送審的版本。"""
    resp = await client.post(
        "/v1/projects", json={"slug": slug, "name": "網頁送審"}, headers=auth(token)
    )
    assert resp.status_code == 201, resp.text
    created = await client.post(
        f"/v1/projects/{slug}/releases", json={"version": "v1.0.0"}, headers=auth(token)
    )
    assert created.status_code == 201, created.text
    release_id = created.json()["id"]
    up = await client.put(
        f"/v1/releases/{release_id}/artifacts/tool.bin?kind=binary",
        content=ELF,
        headers=auth(token),
    )
    assert up.status_code == 201, up.text
    await complete_kinds(client, token, release_id)
    return release_id


async def _web_submit(client, token, release_id):
    resp = await client.post(
        f"/releases/{release_id}/publish",
        headers={**BROWSER, **auth(token)},
        follow_redirects=False,
    )
    assert resp.status_code in (302, 303), resp.text
    return resp


async def _author(app, oidc, sub):
    """一般帳號(**不是**管理員)—— 繞過的危害正是一般人自己就能上架。"""
    await make_user(app, sub)
    return oidc.issue(sub)


async def test_網頁送審後是待審_不是已發布(client, app, oidc):
    token = await _author(app, oidc, "sub-web-author-1")
    release_id = await _ready_release(client, token, "web-review-1")

    await _web_submit(client, token, release_id)

    data = (await client.get(f"/v1/releases/{release_id}", headers=auth(token))).json()
    assert data["status"] == "pending_review"
    assert data["published_at"] is None, "published_at 是「何時變成可下載」,要等核准才寫"


async def test_網頁送審後其他人在專案頁看不到該版本(client, app, oidc):
    token = await _author(app, oidc, "sub-web-author-2")
    release_id = await _ready_release(client, token, "web-review-2")
    await _web_submit(client, token, release_id)

    other = await _author(app, oidc, "sub-web-other-2")
    page = await client.get("/projects/web-review-2", headers={**BROWSER, **auth(other)})
    # T193 起更嚴:這個專案還沒有任何已發布版本,別人連專案頁都看不到(404)——
    # 「未核准的檔案不得出現在別人看得到的頁面」因此由更強的條件保證。
    assert page.status_code == 404
    assert "tool.bin" not in page.text, "未核准的檔案不得出現在別人看得到的專案頁"


async def test_網頁送審留下稽核(client, app, oidc):
    token = await _author(app, oidc, "sub-web-author-3")
    release_id = await _ready_release(client, token, "web-review-3")

    await _web_submit(client, token, release_id)

    async with app.state.sessionmaker() as session:
        rows = (
            await session.execute(
                select(AuditEvent).where(AuditEvent.action == "release.publish")
            )
        ).scalars().all()
    assert [str(r.target_id) for r in rows] == [release_id]


async def test_待審中的上傳頁鎖定檔案_顯示審核中(client, app, oidc):
    token = await _author(app, oidc, "sub-web-author-4")
    release_id = await _ready_release(client, token, "web-review-4")
    await _web_submit(client, token, release_id)

    body = (
        await client.get(f"/releases/{release_id}/upload", headers={**BROWSER, **auth(token)})
    ).text
    assert "審核中" in body
    assert 'type="file"' not in body, "待審中伺服器會拒絕上傳,頁面不該再給選檔"
    assert f"/releases/{release_id}/publish" not in body, "待審中不該再有送審鈕"


async def test_被退回的上傳頁顯示退回理由(client, app, oidc, admin_user):
    token = await _author(app, oidc, "sub-web-author-5")
    release_id = await _ready_release(client, token, "web-review-5")
    await _web_submit(client, token, release_id)
    _, admin_token = admin_user
    rejected = await client.post(
        f"/v1/releases/{release_id}/reject",
        json={"note": "執行檔缺少相依的 DLL"},
        headers=auth(admin_token),
    )
    assert rejected.status_code == 200, rejected.text

    body = (
        await client.get(f"/releases/{release_id}/upload", headers={**BROWSER, **auth(token)})
    ).text
    assert "被退回" in body
    assert "執行檔缺少相依的 DLL" in body


async def test_網頁送審後經核准_專案頁看得到(client, app, oidc):
    """完整流程仍走得通:送審 → 管理員核准 → 可下載。"""
    token = await _author(app, oidc, "sub-web-author-6")
    release_id = await _ready_release(client, token, "web-review-6")
    await _web_submit(client, token, release_id)
    await approve_as_admin(client, release_id)

    page = await client.get("/projects/web-review-6", headers={**BROWSER, **auth(token)})
    assert "tool.bin" in page.text


async def test_上傳頁的按鈕寫送審而不是發布(client, app, oidc):
    """按鈕寫「發布」會讓人以為按下去就上架了 —— 那正是這個 bug 長期沒人發現的原因之一。"""
    token = await _author(app, oidc, "sub-web-author-7")
    release_id = await _ready_release(client, token, "web-review-7")

    body = (
        await client.get(f"/releases/{release_id}/upload", headers={**BROWSER, **auth(token)})
    ).text
    assert "送審" in body
    assert "發布這個版本" not in body


def test_反向守門_web_py不得直接把版本設為已發布():
    """🔴 這個洞的形狀是「第二條路徑忘了改」。

    發布狀態只能由管理員核准函式(`releases.approve_release`)寫入;
    網頁路由一旦再出現這種指派,就是又繞過了審核。

    用 AST 找**真正的指派語句**,而不是字串搜尋:註解與 docstring 裡警告
    「不要這樣寫」時會提到同一段文字,字串搜尋會把警告本身當成違規。
    """
    source = Path(__file__).resolve().parent.parent / "app" / "routers" / "web.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    hits = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Attribute) and t.attr == "status" for t in node.targets)
        and ast.unparse(node.value) == "ReleaseStatus.published"
    ]
    assert hits == [], f"web.py 第 {hits} 行直接把版本設為 published(會繞過 T123 審核)"
