"""追蹤與存取 log。

平台規約:收到 `X-Trace-Id` 就沿用,沒有就產生 UUID v4,並帶進所有 log 與下游呼叫。
"""

import logging
import time
import uuid

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from .logging_setup import trace_id_var, user_id_var

log = logging.getLogger("access")

TRACE_HEADER = "X-Trace-Id"


class TraceMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        trace_id = request.headers.get(TRACE_HEADER) or str(uuid.uuid4())
        trace_id_var.set(trace_id)
        user_id_var.set("")
        started = time.perf_counter()

        try:
            response = await call_next(request)
        except Exception:
            log.exception(
                "request failed",
                extra={
                    "method": request.method,
                    "path": request.url.path,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 2),
                },
            )
            raise

        response.headers[TRACE_HEADER] = trace_id
        log.info(
            "request",
            extra={
                "method": request.method,
                "path": request.url.path,  # 只記路徑,不記 query(可能含 token)
                "status": response.status_code,
                "duration_ms": round((time.perf_counter() - started) * 1000, 2),
            },
        )
        return response


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """本服務散布可執行檔,瀏覽器端的保護要一律加上。"""

    async def dispatch(self, request: Request, call_next) -> Response:
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        # 🔴 刻意不送 X-Frame-Options(portal 施工單 2026-07-29 §5.2):
        # `/upload/` 這個 gateway location 沒有自己的 add_header,完整繼承
        # server 層的 `X-Frame-Options: DENY`。這個標頭語意上不支援多值合併,
        # 若這裡也送,回應會有兩個 X-Frame-Options——多個瀏覽器對此沒有統一
        # 規範。責任只能有一邊,交給 gateway(它才是使用者瀏覽器實際收到
        # 什麼的最終決定者)。`frame-ancestors 'none'`(CSP)已涵蓋同樣的保護,
        # 不依賴這個舊式標頭。
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        # 🔴 CSP:全站零 inline script / inline style。
        # T40 導入的時機是刻意的——當時全站零 JS、CSS 也正要搬進 static/,
        # 是成本最低的一刻;等寫了上傳 JS 再補就得回頭改一輪。
        # `default-src 'self'` 同時涵蓋 script-src 與 style-src,所以內嵌 <style>/<script>
        # 一律被擋:這正好把樣式逼進外部檔案(T44 的上傳 JS 同理)。
        response.headers.setdefault(
            "Content-Security-Policy",
            # T169:加 `form-action 'self'` —— 本服務的頁面就算被注入一張表單,也送不到別的網域。
            "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
            "form-action 'self'",
        )
        return response


class SessionRenewalMiddleware(BaseHTTPMiddleware):
    """把自動續期換到的新 session 寫回 cookie(T52)。

    為什麼需要中介層:續期發生在**相依注入**階段,那時還沒有 response 物件可以設 cookie。
    中介層是唯一同時看得到「請求開始」與「回應完成」的地方。

    不用 `BackgroundTask`——它在回應**送出之後**才跑,設 cookie 已經來不及。
    """

    async def dispatch(self, request: Request, call_next) -> Response:
        response = await call_next(request)
        renewed = getattr(request.state, "renewed_session", None)
        if renewed is not None:
            # 走 CookieCodec 的公開介面,確保 HttpOnly / Secure / SameSite / Path
            # 這些同源義務(契約 §4.10)不會因為換一條路徑就鬆掉。
            request.app.state.cookies.set_session(response, renewed)
        return response


# --- T169:同站 CSRF 防護 ----------------------------------------------------

_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


class OriginCheckMiddleware(BaseHTTPMiddleware):
    """會改狀態的**瀏覽器**請求,必須來自本服務自己的 origin(T169)。

    🔴 為什麼需要:session cookie 是 `SameSite=Lax`,而 Lax 只擋**跨站**。
    `*.sporton.com.tw` 底下任何其他主機對本服務都是**同站** —— 那裡的一頁 HTML 自動送出
    `<form method=post>`,瀏覽器照樣帶上 cookie,登入中的同仁就在不知情下送審、改可見性、加成員。

    判準(依序):
    1. GET / HEAD / OPTIONS 不檢查(不改狀態)。
    2. 帶 `Authorization: Bearer` 的不檢查:那個標頭跨來源送不出來(本服務沒有開 CORS),
       不受 CSRF 影響;而腳本使用者的 Origin 可能是任何值。
    3. 有 `Origin`(且不是字面的 `null`)→ 必須等於本服務對外的 origin(`PUBLIC_BASE_URL` 的 scheme + host)。
    4. 沒有 `Origin`(或是 `null`)但有 `Sec-Fetch-Site` → 必須是 `same-origin`(或 `none`:使用者自己在網址列操作)。
    5. 兩者都沒有 → 放行。瀏覽器送 POST 一定帶其中之一;兩者都沒有的是非瀏覽器的工具,它沒有受害者的 cookie。

    ⚠ 防不到同源的兄弟 App(同為 catsapp.sporton.com.tw/…):它們的 Origin 與本服務相同。
    那一層靠 SSO 契約 §4.10 的同源義務(各 App 不得有 XSS)。
    """

    def __init__(self, app, allowed_origin: str) -> None:
        super().__init__(app)
        self._allowed = allowed_origin.rstrip("/").lower()

    async def dispatch(self, request: Request, call_next) -> Response:
        if request.method in _SAFE_METHODS:
            return await call_next(request)
        if request.headers.get("authorization", "").lower().startswith("bearer "):
            return await call_next(request)

        origin = request.headers.get("origin")
        fetch_site = request.headers.get("sec-fetch-site")
        # 🐛 `Origin: null`(字面字串)當作「沒有 Origin」,改看 Sec-Fetch-Site。
        # 實測(Chromium,2026-12-09):本服務的 `Referrer-Policy: no-referrer` 讓瀏覽器在**同源**
        # 表單 POST 送出 `Origin: null`;只看 Origin 的第一版把全站每一張表單擋成 403,
        # 而手動帶 Origin 的單元測試完全看不出來。沙箱 iframe 的攻擊頁同樣送 null,
        # 但它的 Sec-Fetch-Site 不會是 same-origin,所以照樣被擋。
        if origin is not None and origin.lower() != "null":
            blocked = origin.rstrip("/").lower() != self._allowed
        elif fetch_site is not None:
            blocked = fetch_site.lower() not in ("same-origin", "none")
        else:
            blocked = False

        if blocked:
            # 只記判斷依據,不記 cookie、不記內容。
            log.warning(
                "跨來源的狀態變更請求被拒",
                extra={"method": request.method, "path": request.url.path, "origin": origin or "", "sec_fetch_site": fetch_site or ""},
            )
            from .problems import problem_response

            return problem_response(
                request,
                403,
                "cross-origin-request",
                "請求來源不符",
                "這個操作必須從本服務自己的頁面送出。若你是從書籤或其他網站點進來,請回到本服務頁面再操作一次。",
            )
        return await call_next(request)
