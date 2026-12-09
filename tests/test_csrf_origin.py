"""T169:網頁 POST 的同站 CSRF 防護。

重驗結論(dev-log):session cookie 是 SameSite=Lax,而 Lax 只擋**跨站**;
`*.sporton.com.tw` 底下任何其他主機對本服務都是**同站**,從那裡自動送出的表單會帶著 cookie。
原本沒有任何 Origin 檢查,CSP 也沒有 form-action。
"""

from tests.conftest import auth, make_user
from tests.test_release_review import BROWSER, _project, _ready_release

OURS = "https://catsapp.example.test"  # 測試設定的 PUBLIC_BASE_URL


async def _draft(client, app, oidc, sub, slug):
    await make_user(app, sub)
    token = oidc.issue(sub)
    await _project(client, token, slug)
    return token, await _ready_release(client, token, slug)


async def _status(client, token, release_id):
    return (await client.get(f"/v1/releases/{release_id}", headers=auth(token))).json()["status"]


async def _login_cookie(client, app, token):
    """把 token 包成 session cookie(與瀏覽器一樣靠 cookie 驗身分,而不是 Bearer)。"""
    from fastapi.responses import Response

    from app.session import SessionData

    holder = Response()
    app.state.cookies.set_session(holder, SessionData(access_token=token, refresh_token="", id_token=""))
    raw = holder.headers["set-cookie"].split("=", 1)[1].split(";")[0]
    return {app.state.settings.session_cookie_name: raw}


async def test_同站但不同源的表單POST被拒(client, app, oidc, storage):
    token, release_id = await _draft(client, app, oidc, "csrf-a", "csrf-a")
    cookies = await _login_cookie(client, app, token)
    resp = await client.post(
        f"/releases/{release_id}/publish",
        headers={**BROWSER, "Origin": "https://evil.sporton.com.tw"},
        cookies=cookies,
        follow_redirects=False,
    )
    assert resp.status_code == 403, resp.text
    assert await _status(client, token, release_id) == "draft"


async def test_沒有Origin但SecFetchSite不是同源也被拒(client, app, oidc, storage):
    token, release_id = await _draft(client, app, oidc, "csrf-b", "csrf-b")
    cookies = await _login_cookie(client, app, token)
    resp = await client.post(
        f"/releases/{release_id}/publish",
        headers={**BROWSER, "Sec-Fetch-Site": "same-site"},
        cookies=cookies,
        follow_redirects=False,
    )
    assert resp.status_code == 403, resp.text
    assert await _status(client, token, release_id) == "draft"


async def test_同源的表單POST照常(client, app, oidc, storage):
    token, release_id = await _draft(client, app, oidc, "csrf-c", "csrf-c")
    cookies = await _login_cookie(client, app, token)
    resp = await client.post(
        f"/releases/{release_id}/publish",
        headers={**BROWSER, "Origin": OURS, "Sec-Fetch-Site": "same-origin"},
        cookies=cookies,
        follow_redirects=False,
    )
    assert resp.status_code == 303, resp.text
    assert await _status(client, token, release_id) == "pending_review"


async def test_Bearer的API不受影響(client, app, oidc, storage):
    """Bearer 標頭跨來源送不出來(沒有 CORS),不受 CSRF 影響;腳本使用者常帶奇怪的 Origin。"""
    token, release_id = await _draft(client, app, oidc, "csrf-d", "csrf-d")
    resp = await client.post(
        f"/v1/releases/{release_id}/publish",
        headers={**auth(token), "Origin": "https://evil.sporton.com.tw"},
    )
    assert resp.status_code == 200, resp.text


async def test_GET不受影響(client, app, oidc, storage):
    token, _ = await _draft(client, app, oidc, "csrf-e", "csrf-e")
    cookies = await _login_cookie(client, app, token)
    resp = await client.get(
        "/projects/csrf-e", headers={**BROWSER, "Origin": "https://evil.sporton.com.tw"}, cookies=cookies
    )
    assert resp.status_code == 200


async def test_CSP含form_action_self(client):
    resp = await client.get("/health")
    assert "form-action 'self'" in resp.headers["content-security-policy"]


async def test_真實瀏覽器的同源表單_Origin是null也要放行(client, app, oidc, storage):
    """🐛 實測抓到(Chromium,2026-12-09):本服務的 `Referrer-Policy: no-referrer` 讓瀏覽器在
    **同源**表單 POST 送出 `Origin: null`(字面字串),同時帶 `Sec-Fetch-Site: same-origin`。
    只看 Origin 的第一版會把**全站每一張表單**擋成 403 —— 單元測試手動帶 Origin 完全看不出來。
    """
    token, release_id = await _draft(client, app, oidc, "csrf-f", "csrf-f")
    cookies = await _login_cookie(client, app, token)
    resp = await client.post(
        f"/releases/{release_id}/publish",
        headers={**BROWSER, "Origin": "null", "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "navigate"},
        cookies=cookies,
        follow_redirects=False,
    )
    assert resp.status_code == 303, resp.text
    assert await _status(client, token, release_id) == "pending_review"


async def test_Origin是null但來自同站其他主機_仍被拒(client, app, oidc, storage):
    """沙箱 iframe 之類的攻擊頁也會送 `Origin: null`;那時 Sec-Fetch-Site 不會是 same-origin。"""
    token, release_id = await _draft(client, app, oidc, "csrf-g", "csrf-g")
    cookies = await _login_cookie(client, app, token)
    resp = await client.post(
        f"/releases/{release_id}/publish",
        headers={**BROWSER, "Origin": "null", "Sec-Fetch-Site": "same-site"},
        cookies=cookies,
        follow_redirects=False,
    )
    assert resp.status_code == 403, resp.text
    assert await _status(client, token, release_id) == "draft"
