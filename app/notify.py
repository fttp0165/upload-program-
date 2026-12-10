"""申請事項的通知信(T177;計畫書《計畫_申請通知信與程式碼下載設定_T177-T179》§3)。

三類申請 × 兩個方向,共八種信:

| 事件 | 收件人 |
|---|---|
| 新帳號待開通 / 帳號已開通 | 每位管理員 / 該同仁 |
| 版本送審 / 核准 / 退回 | 每位管理員 / 送審者 / 送審者 |
| 程式碼下載申請 / 核准 / 拒絕 | 專案作者 / 申請人 / 申請人 |

🔴 沿用 T99 的每一條規矩,一條都不放寬(契約 §4.2a **L1b**):

- 收件地址**只**來自 `users.notify_email`(只信 `email_verified=true` 的快取);沒有就不寄、不報錯。
- **寄信失敗不得阻斷業務流程**:呼叫端在 commit **之後**呼叫,本模組只排
  `BackgroundTasks`(回應送出後才連 SMTP);`Mailer.send()` 本身不拋。
- **一人一封**,不用 To 塞多人。
- 🔴 **信裡不放使用者寫的自由文字**(申請理由、退回理由、拒絕理由)—— 信箱不是稽核紀錄,
  也沒有權限判斷;要看理由請登入,那條路上有。
- 🔴 **信裡不放任何人的姓名或信箱**:L1 顯示名稱的放寬只限本服務的 HTML 頁面,
  信件屬於「本服務以外」,不得再散布(CLAUDE.md 紅線)。
  ⚠ **唯一例外:A1 待開通信(T200,CLAUDE.md v2.12)**—— 收件人只有平台管理員,
  得寫申請人的英文名、中文名、營運處 / 單位代碼與識別碼(Benny Q-20261210-1544);
  🔴 **信箱照舊不寫**。
- 🔴 **收件地址不進 log**(L1b 第 5 條);本模組連「寄給誰」都不記。
- **自己處理自己的事不寄**(管理員送審自己的版本、作者核准自己的…):寄給自己只是噪音。
- 只寄給**已開通**的帳號:停用的人不該再收到平台的信。
"""

import uuid
from collections.abc import Iterable
from datetime import datetime
from urllib.parse import quote

from fastapi import BackgroundTasks, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .audit import AuditAction
from .clock import taipei
from .models import AuditEvent, PlatformRole, Project, Release, User, UserStatus
from .web_urls import web_url

_PREFIX = "[upload-program]"
_FOOTER = "\n\n—— 本信由系統自動寄出,請勿直接回覆。"


def _enabled(request: Request) -> bool:
    """寄件者沒開就整段跳過(連查 DB 都省掉)。"""
    return bool(request.app.state.mailer.enabled)


def _link(request: Request, path: str) -> str:
    """站內路徑 → 信裡可點的完整網址。

    🐛 T200 修正:原本是 `external_base + web_url(path)`,而 `external_base` 已含 `api_prefix`、
    `web_url` 又加一次 → `https://host/upload/upload/admin/users`(404)。測試環境的前綴同樣是
    `/upload`,但舊測試只檢查「有沒有 /admin/users」,所以沒抓到。改成 `public_base_url + web_url`。
    """
    settings = request.app.state.settings
    return f"{settings.public_base_url}{web_url(settings, path)}"


def _queue(
    request: Request, background: BackgroundTasks, addresses: Iterable[str], subject: str, body: str
) -> None:
    """一人一封排進背景任務。副作用:排任務(不在這裡連線 SMTP)。"""
    mailer = request.app.state.mailer
    for address in dict.fromkeys(addresses):  # 去重但保持順序:同一人不收兩封
        background.add_task(mailer.send, address, f"{_PREFIX} {subject}", body + _FOOTER)


