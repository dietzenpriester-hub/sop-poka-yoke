"""修复 SQLite 旧迁移中的 now() 默认值，保留已有学习任务和模板。"""

import sqlalchemy as sa
from alembic import op

revision = "20261228_02"
down_revision = "20261228_01"
branch_labels = None
depends_on = None


def _timestamps(default: str) -> None:
    if op.get_bind().dialect.name != "sqlite":
        return
    for table, columns in (("learning_task", ("created_at",)), ("sop_template", ("created_at", "updated_at"))):
        with op.batch_alter_table(table) as batch:
            for column in columns:
                batch.alter_column(column, existing_type=sa.DateTime(timezone=True), server_default=sa.text(default))


def upgrade() -> None:
    _timestamps("CURRENT_TIMESTAMP")


def downgrade() -> None:
    _timestamps("now()")
