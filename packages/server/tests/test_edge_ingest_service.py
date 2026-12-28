"""用真实服务验证串单、旧消息隔离、幂等和统一完工门禁。"""
from uuid import uuid4

import pytest
from sqlalchemy import select

from src.models.alert import AlertEvent
from src.models.workorder import EdgeEventQuarantine, StepRecord
from src.services.edge_ingest_service import attach_step_video, ingest_step_record


def payload(wo, **changes):
    return {
        "workorder_id": wo.id, "work_order_sn": wo.sn, "run_id": wo.run_id,
        "station_code": wo.station_code, "sop_template_id": wo.sop_template_id,
        "template_revision": wo.template_revision, "event_id": str(uuid4()),
        "step_index": 0, "step_name": "检查", "result": "OK", "confidence": 0.91,
        "event": "step_ok", **changes,
    }


async def test_ingest_writes_exact_run_and_idempotent(db_session, run_factory):
    wo = await run_factory()
    event = payload(wo)
    first = await ingest_step_record(db_session, wo.station_code, event)
    second = await ingest_step_record(db_session, wo.station_code, event)
    assert first.id == second.id
    assert first.detail["run_id"] == wo.run_id
    assert first.workorder_id == wo.id
    assert len((await db_session.execute(select(StepRecord))).scalars().all()) == 1


async def test_complete_uses_gate_instead_of_trusting_event(db_session, run_factory):
    wo = await run_factory(steps=[{"name": "首步"}, {"name": "末步"}])
    await ingest_step_record(db_session, wo.station_code, payload(wo, event="complete", step_index=1, step_name="末步"))
    assert wo.status == "awaiting_review"
    assert wo.end_time is None
    assert wo.extra["release_blockers"]
    # 乱序的首步抵达后重新核对，完整且无异常才能完成。
    await ingest_step_record(db_session, wo.station_code, payload(wo, step_name="首步"))
    assert wo.status == "done"


async def test_complete_with_all_required_checks_passes(db_session, run_factory):
    wo = await run_factory()
    await ingest_step_record(db_session, wo.station_code, payload(wo, event="complete"))
    assert wo.status == "done"
    assert wo.end_time is not None


async def test_same_sn_old_event_never_closes_other_station(db_session, run_factory):
    old = await run_factory("SAME-SN")
    new = await run_factory("SAME-SN")
    record = await ingest_step_record(db_session, old.station_code, payload(old, event="complete"))
    assert record.workorder_id == old.id
    assert old.status == "done"
    assert new.status == "running"


@pytest.mark.parametrize("field,value", [
    ("run_id", "old-run"), ("workorder_id", 99999), ("template_revision", "stale"),
    ("sop_template_id", 99999), ("station_code", "wrong-station"), ("work_order_sn", "WRONG"),
])
async def test_identity_mismatch_is_quarantined(db_session, run_factory, field, value):
    wo = await run_factory()
    rec = await ingest_step_record(db_session, wo.station_code, payload(wo, **{field: value}))
    assert rec is None
    assert wo.status == "running"
    quarantined = (await db_session.execute(select(EdgeEventQuarantine))).scalars().all()
    assert len(quarantined) == 1
    assert quarantined[0].payload[field] == value


async def test_legacy_message_not_guessed_by_sn(db_session, run_factory):
    wo = await run_factory()
    rec = await ingest_step_record(db_session, wo.station_code, {
        "work_order_sn": wo.sn, "step_index": 0, "result": "OK", "event": "complete",
    })
    assert rec is None
    assert wo.status == "running"
    assert (await db_session.execute(select(EdgeEventQuarantine))).scalar_one()


async def test_override_preserves_reason_but_cannot_pass(db_session, run_factory):
    wo = await run_factory()
    rec = await ingest_step_record(db_session, wo.station_code, payload(
        wo, event="complete", result="OVERRIDE", operator_id="badge-1", reason="人工处理",
    ))
    assert rec.detail["reason"] == "人工处理"
    assert rec.detail["operator_id"] == "badge-1"
    assert wo.status == "awaiting_review"


async def test_late_ng_revokes_done_and_cannot_be_erased_by_ok(db_session, run_factory):
    wo = await run_factory()
    await ingest_step_record(db_session, wo.station_code, payload(wo, event="complete"))
    assert wo.status == "done"
    await ingest_step_record(db_session, wo.station_code, payload(wo, event="step_ng", result="NG"))
    await ingest_step_record(db_session, wo.station_code, payload(wo, event="complete"))
    assert wo.status == "awaiting_review"


async def test_event_id_conflict_is_not_silently_accepted(db_session, run_factory):
    wo = await run_factory()
    event = payload(wo)
    await ingest_step_record(db_session, wo.station_code, event)
    rec = await ingest_step_record(db_session, wo.station_code, {**event, "result": "NG", "event": "step_ng"})
    assert rec is None
    assert (await db_session.execute(select(EdgeEventQuarantine))).scalar_one()


async def test_video_only_attaches_to_original_run(db_session, run_factory):
    old = await run_factory("SAME")
    new = await run_factory("SAME")
    rec = await ingest_step_record(db_session, old.station_code, payload(old, result="NG", event="step_ng"))
    old_alert = AlertEvent(workorder_id=old.id, station_code=old.station_code, step_index=0, alert_type="STEP_NG")
    unrelated = AlertEvent(workorder_id=new.id, station_code=old.station_code, step_index=0, alert_type="STEP_NG")
    db_session.add_all([old_alert, unrelated])
    await db_session.commit()
    assert await attach_step_video(db_session, old.station_code, payload(old, video_url="sop-videos/original.mp4"))
    assert rec.video_url == old_alert.video_url
    assert not unrelated.video_url


async def test_ambiguous_video_is_retained_for_review(db_session, run_factory):
    wo = await run_factory()
    for _ in range(2):
        await ingest_step_record(db_session, wo.station_code, payload(wo))
    assert not await attach_step_video(db_session, wo.station_code, payload(wo, video_url="clip.mp4"))
    assert (await db_session.execute(select(EdgeEventQuarantine))).scalar_one()
