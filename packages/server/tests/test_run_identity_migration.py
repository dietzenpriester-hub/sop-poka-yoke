"""本地临时库验证迁移保留历史记录，不伪造运行身份。"""
import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
import sqlalchemy as sa


def test_migration_preserves_old_rows_and_quarantines_without_backfill():
    path = Path(__file__).resolve().parents[1] / 'alembic/versions/20261106_01_run_identity.py'
    spec = importlib.util.spec_from_file_location('run_identity_migration', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    engine = sa.create_engine('sqlite:///:memory:')
    with engine.begin() as conn:
        conn.execute(sa.text('CREATE TABLE sop_template (id INTEGER PRIMARY KEY, steps JSON)'))
        conn.execute(sa.text('CREATE TABLE work_order (id INTEGER PRIMARY KEY, sn VARCHAR(100))'))
        conn.execute(sa.text('CREATE TABLE step_record (id INTEGER PRIMARY KEY, workorder_id INTEGER)'))
        conn.execute(sa.text("INSERT INTO work_order VALUES (1, 'OLD-SN')"))
        conn.execute(sa.text('INSERT INTO step_record VALUES (1, 1)'))
        with Operations.context(MigrationContext.configure(conn)):
            module.upgrade()
        old = conn.execute(sa.text('SELECT sn, run_id, template_snapshot FROM work_order')).one()
        assert tuple(old) == ('OLD-SN', None, None)
        assert conn.execute(sa.text('SELECT count(*) FROM step_record')).scalar_one() == 1
        assert 'edge_event_quarantine' in sa.inspect(conn).get_table_names()
    engine.dispose()
