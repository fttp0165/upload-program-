"""T178:作者設定「程式碼下載是否需要申請」。

計畫書:`docs/plans/計畫_申請通知信與程式碼下載設定_T177-T179.md` §4

🔴 本檔最要緊的兩條守門:

- **`test_預設需要申請`** —— 既有專案與新專案都不能因為多了一個開關就默默變成開放。
- **`test_不需申請也不改變誰看得到`** —— 這個開關管的是「看得到的人能不能直接下載」,
  不是可見性;私人專案的原始碼不能因為作者關掉申請就對全公司可下載。
"""

from sqlalchemy import select

from app.audit import AuditAction
from app.models import AuditEvent, Project
from tests.conftest import auth, make_user
from tests.test_source_access import BROWSER, _setup


async def _set(client, token, slug, value: str, follow=False):
    """以網頁表單切換設定。value:'1' 需要申請 / '0' 不需申請。"""
    return await client.post(
        f"/projects/{slug}/source-access",
        data={"requires_approval": value},
        headers={**BROWSER, **auth(token)},
        follow_redirects=follow,
    )


async def _download_src(client, release_id, ids, token):
    return await client.get(
        f"/v1/releases/{release_id}/artifacts/{ids['src.zip']}/download",
        headers=auth(token),
    )


async def test_預設需要申請(client, app, oidc, storage):
    _, owner_token, slug, _, _ = await _setup(client, app, oidc, slug="default-tool")
    resp = await client.get(f"/v1/projects/{slug}", headers=auth(owner_token))
    assert resp.json()["source_requires_approval"] is True
    async with app.state.sessionmaker() as session:
        project = (await session.execute(select(Project).where(Project.slug == slug))).scalar_one()
        assert project.source_requires_approval is True


async def test_擁有者關閉申請後非成員可直接下載程式碼(client, app, oidc, storage):
    _, owner_token, slug, release_id, ids = await _setup(client, app, oidc, slug="open-tool")
    await make_user(app, "sub-outsider")
    outsider = oidc.issue("sub-outsider")
    assert (await _download_src(client, release_id, ids, outsider)).status_code == 403

    resp = await _set(client, owner_token, slug, "0")
    assert resp.status_code in (302, 303), resp.text

    assert (await _download_src(client, release_id, ids, outsider)).status_code == 200
    # 最新版捷徑走同一份判斷
    resp = await client.get(
        f"/v1/projects/{slug}/releases/latest/artifacts/src.zip/download", headers=auth(outsider)
    )
    assert resp.status_code == 200, resp.text


async def test_重新打開申請後又要核准(client, app, oidc, storage):
    _, owner_token, slug, release_id, ids = await _setup(client, app, oidc, slug="reopen-tool")
    await make_user(app, "sub-outsider")
    outsider = oidc.issue("sub-outsider")
    await _set(client, owner_token, slug, "0")
    await _set(client, owner_token, slug, "1")
    assert (await _download_src(client, release_id, ids, outsider)).status_code == 403


async def test_不需申請也不改變誰看得到(client, app, oidc, storage):
    """🔴 私人專案關掉申請,非成員仍然看不到(404),更不能下載。"""
    _, owner_token, slug, release_id, ids = await _setup(client, app, oidc, slug="private-tool")
    resp = await client.post(
        f"/projects/{slug}/visibility",
        data={"visibility": "private"},
        headers={**BROWSER, **auth(owner_token)},
        follow_redirects=False,
    )
    assert resp.status_code in (302, 303)
    await _set(client, owner_token, slug, "0")

    await make_user(app, "sub-outsider")
    resp = await _download_src(client, release_id, ids, oidc.issue("sub-outsider"))
    assert resp.status_code == 404, resp.text


