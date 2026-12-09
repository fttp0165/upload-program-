"""版本(release):一次發布 = 一組檔案。draft 可改可刪,published 定版。"""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Query, Request, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from .. import notify, problems
from ..audit import AuditAction, record
from ..models import Artifact, ArtifactKind, ProjectRole, Release, ReleaseStatus, UploadStatus
from ..queries import query_releases
from ..schemas import ReleaseCreate, ReleaseOut, ReleasePage, ReleaseReject, ReleaseUpdate
from ..security import (
    RELEASE_DELETE_MIN_ROLE,
    AdminUser,
    CurrentUser,
    DbSession,
    get_project,
    may_see_unpublished,
    parse_uuid,
    require_project_read,
    require_project_role,
)

router = APIRouter(prefix="/v1", tags=["releases"])
log = logging.getLogger(__name__)


async def load_release(session, release_id: str) -> Release:
    stmt = (
        select(Release)
        .options(selectinload(Release.artifacts), selectinload(Release.project))
        .where(Release.id == parse_uuid(release_id, "版本"))
    )
    release = (await session.execute(stmt)).scalar_one_or_none()
    if release is None:
        raise problems.not_found("找不到該版本")
    return release


async def latest_published_release(session, project) -> Release:
    """取專案最新的**已發布**版本(F26)。

    🔴 以 `published_at` 判定,**不得用版本號字串排序**——版本號是自由字串(非強制 SemVer),
    字串排序會讓 `v9` 排在 `v10` 前面,發到第十版就會靜默地一直給出舊版而沒人發現。
    也不用 `created_at`:先建的版本可能後發布,建立順序不等於發布順序。

    draft 不算:latest 是給使用者抓的,draft 是作者的工作區。
    """
    stmt = (
        select(Release)
        .options(selectinload(Release.project))
        .where(
            Release.project_id == project.id,
            Release.status == ReleaseStatus.published,
        )
        .order_by(Release.published_at.desc())
        .limit(1)
    )
    release = (await session.execute(stmt)).scalar_one_or_none()
    if release is None:
        raise problems.not_found(f"專案 {project.slug} 尚未發布任何版本")
    return release


@router.get(
    "/projects/{slug}/releases/latest",
    response_model=ReleaseOut,
    summary="最新已發布版本(固定網址,可寫進文件)",
)
async def get_latest_release(
    slug: str, session: DbSession, identity: CurrentUser
) -> ReleaseOut:
    project = await get_project(session, slug)
    await require_project_read(session, project, identity)
    return ReleaseOut.model_validate(await latest_published_release(session, project))


