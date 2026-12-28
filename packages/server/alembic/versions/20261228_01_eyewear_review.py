"""隔离眼镜旁路证据；正式完工未评分时不再由数据库填充零分。"""

from alembic import op
import sqlalchemy as sa

revision = "20261228_01"
down_revision = "20261107_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "eyewear_review",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("fingerprint", sa.String(64), nullable=False, unique=True),
        sa.Column("station_code", sa.String(128), nullable=False),
        sa.Column("result", sa.String(12), nullable=False),
        sa.Column("summary", sa.JSON(), nullable=False),
        sa.Column("frames", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_eyewear_review_station_code", "eyewear_review", ["station_code"])
    with op.batch_alter_table("completion_check") as batch:
        batch.alter_column("similarity_score", existing_type=sa.Float(), server_default=None)


def downgrade() -> None:
    with op.batch_alter_table("completion_check") as batch:
        batch.alter_column("similarity_score", existing_type=sa.Float(), server_default=sa.text("0.0"))
    op.drop_table("eyewear_review")
