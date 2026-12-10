"""跨 API 與網頁共用的查詢(T41)。

🔴 為什麼要有這個模組:專案列表的**可見性規則**(internal 全站可見、private 只有成員
與 owner、admin 全部看得到)若在 API 與網頁各寫一份,兩份遲早會分岔,
而分岔的後果是 **private 專案外洩**。

這與 T35(下載回應)、T37(下載計數)、T47(錯誤協商)是同一個模式:
**同一件事只能有一條路。**
"""

from sqlalchemy import exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from .models import (
    Artifact,
    ArtifactKind,
    Project,
    ProjectMember,
    ProjectOrgScope,
    ProjectTag,
    Release,
    ReleaseStatus,
    UploadStatus,
    User,
    Visibility,
)
from .schemas import normalise_tag


def visible_projects_condition(user: User, units: frozenset[str] = frozenset()):
    """當事人看得到哪些專案;admin 回 None 表示不必過濾。

    參數:user、units 當次 token 的營運處(`security.business_units(claims)`,T199)。
    回傳:SQLAlchemy 條件或 None。副作用:無。

    🔴 T199:`units` 一律來自**當次 token**,不得從 `org_units_cache` 組(契約 v4.26 條件一)。
    與 `security.require_project_read` 是同一條規則的清單版 —— 改一邊要改另一邊。
    """
    if user.is_admin:
        return None
    org_branch = (
        (Project.visibility == Visibility.org)
        & Project.id.in_(
            select(ProjectOrgScope.project_id).where(ProjectOrgScope.unit.in_(sorted(units)))
        )
        if units
        else None
    )
    return or_(
        Project.visibility == Visibility.internal,
        *([org_branch] if org_branch is not None else []),
        Project.owner_id == user.id,
        Project.id.in_(select(ProjectMember.project_id).where(ProjectMember.user_id == user.id)),
    )


def listed_condition():
    """「已上架」:至少一個 published 版本(T193)。與 `security.has_published_release` 同一個定義。"""
    return exists().where(
        Release.project_id == Project.id, Release.status == ReleaseStatus.published
    )


def _member_condition(user: User):
    """當事人是擁有者或成員。"""
    return or_(
        Project.owner_id == user.id,
        Project.id.in_(select(ProjectMember.project_id).where(ProjectMember.user_id == user.id)),
    )


async def count_unlisted(session: AsyncSession) -> int:
    """沒有任何已發布版本的專案數(給管理員的「未發布」分頁標籤)。副作用:唯讀。"""
    return int(
        (
            await session.execute(
                select(func.count()).select_from(Project).where(~listed_condition())
            )
        ).scalar_one()
    )


async def query_projects(
    session: AsyncSession,
    user: User,
    q: str | None = None,
    tag: str | None = None,
    limit: int = 20,
    offset: int = 0,
    view: str = "listed",
    units: frozenset[str] = frozenset(),
) -> tuple[int, list[Project]]:
    """列出當事人看得到的專案(含關鍵字與標籤篩選、分頁)。

    參數:session、user 當事人、q 關鍵字(比對 name/slug/summary)、
    tag 標籤(會先正規化)、limit/offset 分頁、
    view —— `listed`(預設)或 `unpublished`(**只對平台管理員有效**,其他人一律當 listed)。
    回傳:`(符合條件的總數, 本頁的 Project 清單)`。副作用:無(唯讀)。

    T193(Benny 2026-12-09):🔴 **沒有已發布版本的專案不對一般使用者顯示**。
    - 一般使用者:看得到的(可見性)且(已上架 **或** 自己是成員)—— 作者要找得到自己剛建的專案。
    - 平台管理員:`listed` = 已上架 + 自己是成員的;`unpublished` = 全部未上架的。
    直接開專案頁的 404 在 `security.require_project_read`,與這裡同一個「已上架」定義。
    """
    conditions = []
    if (visible := visible_projects_condition(user, units)) is not None:
        conditions.append(visible)
    if user.is_admin and view == "unpublished":
        conditions.append(~listed_condition())
    else:
        conditions.append(or_(listed_condition(), _member_condition(user)))

    if q:
        pattern = f"%{q.strip()}%"
        conditions.append(
            or_(
                Project.name.ilike(pattern),
                Project.slug.ilike(pattern),
                Project.summary.ilike(pattern),
            )
        )

    if tag:
        # 查詢字串同樣要正規化,否則 `?tag=PYTHON` 會查不到存成 `python` 的標籤。
        # 這裡不驗長度/空白(那是寫入端的事),只求比對得上;正規化失敗就當作查不到。
        try:
            wanted = normalise_tag(tag)
        except ValueError:
            wanted = None
        conditions.append(
            Project.id.in_(select(ProjectTag.project_id).where(ProjectTag.tag == wanted))
        )

    total = (
        await session.execute(select(func.count()).select_from(Project).where(*conditions))
    ).scalar_one()
    rows = (
        await session.execute(
            select(Project)
            .where(*conditions)
            .order_by(Project.updated_at.desc())
            .limit(limit)
            .offset(offset)
        )
    ).scalars().all()
    return total, list(rows)