@router.get("/projects/{slug}/releases", response_model=ReleasePage, summary="列出版本")
async def list_releases(
    slug: str,
    session: DbSession,
    identity: CurrentUser,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ReleasePage:
    """列出版本。

    🐛 排序依 `published_at` 而非 `created_at`(T43 修正):
    先建的版本可能後發布,用建立時間排會讓列表第一筆與 `/latest` 指向不同版本。
    查詢與 draft 可見性抽在 `queries.query_releases()`,**與歷史頁網頁共用**。
    """
    project = await get_project(session, slug)
    role = await require_project_read(session, project, identity)

    total, rows = await query_releases(
        session,
        project,
        include_drafts=may_see_unpublished(role, identity.user),  # T157:viewer 不含未發布
        limit=limit,
        offset=offset,
    )
    return ReleasePage(
        total=total,
        limit=limit,
        offset=offset,
        items=[ReleaseOut.model_validate(r) for r in rows],
    )


@router.post(
    "/projects/{slug}/releases",
    response_model=ReleaseOut,
    status_code=status.HTTP_201_CREATED,
    summary="建立版本(draft)",
)
async def create_release(
    slug: str, payload: ReleaseCreate, session: DbSession, identity: CurrentUser
) -> ReleaseOut:
    project = await get_project(session, slug)
    await require_project_role(session, project, identity, ProjectRole.maintainer)

    release = Release(
        project_id=project.id,
        version=payload.version,
        notes=payload.notes,
        created_by_id=identity.user.id,
    )
    session.add(release)
    # 先 flush 再記稽核(同 projects.create_project):版本號重複時不留假紀錄,
    # 而且 `release.id` 要 flush 之後才存在。
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        raise problems.conflict(f"版本 {payload.version} 已存在") from None

    record(
        session,
        action=AuditAction.release_create,
        actor_id=identity.user.id,
        target_type="release",
        target_id=release.id,
        target_label=f"{project.slug}:{release.version}",
    )
    await session.commit()
    await session.refresh(release)
    return ReleaseOut.model_validate(release)


@router.get("/releases/{release_id}", response_model=ReleaseOut, summary="版本詳情")
async def get_release(release_id: str, session: DbSession, identity: CurrentUser) -> ReleaseOut:
    release = await load_release(session, release_id)
    role = await require_project_read(session, release.project, identity)
    # T157:未發布(草稿 / 待審)只給 maintainer 以上與管理員看。🔴 原本只擋「草稿且非成員」,
    # 非成員因此讀得到**待審**版本。404 不是 403:403 等於承認這個版本存在。
    if release.status is not ReleaseStatus.published and not may_see_unpublished(role, identity.user):
        raise problems.not_found("找不到該版本")
    return ReleaseOut.model_validate(release)


@router.patch("/releases/{release_id}", response_model=ReleaseOut, summary="修改版本說明")
async def update_release(
    release_id: str, payload: ReleaseUpdate, session: DbSession, identity: CurrentUser
) -> ReleaseOut:
    release = await load_release(session, release_id)
    await require_project_role(session, release.project, identity, ProjectRole.maintainer)
    if payload.notes is not None:
        # T189(T151 的安全前置):🔴 **待審中不能改說明**。管理員審的是「檔案 + 說明」;
        # 送審後說明還能換,核准的就不是他看過的那一份 —— 與 T154 同一種繞過,只是換成說明。
        # 以列鎖讀狀態(與送審鎖同一列),避免與送審交錯。
        # ⚠ 已發布依 Q1-B 仍可改;「已編輯於」與稽核留改前全文屬 T151 本體。
        current = (
            await session.execute(
                select(Release.status).where(Release.id == release.id).with_for_update()
            )
        ).scalar_one_or_none()
        if current is ReleaseStatus.pending_review:
            raise problems.conflict("待審中的版本不能修改說明;請先請管理員退回。")
        release.notes = payload.notes
    await session.commit()
    await session.refresh(release)
    return ReleaseOut.model_validate(release)


# T65:發布的三類齊備規則(Benny 2026-07-31 裁示)。
# 每一版必須是「可用的交付」:更新文件、執行檔、原始碼包各至少一個——
# 缺任何一類的版本對使用者都是半成品(有檔沒文件、有文件沒程式)。
#
# T86:同一份資料現在有兩個用途——「還缺什麼」那句話,以及上傳頁的三格卡片。
# 合成一個結構而不是兩張表:分成兩份的話,哪天加一類就會出現「卡片有、缺項沒有」
# 這種只在特定情境才看得出來的不一致。
# 🔴 **順序有意義**:卡片與缺項訊息都照這裡的順序,兩處念起來才一樣
#    (Benny 2026-08-05 指定:說明 → 程式碼 → 執行檔)。
@dataclass(frozen=True)
class RequiredKind:
    """一個必備類別:技術值 + 缺項訊息用的長標籤 + 卡片用的短標題與說明。"""

    kind: ArtifactKind
    label: str
    title: str
    hint: str


REQUIRED_KINDS: tuple[RequiredKind, ...] = (
    RequiredKind(ArtifactKind.doc, "更新文件(doc)", "說明", "使用說明、更新內容(PDF / Markdown / 文字檔 / zip · 7z)"),
    RequiredKind(ArtifactKind.source, "原始碼包(source)", "程式碼", "原始碼壓縮檔(zip / tar.gz)"),
    RequiredKind(ArtifactKind.binary, "執行檔(binary)", "執行檔", "可以直接跑的檔案或安裝包"),
)


def missing_required_kinds(release: Release) -> list[str]:
    """回傳缺少的類別中文標籤(依 `REQUIRED_KINDS` 的固定順序);齊了回空 list。

    只算 upload_status=ready 的檔案——上傳到一半的不算數。
    API 與網頁共用這一條,規則只存在一份。
    """
    present = {a.kind for a in release.artifacts if a.upload_status is UploadStatus.ready}
    return [item.label for item in REQUIRED_KINDS if item.kind not in present]


@router.post("/releases/{release_id}/publish", response_model=ReleaseOut, summary="發布版本")
async def publish_release(
    release_id: str,
    request: Request,
    background: BackgroundTasks,
    session: DbSession,
    identity: CurrentUser,
) -> ReleaseOut:
    release = await load_release(session, release_id)
    await require_project_role(session, release.project, identity, ProjectRole.maintainer)

    if release.status is not ReleaseStatus.draft:
        # 冪等:已送審 / 已發布的版本再按一次不算錯,回現況。
        # T154(#34):原本只有 published 走這裡,**待審中**再送一次會重跑送審、多寫一筆稽核。
        return ReleaseOut.model_validate(release)
    ready = [a for a in release.artifacts if a.upload_status is UploadStatus.ready]
    if not ready:
        raise problems.unprocessable(
            "empty-release", "版本沒有檔案", "至少要有一個上傳完成的檔案才能發布。"
        )
    missing = missing_required_kinds(release)
    if missing:
        raise problems.unprocessable(
            "release-missing-kinds",
            "發布內容不齊",
            "每一版發布必須包含:更新文件(doc)、執行檔(binary)、原始碼包(source)"
            f"各至少一個;目前缺:{'、'.join(missing)}。",
        )

    try:
        submitted = await submit_for_review(session, release, identity.user.id)
    except UploadsInProgress as exc:
        raise problems.unprocessable("upload-in-progress", "仍有檔案上傳中", str(exc)) from None
    if submitted:
        # T177:通知管理員有版本待審(網頁表單那條路徑在 web.py 同樣呼叫)。
        await notify.release_submitted(request, session, background, release, identity.user.id)
    return ReleaseOut.model_validate(release)


# T154:「上傳中」的檔案列多久以內算真的還在傳。超過的視為中斷殘骸(容器重啟、網路斷線),
# 不擋送審 —— 否則一次中斷的上傳會讓版本**永遠**送不出去,而畫面上沒有任何入口能清掉它。
# 就算殘骸之後「復活」收尾,上傳收尾閘(artifacts.upload_artifact)也會因版本已非草稿而作廢它。
UPLOAD_IN_PROGRESS_WINDOW = timedelta(hours=6)


class UploadsInProgress(Exception):
    """送審時仍有檔案在上傳中(T154)。訊息是給使用者看的中文。"""


def _aware(value: datetime) -> datetime:
    """SQLite 讀回來的時間沒有時區;本專案一律存 UTC,補上即可比較。"""
    return value if value.tzinfo else value.replace(tzinfo=UTC)


async def submit_for_review(session, release: Release, actor_id) -> bool:
    """把一個已驗證過(有檔、三類齊備)的草稿送審:狀態轉 `pending_review` 並留稽核。

    參數:session、release(呼叫端已驗證可送審)、actor_id 送審者的 user id。
    回傳:True = 這次真的送出;False = 版本已不是草稿(別的請求先送了),什麼都沒做。
    副作用:改寫 `status`、清空 `review_note` 與上次審核人 / 時間、寫一筆 `release.publish` 稽核、commit。
    例外:`UploadsInProgress` —— 仍有檔案在上傳中(呼叫端轉成 422 或帶錯誤回上傳頁)。

    🔴 T154:先以**列鎖**重讀狀態、再查有沒有上傳中的檔案。上傳收尾那一側鎖的是同一列
    (`artifacts.upload_artifact`),兩邊因此不可能交錯:要嘛檔案先收完、送審看得到它;
    要嘛送審先成立、收尾看到「已非草稿」而作廢。

    🔴 **API 與網頁表單共用這一份**(T148)。T123 只改了 API 那條路徑,網頁的
    `publish_release_form` 仍直接把版本設成 `published` —— 一般使用者從網頁按發布
    就繞過了管理員審核,也不留稽核。狀態轉移只存在一份,第二條路徑才不會再漏改。
    """
    current = (
        await session.execute(
            select(Release.status).where(Release.id == release.id).with_for_update()
        )
    ).scalar_one_or_none()
    # ⚠ 兩條提早離開的路**不呼叫 rollback()**:rollback 會讓已載入的物件全部過期,
    # 呼叫端接著讀 `release` 就會在 async 下觸發延遲載入(MissingGreenlet)。
    # 這裡只讀過、鎖過,沒有寫入;交易與鎖在請求結束、session 關閉時一併釋放。
    if current is not ReleaseStatus.draft:
        return False
    cutoff = datetime.now(UTC) - UPLOAD_IN_PROGRESS_WINDOW
    started = (
        await session.execute(
            select(Artifact.created_at).where(
                Artifact.release_id == release.id,
                Artifact.upload_status == UploadStatus.pending,
            )
        )
    ).scalars().all()
    if any(_aware(t) >= cutoff for t in started if t is not None):
        raise UploadsInProgress("仍有檔案上傳中,請等上傳完成後再送審。")

    # T123:作者按「發布」= **送審**,不是直接上架。
    # 🔴 `published_at` 刻意留到核准當下才寫——它是「何時變成可下載」,
    # `latest_published_release()` 依它排序,語意不能因為多了一道審核而漂移。
    release.status = ReleaseStatus.pending_review
    release.review_note = ""  # 重送時清掉上一次的退回理由,否則畫面會顯示已經處理過的舊話
    # T154(#35):退回後重送,上一次的審核人 / 時間也要清掉 —— 留著的話待審清單會顯示
    # 「已由某某審核」,而這一份其實還沒有人看過。
    release.reviewed_by_id = None
    release.reviewed_at = None
    record(
        session,
        action=AuditAction.release_publish,
        actor_id=actor_id,
        target_type="release",
        target_id=release.id,
        target_label=f"{release.project.slug}:{release.version}",
    )
    # 筆數在 commit 前算:commit 之後物件屬性會過期,async 下再讀關聯會觸發延遲載入。
    ready = sum(1 for a in release.artifacts if a.upload_status is UploadStatus.ready)
    await session.commit()
    await session.refresh(release)
    log.info("送出審核", extra={"release_id": str(release.id), "artifacts": ready})
    return True


@router.post("/releases/{release_id}/approve", response_model=ReleaseOut, summary="核准版本")
async def approve_release(
    release_id: str,
    request: Request,
    background: BackgroundTasks,
    session: DbSession,
    identity: AdminUser,
) -> ReleaseOut:
    """核准一個待審版本,使其正式可下載。

    參數:release_id。回傳:更新後的版本。副作用:改寫狀態與 `published_at`、留稽核。

    🔴 **只有平台管理員能審**(`AdminUser`)。專案 maintainer 能送審,但不能核准
    自己的東西——否則審核只是多按一個鈕。

    ⚠️ 已知取捨:管理員可以核准**自己**發布的版本。本系統的管理員是平台維運者
    而非外部稽核;禁止自審會讓「只有一位管理員」的情境完全動不了,而那正是現況。
    """
    release = await load_release(session, release_id)
    if release.status is ReleaseStatus.published:
        return ReleaseOut.model_validate(release)  # 冪等:重複核准不算錯
    if release.status is not ReleaseStatus.pending_review:
        raise problems.conflict("只有待審中的版本可以核准。")

    release.status = ReleaseStatus.published
    release.published_at = datetime.now(UTC)
    release.reviewed_by_id = identity.user.id
    release.reviewed_at = datetime.now(UTC)
    release.review_note = ""
    record(
        session,
        action=AuditAction.release_approve,
        actor_id=identity.user.id,
        target_type="release",
        target_id=release.id,
        target_label=f"{release.project.slug}:{release.version}",
    )
    await session.commit()
    await session.refresh(release)
    log.info("核准版本", extra={"release_id": str(release.id)})
    # T177:通知送審者(網頁「核准」按鈕也走這裡,兩條路徑同一份)。
    await notify.release_decided(request, session, background, release, identity.user.id, approved=True)
    return ReleaseOut.model_validate(release)


@router.post("/releases/{release_id}/reject", response_model=ReleaseOut, summary="退回版本")
async def reject_release(
    release_id: str,
    payload: ReleaseReject,
    request: Request,
    background: BackgroundTasks,
    session: DbSession,
    identity: AdminUser,
) -> ReleaseOut:
    """退回一個待審版本,並附上理由。

    參數:release_id、payload.note 退回理由(必填)。
    回傳:更新後的版本。副作用:改寫狀態與 `review_note`、留稽核。

    🔴 **理由必填**(schema 層已擋空字串與純空白)。沒有理由的退回,作者只能猜,
    然後重傳一次一模一樣的東西——理由欄位不是裝飾,是這個流程能不能運轉的關鍵。

    退回後回到 `draft` 而不是留在待審:作者要能改,而 `draft` 正是「可以改」的狀態。
    """
    release = await load_release(session, release_id)
    if release.status is not ReleaseStatus.pending_review:
        raise problems.conflict("只有待審中的版本可以退回。")

    release.status = ReleaseStatus.draft
    release.review_note = payload.note.strip()
    release.reviewed_by_id = identity.user.id
    release.reviewed_at = datetime.now(UTC)
    record(
        session,
        action=AuditAction.release_reject,
        actor_id=identity.user.id,
        target_type="release",
        target_id=release.id,
        target_label=f"{release.project.slug}:{release.version}",
    )
    await session.commit()
    await session.refresh(release)
    # 🔴 log 不記理由:那是使用者寫的自由文字,可能夾帶任何東西。
    log.info("退回版本", extra={"release_id": str(release.id)})
    # T177:通知送審者(🔴 不附退回理由全文,見 notify.py)。
    await notify.release_decided(request, session, background, release, identity.user.id, approved=False)
    return ReleaseOut.model_validate(release)


@router.delete(
    "/releases/{release_id}", status_code=status.HTTP_204_NO_CONTENT, summary="刪除版本"
)
async def delete_release(
    release_id: str,
    request: Request,
    session: DbSession,
    identity: CurrentUser,
    confirm_version: Annotated[str, Query(max_length=64)] = "",
) -> Response:
    """刪除一個版本(API)。權限依版本狀態分級(T161,見 `RELEASE_DELETE_MIN_ROLE`)。

    參數:release_id;`confirm_version`(query)—— **已發布**的版本必須帶,且與版本號相同。
    回傳:204;已發布而確認不符回 422 `confirm-version-mismatch`。副作用:見 `delete_release_core`。
    ⚠ T161 起 maintainer 可以刪**草稿**(原本一律要 owner);待審 / 已發布仍要 owner 或平台管理員。
    ⚠ T161 起刪**已發布**版本要帶 `confirm_version`(原本 owner 送一個空的 DELETE 就刪掉)——
    規則是 API 與網頁同一套,原本這一步只做在網頁上(獨立審查抓到)。
    """
    release = await load_release(session, release_id)
    await require_project_role(
        session, release.project, identity, RELEASE_DELETE_MIN_ROLE[release.status]
    )
    if not delete_confirmation_ok(release, confirm_version):
        raise problems.unprocessable(
            "confirm-version-mismatch",
            "版本號確認不符",
            f"刪除已發布的版本須帶 confirm_version,且與版本號完全相同(應為「{release.version}」)。",
        )
    await delete_release_core(session, request.app.state.storage, release, identity.user.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def delete_confirmation_ok(release: Release, confirm_version: str) -> bool:
    """刪除前的確認是否通過:**已發布**的版本要(去掉前後空白後)逐字等於版本號,其他狀態不需要。

    參數:release、confirm_version 使用者輸入的確認值。回傳:是否放行。副作用:無。

    🔴 API 與網頁共用這一條(T161 審查補強):原本只寫在網頁表單裡,API 沒有這一步。
    已發布要停一下:別人可能已經下載或引用了這一版的連結;草稿與待審只影響作者與管理員。
    """
    return release.status is not ReleaseStatus.published or confirm_version.strip() == release.version


async def delete_release_core(session, storage, release: Release, actor_id) -> None:
    """刪除一個版本:物件、資料列(檔案隨 CASCADE)、回扣專案容量、留 `release.delete` 稽核。

    參數:session、storage、release(呼叫端已完成權限判斷)、actor_id 操作者 user id。
    副作用:刪除物件儲存 `projects/<專案>/releases/<版本>/` 前綴、刪資料列、改 `total_bytes`、commit。

    🔴 **API 與網頁共用這一份**(T161):刪物件、回扣容量、稽核只有一條路,
    與 T148 的 `submit_for_review` 同一個理由 —— 第二條路徑最容易漏改。

    ⚠ 順序維持「先刪物件、再刪資料列」(與後台刪專案相同):反過來的話物件刪除失敗
    會留下**沒有任何資料列指向的孤兒**,而找孤兒的清理工具(T162)還不存在。
    ⚠ 物件是**逐一**刪除的(T147),刪到一半失敗時前面幾個物件已經不在,例外往上拋、
    資料列與容量都沒動(沒有 commit)—— 也就是「部分檔案已刪、版本還在」。
    再呼叫一次會刪掉剩下的物件並完成刪除,所以呼叫端應該告訴使用者「請再按一次」,不是給 500。
    """
    project = release.project
    # 刪除前先取:delete 之後這些屬性就過期了,而它們正是稽核唯一有價值的部分。
    release_id_value, label = release.id, f"{project.slug}:{release.version}"
    freed = sum(a.size_bytes for a in release.artifacts if a.upload_status is UploadStatus.ready)
    await storage.delete_prefix(f"projects/{project.id}/releases/{release.id}/")
    await session.delete(release)
    project.total_bytes = max(0, project.total_bytes - freed)
    record(
        session,
        action=AuditAction.release_delete,
        actor_id=actor_id,
        target_type="release",
        target_id=release_id_value,
        target_label=label,
    )
    await session.commit()
