"""身分與授權相依。

契約要點:
- 身分鍵一律是 JWT 的 `sub`;首登自動建**零角色**本地 user(§4.3)
- deny-by-default:未開通 → **403 待開通**(不是 401,也不是冷 Forbidden)
- 派角色只在本服務後台,不碰 Keycloak(§4.4)
"""

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import exists, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from . import problems
from .audit import AuditAction, record
from .config import Settings, get_settings
from .db import get_session
from .logging_setup import user_id_var
from .models import (
    PlatformRole,
    Project,
    ProjectMember,
    ProjectRole,
    Release,
    ReleaseStatus,
    User,
    UserStatus,
    Visibility,
)
from .oidc import OidcClient
from .quota import project_limit
from .schemas import ProjectOut
from .session import SessionData

_ROLE_RANK = {ProjectRole.viewer: 0, ProjectRole.maintainer: 1, ProjectRole.owner: 2}


@dataclass(slots=True)
class Identity:
    """通過驗證的身分。email/姓名只在記憶體中傳遞供顯示,**絕不寫進業務庫**。"""

    user: User
    claims: dict

    @property
    def sub(self) -> str:
        return self.user.sub

    @property
    def display_email(self) -> str | None:
        return self.claims.get("email")

    @property
    def display_name(self) -> str | None:
        return self.claims.get("name") or self.claims.get("preferred_username")


