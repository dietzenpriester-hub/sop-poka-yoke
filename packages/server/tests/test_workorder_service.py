"""工单运行身份、版本冻结及完工门禁回归。"""
import pytest
from pydantic import ValidationError
from sqlalchemy import select

from src.models.sop import SOPTemplate
from src.models.workorder import StepRecord
from src.schemas.workorder import WorkOrderCreate
from src.services.workorder_service import WorkOrderService as Service


async def test_create_binds_snapshot_and_unique_run(db_session, run_factory):
    first = await run_factory("SN-001")
    second = await run_factory("SN-001")
    assert first.run_id != second.run_id
    assert len(first.template_revision) == 64
    template = (await db_session.execute(select(SOPTemplate).where(SOPTemplate.id == first.sop_template_id))).scalar_one()
    template.steps = [{"name": "后来改动"}]
    await db_session.commit()
    assert first.template_snapshot["steps"][0]["name"] == "检查"


async def test_create_requires_station_and_template(db_session):
    with pytest.raises(ValueError, match="绑定"):
        await Service.create(db_session, WorkOrderCreate(sn="SN-UNBOUND"))


def test_create_cannot_directly_claim_done():
    with pytest.raises(ValidationError):
        WorkOrderCreate(sn="SN-DONE", status="done")


async def test_zero_steps_cannot_complete(db_session, run_factory):
    wo = await run_factory()
    with pytest.raises(ValueError, match="必做步骤"):
        await Service.complete(db_session, wo)
    assert wo.status == "running"


async def test_station_cannot_have_two_active_runs(db_session, run_factory):
    from src.models.station import Station
    first = await run_factory()
    station = await db_session.get(Station, first.station_id)
    with pytest.raises(ValueError, match="已有"):
        await run_factory("SN-SECOND", station=station)


async def test_create_blocks_missing_bom_policy(db_session, run_factory):
    with pytest.raises(ValueError, match="BOM"):
        await run_factory(policy={"material_check_required": True, "required_bom_items": [], "completion_check_required": True})


async def test_list_workorders_with_pagination(db_session, run_factory):
    for i in range(3):
        await run_factory(f"SN-P{i}")
    items, total = await Service.list_workorders(db_session, skip=0, limit=2)
    assert total == 3
    assert len(items) == 2


async def test_delete_workorder_with_steps_warns(db_session, run_factory):
    wo = await run_factory("SN-DEL")
    db_session.add(StepRecord(workorder_id=wo.id, step_index=0, step_name="检查", result="OK"))
    await db_session.commit()
    with pytest.raises(ValueError, match="步骤"):
        await Service.delete(db_session, wo)