async def query_releases(
    session: AsyncSession,
    project: Project,
    *,
    include_drafts: bool,
    limit: int = 20,
    offset: int = 0,
) -> tuple[int, list[Release]]:
    """列出專案的版本(含分頁),API 與網頁共用。

    🐛 **排序用 `published_at` 而非 `created_at`**(T43 修正的既有缺陷)。
    `latest_published_release()` 從 T35 起就是用 `published_at`,但這支列表原本用
    `created_at`——先建的版本可能後發布,於是**列表第一筆與 `/latest` 會指向不同版本**,
    而且兩邊都不會報錯。使用者在歷史頁看到最上面是 v9,點 latest 卻拿到 v10。

    draft 的 `published_at` 是 NULL,排在最前面(NULLS FIRST):
    那是作者正在做的東西,對看得到它的人最相關。

    參數:session、project、include_drafts 是否含 draft(非成員一律 False)、limit/offset。
    回傳:`(總數, 本頁的 Release 清單)`。副作用:無(唯讀)。
    """
    conditions = [Release.project_id == project.id]
    if not include_drafts:
        # draft 是作者的工作區,不是給別人看的。
        conditions.append(Release.status == ReleaseStatus.published)

    total = (
        await session.execute(select(func.count()).select_from(Release).where(*conditions))
    ).scalar_one()
    rows = (
        await session.execute(
            select(Release)
            .options(selectinload(Release.artifacts))
            .where(*conditions)
            .order_by(Release.published_at.desc().nullsfirst(), Release.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
    ).scalars().all()
    return total, list(rows)


# --- T106:檢視面只顯示上傳成功的檔案 ---------------------------------------


# T180:檔案顯示順序 —— 執行檔 → 說明 → 程式碼(Benny 2026-12-08 指示)。
# 🔴 理由:大多數人點進專案是要「拿來用」,執行檔排第一個就不必往下找;
#    程式碼是少數人(要接手維護的)才要的,而且非成員還要申請(T142),放最後。
#    原本依檔名排序,哪一類排前面全看檔名的第一個字,同一個專案每版都可能不一樣。
_KIND_ORDER = {ArtifactKind.binary: 0, ArtifactKind.doc: 1, ArtifactKind.source: 2}


def artifact_sort_key(artifact: Artifact) -> tuple[int, str]:
    """檔案的排序鍵:先依類別(執行檔 → 說明 → 程式碼),同類再依檔名。

    參數:artifact(只讀 `kind` 與 `filename`)。回傳:可比較的 tuple。副作用:無。
    ⚠ 未知類別排最後(不拋錯):多一種類別時畫面照樣能開,只是那一類暫時墊底。
    """
    return (_KIND_ORDER.get(artifact.kind, len(_KIND_ORDER)), artifact.filename)


def ready_artifacts(release: Release | None) -> list[Artifact]:
    """回傳這一版**上傳成功**的檔案,依 `artifact_sort_key` 排序(T180 起不再只看檔名)。

    參數:release(可為 None,例如專案還沒有任何已發布版本)。
    回傳:`upload_status is ready` 的 Artifact 清單。副作用:無(純函式,不查 DB)。

    🔴 為什麼要有這個函式,而不是在三個模板各寫一次過濾:
    下載端點、三類齊備、配額計算**早就**只認 `ready`,只有網頁清單沒有 ——
    於是畫面出現一個按下去會 404 的下載按鈕(Benny 2026-08-31 截圖回報:
    `dashboard.html  binary · 0 bytes`)。**畫面在承諾一件伺服器已經拒絕的事**,
    而使用者會以為是自己的網路壞掉。

    過濾條件寫成一份的理由與本模組開頭同一個:同一件事只能有一條路。
    三份各寫一次的話,分岔的方向是「某一頁又開始顯示壞掉的檔案」。

    ⚠ **上傳頁刻意不使用本函式**:那是擁有者的作業面,他必須看得到
    「這個檔沒傳成功」才知道要重傳;藏起來會讓殘留列變成沒有入口的幽靈。
    """
    if release is None:
        return []
    return sorted(
        (a for a in release.artifacts if a.upload_status is UploadStatus.ready),
        key=artifact_sort_key,
    )
