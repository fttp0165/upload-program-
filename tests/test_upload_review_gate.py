"""T154:上傳收尾與送審的狀態閘(第二條審核繞過)。

🔴 本檔第一條是整個安全修補裡最要緊的一條:
大檔上傳要好幾分鐘。原本只在**開始**時檢查「是草稿」,串流收完就直接標成 ready ——
這段期間作者按了送審、甚至管理員已核准,檔案照樣掛進待審 / 已發布版本,
「管理員核准的就是他看過的那一份」(T123)不成立。
"""

from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select, update

from app.audit import AuditAction
from app.models import Artifact, AuditEvent, Release, ReleaseStatus, UploadStatus
from tests.conftest import approve_as_admin, auth, make_user
from tests.test_release_review import BROWSER, ELF, _project, _ready_release

EXE2 = b"MZ" + b"\x00" * 200


def _during_stream(app, action):
    """讓下一次上傳在「串流收完、還沒收尾」那一刻先執行 action(另一個連線改資料庫)。"""
    storage = app.state.storage
    original = storage.upload_stream

    async def wrapped(key, chunks, max_bytes, on_head=None):
        result = await original(key, chunks, max_bytes, on_head)
        storage.upload_stream = original  # 只作用一次
        async with app.state.sessionmaker() as s:
            await action(s)
            await s.commit()
        return result

    storage.upload_stream = wrapped


async def _set_status(release_id, status):
    import uuid

    async def action(s):
        await s.execute(update(Release).where(Release.id == uuid.UUID(release_id)).values(status=status))

    return action


async def _upload_extra(client, token, release_id):
    return await client.put(
        f"/v1/releases/{release_id}/artifacts/extra.exe?kind=binary", content=EXE2, headers=auth(token)
    )


async def _filenames(app, release_id):
    import uuid

    async with app.state.sessionmaker() as s:
        return set(
            (await s.execute(select(Artifact.filename).where(Artifact.release_id == uuid.UUID(release_id))))
            .scalars()
            .all()
        )


async def test_上傳途中被送審_收尾作廢並回409(client, app, oidc, storage):
    await make_user(app, "gate-owner")
    token = oidc.issue("gate-owner")
    await _project(client, token, "gate-a")
    release_id = await _ready_release(client, token, "gate-a")

    _during_stream(app, await _set_status(release_id, ReleaseStatus.pending_review))
    resp = await _upload_extra(client, token, release_id)

    assert resp.status_code == 409, resp.text
    assert "作廢" in resp.json()["detail"]
    assert "extra.exe" not in await _filenames(app, release_id), "送審後才收完的檔案不得進入版本"
    assert not [k for k in storage.objects if k.endswith("/extra.exe")], "物件也要刪掉"


async def test_上傳途中已被核准_同樣作廢(client, app, oidc, storage):
    await make_user(app, "gate-owner-b")
    token = oidc.issue("gate-owner-b")
    await _project(client, token, "gate-b")
    release_id = await _ready_release(client, token, "gate-b")

    _during_stream(app, await _set_status(release_id, ReleaseStatus.published))
    resp = await _upload_extra(client, token, release_id)
    assert resp.status_code == 409, resp.text
    assert "extra.exe" not in await _filenames(app, release_id)


async def test_上傳途中版本被刪除_回404不是500(client, app, oidc, storage):
    import uuid

    await make_user(app, "gate-owner-c")
    token = oidc.issue("gate-owner-c")
    await _project(client, token, "gate-c")
    release_id = await _ready_release(client, token, "gate-c")

    async def drop(s):
        await s.execute(delete(Artifact).where(Artifact.release_id == uuid.UUID(release_id)))
        await s.execute(delete(Release).where(Release.id == uuid.UUID(release_id)))

    _during_stream(app, drop)
    resp = await _upload_extra(client, token, release_id)
    assert resp.status_code == 404, resp.text
    assert not [k for k in storage.objects if k.endswith("/extra.exe")]


async def _add_pending(app, release_id, minutes_ago=1):
    """造一筆「上傳中」的檔案列(另一個分頁正在傳)。"""
    import uuid

    async with app.state.sessionmaker() as s:
        release = await s.get(Release, uuid.UUID(release_id))
        s.add(
            Artifact(
                release_id=release.id,
                kind="binary",
                filename="big.exe",
                size_bytes=0,
                sha256="",
                storage_key="",
                upload_status=UploadStatus.pending,
                created_by_id=release.created_by_id,
                created_at=datetime.now(UTC) - timedelta(minutes=minutes_ago),
            )
        )
        await s.commit()


