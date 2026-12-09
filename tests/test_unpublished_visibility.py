"""T157:未發布版本(草稿 / 待審)的可見性收斂。

Q6 裁示:**只有 maintainer、owner 與平台管理員看得到**未發布版本(含檔案下載與退回理由);
viewer 與一般同仁一樣,等核准後才看得到 —— 核准的意義是「檢查過才給人用」。

🔴 第一條是既有漏洞:原本只擋「草稿且非成員」,**非成員讀得到待審版本**。
"""

import ast
from pathlib import Path

from tests.conftest import approve_as_admin, auth, make_user
from tests.test_release_review import BROWSER, _ready_release

ROOT = Path(__file__).resolve().parent.parent


async def _setup(client, app, oidc, slug):
    """owner 建專案;另有 maintainer、viewer、非成員。回傳 tokens 與一個待審版本、一個草稿。"""
    owner = await make_user(app, f"{slug}-owner")
    t_owner = oidc.issue(owner.sub)
    r = await client.post("/v1/projects", json={"slug": slug, "name": "可見性"}, headers=auth(t_owner))
    assert r.status_code == 201, r.text
    tokens = {"owner": t_owner}
    for role in ("maintainer", "viewer"):
        user = await make_user(app, f"{slug}-{role}")
        r = await client.put(
            f"/v1/projects/{slug}/members", json={"user_id": str(user.id), "role": role}, headers=auth(t_owner)
        )
        assert r.status_code in (200, 201), r.text
        tokens[role] = oidc.issue(user.sub)
    await make_user(app, f"{slug}-outsider")
    tokens["outsider"] = oidc.issue(f"{slug}-outsider")

    pending_id = await _ready_release(client, t_owner, slug, "v1.0.0")
    r = await client.post(f"/v1/releases/{pending_id}/publish", headers=auth(t_owner))
    assert r.json()["status"] == "pending_review"
    draft_id = await _ready_release(client, t_owner, slug, "v2.0.0-draft")
    return tokens, pending_id, draft_id


async def _artifact(client, token, release_id):
    r = await client.get(f"/v1/releases/{release_id}", headers=auth(token))
    return r.json()["artifacts"][0]["id"]


async def test_非成員讀不到待審版本(client, app, oidc, storage):
    tokens, pending_id, _ = await _setup(client, app, oidc, "vis-out")
    r = await client.get(f"/v1/releases/{pending_id}", headers=auth(tokens["outsider"]))
    assert r.status_code == 404, r.text


async def test_viewer讀不到也下載不到待審與草稿(client, app, oidc, storage):
    tokens, pending_id, draft_id = await _setup(client, app, oidc, "vis-viewer")
    for rid in (pending_id, draft_id):
        aid = await _artifact(client, tokens["owner"], rid)
        assert (await client.get(f"/v1/releases/{rid}", headers=auth(tokens["viewer"]))).status_code == 404
        r = await client.get(f"/v1/releases/{rid}/artifacts/{aid}/download", headers=auth(tokens["viewer"]))
        assert r.status_code == 404, r.text


async def test_viewer的版本清單只有已發布(client, app, oidc, storage):
    tokens, pending_id, _ = await _setup(client, app, oidc, "vis-list")
    await approve_as_admin(client, pending_id)
    r = await client.get("/v1/projects/vis-list/releases", headers=auth(tokens["viewer"]))
    assert [i["version"] for i in r.json()["items"]] == ["v1.0.0"]

    page = await client.get("/projects/vis-list/releases", headers={**BROWSER, **auth(tokens["viewer"])})
    assert "v2.0.0-draft" not in page.text
    assert "v1.0.0" in page.text


async def test_maintainer與管理員照常看得到(client, app, oidc, storage):
    tokens, pending_id, draft_id = await _setup(client, app, oidc, "vis-maint")
    await make_user(app, "vis-maint-admin", admin=True)
    admin = oidc.issue("vis-maint-admin")
    for who in (tokens["maintainer"], tokens["owner"], admin):
        for rid in (pending_id, draft_id):
            assert (await client.get(f"/v1/releases/{rid}", headers=auth(who))).status_code == 200
            aid = await _artifact(client, who, rid)
            r = await client.get(f"/v1/releases/{rid}/artifacts/{aid}/download", headers=auth(who))
            assert r.status_code == 200, r.text
    r = await client.get("/v1/projects/vis-maint/releases", headers=auth(tokens["maintainer"]))
    assert {i["version"] for i in r.json()["items"]} == {"v1.0.0", "v2.0.0-draft"}


async def test_已發布對看得到專案的人照常(client, app, oidc, storage):
    tokens, pending_id, _ = await _setup(client, app, oidc, "vis-pub")
    await approve_as_admin(client, pending_id)
    for who in ("viewer", "outsider"):
        r = await client.get(f"/v1/releases/{pending_id}", headers=auth(tokens[who]))
        assert r.status_code == 200, (who, r.text)


def test_可見性判準只有一份():
    """🔴 反向守門:不得再各自用「role is None」判斷未發布版本的可見性。"""
    for name in ("releases.py", "artifacts.py", "web.py"):
        src = (ROOT / "app" / "routers" / name).read_text(encoding="utf-8")
        assert "role is None and not identity.user.is_admin" not in src, name
        # 用 AST 看真正傳進去的參數(註解與 docstring 裡的字樣不算)。
        # 允許的只有 may_see_unpublished(...),或 True(只有 maintainer 才進得來的頁面)。
        for node in ast.walk(ast.parse(src)):
            if not isinstance(node, ast.Call):
                continue
            for kw in node.keywords:
                if kw.arg != "include_drafts":
                    continue
                v = kw.value
                ok = (isinstance(v, ast.Constant) and v.value is True) or (
                    isinstance(v, ast.Call) and getattr(v.func, "id", "") == "may_see_unpublished"
                )
                assert ok, (name, ast.unparse(v))
