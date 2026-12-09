"""T156:網頁表單補「已開通」閘。

API 由 `CurrentUser` 擋未開通帳號;網頁的 POST 路由卻各寫各的,而且
`require_project_role` 不看帳號狀態 —— 帳號退回待開通的人,仍能從網頁建立版本、
送審、改簡介、改可見性。

🔴 本檔最後一條是反向守門:`web.py` 每個 POST 路由都必須經過已開通閘。
下一個新增的表單忘了加,CI 會紅,而不是等到有人發現漏洞。
"""

import ast
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select

from app.models import Project, ProjectMember, Release, User, UserStatus
from tests.conftest import auth, make_user
from tests.test_release_review import BROWSER, _ready_release

ROOT = Path(__file__).resolve().parent.parent


async def _owner_then_pending(client, app, oidc, sub, slug):
    """建好專案與一個可送審的草稿,再把擁有者打回待開通。回傳 (token, release_id)。"""
    await make_user(app, sub)
    token = oidc.issue(sub)
    r = await client.post("/v1/projects", json={"slug": slug, "name": "原名"}, headers=auth(token))
    assert r.status_code == 201, r.text
    release_id = await _ready_release(client, token, slug)
    async with app.state.sessionmaker() as s:
        user = (await s.execute(select(User).where(User.sub == sub))).scalar_one()
        user.status = UserStatus.pending
        await s.commit()
    return token, release_id


def _to_pending(resp):
    assert resp.status_code in (302, 303), resp.text
    assert resp.headers["location"].endswith("/pending"), resp.headers["location"]


@pytest.mark.parametrize(
    ("path", "data"),
    [
        ("/projects/{slug}/edit", {"name": "被改掉了", "summary": "x"}),
        ("/projects/{slug}/visibility", {"visibility": "private"}),
        ("/projects/{slug}/source-access", {"requires_approval": "0"}),
        ("/projects/{slug}/releases/new", {"version": "v9.9.9", "notes": ""}),
        ("/releases/{release_id}/publish", {}),
        ("/projects/{slug}/comments", {"body_markdown": "待開通的留言"}),
    ],
)
async def test_待開通帳號的網頁表單一律導向pending且資料不變(client, app, oidc, storage, path, data):
    slug = f"act-{uuid.uuid4().hex[:8]}"
    token, release_id = await _owner_then_pending(client, app, oidc, f"sub-{slug}", slug)

    resp = await client.post(
        path.format(slug=slug, release_id=release_id),
        data=data,
        headers={**BROWSER, **auth(token)},
        follow_redirects=False,
    )
    _to_pending(resp)

    async with app.state.sessionmaker() as s:
        project = (await s.execute(select(Project).where(Project.slug == slug))).scalar_one()
        assert project.name == "原名"
        assert project.visibility.value == "internal"
        assert project.source_requires_approval is True
        releases = (await s.execute(select(Release).where(Release.project_id == project.id))).scalars().all()
        assert [(r.version, r.status.value) for r in releases] == [("v1.0.0", "draft")]


async def test_待開通帳號不能從網頁加成員(client, app, oidc, storage):
    slug = "act-member"
    token, _ = await _owner_then_pending(client, app, oidc, "sub-act-member", slug)
    other = await make_user(app, "sub-act-other")
    resp = await client.post(
        f"/projects/{slug}/members",
        data={"user_id": str(other.id), "role": "maintainer"},
        headers={**BROWSER, **auth(token)},
        follow_redirects=False,
    )
    _to_pending(resp)
    async with app.state.sessionmaker() as s:
        assert (await s.execute(select(ProjectMember).where(ProjectMember.user_id == other.id))).first() is None


async def test_待開通帳號不能申請下載程式碼(client, app, oidc, storage):
    await make_user(app, "sub-act-src-owner")
    owner = oidc.issue("sub-act-src-owner")
    r = await client.post("/v1/projects", json={"slug": "act-src", "name": "x"}, headers=auth(owner))
    assert r.status_code == 201
    await make_user(app, "sub-act-asker", status=UserStatus.pending)
    resp = await client.post(
        "/projects/act-src/access/request",
        data={"reason": "想看"},
        headers={**BROWSER, **auth(oidc.issue("sub-act-asker"))},
        follow_redirects=False,
    )
    _to_pending(resp)


async def test_不能把待開通帳號加成成員(client, app, oidc, storage):
    """🔴 表單的 user_id 可以偽造;搜尋候選只列已開通,不等於伺服器有擋。API 與網頁共用 set_member。"""
    await make_user(app, "sub-act-o2")
    owner = oidc.issue("sub-act-o2")
    r = await client.post("/v1/projects", json={"slug": "act-m2", "name": "x"}, headers=auth(owner))
    assert r.status_code == 201
    waiting = await make_user(app, "sub-act-waiting", status=UserStatus.pending)

    resp = await client.put(
        "/v1/projects/act-m2/members",
        json={"user_id": str(waiting.id), "role": "maintainer"},
        headers=auth(owner),
    )
    assert resp.status_code in (409, 422), resp.text
    assert "開通" in resp.json()["detail"]


async def test_已開通的擁有者照常可用(client, app, oidc, storage):
    await make_user(app, "sub-act-ok")
    token = oidc.issue("sub-act-ok")
    r = await client.post("/v1/projects", json={"slug": "act-ok", "name": "原名"}, headers=auth(token))
    assert r.status_code == 201
    resp = await client.post(
        "/projects/act-ok/edit",
        data={"name": "新名", "summary": ""},
        headers={**BROWSER, **auth(token)},
        follow_redirects=False,
    )
    assert resp.status_code in (302, 303)
    assert not resp.headers["location"].endswith("/pending")


_GATES = {"_require_active_web", "_require_project_author", "_require_web_admin"}


def test_web_py每個POST路由都經過已開通閘():
    """🔴 反向守門:新增網頁表單忘了檢查帳號狀態,這條會紅。"""
    tree = ast.parse((ROOT / "app" / "routers" / "web.py").read_text(encoding="utf-8"))
    missing = []
    for node in tree.body:
        if not isinstance(node, ast.AsyncFunctionDef):
            continue
        is_post = any(
            isinstance(d, ast.Call) and getattr(d.func, "attr", "") == "post" for d in node.decorator_list
        )
        if not is_post:
            continue
        called = {
            n.func.id for n in ast.walk(node) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
        }
        if not called & _GATES:
            missing.append(node.name)
    assert not missing, f"這些網頁 POST 沒有經過已開通閘:{missing}"
