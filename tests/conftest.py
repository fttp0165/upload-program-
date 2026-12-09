"""測試共用夾具。

🔴 契約 §4.8:測試一律假帳號,嚴禁真實個資。本檔所有 sub / token 都是編出來的字串。
"""

import uuid
from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.config import Settings
from app.db import Base
from app.main import create_app
from app.models import User, UserStatus
from app.storage import TooLarge

TEST_ISSUER = "https://auth.example.test/realms/test"
TEST_CLIENT_ID = "upload-program-test"


class FakeOidc:
    """假 IdP:測試不打真實 Keycloak,但保留「token 無效就 401」的行為。

    🐛 T52 補上**過期**與 **refresh**:原本這個替身的 token 永不過期,
    於是「access token 只有 300 秒、網頁零 JS 不會續期」這個缺陷藏了很久
    ——240 條測試一條都抓不到。**替身與真實行為的落差本身就是風險。**
    """

    def __init__(self) -> None:
        self.tokens: dict[str, dict] = {}
        self.expired: set[str] = set()
        self.refresh_tokens: dict[str, str] = {}  # refresh_token -> sub
        self.dead_refresh: set[str] = set()  # IdP 端已失效(例:帳號被停用)
        self.refresh_calls = 0
        self.ready = True

    def issue(self, sub: str, *, expired: bool = False, **extra) -> str:
        token = f"tok-{uuid.uuid4()}"
        self.tokens[token] = {"sub": sub, "aud": TEST_CLIENT_ID, "iss": TEST_ISSUER, **extra}
        if expired:
            self.expired.add(token)
        return token

    def issue_refresh(self, sub: str) -> str:
        rt = f"rt-{uuid.uuid4()}"
        self.refresh_tokens[rt] = sub
        return rt

    async def load_discovery(self, force: bool = False):
        return None

    def authorization_url(self, discovery, state, challenge, nonce, prompt=None):
        # T64:記下 prompt 供測試斷言;回傳假的 IdP 授權網址
        self.last_prompt = prompt
        return f"https://idp.example.test/auth?state={state}&prompt={prompt or ''}"

    def verify(self, token: str, *, expected_nonce: str | None = None) -> dict:
        return self.verify_access_token(token)

    def verify_access_token(self, token: str) -> dict:
        from app.problems import unauthorized

        if token in self.expired:
            raise unauthorized("token 已過期(測試用假 IdP)")
        claims = self.tokens.get(token)
        if claims is None:
            raise unauthorized("token 無效(測試用假 IdP)")
        return claims

    async def refresh(self, refresh_token: str) -> dict:
        """換一組**新的、未過期的** token;refresh 本身失效時拋 401(與真實一致)。"""
        from app.problems import unauthorized

        self.refresh_calls += 1
        sub = self.refresh_tokens.get(refresh_token)
        if sub is None or refresh_token in self.dead_refresh:
            raise unauthorized("refresh token 已失效(測試用假 IdP)")
        return {
            "access_token": self.issue(sub),
            "refresh_token": self.issue_refresh(sub),
            "id_token": "fake-id-token",
        }


