"""以同一次运行的最终结论检查重试、补传和复核，不连接现场服务。"""

from uuid import uuid4

import pytest
from sqlalchemy import select

from src.models.completion_check import CompletionCheck
from src.models.operations import IntegrationOutbox
from src.services.deviation_service import approve_deviation, execute_deviation, request_deviation
from src.services.edge_ingest_service import ingest_completion_report, ingest_material_report, ingest_step_record
from src.services.mes_adapter import MESAdapter
from src.services.outbox_service import dispatch_pending, enqueue_disposition
from src.services.release_gate import evaluate_release, ReleaseBlocked
from src.services.workorder_service import WorkOrderService


def message(wo, **body):
    return dict(
        workorder_id=wo.id,
        work_order_sn=wo.sn,
        station_code=wo.station_code,
        run_id=wo.run_id,
        sop_template_id=wo.sop_template_id,
        template_revision=wo.template_revision,
        **{"event_id": uuid4().hex, **body},
    )


async def step(db, wo, event="complete", result="OK", **changes):
    item = message(wo, event=event, result=result, step_index=0, step_name="检查", **changes)
    return await ingest_step_record(db, wo.station_code, item)


class Transport:
    def __init__(self):
        self.attempts = []
        self.calls = []
        self.fail = False

    async def post_json(self, url, payload):
        self.attempts.append(payload)
        if self.fail:
            self.fail = False
            raise TimeoutError("模拟回执超时")
        self.calls.append(payload["event_type"])
        return 202


async def dispatch(db, transport):
    return await dispatch_pending(db, MESAdapter("mock://isolated", transport))


@pytest.mark.parametrize("late", ["step", "material", "completion", "conflict"])
async def test_release_retry_cannot_overtake_hold(db_session, run_factory, late):
    wo = await run_factory()
    await step(db_session, wo, event_id="step-1")
    assert wo.status == "done"
    t = Transport()
    t.fail = True
    await dispatch(db_session, t)
    assert len(t.attempts) == 1 and not t.calls
    if late == "step":
        await step(db_session, wo, "step_ng", "NG")
    elif late == "material":
        await ingest_material_report(
            db_session, wo.station_code, message(wo, result="NG", items=[{"name": "A", "result": "NG"}])
        )
    elif late == "completion":
        await ingest_completion_report(db_session, wo.station_code, message(wo, result="FAIL", defects="错装"))
    else:
        await step(db_session, wo, "step_ng", "NG", event_id="step-1")
    assert wo.status == "awaiting_review" and wo.end_time is None
    assert await evaluate_release(db_session, wo)
    await dispatch(db_session, t)
    await dispatch(db_session, t)
    assert t.calls == ["hold"]
    assert [a["event_type"] for a in t.attempts] == ["release", "hold"]
    assert t.attempts[1]["disposition_version"] > t.attempts[0]["disposition_version"]


async def test_stale_pending_release_fails_closed_on_dispatch(db_session, run_factory):
    wo = await run_factory()
    old = enqueue_disposition(db_session, wo, "release")
    await db_session.commit()
    t = Transport()
    await dispatch(db_session, t)
    assert not t.attempts and old.status == "superseded"


async def test_retry_preserves_idempotency_key(db_session, run_factory):
    wo = await run_factory()
    await step(db_session, wo)
    t = Transport()
    t.fail = True
    await dispatch(db_session, t)
    await dispatch(db_session, t)
    assert t.calls == ["release"]
    assert t.attempts[0]["idempotency_key"] == t.attempts[1]["idempotency_key"]
    assert t.attempts[0]["run_id"] == wo.run_id


