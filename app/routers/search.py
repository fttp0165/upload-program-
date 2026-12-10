"""跨專案搜尋與標籤瀏覽。"""

from typing import Annotated

from fastapi import APIRouter, Query, Request
from sqlalchemy import func, or_, select

from ..models import Project, ProjectTag
from ..queries import visible_projects_condition
from ..schemas import ProjectPage, TagCount, TagPage
from ..security import CurrentUser, DbSession, business_units, project_out

router = APIRouter(prefix="/v1", tags=["search"])


def _visible_condition(identity: CurrentUser):
    """當事人看得到哪些專案。admin 全部看得到,回傳 None 表示不必過濾。

    T199:改為直接用 `queries.visible_projects_condition` —— 原本這裡自己抄了一份
    (只有 internal / 成員兩個分支),加上「限營運處」之後兩份就會分岔,
    而分岔的後果是搜尋與首頁看到的專案不一樣。
    """
    return visible_projects_condition(identity.user, business_units(identity.claims))


@router.get("/search", response_model=ProjectPage, summary="搜尋專案")
async def search(
    request: Request,
    session: DbSession,
    identity: CurrentUser,
    q: Annotated[str, Query(min_length=1, max_length=128)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ProjectPage:
    pattern = f"%{q.strip()}%"
    keyword = or_(
        Project.name.ilike(pattern),
        Project.slug.ilike(pattern),
        Project.summary.ilike(pattern),
    )
    conditions = [keyword]
    if (visible := _visible_condition(identity)) is not None:
        conditions.append(visible)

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

    settings = request.app.state.settings
    items = [await project_out(session, project, identity, settings) for project in rows]
    return ProjectPage(total=total, limit=limit, offset=offset, items=items)


@router.get("/tags", response_model=TagPage, summary="列出標籤與使用計數")
async def list_tags(session: DbSession, identity: CurrentUser) -> TagPage:
    """列出標籤與各自的專案數(F42),供前端做標籤篩選。

    🔴 只計算**當事人看得到**的專案。private 專案的標籤若出現在非成員的清單裡,
    等於洩漏該專案存在——連標籤名稱本身都可能是機密。
    """
    conditions = []
    if (visible := _visible_condition(identity)) is not None:
        conditions.append(visible)

    stmt = (
        select(ProjectTag.tag, func.count(ProjectTag.project_id).label("n"))
        .join(Project, Project.id == ProjectTag.project_id)
        .where(*conditions)
        .group_by(ProjectTag.tag)
        .order_by(func.count(ProjectTag.project_id).desc(), ProjectTag.tag)
    )
    rows = (await session.execute(stmt)).all()
    return TagPage(items=[TagCount(tag=tag, project_count=n) for tag, n in rows])