class FakeStorage:
    """記憶體版物件儲存,行為對齊 ObjectStorage(含 magic bytes 前置檢查與大小上限)。"""

    def __init__(self, sniff_bytes: int = 4096) -> None:
        self.objects: dict[str, bytes] = {}
        self._sniff = sniff_bytes

    async def ensure_bucket(self) -> None: ...

    async def check_ready(self) -> None: ...

    async def upload_stream(self, key, chunks, max_bytes, on_head=None):
        import hashlib

        from app.storage import UploadResult

        body = bytearray()
        async for chunk in chunks:
            body.extend(chunk)
            if len(body) > max_bytes:
                raise TooLarge(max_bytes)
        head = bytes(body[: self._sniff])
        if on_head is not None:
            on_head(head)  # 判型不過就中止,且不留下物件
        self.objects[key] = bytes(body)
        return UploadResult(
            size_bytes=len(body), sha256=hashlib.sha256(body).hexdigest(), head=head
        )

    async def iter_object(self, key: str) -> AsyncIterator[bytes]:
        yield self.objects[key]

    async def delete(self, key: str) -> None:
        self.objects.pop(key, None)

    async def delete_prefix(self, prefix: str) -> None:
        # 與 ObjectStorage 同一條防呆(T147):呼叫端若傳出不以 / 結尾的前綴,路由測試也要紅。
        if not prefix or not prefix.endswith("/"):
            raise ValueError(f"delete_prefix 的前綴必須非空且以 / 結尾:{prefix!r}")
        for key in [k for k in self.objects if k.startswith(prefix)]:
            del self.objects[key]


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        public_base_url="https://catsapp.example.test",
        api_prefix="/upload",
        database_url=f"sqlite+aiosqlite:///{tmp_path}/test.db",
        oidc_issuer=TEST_ISSUER,
        oidc_client_id=TEST_CLIENT_ID,
        oidc_client_secret="not-a-real-secret",
        session_secret="not-a-real-session-secret",
        s3_endpoint_url="http://minio.invalid:9000",
        s3_bucket="test-bucket",
        s3_access_key="test",
        s3_secret_key="test",
        session_cookie_secure=False,
        max_artifact_bytes=1024 * 1024,
        # 測試用小數字才跑得快;真實級距數值由 test_config_and_logging 的預設值測試把關。
        max_project_bytes=4 * 1024 * 1024,
        max_project_extended_bytes=16 * 1024 * 1024,
    )


@pytest.fixture
async def app(settings):
    application = create_app(settings)
    application.state.oidc = FakeOidc()
    application.state.storage = FakeStorage(settings.magic_sniff_bytes)

    async with application.state.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield application
    await application.state.engine.dispose()


@pytest.fixture
async def client(app) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        # T64:預設帶探測 cookie=模擬「已靜默探測過」的瀏覽器——既有測試斷言的
        # 是落地頁本身的內容與行為,不是首訪的探測轉址;首訪行為由
        # test_silent_sso.py 自行清掉這個 cookie 來驗。
        ac.cookies.set(app.state.cookies.sso_probe_cookie_name, "1")
        # T123:把 app 掛在 client 上,讓 `publish_and_approve()` 只靠 client 就能
        # 取到 app 與假 oidc。否則幾十個既有的 `_publish(client, token, ...)` helper
        # 都得改簽章、連帶每個呼叫它的測試都要多要兩個 fixture——那是純粹的雜訊改動。
        ac.app = app
        yield ac


class FakeMailer:
    """記憶體版寄件者(T99)。行為對齊 `app.mailer.Mailer`:**send 絕不拋**。

    `fail = True` 模擬 SMTP 掛掉 —— 那條路徑要驗的是「回報照樣成立」,
    而真的 Mailer 也是回 False 不拋(所以替身不該用拋例外來模擬失敗)。
    """

    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled
        self.fail = False
        self.sent: list[tuple[str, str, str]] = []

    def send(self, to: str, subject: str, body: str) -> bool:
        if self.fail:
            return False
        self.sent.append((to, subject, body))
        return True


@pytest.fixture
def mailer(app) -> FakeMailer:
    """把 app 的寄件者換成替身,並預設啟用(測試要驗的是寄了什麼)。"""
    fake = FakeMailer()
    app.state.mailer = fake
    return fake


@pytest.fixture
def oidc(app) -> FakeOidc:
    return app.state.oidc


@pytest.fixture
def storage(app) -> FakeStorage:
    return app.state.storage


async def make_user(app, sub: str, status: UserStatus = UserStatus.active, admin: bool = False):
    """直接在 DB 造一個已開通(或指定狀態)的假帳號。"""
    from app.models import PlatformRole

    async with app.state.sessionmaker() as session:
        user = User(
            sub=sub,
            status=status,
            platform_role=PlatformRole.admin if admin else PlatformRole.member,
        )
        session.add(user)
        await session.commit()
        await session.refresh(user)
        return user


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def active_user(app, oidc):
    user = await make_user(app, "sub-active")
    return user, oidc.issue("sub-active")


@pytest.fixture
async def admin_user(app, oidc):
    user = await make_user(app, "sub-admin", admin=True)
    return user, oidc.issue("sub-admin")


