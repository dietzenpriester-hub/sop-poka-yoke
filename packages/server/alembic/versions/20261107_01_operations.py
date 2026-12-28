"""质量运营：特批、出站、模型针、难例、标定、报警搁置和工位范围。"""

from alembic import op
import sqlalchemy as sa

revision = "20261107_01"
down_revision = "20261106_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("user_account", sa.Column("station_scope", sa.JSON(), nullable=True))
    op.add_column(
        "station",
        sa.Column("calibration_required", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    with op.batch_alter_table("alert_event") as batch:
        batch.add_column(sa.Column("acknowledged_by", sa.String(64), nullable=True))
        batch.add_column(sa.Column("shelved_until", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("priority", sa.String(16), nullable=True))
    op.create_table(
        "deviation_approval",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("workorder_id", sa.Integer(), sa.ForeignKey("work_order.id"), nullable=False),
        sa.Column("run_id", sa.String(36), nullable=False),
        sa.Column("reason_code", sa.String(64), nullable=False),
        sa.Column("reason_text", sa.Text(), nullable=True),
        sa.Column("requested_by", sa.Integer(), nullable=False),
        sa.Column("approved_by", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("executed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_deviation_approval_run_id", "deviation_approval", ["run_id"])
    op.create_table(
        "integration_outbox",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("aggregate_type", sa.String(32), nullable=False),
        sa.Column("aggregate_id", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(32), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_integration_outbox_aggregate_id", "integration_outbox", ["aggregate_id"])
    op.create_table(
        "station_model_pin",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("station_id", sa.Integer(), sa.ForeignKey("station.id"), nullable=False, unique=True),
        sa.Column("model_key", sa.String(64), nullable=False),
        sa.Column("version", sa.String(64), nullable=False),
        sa.Column("mode", sa.String(16), nullable=False),
        sa.Column("eval_passed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_table(
        "hard_example",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("station_code", sa.String(128), nullable=False),
        sa.Column("run_id", sa.String(64), nullable=True),
        sa.Column("reason", sa.String(512), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("learning_task_id", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_hard_example_station_code", "hard_example", ["station_code"])
    op.create_table(
        "camera_calibration",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("station_id", sa.Integer(), sa.ForeignKey("station.id"), nullable=False),
        sa.Column("revision", sa.String(64), nullable=False),
        sa.Column("intrinsics", sa.JSON(), nullable=False),
        sa.Column("pose", sa.JSON(), nullable=False),
        sa.Column("roi_version", sa.String(64), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_camera_calibration_station_id", "camera_calibration", ["station_id"])


def downgrade() -> None:
    raise RuntimeError("质量运营记录不支持自动删除回退；请先保全数据库")
