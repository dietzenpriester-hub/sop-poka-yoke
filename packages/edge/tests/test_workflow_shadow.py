"""新模板不得进入旧状态机；观察转换不得把跟踪号当成料号。"""

import pytest

from src.engine.state_machine import SOPStateMachine, SOPStatus
from src.engine.station_evidence import MaterialWindow
from src.engine.workflow_observer import detections_to_observe_event
from src.main import _start_bound_run
from shared.run_identity import template_revision
from shared.workflow.compat import EDGE_PROTOCOLS
from shared.workflow.schema import compile_station
from shared.workflow.demo import DEMO_DOCUMENT


def test_legacy_fsm_still_drops_untyped_workflow_fields():
    machine = SOPStateMachine({
        "name": "旧模板",
        "steps": [{"name": "放入A", "step_id": "load_a", "depends_on": [], "slot_id": "S1", "required_qty": 1}],
    })
    step = machine.steps[0]
    assert not hasattr(step, "step_id")
    assert not hasattr(step, "depends_on")


def test_legacy_material_window_still_only_checks_presence():
    policy = {"material_check_required": True, "required_bom_items": ["A"]}
    for names in (["A"], ["A", "B"], ["A", "A"]):
        window = MaterialWindow()
        result = None
        for _ in range(15):
            result = window.observe(policy, names)
        assert result is not None and result["result"] == "OK"


def test_workflow_snapshot_cannot_start_legacy_fsm():
    snapshot = compile_station(DEMO_DOCUMENT, "DEMO-A")
    snapshot.update({"id": 7, "name": "demo", "version": "1", "steps": [{"name": "x"}], "release_policy": {}})
    command = {
        "workorder_id": 12,
        "work_order_sn": "SN-1",
        "run_id": "de62b356-6eb6-4854-b397-745ddcde03cf",
        "station_code": "ST-01",
        "sop_template_id": 7,
        "template_snapshot": snapshot,
        "template_revision": template_revision(snapshot),
    }
    machine = SOPStateMachine({"name": "待命", "steps": []})
    with pytest.raises(ValueError, match="workflow.v1"):
        _start_bound_run(machine, command, "ST-01")
    assert machine.status is SOPStatus.IDLE


def test_observer_does_not_treat_track_id_as_part_number():
    event = detections_to_observe_event(
        [{"track_id": 9, "center": [0.2, 0.4], "class_name": "A"}],
        frame_shape=(100, 100),
        identity={"run_id": "r1", "attempt_id": "a1", "station_code": "DEMO-A", "workorder_id": 1},
        source_id="sim-a",
        sequence=1,
        captured_at=1.0,
        received_at=1.0,
    )
    assert event["instances"][0]["part_no"] is None
    assert event["instances"][0]["identity"] == "unknown"
    assert event["instances"][0]["track_id"] == 9
    assert "workflow.v1" in EDGE_PROTOCOLS
