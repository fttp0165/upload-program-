"""T204:「稽核員」角色 —— 稽核處可以查看使用者登入紀錄。

Benny 2026-12-14(Q-20261214-0939):「稽核處可以查看使用者登入紀錄」→「照建議做稽核員」:
平台管理員在使用者頁指派、只看登入紀錄、先不匯出。
"""

import ast
import pathlib
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.audit import AuditAction
from app.models import AuditEvent, User, UserStatus
from tests.conftest import auth, make_user

BROWSER = {"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}
ROOT = pathlib.Path(__file__).resolve().parents[1]


async def _set_auditor(client, admin_token, user_id, value: str):
    return await client.post(
        f"/admin/users/{user_id}/auditor",
        data={"auditor": value},
        headers={**BROWSER, **auth(admin_token)},
        follow_redirects=False,
    )


async def _is_auditor(app, sub):
    async with app.state.sessionmaker() as s:
        return (await s.execute(select(User.is_auditor).where(User.sub == sub))).scalar_one()


async def _event(app, sub, action, when, name=None, units=None):
    """直接造一筆登入事件(與 auth.py 寫的形狀相同:actor = target = 該使用者)。"""
    async with app.state.sessionmaker() as s:
        u = (await s.execute(select(User).where(User.sub == sub))).scalar_one()
        if name is not None:  # 沒給就不動(同一人多筆事件時不要把名字洗掉)
            u.display_name_cache = name
        if units is not None:
            u.org_units_cache = units
        s.add(
            AuditEvent(
                action=action.value,
                actor_id=u.id,
                target_type="user",
                target_id=u.id,
                occurred_at=when,
            )
        )
        await s.commit()


# ── 指派 ──────────────────────────────────────────────────────


async def test_管理員可指派與取消稽核員_並留稽核(client, app, oidc):
    await make_user(app, "a-admin", admin=True)
    admin = oidc.issue("a-admin", name="Admin")
    target = await make_user(app, "a-target")

    r = await _set_auditor(client, admin, target.id, "1")
    assert r.status_code == 303, r.text
    assert await _is_auditor(app, "a-target") is True

    r = await _set_auditor(client, admin, target.id, "0")
    assert r.status_code == 303
    assert await _is_auditor(app, "a-target") is False

    async with app.state.sessionmaker() as s:
        n = len(
            (
                await s.execute(
                    select(AuditEvent).where(AuditEvent.action == AuditAction.user_set_auditor.value)
                )
            ).scalars().all()
        )
    assert n == 2


async def test_待開通不能指派稽核員(client, app, oidc):
    await make_user(app, "a-admin2", admin=True)
    admin = oidc.issue("a-admin2", name="Admin")
    pending = await make_user(app, "a-pending", status=UserStatus.pending)
    r = await _set_auditor(client, admin, pending.id, "1")
    assert r.status_code == 409
    assert await _is_auditor(app, "a-pending") is False


async def test_非管理員不能指派(client, app, oidc):
    await make_user(app, "a-member")
    member = oidc.issue("a-member")
    target = await make_user(app, "a-target2")
    r = await _set_auditor(client, member, target.id, "1")
    assert r.status_code == 403
    assert await _is_auditor(app, "a-target2") is False


async def test_使用者頁有指派按鈕(client, app, oidc):
    await make_user(app, "a-admin3", admin=True)
    admin = oidc.issue("a-admin3", name="Admin")
    await make_user(app, "a-target3")
    body = (await client.get("/admin/users", headers={**BROWSER, **auth(admin)})).text
    assert "設為稽核員" in body


# ── 查看登入紀錄 ──────────────────────────────────────────────


async def _auditor(client, app, oidc, sub="aud-1"):
    await make_user(app, "aud-admin", admin=True)
    admin = oidc.issue("aud-admin", name="Admin")
    u = await make_user(app, sub)
    await _set_auditor(client, admin, u.id, "1")
    return oidc.issue(sub, name="Auditor")


async def test_稽核員看得到登入紀錄_只有登入兩種事件(client, app, oidc):
    tok = await _auditor(client, app, oidc)
    await make_user(app, "who-1")
    now = datetime.now(UTC)
    await _event(app, "who-1", AuditAction.user_login, now - timedelta(hours=1), "Benny Lin", "HY/eng/pm")
    await _event(app, "who-1", AuditAction.user_login_denied, now - timedelta(hours=2), "Benny Lin", "HY/eng/pm")
    await _event(app, "who-1", AuditAction.user_set_role, now - timedelta(hours=3))  # 不是登入,不得出現

    r = await client.get("/audit/logins", headers={**BROWSER, **auth(tok)})
    assert r.status_code == 200, r.text
    body = r.text
    assert "Benny Lin" in body and "HY/eng/pm" in body
    assert "登入成功" in body and "停用帳號被拒" in body
    assert "user.set_role" not in body
    assert "登入紀錄" in body  # 側欄入口


async def test_稽核員看不到管理後台(client, app, oidc):
    tok = await _auditor(client, app, oidc, "aud-2")
    for path in ("/admin", "/admin/users", "/admin/audit"):
        r = await client.get(path, headers={**BROWSER, **auth(tok)})
        assert r.status_code == 403, path


async def test_一般成員看不到登入紀錄(client, app, oidc):
    await make_user(app, "plain")
    r = await client.get("/audit/logins", headers={**BROWSER, **auth(oidc.issue("plain"))})
    assert r.status_code == 403


async def test_管理員也看得到(client, app, oidc):
    await make_user(app, "adm-view", admin=True)
    r = await client.get("/audit/logins", headers={**BROWSER, **auth(oidc.issue("adm-view", name="A"))})
    assert r.status_code == 200


async def test_未登入去登入(client):
    r = await client.get("/audit/logins", headers=BROWSER, follow_redirects=False)
    assert r.status_code in (302, 303)


async def test_篩選_名字單位與結果與日期(client, app, oidc):
    tok = await _auditor(client, app, oidc, "aud-3")
    await make_user(app, "who-a")
    await make_user(app, "who-b")
    now = datetime.now(UTC)
    await _event(app, "who-a", AuditAction.user_login, now - timedelta(days=10), "Anna Tang", "HQ/it")
    await _event(app, "who-b", AuditAction.user_login_denied, now - timedelta(hours=1), "Bob Wu", "HY/eng/qa")

    async def page(q):
        return (await client.get(f"/audit/logins{q}", headers={**BROWSER, **auth(tok)})).text

    body = await page("?q=anna")
    assert "Anna Tang" in body and "Bob Wu" not in body
    body = await page("?q=eng%2Fqa")
    assert "Bob Wu" in body and "Anna Tang" not in body
    body = await page("?result=denied")
    assert "Bob Wu" in body and "Anna Tang" not in body
    since = (now - timedelta(days=2)).strftime("%Y-%m-%d")
    body = await page(f"?from={since}")
    assert "Bob Wu" in body and "Anna Tang" not in body
    body = await page("?from=not-a-date")  # 打錯字不報錯,當作沒篩
    assert "Anna Tang" in body


# ── 唯讀守門 ──────────────────────────────────────────────────


def test_is_auditor只出現在允許的地方():
    """稽核員沒有任何寫入權:`is_auditor` 只准在查看頁的權限判斷與指派路由裡讀。"""
    allowed = {"audit_logins_page", "admin_set_auditor", "_require_web_auditor"}
    for path in (ROOT / "app").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for fn in ast.walk(tree):
            if isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef) and fn.name not in allowed:
                used = any(
                    isinstance(n, ast.Attribute) and n.attr == "is_auditor" for n in ast.walk(fn)
                )
                assert not used, f"{path.relative_to(ROOT)}:{fn.name} 讀了 is_auditor"