async def test_automatic_pass_event_identity_is_not_a_defect(db_session, run_factory):
    wo = await run_factory(
        policy=dict(material_check_required=True, required_bom_items=["A"], completion_check_required=True)
    )
    await step(db_session, wo)
    assert wo.status == "awaiting_review"
    await ingest_material_report(
        db_session, wo.station_code, message(wo, result="OK", items=[{"name": "A", "result": "OK", "detected": "A"}])
    )
    assert wo.status == "awaiting_review"
    evidence = message(wo, result="PASS", defects="", check_items=[{"name": "检查", "passed": True}])
    for _ in range(2):
        assert await ingest_completion_report(db_session, wo.station_code, evidence)
    check = (await db_session.execute(select(CompletionCheck))).scalar_one()
    assert check.defects == ""
    assert wo.status == "done" and not await evaluate_release(db_session, wo)
    assert not await ingest_completion_report(db_session, wo.station_code, {**evidence, "result": "FAIL"})
    assert wo.status == "awaiting_review" and await evaluate_release(db_session, wo)
    t = Transport()
    await dispatch(db_session, t)
    assert t.calls == ["hold"]


async def test_step_ok_is_not_operation_complete(db_session, run_factory):
    wo = await run_factory(steps=[{"name": "检查"}, {"name": "辅助", "is_optional": True}])
    await step(db_session, wo, "step_ok")
    with pytest.raises(ReleaseBlocked, match="结束"):
        await WorkOrderService.complete(db_session, wo)
    assert wo.status == "running"


async def test_manual_disposition_never_converts_to_automatic_pass(db_session, run_factory):
    wo = await run_factory()
    req = await request_deviation(db_session, wo, user_id=1, reason_code="偏差", reason_text="模拟")
    await approve_deviation(db_session, req.id, user_id=2, role="quality")
    await execute_deviation(db_session, req.id, user_id=3, role="supervisor")
    await step(db_session, wo)
    assert wo.status == "awaiting_review"
    with pytest.raises(ReleaseBlocked, match="特批"):
        await WorkOrderService.complete(db_session, wo)
    rows = (await db_session.execute(select(IntegrationOutbox))).scalars().all()
    assert all(row.event_type != "release" for row in rows)


async def test_conflicting_vision_evidence_survives_a_later_clean_frame(db_session, run_factory):
    wo = await run_factory()
    await step(db_session, wo, "step_review", "REVIEW", reason="match_ng_conflict")
    await step(db_session, wo)
    assert wo.status == "awaiting_review"
    assert any("REVIEW" in reason for reason in await evaluate_release(db_session, wo))
    t = Transport()
    await dispatch(db_session, t)
    assert t.calls == ["hold"]


async def test_partial_automatic_check_cannot_fill_a_full_template(db_session, run_factory):
    wo = await run_factory(
        policy=dict(material_check_required=False, required_bom_items=[], completion_check_required=True)
    )
    await step(db_session, wo)
    await ingest_completion_report(
        db_session,
        wo.station_code,
        message(wo, result="PASS", check_items=[{"name": "未配置的检查项", "passed": True}]),
    )
    assert wo.status == "awaiting_review" and await evaluate_release(db_session, wo)


async def test_pending_release_and_hold_before_first_dispatch(db_session, run_factory):
    wo = await run_factory()
    await step(db_session, wo)
    await step(db_session, wo, "step_ng", "NG")
    t = Transport()
    await dispatch(db_session, t)
    assert t.calls == ["hold"]
    assert (
        await db_session.scalar(select(IntegrationOutbox.status).where(IntegrationOutbox.event_type == "release"))
    ) == "superseded"


async def test_older_retry_is_ignored_even_if_newer_hold_already_sent(db_session, run_factory):
    wo = await run_factory()
    await step(db_session, wo)
    older = await db_session.scalar(select(IntegrationOutbox))
    await step(db_session, wo, "step_ng", "NG")
    t = Transport()
    await dispatch(db_session, t)
    older.status = "pending"  # 模拟升级前遗留的重试记录
    await db_session.commit()
    await dispatch(db_session, t)
    assert older.status == "superseded" and t.calls == ["hold"]
