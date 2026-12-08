"""T161:網頁刪除版本與草稿 —— 依狀態分級的刪除權限(Q7,2026-12-08 裁示)。

| 狀態 | 誰能刪 | 確認方式 |
|---|---|---|
| 草稿 | maintainer 以上(含平台管理員) | 直接按 |
| 待審核 | owner 或平台管理員 | 直接按 |
| 已發布 | owner 或平台管理員 | 輸入版本號 |

原本網頁完全沒有刪除入口,API 則不分狀態一律要 owner。
"""

from sqlalchemy import select

from app.models import AuditEvent, Project, Release
from tests.conftest import approve_as_admin, auth, complete_kinds, make_user

ELF = b"\x7fELF\x02\x01\x01\x00" + b"\x00" * 200
BROWSER = {"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}


async def _team(client, app, oidc, slug):
    """建專案(owner)+ maintainer + viewer,回傳三人的 token。"""
    await make_user(app, f"{slug}-owner")
    owner = oidc.issue(f"{slug}-owner")
    resp = await client.post(
        "/v1/projects", json={"slug": slug, "name": "刪除測試"}, headers=auth(owner)
    )
    assert resp.status_code == 201, resp.text
    tokens = {"owner": owner}
    for role in ("maintainer", "viewer"):
        user = await make_user(app, f"{slug}-{role}")
        put = await client.put(
            f"/v1/projects/{slug}/members",
            json={"user_id": str(user.id), "role": role},
            headers=auth(owner),
        )
        assert put.status_code == 200, put.text
        tokens[role] = oidc.issue(f"{slug}-{role}")
    return tokens


async def _release(client, token, slug, version, state="draft"):
    """建一個三類齊備的版本,推到指定狀態(draft / pending_review / published)。"""
    created = await client.post(
        f"/v1/projects/{slug}/releases", json={"version": version}, headers=auth(token)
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
    if state in ("pending_review", "published"):
        sent = await client.post(f"/v1/releases/{release_id}/publish", headers=auth(token))
        assert sent.status_code == 200, sent.text
    if state == "published":
        await approve_as_admin(client, release_id)
    return release_id


async def _web_delete(client, token, release_id, confirm=None):
    data = {} if confirm is None else {"confirm_version": confirm}
    return await client.post(
        f"/releases/{release_id}/delete",
        data=data,
        headers={**BROWSER, **auth(token)},
        follow_redirects=False,
    )


async def _exists(app, release_id) -> bool:
    async with app.state.sessionmaker() as session:
        return (await session.get(Release, release_id)) is not None


async def _uuid(release_id):
    import uuid

    return uuid.UUID(release_id)


# --- 草稿 -------------------------------------------------------------------


async def test_maintainer從網頁刪草稿_版本與檔案消失_容量回扣_留稽核(client, app, oidc, storage):
    t = await _team(client, app, oidc, "del-draft")
    rid = await _release(client, t["owner"], "del-draft", "v0.1.0")
    assert any(k.startswith("projects/") and rid in k for k in storage.objects)

    resp = await _web_delete(client, t["maintainer"], rid)
    assert resp.status_code in (302, 303), resp.text
    assert resp.headers["location"].endswith("/projects/del-draft/releases?deleted=1")

    assert not await _exists(app, await _uuid(rid))
    assert not any(rid in k for k in storage.objects), "物件要跟著刪"
    async with app.state.sessionmaker() as session:
        project = (await session.execute(select(Project).where(Project.slug == "del-draft"))).scalar_one()
        assert project.total_bytes == 0, "容量要回扣"
        audits = (
            await session.execute(select(AuditEvent).where(AuditEvent.action == "release.delete"))
        ).scalars().all()
    assert [a.target_label for a in audits] == ["del-draft:v0.1.0"]


async def test_viewer不能刪草稿(client, app, oidc):
    t = await _team(client, app, oidc, "del-viewer")
    rid = await _release(client, t["owner"], "del-viewer", "v0.1.0")

    resp = await _web_delete(client, t["viewer"], rid)
    assert resp.status_code == 403
    assert await _exists(app, await _uuid(rid))


async def test_未開通帳號不能刪(client, app, oidc):
    from app.models import UserStatus

    t = await _team(client, app, oidc, "del-pending")
    rid = await _release(client, t["owner"], "del-pending", "v0.1.0")
    # 一個被停權 / 未開通、卻仍掛著 maintainer 身分的帳號:網頁一律不准(deny-by-default)
    pending = await make_user(app, "del-pending-x", status=UserStatus.pending)
    async with app.state.sessionmaker() as session:
        from app.models import ProjectMember, ProjectRole

        project = (await session.execute(select(Project).where(Project.slug == "del-pending"))).scalar_one()
        session.add(ProjectMember(project_id=project.id, user_id=pending.id, role=ProjectRole.maintainer))
        await session.commit()

    resp = await _web_delete(client, oidc.issue("del-pending-x"), rid)
    assert resp.status_code in (302, 303, 403)
    assert await _exists(app, await _uuid(rid))


# --- 待審核 -----------------------------------------------------------------


async def test_maintainer不能刪待審版本_owner可以(client, app, oidc):
    t = await _team(client, app, oidc, "del-pend")
    rid = await _release(client, t["owner"], "del-pend", "v0.2.0", state="pending_review")

    assert (await _web_delete(client, t["maintainer"], rid)).status_code == 403
    assert await _exists(app, await _uuid(rid))

    resp = await _web_delete(client, t["owner"], rid)
    assert resp.status_code in (302, 303), resp.text
    assert not await _exists(app, await _uuid(rid))


# --- 已發布 -----------------------------------------------------------------


async def test_已發布_maintainer不能刪(client, app, oidc):
    t = await _team(client, app, oidc, "del-pub-mt")
    rid = await _release(client, t["owner"], "del-pub-mt", "v1.0.0", state="published")

    resp = await _web_delete(client, t["maintainer"], rid, confirm="v1.0.0")
    assert resp.status_code == 403
    assert await _exists(app, await _uuid(rid))


async def test_已發布_版本號打錯就不刪_並顯示錯誤(client, app, oidc):
    t = await _team(client, app, oidc, "del-pub-typo")
    rid = await _release(client, t["owner"], "del-pub-typo", "v1.0.0", state="published")

    for wrong in (None, "", "v1.0", "V1.0.0"):
        resp = await _web_delete(client, t["owner"], rid, confirm=wrong)
        assert resp.status_code in (302, 303), resp.text
        assert "delete_error=confirm" in resp.headers["location"]
        assert await _exists(app, await _uuid(rid)), f"確認值 {wrong!r} 不該刪"

    # 跟著實際的導回網址走(v1.1 起帶 target 與錨點,提示放在那一版旁邊)
    page = await client.get(
        resp.headers["location"].split("#")[0], headers={**BROWSER, **auth(t["owner"])}
    )
    assert "版本號不符" in page.text


async def test_已發布_owner輸入正確版本號就刪(client, app, oidc):
    t = await _team(client, app, oidc, "del-pub-ok")
    rid = await _release(client, t["owner"], "del-pub-ok", "v1.0.0", state="published")

    resp = await _web_delete(client, t["owner"], rid, confirm=" v1.0.0 ")
    assert resp.status_code in (302, 303), resp.text
    assert not await _exists(app, await _uuid(rid))

    page = await client.get(
        "/projects/del-pub-ok/releases?deleted=1", headers={**BROWSER, **auth(t["owner"])}
    )
    assert "已刪除" in page.text


async def test_平台管理員可刪已發布(client, app, oidc, admin_user):
    t = await _team(client, app, oidc, "del-pub-admin")
    rid = await _release(client, t["owner"], "del-pub-admin", "v1.0.0", state="published")
    _, admin_token = admin_user

    resp = await _web_delete(client, admin_token, rid, confirm="v1.0.0")
    assert resp.status_code in (302, 303), resp.text
    assert not await _exists(app, await _uuid(rid))


# --- 入口顯示 ---------------------------------------------------------------


def _delete_forms(html: str) -> int:
    return html.count('class="release-delete"')


async def test_版本歷史頁依權限顯示刪除(client, app, oidc):
    t = await _team(client, app, oidc, "del-ui")
    await _release(client, t["owner"], "del-ui", "v0.1.0")  # 草稿
    await _release(client, t["owner"], "del-ui", "v1.0.0", state="published")

    def page(token):
        return client.get("/projects/del-ui/releases", headers={**BROWSER, **auth(token)})

    assert _delete_forms((await page(t["viewer"])).text) == 0, "viewer 不該看到刪除"
    assert _delete_forms((await page(t["maintainer"])).text) == 1, "maintainer 只能刪草稿"
    owner_html = (await page(t["owner"])).text
    assert _delete_forms(owner_html) == 2
    assert 'name="confirm_version"' in owner_html, "已發布要有輸入版本號的欄位"


async def test_上傳頁草稿有刪除這個版本(client, app, oidc):
    t = await _team(client, app, oidc, "del-upload")
    rid = await _release(client, t["owner"], "del-upload", "v0.1.0")

    body = (
        await client.get(f"/releases/{rid}/upload", headers={**BROWSER, **auth(t["maintainer"])})
    ).text
    assert f"/releases/{rid}/delete" in body
    assert "刪除這個版本" in body


# --- API --------------------------------------------------------------------


async def test_API_maintainer可刪草稿_不能刪已發布(client, app, oidc):
    t = await _team(client, app, oidc, "del-api")
    draft = await _release(client, t["owner"], "del-api", "v0.1.0")
    published = await _release(client, t["owner"], "del-api", "v1.0.0", state="published")

    ok = await client.delete(f"/v1/releases/{draft}", headers=auth(t["maintainer"]))
    assert ok.status_code == 204, ok.text
    denied = await client.delete(f"/v1/releases/{published}", headers=auth(t["maintainer"]))
    assert denied.status_code == 403
    assert await _exists(app, await _uuid(published))


# --- 審查補強(v1.1):API 也要確認版本號、物件刪到一半失敗、打錯後回得到原處 ----


async def test_API_owner刪已發布_不帶或帶錯版本號就拒絕(client, app, oidc):
    """🔴 規則是 API 與網頁同一套:已發布要輸入版本號。原本只有網頁有這一步,
    owner 對 API 送一個空的 DELETE 就能把已發布版本一次刪掉(獨立審查抓到)。"""
    t = await _team(client, app, oidc, "del-api-confirm")
    rid = await _release(client, t["owner"], "del-api-confirm", "v1.0.0", state="published")

    for params in ({}, {"confirm_version": "v1.0"}, {"confirm_version": ""}):
        resp = await client.delete(f"/v1/releases/{rid}", params=params, headers=auth(t["owner"]))
        assert resp.status_code == 422, (params, resp.text)
        assert resp.json()["type"].endswith("/confirm-version-mismatch")
        assert await _exists(app, await _uuid(rid))

    ok = await client.delete(
        f"/v1/releases/{rid}", params={"confirm_version": "v1.0.0"}, headers=auth(t["owner"])
    )
    assert ok.status_code == 204, ok.text
    assert not await _exists(app, await _uuid(rid))


async def test_API_刪草稿不需要版本號(client, app, oidc):
    """草稿只影響作者自己,不加這一步(與網頁一致)。"""
    t = await _team(client, app, oidc, "del-api-draft")
    rid = await _release(client, t["owner"], "del-api-draft", "v0.1.0")
    assert (await client.delete(f"/v1/releases/{rid}", headers=auth(t["owner"]))).status_code == 204


async def test_物件刪到一半失敗_網頁不給500_資料列與容量不變_再按一次可刪完(
    client, app, oidc, storage
):
    """物件是逐一刪除的(T147),刪到一半失敗時前面幾個已經不在了。
    資料列與容量要維持原狀(沒有 commit),網頁導回並告訴使用者可以再按一次,而不是 500。"""
    t = await _team(client, app, oidc, "del-partial")
    rid = await _release(client, t["owner"], "del-partial", "v0.1.0")
    async with app.state.sessionmaker() as session:
        before = (await session.execute(select(Project).where(Project.slug == "del-partial"))).scalar_one().total_bytes
    assert before > 0

    real = storage.delete_prefix

    async def flaky(prefix):
        keys = [k for k in storage.objects if k.startswith(prefix)]
        del storage.objects[keys[0]]  # 刪掉第一個……
        raise RuntimeError("MinIO 暫時無法連線")  # ……第二個就失敗

    storage.delete_prefix = flaky
    resp = await _web_delete(client, t["maintainer"], rid)
    assert resp.status_code in (302, 303), resp.text
    assert "delete_error=storage" in resp.headers["location"]
    assert await _exists(app, await _uuid(rid))
    async with app.state.sessionmaker() as session:
        after = (await session.execute(select(Project).where(Project.slug == "del-partial"))).scalar_one().total_bytes
    assert after == before, "沒有 commit,容量不能先扣"

    page = await client.get(resp.headers["location"], headers={**BROWSER, **auth(t["maintainer"])})
    assert "請再按一次" in page.text

    storage.delete_prefix = real
    again = await _web_delete(client, t["maintainer"], rid)
    assert "deleted=1" in again.headers["location"]
    assert not await _exists(app, await _uuid(rid))


async def test_版本號打錯_導回時那一版展開並在旁邊說明是哪一版(client, app, oidc):
    """原本導回第一頁、該版收合、提示沒說是哪一版 —— 使用者得自己找。
    🔴 提示裡的版本號由伺服器從資料庫取,不回顯使用者打的字。"""
    t = await _team(client, app, oidc, "del-typo-ux")
    await _release(client, t["owner"], "del-typo-ux", "v1.0.0", state="published")
    rid = await _release(client, t["owner"], "del-typo-ux", "v2.0.0", state="published")

    resp = await _web_delete(client, t["owner"], rid, confirm="<b>oops</b>")
    loc = resp.headers["location"]
    assert f"target={rid}" in loc
    assert loc.endswith(f"#release-{rid}")

    page = (await client.get(loc.split("#")[0], headers={**BROWSER, **auth(t["owner"])})).text
    import re

    target = re.search(rf'<details[^>]*id="release-{rid}"[^>]*>', page)
    assert target is not None and "open" in target.group(0), "要刪的那一版要展開"
    assert "v2.0.0" in page.split(f'id="release-{rid}"')[1].split("</details>")[0]
    assert "oops" not in page, "不回顯使用者輸入"