async def admin_addresses(session: AsyncSession, exclude: uuid.UUID | None = None) -> list[str]:
    """每位**已開通、有已驗證信箱**的平台管理員的信箱。

    參數:exclude 要排除的 user id(通常是觸發事件的那個人)。副作用:唯讀。
    🔴 T99 的問題回報也用這一份,收件人規則只有一套。
    """
    stmt = select(User.notify_email).where(
        User.platform_role == PlatformRole.admin,
        User.status == UserStatus.active,
        User.notify_email.is_not(None),
    )
    if exclude is not None:
        stmt = stmt.where(User.id != exclude)
    return list((await session.execute(stmt)).scalars().all())


async def _user_address(
    session: AsyncSession, user_id: uuid.UUID | None, actor_id: uuid.UUID | None = None
) -> list[str]:
    """單一使用者的信箱(0 或 1 個)。自己處理自己的事 → 不寄。副作用:唯讀。"""
    if user_id is None or user_id == actor_id:
        return []
    address = (
        await session.execute(
            select(User.notify_email).where(
                User.id == user_id,
                User.status == UserStatus.active,
                User.notify_email.is_not(None),
            )
        )
    ).scalar_one_or_none()
    return [address] if address else []


# --- A:帳號開通 -------------------------------------------------------------


def _one_line(value, limit: int = 100) -> str:
    """把 IdP 給的字串變成信裡的一行:去掉換行與控制字元、截長度;沒有值寫「(未提供)」。

    🔴 不清換行的話,IdP 的 `name` 欄位可以在信裡偽造出一行「識別碼:別人」——
       管理員是照著這封信去開通的。
    """
    if not isinstance(value, str):
        return "(未提供)"
    text = "".join(ch if ch.isprintable() else " " for ch in value).strip()
    return text[:limit] if text else "(未提供)"


async def account_pending(
    request: Request,
    session: AsyncSession,
    background: BackgroundTasks,
    sub: str,
    claims: dict,
    applied_at: datetime,
) -> None:
    """A1:有新同仁首次登入、等待開通 → 每位管理員。

    參數:sub 申請人、claims **這次登入**的 token claims(名字與營運處都從這裡取,不另存)、
    applied_at 首登時間(UTC)。副作用:排背景寄信。

    T200(Q-20261210-1544,CLAUDE.md v2.12):寫出英文名(`name`)、中文名(`name_zh`)、
    營運處(`/org/<處>` 第一段)、所屬單位、識別碼與申請時間;連結直接篩到這個人。
    🔴 **信箱不寫**(L1b 自我加嚴照舊)。`/svc/`、`/mgr/` 是權限,不寫進信。
    """
    if not _enabled(request):
        return
    from .security import business_units, org_units  # 延遲匯入:security 匯入 notify 會成環

    units = org_units(claims)
    lines = [
        f"英文名:{_one_line(claims.get('name'))}",
        f"中文名:{_one_line(claims.get('name_zh'))}",
        f"營運處:{_one_line('、'.join(sorted(business_units(claims))))}",
        f"所屬單位:{_one_line('、'.join(units.split(chr(10))) if units else None, 300)}",
        f"識別碼:{_one_line(sub, 255)}",
        f"申請時間:{taipei(applied_at).strftime('%Y-%m-%d %H:%M')}(台北時間)",
    ]
    _queue(
        request,
        background,
        await admin_addresses(session),
        "有新同仁等待開通",
        "有一位新同仁第一次登入 upload-program,帳號等待開通。\n\n"
        + "\n".join(lines)
        + "\n\n請到管理後台開通(需登入):\n"
        + _link(request, f"/admin/users?q={quote(sub, safe='')}"),
    )


async def account_activated(
    request: Request, session: AsyncSession, background: BackgroundTasks, user_id: uuid.UUID, actor_id
) -> None:
    """A2:帳號已開通 → 該同仁。"""
    if not _enabled(request):
        return
    _queue(
        request,
        background,
        await _user_address(session, user_id, actor_id),
        "你的帳號已開通",
        "你的 upload-program 帳號已開通,現在可以瀏覽、下載與發布程式了。\n\n"
        f"{_link(request, '/')}",
    )


# --- B:版本送審 -------------------------------------------------------------


def _release_line(project: Project, release: Release) -> str:
    return f"專案:{project.name}\n版本:{release.version}"


