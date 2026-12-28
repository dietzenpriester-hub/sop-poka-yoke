import pytest

from src.core.security import create_access_token, station_allowed
from src.models.operations import CameraCalibration, IntegrationOutbox, StationModelPin
from src.services.calibration_service import calibration_revision, save_calibration
from src.services.deviation_service import DeviationError, approve_deviation, execute_deviation, request_deviation
from src.services.mes_adapter import MESAdapter, MesNotConfigured
from src.services.outbox_service import dispatch_pending


def test_station_scope_denies_other_station():
    user = {"role": "operator", "stations": ["ST-01"]}
    assert station_allowed(user, "ST-01")
    assert not station_allowed(user, "ST-02")
    assert station_allowed({"role": "admin", "stations": []}, "ST-02")


def test_token_can_carry_station_scope():
    token = create_access_token(3, role="quality", station_scope=["ST-01"])
    from src.core.security import verify_token

    assert verify_token(token)["stations"] == ["ST-01"]


async def test_deviation_cannot_mark_workorder_done(db_session, run_factory):
    wo = await run_factory()
    row = await request_deviation(db_session, wo, user_id=2, reason_code="TOOLING", reason_text="夹具让位")
    with pytest.raises(DeviationError, match="申请人"):
        await approve_deviation(db_session, row.id, user_id=2, role="quality")
    approved = await approve_deviation(db_session, row.id, user_id=8, role="quality")
    executed = await execute_deviation(db_session, approved.id, user_id=8, role="supervisor")
    await db_session.refresh(wo)
    assert executed.status == "executed"
    assert wo.status == "awaiting_review"


async def test_outbox_stays_pending_without_mes(db_session, run_factory):
    wo = await run_factory()
    from sqlalchemy import select
    from src.services.outbox_service import enqueue_disposition

    enqueue_disposition(db_session, wo, "hold")
    await db_session.commit()
    result = await dispatch_pending(db_session, MESAdapter(""))
    assert result["sent"] == 0
    row = (await db_session.execute(select(IntegrationOutbox))).scalar_one()
    assert row.status == "pending"


class RecordingTransport:
    def __init__(self):
        self.calls = []

    async def post_json(self, url: str, payload: dict) -> int:
        self.calls.append((url, payload))
        return 202


async def test_outbox_sends_once_transport_accepts(db_session, run_factory):
    wo = await run_factory()
    from src.services.edge_ingest_service import ingest_step_record

    await ingest_step_record(db_session, wo.station_code, {
        "workorder_id": wo.id, "run_id": wo.run_id, "work_order_sn": wo.sn,
        "station_code": wo.station_code, "sop_template_id": wo.sop_template_id,
        "template_revision": wo.template_revision, "event_id": "complete-once",
        "step_index": 0, "step_name": "检查", "event": "complete", "result": "OK",
    })
    assert wo.status == "done"
    transport = RecordingTransport()
    result = await dispatch_pending(db_session, MESAdapter("http://mes.example/release", transport))
    assert result["sent"] == 1
    assert transport.calls[0][0] == "http://mes.example/release"


async def test_calibration_and_active_pin_gate(db_session, run_factory):
    wo = await run_factory()
    wo.status = "aborted"
    from src.models.station import Station

    station = await db_session.get(Station, wo.station_id)
    station.calibration_required = True
    await db_session.commit()
    with pytest.raises(ValueError, match="标定"):
        await run_factory(sn="NEED-CAL", station=station)
    revision = calibration_revision({"fx": 1}, {"x": 0}, "roi-a")
    saved = await save_calibration(db_session, station, intrinsics={"fx": 1}, pose={"x": 0}, roi_version="roi-a")
    assert saved.revision == revision
    created = await run_factory(sn="CAL-OK", station=station)
    assert created.template_snapshot["camera_calibration_revision"] == revision
    created.status = "aborted"
    db_session.add(
        StationModelPin(
            station_id=station.id,
            model_key="yolox_detector",
            version="0.1.1rc0",
            mode="active",
            eval_passed=False,
        )
    )
    await db_session.commit()
    with pytest.raises(ValueError, match="评测"):
        await run_factory(sn="PIN", station=station)
    assert await db_session.get(CameraCalibration, saved.id)


async def test_mes_not_configured_is_explicit():
    adapter = MESAdapter("")
    with pytest.raises(MesNotConfigured):
        await adapter.push_workorder_result("SN", "done", {})