# T65:發布需三類齊備。給既有測試用的最小補齊——上傳 source(zip)與 doc(pdf)。
SOURCE_ZIP = b"PK\x03\x04" + b"\x00" * 60
DOC_PDF = b"%PDF-1.4\n" + b"\x00" * 60


async def complete_kinds(client, token, release_id):
    """把 release 補上 source 與 doc 各一檔(binary 由呼叫端自理)。"""
    for name, kind, body in (
        ("src.zip", "source", SOURCE_ZIP),
        ("notes.pdf", "doc", DOC_PDF),
    ):
        resp = await client.put(
            f"/v1/releases/{release_id}/artifacts/{name}?kind={kind}",
            content=body,
            headers=auth(token),
        )
        assert resp.status_code == 201, resp.text

async def make_listed(client, token, slug, version="v0.0.1-listed"):
    """讓專案「上架」:建一個三類齊備的版本 → 送審 → 核准(T193)。

    T193 起,沒有任何已發布版本的專案對非成員是 404、也不在清單裡。既有測試裡
    「建了專案就用別人的帳號去看」的,要驗的是別的事(擁有者名字、留言、標籤…),
    不是「未上架專案看不看得到」—— 所以讓專案真的上架,而不是放寬規則。
    🔴 走真實 API(同 publish_and_approve 的理由),不直接塞 DB。
    回傳:核准後的 ReleaseOut JSON。
    """
    created = await client.post(
        f"/v1/projects/{slug}/releases", json={"version": version}, headers=auth(token)
    )
    assert created.status_code == 201, created.text
    release_id = created.json()["id"]
    up = await client.put(
        f"/v1/releases/{release_id}/artifacts/listed.exe?kind=binary",
        content=b"MZ" + b"\x00" * 200,
        headers=auth(token),
    )
    assert up.status_code == 201, up.text
    await complete_kinds(client, token, release_id)
    return await publish_and_approve(client, token, release_id)


async def publish_and_approve(client, token, release_id):
    """送審 + 核准,把版本推到「真的可以下載」的狀態(T123)。

    為什麼需要這個 helper:T123 之後 `POST /releases/{id}/publish` 的語意變成
    **送審**,版本會停在 `pending_review`。既有測試裡幾十處「發布完就假設可下載」
    因此全部要多走一步核准。

    🔴 **刻意走真實 API 而不是直接把 status 塞成 published**:
    手動塞 DB 的狀態測到的是「我自己寫進去的東西」,不是系統真的能走到那裡——
    T84 的假綠就是這樣來的。多一次 HTTP 呼叫換一個真的算數的前提,划算。

    參數:client(需為本檔 `client` fixture,帶有 `.app`)、token 作者的 token、release_id。
    回傳:核准後的 ReleaseOut JSON。副作用:建立(或沿用)一個管理員帳號。
    """
    sent = await client.post(f"/v1/releases/{release_id}/publish", headers=auth(token))
    assert sent.status_code == 200, sent.text
    assert sent.json()["status"] == "pending_review"
    return await approve_as_admin(client, release_id)


async def approve_as_admin(client, release_id):
    """以平台管理員身分核准一個**已在待審中**的版本(T123 / T148)。

    從 `publish_and_approve` 拆出來:T148 起網頁表單也會送審,
    網頁送審後的測試要接「核准」這一半,而核准的寫法只該有一份。

    參數:client(本檔 `client` fixture)、release_id。
    回傳:核准後的 ReleaseOut JSON。副作用:建立(或沿用)一個管理員帳號。
    """
    from app.models import User

    app = client.app
    oidc = app.state.oidc

    # 核准要平台管理員。沿用同一個固定 sub,重複呼叫時不會一直長出新帳號。
    sub = "sub-review-admin"
    async with app.state.sessionmaker() as session:
        existing = (
            await session.execute(select(User).where(User.sub == sub))
        ).scalar_one_or_none()
    if existing is None:
        await make_user(app, sub, admin=True)

    ok = await client.post(
        f"/v1/releases/{release_id}/approve", headers=auth(oidc.issue(sub))
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["status"] == "published"
    return ok.json()
