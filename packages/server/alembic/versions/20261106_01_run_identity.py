"""冻结运行身份和 SOP 快照，保留无法归属的边缘消息。

旧工单不回填快照或运行身份；禁止把当前模板伪装成历史判定依据。
"""

from alembic import op
import sqlalchemy as sa

revision = "20261106_01"
down_revision = "de8bdeced191"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("sop_template", sa.Column("release_policy", sa.JSON(), nullable=True))
    with op.batch_alter_table("work_order") as batch:
        batch.add_column(sa.Column("run_id", sa.String(36), nullable=True))
        batch.add_column(sa.Column("station_code", sa.String(128), nullable=True))
        batch.add_column(sa.Column("template_revision", sa.String(64), nullable=True))
        batch.add_column(sa.Column("template_snapshot", sa.JSON(), nullable=True))
        batch.create_unique_constraint("uq_work_order_run_id", ["run_id"])
    with op.batch_alter_table("step_record") as batch:
        batch.add_column(sa.Column("event_id", sa.String(128), nullable=True))
        batch.create_unique_constraint("uq_step_record_event_id", ["event_id"])
    op.create_table(
        "edge_event_quarantine",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("station_code", sa.String(128), nullable=False),
        sa.Column("event_kind", sa.String(32), nullable=False),
        sa.Column("event_id", sa.String(128), nullable=True),
        sa.Column("reason", sa.String(512), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_edge_event_quarantine_event_id", "edge_event_quarantine", ["event_id"])


def downgrade() -> None:
    # 不静默丢弃运行身份和待核对证据；回退应先停止新任务并另行保全数据。
    raise RuntimeError("此迁移含质量追溯证据，不支持自动删除字段回退；请先保全数据并制定恢复方案")
