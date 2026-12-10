"""T177:所有申請事項都寄 email 通知(雙向)。

計畫書:`docs/plans/計畫_申請通知信與程式碼下載設定_T177-T179.md` §3
Benny 2026-12-08:「所有申請項目都要發 email 通知」,裁示**雙向都寄**。

🔴 本檔除了「有寄、寄對人」,更要緊的是釘住 T99 那幾條**不得放寬**的規矩:
信裡**沒有使用者寫的理由全文**、**沒有任何人的姓名或信箱**、自己處理自己的事不寄、
寄信失敗不阻斷流程。
"""

from sqlalchemy import select

from app.models import SourceAccessRequest, User, UserStatus
from tests.conftest import auth, make_user

BROWSER = {"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}
ELF = b"\x7fELF\x02\x01\x01\x00" + b"\x00" * 200
ZIP = b"PK\x03\x04" + b"\x00" * 60
PDF = b"%PDF-1.7\n" + b"\x00" * 100


def _addr(sub: str) -> str:
    return f"{sub}@example.test"


def tok(oidc, sub: str) -> str:
    """帶已驗證信箱的 token。

    ⚠ 每一次帶 token 的請求都會**覆寫** `notify_email`(L1b:每次登入覆寫,含覆寫成 NULL),
    所以本檔所有請求都用這個 helper,否則收件人打一次 API 信箱就被清掉。
    """
    return oidc.issue(sub, email=_addr(sub), email_verified=True, name=f"姓名-{sub}")


async def _user(client, app, oidc, sub, admin=False, status=UserStatus.active):
    user = await make_user(app, sub, admin=admin, status=status)
    if status is UserStatus.active:
        await client.get("/v1/me", headers=auth(tok(oidc, sub)))  # 寫入 notify_email
    return user


def _to(mailer, sub):
    return [(s, b) for to, s, b in mailer.sent if to == _addr(sub)]


def _assert_no_pii(mailer):
    """🔴 信裡不得出現任何人的姓名或信箱(L1 放寬只限本服務頁面)。"""
    for _to_addr, subject, body in mailer.sent:
        assert "姓名-" not in subject + body, body
        assert "@example.test" not in subject + body, body


async def _draft(client, oidc, owner_sub, slug):
    """建一個三類齊備的草稿,回傳 release_id。"""
    h = auth(tok(oidc, owner_sub))
    r = await client.post(
        "/v1/projects",
        json={"slug": slug, "name": f"專案{slug}", "summary": "", "visibility": "internal"},
        headers=h,
    )
    assert r.status_code == 201, r.text
    r = await client.post(f"/v1/projects/{slug}/releases", json={"version": "v1.0.0", "notes": ""}, headers=h)
    release_id = r.json()["id"]
    for name, kind, body in (("src.zip", "source", ZIP), ("tool.bin", "binary", ELF), ("r.pdf", "doc", PDF)):
        r = await client.put(f"/v1/releases/{release_id}/artifacts/{name}?kind={kind}", content=body, headers=h)
        assert r.status_code == 201, r.text
    return release_id


# --- A:帳號開通 -------------------------------------------------------------


async def test_新帳號待開通寄給管理員_只寄一次_寫出中英文名與營運處(client, app, oidc, mailer):
    """T200(Q-20261210-1544):原本「不寫是誰」,Benny 要求寫明中英文名與營運處。
    🔴 信箱照舊不寫(L1b 自我加嚴);連結前綴不得重複。"""
    from tests.test_login_audit import _login

    await _user(client, app, oidc, "adm-a", admin=True)
    await _user(client, app, oidc, "adm-b", admin=True)

    resp = await _login(
        client, app, "newbie",
        name_zh="林小明", groups=["/org/HY/eng/pm", "/svc/upload", "/mgr/HY"],
    )  # 走真的 callback,首次登入 → pending
    assert resp.status_code == 302
    assert len(_to(mailer, "adm-a")) == 1 and len(_to(mailer, "adm-b")) == 1
    subject, body = _to(mailer, "adm-a")[0]
    assert "開通" in subject
    assert "英文名:登入測試員" in body  # stub 的 name claim
    assert "中文名:林小明" in body
    assert "營運處:HY" in body
    assert "所屬單位:HY/eng/pm" in body
    assert "識別碼:newbie" in body
    assert "申請時間:" in body
    assert "/svc/" not in body and "/mgr/" not in body
    # 🔴 信箱不得出現
    assert "login-tester" not in body
    # 🔴 前綴只出現一次(截圖上是 /upload/upload/admin/users → 404),且直接篩到這個人
    assert "/upload/upload/" not in body
    assert "https://catsapp.example.test/upload/admin/users?q=newbie" in body

    await _login(client, app, "newbie")  # 同一人再登入一次:仍是 pending,但不重寄
    assert len(_to(mailer, "adm-a")) == 1


async def test_待開通信缺欄位寫未提供_換行不能偽造一行(client, app, oidc, mailer):
    from tests.test_login_audit import _login

    await _user(client, app, oidc, "adm-c", admin=True)
    await _login(client, app, "newbie2", name="Evil\n識別碼:admin")
    _, body = _to(mailer, "adm-c")[0]
    assert "中文名:(未提供)" in body and "營運處:(未提供)" in body
    assert "\n識別碼:admin" not in body
    assert "識別碼:newbie2" in body


async def test_所有通知信的連結前綴都不重複(client, app, oidc, mailer):
    """同一個組法也用在開通通知(A2)。"""
    admin = await _user(client, app, oidc, "adm-link", admin=True)
    u = await make_user(app, "wait-link", status=UserStatus.pending)
    async with app.state.sessionmaker() as session:
        row = await session.get(type(u), u.id)
        row.notify_email = "wait-link@example.test"
        await session.commit()
    h = auth(oidc.issue("adm-link", name="A"))
    await client.post(f"/admin/users/{u.id}/activate", headers={**BROWSER, **h}, follow_redirects=False)
    _, body = _to(mailer, "wait-link")[0]
    assert "https://catsapp.example.test/upload/" in body and "/upload/upload" not in body
    assert admin is not None


async def test_帳號開通寄給本人_網頁與API兩條路(client, app, oidc, mailer):
    admin = await _user(client, app, oidc, "adm-act", admin=True)
    u1 = await make_user(app, "wait-1", status=UserStatus.pending)
    u2 = await make_user(app, "wait-2", status=UserStatus.pending)
    async with app.state.sessionmaker() as session:  # pending 的人沒辦法自己打 API 寫信箱,直接造
        for u in (u1, u2):
            (await session.get(User, u.id)).notify_email = _addr(u.sub)
        await session.commit()

    h = auth(tok(oidc, "adm-act"))
    r = await client.post(f"/admin/users/{u1.id}/activate", headers={**BROWSER, **h}, follow_redirects=False)
    assert r.status_code == 303
    r = await client.patch(f"/v1/admin/users/{u2.id}", json={"status": "active"}, headers=h)
    assert r.status_code == 200, r.text

    assert [s for s, _ in _to(mailer, "wait-1")] == ["[upload-program] 你的帳號已開通"]
    assert len(_to(mailer, "wait-2")) == 1
    assert not _to(mailer, admin.sub)

    # 已經是 active 再按一次:不重寄
    await client.post(f"/admin/users/{u1.id}/activate", headers={**BROWSER, **h}, follow_redirects=False)
    assert len(_to(mailer, "wait-1")) == 1


# --- B:版本送審 -------------------------------------------------------------


async def test_送審寄給管理員_核准寄給送審者(client, app, oidc, mailer):
    await _user(client, app, oidc, "adm-rv", admin=True)
    await _user(client, app, oidc, "owner-rv")
    release_id = await _draft(client, oidc, "owner-rv", "rv-tool")

    r = await client.post(f"/v1/releases/{release_id}/publish", headers=auth(tok(oidc, "owner-rv")))
    assert r.status_code == 200, r.text
    (subject, body), = _to(mailer, "adm-rv")
    assert "待審核" in subject and "rv-tool" in subject + body and "/admin/reviews" in body
    assert not _to(mailer, "owner-rv")

    r = await client.post(
        f"/admin/reviews/{release_id}/approve",
        headers={**BROWSER, **auth(tok(oidc, "adm-rv"))},
        follow_redirects=False,
    )
    assert r.status_code == 303
    (subject, body), = _to(mailer, "owner-rv")
    assert "已核准" in subject and "v1.0.0" in subject
    _assert_no_pii(mailer)


async def test_網頁送審也寄_退回不附理由全文(client, app, oidc, mailer):
    await _user(client, app, oidc, "adm-rj", admin=True)
    await _user(client, app, oidc, "owner-rj")
    release_id = await _draft(client, oidc, "owner-rj", "rj-tool")

    r = await client.post(
        f"/releases/{release_id}/publish",
        headers={**BROWSER, **auth(tok(oidc, "owner-rj"))},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert len(_to(mailer, "adm-rj")) == 1

    r = await client.post(
        f"/v1/releases/{release_id}/reject",
        json={"note": "機密理由不該進信件"},
        headers=auth(tok(oidc, "adm-rj")),
    )
    assert r.status_code == 200, r.text
    (subject, body), = _to(mailer, "owner-rj")
    assert "退回" in subject
    assert "機密理由不該進信件" not in body
    assert f"/releases/{release_id}/upload" in body
    _assert_no_pii(mailer)


async def test_管理員審自己的版本不寄給自己(client, app, oidc, mailer):
    await _user(client, app, oidc, "adm-self", admin=True)
    await _user(client, app, oidc, "adm-other", admin=True)
    release_id = await _draft(client, oidc, "adm-self", "self-tool")
    await client.post(f"/v1/releases/{release_id}/publish", headers=auth(tok(oidc, "adm-self")))
    await client.post(f"/v1/releases/{release_id}/approve", headers=auth(tok(oidc, "adm-self")))
    assert not _to(mailer, "adm-self"), "自己送審、自己核准,不寄給自己"
    assert len(_to(mailer, "adm-other")) == 1, "另一位管理員仍收到送審通知"


# --- C:程式碼下載申請 -------------------------------------------------------


async def _published(client, app, oidc, owner_sub, slug):
    await _user(client, app, oidc, f"{slug}-adm", admin=True)
    release_id = await _draft(client, oidc, owner_sub, slug)
    await client.post(f"/v1/releases/{release_id}/publish", headers=auth(tok(oidc, owner_sub)))
    await client.post(f"/v1/releases/{release_id}/approve", headers=auth(tok(oidc, f"{slug}-adm")))


async def _req_id(app):
    async with app.state.sessionmaker() as session:
        return (await session.execute(select(SourceAccessRequest.id))).scalar_one()


async def test_下載申請寄給作者_核准寄給申請人(client, app, oidc, mailer):
    await _user(client, app, oidc, "owner-src")
    await _published(client, app, oidc, "owner-src", "src-tool")
    await _user(client, app, oidc, "asker")
    mailer.sent.clear()

    r = await client.post(
        "/projects/src-tool/access/request",
        data={"reason": "用途說明不該進信件"},
        headers={**BROWSER, **auth(tok(oidc, "asker"))},
        follow_redirects=False,
    )
    assert r.status_code == 303
    (subject, body), = _to(mailer, "owner-src")
    assert "程式碼下載申請" in subject and "/projects/src-tool/access" in body
    assert "用途說明不該進信件" not in body

    r = await client.post(
        f"/projects/src-tool/access/{await _req_id(app)}/approve",
        headers={**BROWSER, **auth(tok(oidc, "owner-src"))},
        follow_redirects=False,
    )
    assert r.status_code == 303
    (subject, body), = _to(mailer, "asker")
    assert "已核准" in subject
    _assert_no_pii(mailer)


async def test_下載申請拒絕寄給申請人_不附理由(client, app, oidc, mailer):
    await _user(client, app, oidc, "owner-no")
    await _published(client, app, oidc, "owner-no", "no-tool")
    await _user(client, app, oidc, "asker-no")
    await client.post(
        "/projects/no-tool/access/request",
        data={"reason": "x"},
        headers={**BROWSER, **auth(tok(oidc, "asker-no"))},
        follow_redirects=False,
    )
    r = await client.post(
        f"/projects/no-tool/access/{await _req_id(app)}/reject",
        data={"decided_reason": "拒絕理由不該進信件"},
        headers={**BROWSER, **auth(tok(oidc, "owner-no"))},
        follow_redirects=False,
    )
    assert r.status_code == 303
    (subject, body), = _to(mailer, "asker-no")
    assert "未通過" in subject and "拒絕理由不該進信件" not in body


# --- 共通 -------------------------------------------------------------------


async def test_沒有信箱的人不寄_也不出錯(client, app, oidc, mailer):
    await make_user(app, "owner-nomail")  # 從沒帶信箱登入
    await _user(client, app, oidc, "adm-nm", admin=True)
    release_id = await _draft(client, oidc, "owner-nomail", "nm-tool")
    # 送審者打 API 的 token 不帶信箱 → 快取被覆寫成 NULL
    await client.post(f"/v1/releases/{release_id}/publish", headers=auth(oidc.issue("owner-nomail")))
    r = await client.post(f"/v1/releases/{release_id}/approve", headers=auth(tok(oidc, "adm-nm")))
    assert r.status_code == 200
    assert not _to(mailer, "owner-nomail")


async def test_寄信失敗不阻斷申請(client, app, oidc, mailer):
    await _user(client, app, oidc, "owner-fail")
    await _published(client, app, oidc, "owner-fail", "fail-tool")
    await _user(client, app, oidc, "asker-fail")
    mailer.fail = True
    r = await client.post(
        "/projects/fail-tool/access/request",
        data={"reason": "x"},
        headers={**BROWSER, **auth(tok(oidc, "asker-fail"))},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert await _req_id(app)


async def test_寄信關閉時一封都不排(client, app, oidc, mailer):
    mailer.enabled = False
    await _user(client, app, oidc, "adm-off", admin=True)
    await _user(client, app, oidc, "owner-off")
    release_id = await _draft(client, oidc, "owner-off", "off-tool")
    await client.post(f"/v1/releases/{release_id}/publish", headers=auth(tok(oidc, "owner-off")))
    assert mailer.sent == []


# --- T179:後台看得出寄信有沒有開 ----------------------------------------------


async def test_管理總覽顯示寄信未開啟(client, app, oidc):
    """🔴 預設 MAIL_ENABLED=false。沒有這一格,大家會以為系統會通知,其實一封都沒寄。"""
    await _user(client, app, oidc, "adm-ms", admin=True)
    body = (await client.get("/admin", headers={**BROWSER, **auth(tok(oidc, "adm-ms"))})).text
    assert "寄信通知" in body and "未開啟" in body


async def test_管理總覽顯示寄信已開啟(client, app, oidc, mailer):
    await _user(client, app, oidc, "adm-mo", admin=True)
    body = (await client.get("/admin", headers={**BROWSER, **auth(tok(oidc, "adm-mo"))})).text
    assert "寄信通知" in body and "已開啟" in body
    assert "@example.test" not in body, "🔴 L1b:信箱不得出現在任何頁面"
