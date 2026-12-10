"""T199:專案「限營運處」開放清單。

Revision ID: 0016_project_org_scopes
Revises: 0015_org_units_cache

🟡 加表,不 UPDATE 既有列。`projects.visibility` 是 VARCHAR(`native_enum=False`),
新值 `org` 不必改型別。

🔴 downgrade 會先把 `visibility='org'` 的專案改成 `private`(**較嚴,不外洩**),再刪表 ——
舊版程式不認得 `org`,留著會讓那些專案整頁出錯。被改的專案要事後請擁有者重設。退版前先記錄:

    SELECT slug FROM projects WHERE visibility = 'org';
"""

import sqlalchemy as sa

from alembic import op

revision = "0016_project_org_scopes"
down_revision = "0015_org_units_cache"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 舊版 SQLAlchemy 的非原生 Enum 可能建過 CHECK(只准 internal/private);
    # 若存在就拿掉,否則寫入 'org' 會被資料庫擋下。只在 PostgreSQL 檢查(測試用 SQLite 不會有)。
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        for ck in sa.inspect(bind).get_check_constraints("projects"):
            if "visibility" in (ck.get("sqltext") or "") and ck.get("name"):
                op.drop_constraint(ck["name"], "projects", type_="check")
        # VARCHAR 長度若剛好是 8(internal)也裝得下 'org';不必改長度。

    op.create_table(
        "project_org_scopes",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "project_id",
            sa.Uuid(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("unit", sa.String(32), nullable=False),
        sa.UniqueConstraint("project_id", "unit", name="uq_project_org_scope"),
    )
    op.create_index("ix_project_org_scopes_project_id", "project_org_scopes", ["project_id"])
    op.create_index("ix_project_org_scopes_unit", "project_org_scopes", ["unit"])


def downgrade() -> None:
    op.execute("UPDATE projects SET visibility = 'private' WHERE visibility = 'org'")
    op.drop_index("ix_project_org_scopes_unit", table_name="project_org_scopes")
    op.drop_index("ix_project_org_scopes_project_id", table_name="project_org_scopes")
    op.drop_table("project_org_scopes")
