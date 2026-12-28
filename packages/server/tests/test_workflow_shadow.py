"""workflow.v1 不得进入生产工单，服务端独立复核旁路结论。"""

import pytest

from src.models.sop import SOPTemplate
from src.models.station import Station
from src.schemas.workorder import WorkOrderCreate
from src.services.workflow_review import review_shadow_report
from src.services.workorder_service import WorkOrderService
from shared.workflow.demo import DEMO_DOCUMENT, play_pack
from shared.workflow.engine import replay_events
from shared.workflow.schema import compile_station


async def test_workflow_template_cannot_start_production_workorder(db_session):
    station = Station(name="旁路站", line_id="L1", edge_device_id="DEMO-A")
    template = SOPTemplate(
        name="workflow-demo",
        version="1.0",
        steps=[{"name": "放入A", "capability": "place", "step_id": "load_a"}],
        release_policy={
            "material_check_required": True,
            "required_bom_items": ["A"],
            "completion_check_required": True,
        },
        is_active=True,
    )
    db_session.add_all([station, template])
    await db_session.commit()
    await db_session.refresh(station)
    await db_session.refresh(template)
    with pytest.raises(ValueError, match="workflow.v1"):
        await WorkOrderService.create(
            db_session,
            WorkOrderCreate(sn="SN-WF", station_id=station.id, sop_template_id=template.id),
        )


def test_server_review_replays_evidence_and_never_releases():
    snapshot = compile_station(DEMO_DOCUMENT, "DEMO-A")
    identity, events = play_pack(DEMO_DOCUMENT, "DEMO-A")
    identity = {
        **identity,
        "template_revision": snapshot["config_revision"],
        "source_id": snapshot["station"]["source"],
        "station_code": "DEMO-A",
    }
    claimed = replay_events(snapshot, identity, events)
    reviewed = review_shadow_report(snapshot, identity, events, claimed)
    assert reviewed["matched"] is True
    assert reviewed["release_allowed"] is False
    tampered = dict(claimed, result="MATCH")
    bad_events = events[:-2]
    reviewed_bad = review_shadow_report(snapshot, identity, bad_events, tampered)
    assert reviewed_bad["matched"] is False
    assert reviewed_bad["recomputed"]["result"] != "MATCH"