async def _submitter_id(session: AsyncSession, release: Release) -> uuid.UUID | None:
    """這一版最近一次是誰送審的。

    🔴 版本表沒有「送審者」欄位,而送審者不一定是建立者(maintainer 可以替作者送審)。
       答案在稽核表(`release.publish` 的 actor)——那正是稽核存在的用途。
       查不到(稽核被清除)時退回建立者,總比不寄好。
    """
    actor = (
        await session.execute(
            select(AuditEvent.actor_id)
            .where(
                AuditEvent.action == AuditAction.release_publish.value,
                AuditEvent.target_id == release.id,
            )
            .order_by(AuditEvent.occurred_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    return actor or release.created_by_id


async def release_submitted(
    request: Request, session: AsyncSession, background: BackgroundTasks, release: Release, actor_id
) -> None:
    """B1:版本送審 → 每位管理員(送審者本人是管理員時不寄給自己)。"""
    if not _enabled(request):
        return
    _queue(
        request,
        background,
        await admin_addresses(session, exclude=actor_id),
        f"版本待審核:{release.project.name} {release.version}"[:120],
        f"有一個版本送審,等待管理員審核。\n\n{_release_line(release.project, release)}\n\n"
        f"審核清單(需登入):\n{_link(request, '/admin/reviews')}",
    )


async def release_decided(
    request: Request,
    session: AsyncSession,
    background: BackgroundTasks,
    release: Release,
    actor_id,
    approved: bool,
) -> None:
    """B2 / B3:版本核准或退回 → 送審者。

    🔴 退回**不附理由全文**:理由是管理員寫的自由文字,登入後在上傳頁看得到。
    """
    if not _enabled(request):
        return
    project = release.project
    if approved:
        subject = f"版本已核准:{project.name} {release.version}"
        body = (
            f"你送審的版本已核准,現在同仁可以下載了。\n\n{_release_line(project, release)}\n\n"
            f"{_link(request, f'/projects/{project.slug}')}"
        )
    else:
        subject = f"版本被退回:{project.name} {release.version}"
        body = (
            f"你送審的版本被退回,已回到草稿,可以修改後再送審。\n\n{_release_line(project, release)}\n\n"
            f"退回理由請登入查看:\n{_link(request, f'/releases/{release.id}/upload')}"
        )
    _queue(
        request,
        background,
        await _user_address(session, await _submitter_id(session, release), actor_id),
        subject[:120],
        body,
    )


# --- C:程式碼下載申請 -------------------------------------------------------


async def source_requested(
    request: Request, session: AsyncSession, background: BackgroundTasks, project: Project, actor_id
) -> None:
    """C1:有人申請下載程式碼 → 專案作者。

    🔴 不寫申請人是誰、不附用途說明:作者登入申請處理頁就看得到,而那一頁有權限判斷。
    """
    if not _enabled(request):
        return
    _queue(
        request,
        background,
        await _user_address(session, project.owner_id, actor_id),
        f"程式碼下載申請:{project.name}"[:120],
        f"有同仁申請下載你的專案程式碼,等待你核准或拒絕。\n\n專案:{project.name}\n\n"
        f"請到申請處理頁(需登入):\n{_link(request, f'/projects/{project.slug}/access')}",
    )


async def source_decided(
    request: Request,
    session: AsyncSession,
    background: BackgroundTasks,
    project: Project,
    requester_id: uuid.UUID,
    actor_id,
    approved: bool,
) -> None:
    """C2 / C3:程式碼下載申請核准或拒絕 → 申請人(拒絕不附理由全文)。"""
    if not _enabled(request):
        return
    link = _link(request, f"/projects/{project.slug}")
    if approved:
        subject = f"程式碼下載申請已核准:{project.name}"
        body = f"你的程式碼下載申請已核准,現在可以下載了。\n\n專案:{project.name}\n\n{link}"
    else:
        subject = f"程式碼下載申請未通過:{project.name}"
        body = f"你的程式碼下載申請未通過。\n\n專案:{project.name}\n\n理由請登入查看:\n{link}"
    _queue(
        request,
        background,
        await _user_address(session, requester_id, actor_id),
        subject[:120],
        body,
    )
