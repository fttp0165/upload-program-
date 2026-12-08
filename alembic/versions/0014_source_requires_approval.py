"""T178:projects 加「程式碼下載是否需要申請」欄位。

Revision ID: 0014_source_requires_approval
Revises: 0013_source_access

🟡 加欄位。`NOT NULL DEFAULT true` —— 既有專案一律「需要申請」,
也就是 T142 上線以來的行為,**逐字不變**,不需要任何 UPDATE。

🔴 **可回滾,但會失去作者的決定**:down 之後被設成「不需申請」的專案
全部回到需要申請(比較嚴,不會外洩;但作者會發現設定不見了)。退版前先記錄:

    SELECT slug FROM projects WHERE source_requires_approval = false;

⚠ 這句寫在這裡而不只寫在計畫書裡,是因為**執行 downgrade 的人讀的是這個檔案**。
"""

import sqlalchemy as sa

from alembic import op

revision = "0014_source_requires_approval"
down_revision = "0013_source_access"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # server_default 讓既有列在 ALTER 當下就有值;NOT NULL 才加得上去。
    op.add_column(
        "projects",
        sa.Column(
            "source_requires_approval",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
    )


def downgrade() -> None:
    op.drop_column("projects", "source_requires_approval")
