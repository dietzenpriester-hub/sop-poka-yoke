"""试点经真实内存库走人工、自动、最终门禁；不加载生产生命周期。"""

import base64
from copy import deepcopy
from uuid import uuid4

import cv2
import numpy as np
import pytest
from sqlalchemy import select

from src.models.operations import IntegrationOutbox
from src.models.station import Station
from src.schemas.sop import SOPCreate
from src.schemas.workorder import WorkOrderCreate
from src.services.edge_ingest_service import (
    acknowledge_pilot_start, ingest_completion_report, ingest_material_report, ingest_step_record,
)
from src.services.release_gate import evaluate_release
from src.services.sop_service import SOPService
from src.services.workorder_service import WorkOrderService


def template():
    image = cv2.imencode(".png", np.zeros((32, 32, 3), np.uint8))[1]
    return SOPCreate(name="试点", steps=[{"name": name} for name in "甲乙丙"], release_policy={
        "material_check_required": True, "required_bom_items": ["cup"], "completion_check_required": True,
        "pilot": {"mode": "strict_shadow", "items": ["在位", "治具空"],
                  "reference_b64": base64.b64encode(image).decode()},
    })


async def create(db):
    station = Station(name="隔离", edge_device_id="TEST")
    db.add(station)
    sop = await SOPService.create(db, template())
    data = WorkOrderCreate(sn="UNIT", station_id=station.id, sop_template_id=sop.id)
    with pytest.raises(ValueError, match="隔离"):
        await WorkOrderService.create(db, data)
    wo = await WorkOrderService.create(db, data, isolated_replay=True)
    assert wo.extra["startup"]["state"] == "dispatched"
    header = dict(workorder_id=wo.id, run_id=wo.run_id, template_revision=wo.template_revision,
                  station_code="TEST", sop_template_id=sop.id, work_order_sn=wo.sn, attempt_id="boot-1")
    assert await acknowledge_pilot_start(db, "TEST", header)
    assert await acknowledge_pilot_start(db, "TEST", header)
    return wo, header


def step(header, index):
    return dict(header, event_id=uuid4().hex, event="complete" if index == 2 else "step_ok",
                result="OK", step_index=index, sequence=index + 1)


def final(header):
    return dict(header, event_id=uuid4().hex, result="PASS",
                check_items=[{"name": n, "passed": True} for n in ("在位", "治具空")])


@pytest.mark.parametrize("change", ["image", "duplicate", "optional"])
async def test_invalid_template(db_session, change):
    data = template()
    if change == "image":
        data.release_policy.pilot.reference_b64 = "not-an-image"
    elif change == "duplicate":
        data.release_policy.pilot.items = ["在位", "在位"]
    else:
        data.steps[1].is_optional = True
    with pytest.raises(ValueError):
        await SOPService.create(db_session, data)


async def test_network_reorder_and_late_ng(db_session):
    db = db_session
    wo, header = await create(db)
    await ingest_material_report(db, "TEST", dict(header, event_id="mat", result="OK", sample_count=15,
                                                 items=[{"name": "cup", "detected": "cup", "result": "OK"}]))
    await ingest_completion_report(db, "TEST", final(header))
    for index in (2, 0, 1):
        msg = step(header, index)
        assert await ingest_step_record(db, "TEST", msg)
        assert await ingest_step_record(db, "TEST", msg)
        assert wo.status == ("done" if index == 1 else "awaiting_review")
    assert not await evaluate_release(db, wo)
    await ingest_step_record(db, "TEST", dict(step(header, 2), sequence=4, event="step_ng", result="NG"))
    assert wo.status == "awaiting_review"
    rows = (await db.execute(select(IntegrationOutbox))).scalars().all()
    assert rows and all(row.status == "simulated" for row in rows)


@pytest.mark.parametrize("change", ["reboot", "order", "reused", "other_attempt"])
async def test_attempt_or_order_conflict(db_session, change):
    wo, header = await create(db_session)
    first = step(header, 0)
    await ingest_step_record(db_session, "TEST", first)
    if change == "reboot":
        assert not await acknowledge_pilot_start(db_session, "TEST", dict(header, attempt_id="boot-2"))
    else:
        msg = step(header, 1)
        if change == "order":
            msg["sequence"] = 3
        elif change == "reused":
            msg["event_id"] = first["event_id"]
        else:
            msg["attempt_id"] = "boot-2"
        assert not await ingest_step_record(db_session, "TEST", msg)
    assert wo.status == "awaiting_review" and wo.extra["integrity_issues"]


async def test_manual_auto_and_final_use_frozen_items(db_session, async_client_admin):
    wo, header = await create(db_session)
    valid = final(header)
    for items in (valid["check_items"][:1], valid["check_items"][:1] * 2, [{"name": "甲", "passed": True}]):
        response = await async_client_admin.post("/api/completion-check/", json=dict(valid, check_items=items))
        assert response.status_code == 422
    response = await async_client_admin.post("/api/completion-check/", json=dict(valid, template_revision="old"))
    assert response.status_code == 422
    response = await async_client_admin.post("/api/completion-check/", json=valid)
    assert response.status_code == 201
    assert not any("完工检验" in r for r in await evaluate_release(db_session, wo))
    bad = deepcopy(valid)
    bad["check_items"].pop()
    await ingest_completion_report(db_session, "TEST", bad)
    assert any("REVIEW" in r for r in await evaluate_release(db_session, wo))