def _bearer_token(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() == "bearer" and token.strip():
        return token.strip()
    return None


# 續期後的新 session 暫存在這個 request.state 欄位,由中介層在回應產生後寫成 cookie。
log = logging.getLogger(__name__)

RENEWED_SESSION_ATTR = "renewed_session"


async def _session_token(request: Request) -> str | None:
    """從 session cookie 取 access token,**必要時自動向 IdP 續期**(T52)。

    🐛 為什麼需要自動續期:SSO 契約 §3.3 把 access token 壓到 **300 秒**,
    但本服務的網頁是伺服器端算繪、全站零 JS,沒有人會去打 `POST /auth/refresh`;
    session cookie 卻活 10 小時。不續期的話,登入 5 分鐘後所有頁面都會靜默
    退回「請先登入」,而伺服器沒有任何錯誤。

    🔴 **續期不得繞過收權**:契約把 access token 壓到 300 秒的目的,正是
    「管理員收權 / IdP 停用帳號後,既發 token 最長只再活 5 分鐘」。所以這裡是
    **真的去問 IdP**(refresh_token grant)——IdP 那邊帳號被停用時 refresh 會失敗,
    使用者立刻被登出。自行延長任何東西都會把這個保護拆掉。
    (本地的 `user.status is disabled` 檢查在 `get_identity` 裡,兩層都保留。)

    參數:request。回傳:可用的 access token 或 None。
    副作用:可能呼叫 IdP 換發 token,並把新 session 暫存到 `request.state`
    (由 `SessionRenewalMiddleware` 寫回 cookie——相依注入階段還沒有 response 物件)。
    """
    codec = request.app.state.cookies
    settings: Settings = request.app.state.settings
    raw = request.cookies.get(settings.session_cookie_name)
    data: SessionData | None = codec.read_session(raw)
    if data is None or not data.access_token:
        # T113:cookie **存在但讀不動**(壞簽章/內容毀)要留痕——portal 現場重現裡
        # 「登入成功 23 秒後被踢回」若走的是這條路,原本 log 一片空白,事後無從
        # 分辨「沒帶 cookie」與「帶了但無法解析」。
        # 🔴 只記長度不記內容:session cookie 內含 access/refresh token,
        #    記原文等於把 token 寫進 log。cookie 不存在時**不記**(匿名是常態)。
        if raw:
            log.warning("session cookie 無法解析,視為未登入", extra={"cookie_len": len(raw)})
        return None

    oidc: OidcClient = request.app.state.oidc
    try:
        oidc.verify_access_token(data.access_token)
        return data.access_token  # 還有效就直接用,不要每次請求都去打 IdP
    except problems.ProblemError:
        pass

    if not data.refresh_token:
        return None

    try:
        tokens = await oidc.refresh(data.refresh_token)
    except Exception:
        # refresh 也失效(IdP 停用帳號、refresh 過期…)→ 視為未登入,由呼叫端決定怎麼呈現。
        return None

    renewed = SessionData(
        access_token=tokens.get("access_token", ""),
        refresh_token=tokens.get("refresh_token", data.refresh_token),
        id_token=tokens.get("id_token", data.id_token),
    )
    if not renewed.access_token:
        return None
    setattr(request.state, RENEWED_SESSION_ATTR, renewed)
    return renewed.access_token


def verified_email(claims: dict) -> str | None:
    """從 token claims 取**已驗證**的信箱;未驗證或缺席一律回 None(T99 / L1b 第 13 條)。

    參數:claims(ID/access token 的 claims)。回傳:地址或 None。副作用:無。

    🔴 `email_verified` **缺席不等於通過**:未驗證的信箱可以是任何人打上去的字串,
    拿它做任何事都是把「聲稱」當成「事實」。所以這裡要求它**恰好是 True**。
    """
    if claims.get("email_verified") is not True:
        return None
    email = claims.get("email")
    return email if isinstance(email, str) and email.strip() else None


def business_units(claims: dict) -> frozenset[str]:
    """當次 token 裡這個人屬於哪些**營運處**(T199)。

    參數:claims(當次 access token 的 claims)。回傳:處代碼集合(可能為空)。副作用:無。

    處代碼 = `/org/<處>/…` 的**第一段整段**。🔴 契約 v4.26 另案核可的五條件之二:**分段比對** ——
    `/org/HYX/eng` 的處是 `HYX`,不是 `HY` 的延伸;取段而不是比字串前綴。
    🔴 條件之一:**只讀當次 token**,不讀 `users.org_units_cache`(那是給管理後台看的過期資料)。
    🔴 條件之五:沒有 `groups`、形狀不對、或沒有 `/org/` 路徑 → 空集合(不屬任何處),不報錯。
    `/svc/`、`/mgr/` 不算處(那是權限,不是歸屬)。
    """
    groups = claims.get("groups")
    if not isinstance(groups, list):
        return frozenset()
    units = set()
    for g in groups:
        if isinstance(g, str) and g.startswith(_ORG_PREFIX):
            first = g[len(_ORG_PREFIX) :].split("/", 1)[0]
            if first:
                units.add(first)
    return frozenset(units)


# T195:單位快取的上限。正常人只屬一兩個單位;上限是防 IdP 設定出錯時把整棵樹塞進來,
# 不是業務規則。超過的截掉,不報錯 —— 管理後台多看一行少看一行,不值得讓人登入失敗。
_ORG_PREFIX = "/org/"
_ORG_MAX_UNITS = 20
_ORG_MAX_LEN = 200


def org_units(claims: dict) -> str | None:
    """從 token `groups` claim 取出**單位代碼**(T195,契約 v4.0 §4.2 組織歸屬)。

    參數:claims(ID/access token 的 claims)。
    回傳:去掉 `/org/` 前綴、去重、排序後以換行串接的字串(如 `"HQ/it\nHY/eng/pm"`);
          沒有任何單位時回 None。副作用:無。

    🔴 只收 `/org/` 開頭:`/svc/...` 是服務開通、`/mgr/...` 是主管範圍 —— 那是**權限**,
       不是「這個人屬於哪個單位」。快取權限就會有人拿快取去做判斷,而快取是過期資料。
    🔴 claim 形狀不可信:不是 list、元素不是字串 → 當作沒有,不拋錯
       (portal 契約 §3.1:group 路徑日後可能增加,本服務必須能承受)。
    """
    groups = claims.get("groups")
    if not isinstance(groups, list):
        return None
    units = {
        g[len(_ORG_PREFIX) :].strip("/")[:_ORG_MAX_LEN]
        for g in groups
        if isinstance(g, str) and g.startswith(_ORG_PREFIX)
    }
    units.discard("")
    if not units:
        return None
    return "\n".join(sorted(units)[:_ORG_MAX_UNITS])


async def upsert_user(
    session: AsyncSession,
    sub: str,
    settings: Settings,
    display_name: str | None = None,
    notify_email: str | None = None,
    org_units: str | None = None,
) -> User:
    """首登自動建 user:狀態 pending、零角色。之後由本服務管理員開通。

    副作用:首登建立資料列;既有 pending 帳號在 bootstrap 清單內時升級並寫稽核;
    T59(契約 §4.2a):每次登入以本人 token 的 `name` claim 覆寫顯示名稱快取
    (claim 不存在 → 寫 NULL,畫面 fallback 到 sub)。
    T195:單位快取(`org_units`,見 `org_units()`)同一語意 —— 每次登入覆寫,含覆寫成 NULL。
    """
    user = (await session.execute(select(User).where(User.sub == sub))).scalar_one_or_none()
    if user is not None:
        # §4.2a:每次登入覆寫(含覆寫成 NULL——IdP 拿掉名字,快取不得留舊值)。
        # T99:`notify_email`(L1b)走**完全相同**的語意,包括覆寫成 NULL
        # ——信箱從已驗證變成未驗證時,舊值留著就等於拿「聲稱」當「事實」。
        # T195:單位同語意 —— 人被調離單位時,舊單位留著就是在畫面上說謊。
        if (
            user.display_name_cache != display_name
            or user.notify_email != notify_email
            or user.org_units_cache != org_units
        ):
            user.display_name_cache = display_name
            user.notify_email = notify_email
            user.org_units_cache = org_units
            await session.commit()
            await session.refresh(user)
        # 🐛 首次上線實測(2026-07-29):bootstrap 原本只在**建號時**生效,但 T45 的
        # 「先部署、後拿 sub」自助流程在結構上保證了管理員的帳號會先以 pending 存在
        # ——要看到自己的 sub 就得先登入。結果清單永遠升不了級,第一個管理員只能
        # 手打 SQL 解鎖。改為:既有帳號在清單內且**仍為 pending**時,登入當下升級。
        # 🔴 只升 pending:disabled 是被刻意停權的(清單不是繞過停權的後門);
        # active 成員的角色調整是管理後台的職權(清單只解「第一個管理員」的死結,
        # 不該成為藏在環境變數裡、稽核看不見操作者的第二條派角色路)。
        if user.status is UserStatus.pending and sub in settings.bootstrap_admins:
            user.status = UserStatus.active
            user.platform_role = PlatformRole.admin
            user.activated_at = datetime.now(UTC)
            # 開通就是開通,不因操作者是系統就不留稽核;actor 為空 = 系統動作。
            record(
                session,
                action=AuditAction.user_activate,
                actor_id=None,
                target_type="user",
                target_id=user.id,
            )
            await session.commit()
            await session.refresh(user)
        return user

    is_bootstrap = sub in settings.bootstrap_admins
    user = User(
        sub=sub,
        display_name_cache=display_name,
        notify_email=notify_email,
        org_units_cache=org_units,
        status=UserStatus.active if is_bootstrap else UserStatus.pending,
        platform_role=PlatformRole.admin if is_bootstrap else PlatformRole.member,
        activated_at=datetime.now(UTC) if is_bootstrap else None,
    )
    session.add(user)
    try:
        await session.commit()
    except IntegrityError:
        # 同一人並發首登:另一個請求先建好了,讀回來即可。
        await session.rollback()
        user = (await session.execute(select(User).where(User.sub == sub))).scalar_one()
    await session.refresh(user)
    return user


async def get_identity(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Identity:
    """驗 token → 取 sub → 對應本地 user。token 有問題一律 401。"""
    token = _bearer_token(request) or await _session_token(request)
    if not token:
        raise problems.unauthorized("缺少憑證:請帶 Authorization: Bearer,或先登入。")

    oidc: OidcClient = request.app.state.oidc
    claims = oidc.verify_access_token(token)
    sub = claims.get("sub")
    if not sub:
        raise problems.unauthorized("token 缺少 sub")

    settings: Settings = request.app.state.settings
    # §4.2a:快取來源**僅限 name claim**(裁決原文;preferred_username 不在准許範圍)。
    user = await upsert_user(
        session,
        sub,
        settings,
        display_name=claims.get("name"),
        notify_email=verified_email(claims),
        org_units=org_units(claims),  # T195
    )
    if user.status is UserStatus.disabled:
        raise problems.forbidden("此帳號已被停用,請聯絡平台管理員。")

    user_id_var.set(str(user.id))
    return Identity(user=user, claims=claims)


async def require_active(identity: Annotated[Identity, Depends(get_identity)]) -> Identity:
    """已認證但未開通 → 403 待開通(deny-by-default)。"""
    if not identity.user.is_active:
        raise problems.pending_activation()
    return identity


async def require_admin(identity: Annotated[Identity, Depends(require_active)]) -> Identity:
    if not identity.user.is_admin:
        raise problems.forbidden("需要平台管理員權限。")
    return identity


async def optional_identity(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Identity | None:
    """取身分,**取不到就回 None 而不是拋錯**——給網頁用的(T40)。

    網頁跟 API 不同:匿名訪客開首頁該看到登入按鈕,不是一頁 401;
    待開通或被停用的人也該看得到導航列(頁面內容自己再決定要不要擋)。

    參數:request、session。回傳:Identity 或 None。副作用:首登會建立本地 user
    (與 `get_identity` 相同)。
    """
    try:
        return await get_identity(request, session)
    except problems.ProblemError:
        return None


CurrentUser = Annotated[Identity, Depends(require_active)]
OptionalUser = Annotated[Identity | None, Depends(optional_identity)]
AdminUser = Annotated[Identity, Depends(require_admin)]
DbSession = Annotated[AsyncSession, Depends(get_session)]
AppSettings = Annotated[Settings, Depends(get_settings)]


# --- 專案層授權 -------------------------------------------------------------


async def project_role(
    session: AsyncSession, project: Project, user: User
) -> ProjectRole | None:
    if project.owner_id == user.id:
        return ProjectRole.owner
    stmt = select(ProjectMember).where(
        ProjectMember.project_id == project.id, ProjectMember.user_id == user.id
    )
    member = (await session.execute(stmt)).scalar_one_or_none()
    return member.role if member else None


async def get_project(session: AsyncSession, slug: str) -> Project:
    project = (
        await session.execute(select(Project).where(Project.slug == slug))
    ).scalar_one_or_none()
    if project is None:
        raise problems.not_found(f"找不到專案 {slug}")
    return project


async def require_project_read(
    session: AsyncSession, project: Project, identity: Identity
) -> ProjectRole | None:
    """internal 專案所有已開通者可讀;private 僅成員可讀;org 限開放清單內營運處的人(T199)。"""
    role = await project_role(session, project, identity.user)
    if role is not None or identity.user.is_admin:
        return role
    # T199:限營運處 —— 當次 token 的處與開放清單有交集,就比照 internal(含下面的 T193 未上架 404)。
    #   交集為空 → 404,與 private 同立場(不承認存在)。
    org_ok = project.visibility is Visibility.org and bool(
        business_units(identity.claims) & set(project.org_scope)
    )
    if project.visibility is Visibility.internal or org_ok:
        # T193:🔴 還沒有任何已發布版本的專案,不對非成員顯示(Benny 2026-12-09)——
        # 它對外只是一個空殼,而作者可能還在測。404 而非 403:不承認它存在(與 private 同一個立場)。
        # 放在這裡而不是各頁面各判一次:專案頁、留言、下載申請、API 全都經過本函式。
        if not await has_published_release(session, project):
            raise problems.not_found(f"找不到專案 {project.slug}")
        return None
    raise problems.not_found(f"找不到專案 {project.slug}")  # 不洩漏 private 專案是否存在


async def has_published_release(session: AsyncSession, project: Project) -> bool:
    """這個專案是否「已上架」—— 至少有一個 published 版本(T193)。副作用:唯讀。"""
    stmt = select(
        exists().where(Release.project_id == project.id, Release.status == ReleaseStatus.published)
    )
    return bool((await session.execute(stmt)).scalar())


def may_manage_releases(role: ProjectRole | None, user: User) -> bool:
    """這個人能不能編輯/發布這個專案的版本(用來決定草稿入口要不要出現)。

    參數:role 當事人在該專案的角色(`None` = 非成員)、user 當事人。
    回傳:能否管理版本。副作用:無(純判斷,不查 DB)。

    T121:與 `require_project_role(..., maintainer)` **共用同一條判準與 `_ROLE_RANK`**,
    差別只在不拋例外——網頁層要問的是「這個入口該不該出現」,不是「擋下這個請求」。

    🔴 真正的把關仍在 API(publish / 上傳都走 `require_project_role`)。
    這裡判錯只會多給或少給一個連結,不會放行任何操作;但**少判**會讓 viewer
    看到一個按下去必然 403 的入口,那比不給更糟。
    """
    if user.is_admin:
        return True
    return role is not None and _ROLE_RANK[role] >= _ROLE_RANK[ProjectRole.maintainer]


def may_see_unpublished(role: ProjectRole | None, user: User) -> bool:
    """這個人看不看得到**未發布**(草稿 / 待審)的版本 —— 含版本詳情、檔案下載、退回理由、清單(T157)。

    參數:role 當事人在該專案的角色(`None` = 非成員)、user 當事人。
    回傳:看得到與否。副作用:無(純判斷)。

    🔴 Q6 裁示:**只有 maintainer 以上與平台管理員**。viewer 與一般同仁一樣,等核准後才看得到 ——
    核准的意義是「檢查過才給人用」,讓 viewer 在核准前就下載,等於審核只管了一半的人。
    🔴 這是**唯一的判準**:版本詳情、下載、版本清單(API 與網頁)全部呼叫它。
    T157 之前四處各寫一份,其中「版本詳情」只擋草稿,非成員因此讀得到待審版本。
    `tests/test_unpublished_visibility.py` 有反向守門。
    """
    return may_manage_releases(role, user)


# T161(Q7 裁示「依狀態分級」):刪除一個版本需要的最低專案角色。
# 草稿只影響作者自己 → maintainer 即可;待審 / 已發布牽涉管理員的審核或別人的下載 → owner。
# 平台管理員在 `require_project_role` 視同 owner,所以三種狀態都能刪。
# 🔴 這張表是唯一的判準:API、網頁表單、按鈕要不要出現,全部查它,不各寫一份。
RELEASE_DELETE_MIN_ROLE = {
    ReleaseStatus.draft: ProjectRole.maintainer,
    ReleaseStatus.pending_review: ProjectRole.owner,
    ReleaseStatus.published: ProjectRole.owner,
}


def may_delete_release(role: ProjectRole | None, user: User, release_status: ReleaseStatus) -> bool:
    """這個人能不能刪這個狀態的版本(網頁用來決定刪除鈕要不要出現)。

    參數:role 當事人在該專案的角色(`None` = 非成員)、user 當事人、release_status 版本狀態。
    回傳:能否刪除。副作用:無(純判斷)。

    與 `may_manage_releases` 同一個道理:真正的把關在 `require_project_role`,這裡只決定入口;
    但判準查的是同一張 `RELEASE_DELETE_MIN_ROLE`,兩邊才不會說法不一。
    """
    if user.is_admin:
        return True
    minimum = RELEASE_DELETE_MIN_ROLE[release_status]
    return role is not None and _ROLE_RANK[role] >= _ROLE_RANK[minimum]


async def require_project_role(
    session: AsyncSession, project: Project, identity: Identity, minimum: ProjectRole
) -> ProjectRole:
    role = await project_role(session, project, identity.user)
    if role is None or _ROLE_RANK[role] < _ROLE_RANK[minimum]:
        if identity.user.is_admin:
            return ProjectRole.owner
        raise problems.forbidden(f"需要專案 {minimum.value} 以上的權限。")
    return role


async def project_out(
    session: AsyncSession,
    project: Project,
    identity: Identity,
    settings: Settings,
    role: ProjectRole | None = None,
    role_known: bool = False,
) -> ProjectOut:
    """組出「當事人視角」的專案輸出。

    為什麼要有這個函式:`ProjectOut` 有兩個欄位**不是 ORM 欄位**——
    `my_role`(看的人是誰決定)與 `quota_bytes`(政策值,來自設定)。
    這段組裝原本散在 8 個地方,漏掉任何一處就是一個欄位靜默變 null 的 bug,
    而且不會有任何錯誤訊息。集中在這裡,只有一條路。

    參數:session、project、identity 當事人、settings、
    role/role_known 已知角色時可省一次查詢(role=None 且 role_known=True 表示「確定沒有角色」)。
    回傳:填好的 ProjectOut。副作用:可能查一次 project_members。
    """
    out = ProjectOut.model_validate(project)
    out.my_role = role if role_known else await project_role(session, project, identity.user)
    out.quota_bytes = project_limit(settings, project)
    return out


def parse_uuid(value: str, what: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError:
        raise problems.not_found(f"找不到{what}") from None
