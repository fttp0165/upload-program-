"""T195:users 加「單位代碼快取」欄位。

Revision ID: 0015_org_units_cache
Revises: 0014_source_requires_approval

🟡 加欄位,nullable,**不 UPDATE 任何列**。既有帳號在下次登入前為 NULL,
畫面寫「(無單位資料)」。

可回滾且**沒有資料遺失的代價**:這是登入時從 token 抄來的快取,
down 之後再 up,下一次登入就重建回來。
"""

import sqlalchemy as sa

from alembic import op

revision = "0015_org_units_cache"
down_revision = "0014_source_requires_approval"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("org_units_cache", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "org_units_cache")
