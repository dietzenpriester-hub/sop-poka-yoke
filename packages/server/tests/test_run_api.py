"""HTTP 入口不能绕过运行身份和完工门禁。"""
from sqlalchemy import select

from src.models.sop import SOPTemplate
from src.models.workorder import EdgeEventQuarantine, StepRecord
from src.services.edge_ingest_service import ingest_step_record


def event_for(wo, **changes):
    from uuid import uuid4
    return {
        "workorder_id": wo.id, "run_id": wo.run_id, "work_order_sn": wo.sn,
        "station_code": wo.station_code, "sop_template_id": wo.sop_template_id,
        "template_revision": wo.template_revision, "event_id": str(uuid4()),
        "step_index": 0, "step_name": "检查", "event": "complete", "result": "OK", **changes,
    }


async def test_complete_api_cannot_skip_steps(async_client_operator, run_factory):
    wo = await run_factory()
    result = await async_client_operator.put(f"/api/workorder/{wo.id}/complete")
    assert result.status_code == 409
    assert "必做步骤" in result.json()["detail"]
    check = await async_client_operator.get(f"/api/workorder/{wo.id}/release-check")
    assert check.json()["eligible"] is False


async def test_create_done_and_unbound_are_blocked(async_client_operator):
    result = await async_client_operator.post("/api/workorder/", json={"sn": "NO-CHECK", "status": "done"})
    assert result.status_code == 422
    result = await async_client_operator.post("/api/workorder/", json={"sn": "NO-BINDING"})
    assert result.status_code == 409


async def test_operator_cannot_write_inspection_results(async_client_operator, run_factory):
    wo = await run_factory()
    material = await async_client_operator.post("/api/material-check/", json={
        "workorder_id": wo.id, "bom_item": "A", "result": "OK",
    })
    completion = await async_client_operator.post("/api/completion-check/", json={
        "workorder_id": wo.id, "result": "PASS", "check_items": [{"name": "齐全", "passed": True}],
    })
    assert material.status_code == completion.status_code == 403


async def test_admin_inspections_complete_required_gate(async_client_admin, db_session, run_factory):
    wo = await run_factory(policy={
        "material_check_required": True, "required_bom_items": ["A", "B"], "completion_check_required": True,
    })
    await ingest_step_record(db_session, wo.station_code, event_for(wo))
    assert wo.status == "awaiting_review"
    for item in ("A", "B"):
        response = await async_client_admin.post("/api/material-check/", json={
            "workorder_id": wo.id, "bom_item": item, "result": "OK",
        })
        assert response.status_code == 201
    response = await async_client_admin.post("/api/completion-check/", json={
        "workorder_id": wo.id, "result": "PASS", "check_items": [{"name": "齐全", "passed": True}],
    })
    assert response.status_code == 201
    response = await async_client_admin.put(f"/api/workorder/{wo.id}/complete")
    assert response.status_code == 200
    response = await async_client_admin.get(f"/api/workorder/{wo.id}")
    assert response.json()["status"] == "done"
    # 已结束工单禁止追加人工检验覆盖原依据。
    response = await async_client_admin.post("/api/material-check/", json={
        "workorder_id": wo.id, "bom_item": "A", "result": "NG",
    })
    assert response.status_code == 409


async def test_edge_active_uses_frozen_snapshot(async_client, db_session, run_factory):
    from src.core.config import settings
    wo = await run_factory()
    template = await db_session.get(SOPTemplate, wo.sop_template_id)
    template.is_active = False
    template.steps = [{"name": "被修改的新步骤"}]
    await db_session.commit()
    response = await async_client.get("/api/edge/workorders/active", params={"station_id": wo.station_code},
                                      headers={"X-Edge-Secret": settings.EDGE_SECRET})
    assert response.status_code == 200
    bound = response.json()["workorder"]
    assert bound["run_id"] == wo.run_id
    assert bound["template_snapshot"]["steps"][0]["name"] == "检查"
    assert bound["template_revision"] == wo.template_revision


async def test_abort_requires_admin_and_keeps_evidence(async_client_operator, async_client_admin, db_session, run_factory):
    wo = await run_factory()
    record = await ingest_step_record(db_session, wo.station_code, event_for(wo, event="step_ng", result="NG"))
    # 两个fixture复用同一client，显式指定operator token以免header互相覆盖。
    from src.core.security import create_access_token
    response = await async_client_operator.post(f"/api/workorder/{wo.id}/abort", json={"reason": "重测处理"},
        headers={"Authorization": "Bearer " + create_access_token(2, "operator")})
    assert response.status_code == 403
    response = await async_client_admin.post(f"/api/workorder/{wo.id}/abort", json={"reason": "重测处理"},
        headers={"Authorization": "Bearer " + create_access_token(1, "admin")})
    assert response.status_code == 200
    assert await db_session.get(StepRecord, record.id) is not None
    await db_session.refresh(wo)
    assert wo.status == "aborted"
    assert wo.extra["abort"]["reason"] == "重测处理"


async def test_quarantined_legacy_event_visible_to_admin(async_client_admin, db_session, run_factory):
    wo = await run_factory()
    await ingest_step_record(db_session, wo.station_code, {"work_order_sn": wo.sn, "event": "complete"})
    response = await async_client_admin.get("/api/workorder/quarantine/events")
    assert response.status_code == 200
    assert response.json()["total"] == 1
    assert response.json()["items"][0]["payload"]["work_order_sn"] == wo.sn
    assert (await db_session.execute(select(EdgeEventQuarantine))).scalar_one()


async def test_old_template_without_policy_still_readable(async_client_admin, db_session):
    template = SOPTemplate(name="历史模板", version="1.0", steps=[{"name": "检查"}], is_active=True)
    db_session.add(template)
    await db_session.commit()
    response = await async_client_admin.get(f"/api/sop/{template.id}")
    assert response.status_code == 200
    assert response.json()["release_policy"] is None
