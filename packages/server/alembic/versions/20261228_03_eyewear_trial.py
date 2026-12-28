"""独立的工位验证报告，不关联生产模板与放行记录。"""

import sqlalchemy as sa
from alembic import op

revision = "20261228_03"
down_revision = "20261228_02"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "eyewear_trial",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("fingerprint", sa.String(64), unique=True, nullable=False),
        sa.Column("source_id", sa.String(64), nullable=False),
        sa.Column("summary", sa.JSON(), nullable=False),
        sa.Column("report", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def downgrade() -> None:
    op.drop_table("eyewear_trial")