async def test_仍有檔案上傳中時送審_API回422(client, app, oidc, storage):
    await make_user(app, "gate-owner-d")
    token = oidc.issue("gate-owner-d")
    await _project(client, token, "gate-d")
    release_id = await _ready_release(client, token, "gate-d")
    await _add_pending(app, release_id)

    resp = await client.post(f"/v1/releases/{release_id}/publish", headers=auth(token))
    assert resp.status_code == 422, resp.text
    assert "上傳中" in resp.json()["detail"]


async def test_仍有檔案上傳中時送審_網頁帶錯誤回上傳頁(client, app, oidc, storage):
    await make_user(app, "gate-owner-e")
    token = oidc.issue("gate-owner-e")
    await _project(client, token, "gate-e")
    release_id = await _ready_release(client, token, "gate-e")
    await _add_pending(app, release_id)

    resp = await client.post(
        f"/releases/{release_id}/publish", headers={**BROWSER, **auth(token)}, follow_redirects=False
    )
    assert resp.status_code == 303
    assert resp.headers["location"].endswith(f"/releases/{release_id}/upload?error=uploading")
    page = await client.get(f"/releases/{release_id}/upload?error=uploading", headers={**BROWSER, **auth(token)})
    assert "上傳中" in page.text


async def test_超過六小時的上傳中殘骸不擋送審(client, app, oidc, storage):
    await make_user(app, "gate-owner-f")
    token = oidc.issue("gate-owner-f")
    await _project(client, token, "gate-f")
    release_id = await _ready_release(client, token, "gate-f")
    await _add_pending(app, release_id, minutes_ago=7 * 60)

    resp = await client.post(f"/v1/releases/{release_id}/publish", headers=auth(token))
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "pending_review"


async def test_API連送兩次只寫一筆稽核(client, app, oidc, storage):
    await make_user(app, "gate-owner-g")
    token = oidc.issue("gate-owner-g")
    await _project(client, token, "gate-g")
    release_id = await _ready_release(client, token, "gate-g")

    for _ in range(2):
        resp = await client.post(f"/v1/releases/{release_id}/publish", headers=auth(token))
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "pending_review"
    async with app.state.sessionmaker() as s:
        n = (
            await s.execute(
                select(func.count()).select_from(AuditEvent).where(AuditEvent.action == AuditAction.release_publish.value)
            )
        ).scalar_one()
    assert n == 1


async def test_退回後重送_清掉上次審核人與時間(client, app, oidc, storage):
    import uuid

    await make_user(app, "gate-owner-h")
    token = oidc.issue("gate-owner-h")
    await _project(client, token, "gate-h")
    release_id = await _ready_release(client, token, "gate-h")
    await client.post(f"/v1/releases/{release_id}/publish", headers=auth(token))

    await make_user(app, "gate-admin", admin=True)
    resp = await client.post(
        f"/v1/releases/{release_id}/reject", json={"note": "請補說明"}, headers=auth(oidc.issue("gate-admin"))
    )
    assert resp.status_code == 200, resp.text

    resp = await client.post(f"/v1/releases/{release_id}/publish", headers=auth(token))
    assert resp.status_code == 200, resp.text
    async with app.state.sessionmaker() as s:
        rel = await s.get(Release, uuid.UUID(release_id))
        assert rel.reviewed_by_id is None and rel.reviewed_at is None


async def test_正常流程不受影響(client, app, oidc, storage):
    await make_user(app, "gate-owner-i")
    token = oidc.issue("gate-owner-i")
    await _project(client, token, "gate-i")
    release_id = await _ready_release(client, token, "gate-i")
    assert (await _upload_extra(client, token, release_id)).status_code == 201
    resp = await client.post(f"/v1/releases/{release_id}/publish", headers=auth(token))
    assert resp.status_code == 200
    out = await approve_as_admin(client, release_id)
    assert out["status"] == "published"
    _ = ELF


# --- T189:待審中禁止改版本說明 --------------------------------------------


async def test_待審中不能改版本說明(client, app, oidc, storage):
    """管理員審的是檔案 + 說明;送審後說明還能換,核准的就不是他看過的那一份。"""
    await make_user(app, "notes-owner")
    token = oidc.issue("notes-owner")
    await _project(client, token, "notes-a")
    release_id = await _ready_release(client, token, "notes-a")
    assert (await client.patch(f"/v1/releases/{release_id}", json={"notes": "草稿時可改"}, headers=auth(token))).status_code == 200
    await client.post(f"/v1/releases/{release_id}/publish", headers=auth(token))

    resp = await client.patch(f"/v1/releases/{release_id}", json={"notes": "送審後偷改"}, headers=auth(token))
    assert resp.status_code == 409, resp.text
    got = await client.get(f"/v1/releases/{release_id}", headers=auth(token))
    assert got.json()["notes"] == "草稿時可改"
