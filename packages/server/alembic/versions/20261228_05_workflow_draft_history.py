"""草稿保留历史修订，不接入生产放行。"""

import sqlalchemy as sa
from alembic import op

revision = "20261228_05"
down_revision = "20261228_04"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "workflow_draft",
        sa.Column("history", sa.JSON(), nullable=False, server_default=sa.text("'[]'")),
    )


def downgrade() -> None:
    op.drop_column("workflow_draft", "history")