async def test_只有擁有者或平台管理員能改(client, app, oidc, storage):
    _, owner_token, slug, _, _ = await _setup(client, app, oidc, slug="perm-tool")
    maintainer = await make_user(app, "sub-maint")
    resp = await client.put(
        f"/v1/projects/{slug}/members",
        json={"user_id": str(maintainer.id), "role": "maintainer"},
        headers=auth(owner_token),
    )
    assert resp.status_code in (200, 201), resp.text

    resp = await _set(client, oidc.issue("sub-maint"), slug, "0")
    assert resp.status_code == 403, resp.text
    await make_user(app, "sub-outsider")
    resp = await _set(client, oidc.issue("sub-outsider"), slug, "0")
    assert resp.status_code == 403, resp.text

    await make_user(app, "sub-boss", admin=True)
    resp = await _set(client, oidc.issue("sub-boss"), slug, "0")
    assert resp.status_code in (302, 303), resp.text


async def test_改設定留稽核(client, app, oidc, storage):
    _, owner_token, slug, _, _ = await _setup(client, app, oidc, slug="audit-tool")
    await _set(client, owner_token, slug, "0")
    await _set(client, owner_token, slug, "0")  # 沒變就不重複記
    async with app.state.sessionmaker() as session:
        rows = (
            await session.execute(
                select(AuditEvent).where(AuditEvent.action == AuditAction.project_set_source_access.value)
            )
        ).scalars().all()
    assert [r.target_label for r in rows] == [f"{slug}:open"]


async def test_不認得的值不改設定(client, app, oidc, storage):
    _, owner_token, slug, _, _ = await _setup(client, app, oidc, slug="bad-tool")
    resp = await _set(client, owner_token, slug, "maybe")
    assert resp.status_code in (302, 303)
    async with app.state.sessionmaker() as session:
        project = (await session.execute(select(Project).where(Project.slug == slug))).scalar_one()
        assert project.source_requires_approval is True


async def test_專案頁依設定顯示(client, app, oidc, storage):
    _, owner_token, slug, _, _ = await _setup(client, app, oidc, slug="page-tool")
    await make_user(app, "sub-outsider")
    outsider = {**BROWSER, **auth(oidc.issue("sub-outsider"))}

    body = (await client.get(f"/projects/{slug}", headers=outsider)).text
    assert "申請下載" in body and "需作者同意" in body

    await _set(client, owner_token, slug, "0")
    body = (await client.get(f"/projects/{slug}", headers=outsider)).text
    assert "申請下載" not in body and "需作者同意" not in body
    assert "下載 src.zip" in body

    # 擁有者看得到設定表單,目前值為「不需申請」
    owner_body = (await client.get(f"/projects/{slug}", headers={**BROWSER, **auth(owner_token)})).text
    assert 'action="/upload/projects/' + slug + '/source-access"' in owner_body
    assert 'value="0" selected' in owner_body


# --- T202:需申請時,程式碼那一列顯示紅色粗體提示 -----------------------------

_NOTICE = "此檔案未開放下載,需提交申請"


def _row(body: str, filename: str) -> str:
    """專案頁「版本檔案」裡某個檔名所在的那一列(到下一個 </li> 為止)。"""
    start = body.index(f"<h4>{filename}</h4>")
    return body[start : body.index("</li>", start)]


async def test_需申請時程式碼列顯示紅字提示_擁有者與非成員都看得到(client, app, oidc, storage):
    _, owner_token, slug, _, ids = await _setup(client, app, oidc, slug="notice-tool")
    await make_user(app, "sub-notice-out")
    outsider = oidc.issue("sub-notice-out")
    for token in (owner_token, outsider):
        body = (await client.get(f"/projects/{slug}", headers={**BROWSER, **auth(token)})).text
        src = next(n for n in ids if n.endswith(".zip"))
        assert _NOTICE in _row(body, src)
        assert 'class="source-locked-notice"' in _row(body, src)
        for other in (n for n in ids if not n.endswith(".zip")):
            assert _NOTICE not in _row(body, other)


async def test_不需申請時沒有紅字提示(client, app, oidc, storage):
    _, owner_token, slug, _, _ = await _setup(client, app, oidc, slug="notice-open")
    await _set(client, owner_token, slug, "0")
    body = (await client.get(f"/projects/{slug}", headers={**BROWSER, **auth(owner_token)})).text
    assert _NOTICE not in body
