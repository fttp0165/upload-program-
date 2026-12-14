"""T204:users 加「稽核員」旗標。

Revision ID: 0017_user_is_auditor
Revises: 0016_project_org_scopes

🟡 加欄位。`NOT NULL DEFAULT false` —— 既有帳號一律不是稽核員,行為逐字不變,不需要 UPDATE。

可回滾;down 之後所有稽核員指派會消失,要重新指派。退版前先記錄:

    SELECT sub FROM users WHERE is_auditor;
"""

import sqlalchemy as sa

from alembic import op

revision = "0017_user_is_auditor"
down_revision = "0016_project_org_scopes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("is_auditor", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("users", "is_auditor")
