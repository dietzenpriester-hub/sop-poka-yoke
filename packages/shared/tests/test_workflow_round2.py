"""第二轮 R13–R22：反例、正常对照与跨入口一致性。"""

from copy import deepcopy
from uuid import uuid4

from shared.workflow.demo import (
    DEMO_DOCUMENT,
    FIXTURE_DOCUMENT,
    EventFactory,
    _center_of,
    _instance,
    move_and_stable,
    new_identity,
    play_pack,
    station_slots,
)
from shared.workflow.engine import (
    compile_and_replay,
    replay_events,
    review_claimed_report,
)
from shared.workflow.migrate import FASTEN_PROCESS, document_for
from shared.workflow.runtime import StationRuntime
from shared.workflow.schema import compile_station, validate_workflow
from shared.workflow.teach import copy_process_for_station
from shared.workflow.errors import WorkflowValidationError
import pytest


def _bind(document, station, identity, factory=None, events=None):
    snapshot = compile_station(document, station)
    identity = dict(identity)
    identity["template_revision"] = snapshot["config_revision"]
    identity["source_id"] = snapshot["station"]["source"]
    identity["station_code"] = station
    payload = factory.events if factory is not None else events
    stamped = []
    for event in payload or []:
        item = dict(event)
        item["template_revision"] = snapshot["config_revision"]
        item.setdefault("station_code", station)
        stamped.append(item)
    if factory is not None:
        factory.events = stamped
        factory.identity = identity
    return identity, stamped, snapshot


def _fixture_run(swap: bool):
    identity = new_identity("FIX-1")
    factory = EventFactory(identity, "sim-fix")
    src, fix, out = [0.17, 0.55], [0.50, 0.55], [0.82, 0.55]
    for _ in range(4):
        factory.observe([_instance("p1", "P", src)])
    move_and_stable(factory, "p1", "P", src, fix)
    if swap:
        move_and_stable(factory, "p1", "P", fix, [0.50, 0.10])
        move_and_stable(factory, "p2", "P", [0.82, 0.10], out)
    else:
        move_and_stable(factory, "p1", "P", fix, out)
    factory.checkpoint("final")
    factory.end()
    identity, events, _snapshot = _bind(FIXTURE_DOCUMENT, "FIX-1", identity, factory)
    return compile_and_replay(FIXTURE_DOCUMENT, "FIX-1", identity, events)


def test_r13_same_piece_matches_and_swap_cannot_match():
    same = _fixture_run(False)
    assert same["result"] == "MATCH", same["reasons"]
    swapped = _fixture_run(True)
    assert swapped["result"] != "MATCH"
    assert any(item["code"] == "subject_mismatch" for item in swapped["failures"])
    unload = next(step for step in swapped["steps"] if step["step_id"] == "unload")
    assert unload["state"] != "passed"


def test_r13_occlusion_without_continuity_is_review():
    identity = new_identity("FIX-1")
    factory = EventFactory(identity, "sim-fix")
    src, fix, out = [0.17, 0.55], [0.50, 0.55], [0.82, 0.55]
    for _ in range(4):
        factory.observe([_instance("p1", "P", src)])
    move_and_stable(factory, "p1", "P", src, fix)
    factory.observe([])
    factory.observe([])
    move_and_stable(factory, "p1", "P", fix, out)
    factory.checkpoint("final")
    factory.end()
    identity, events, _snapshot = _bind(FIXTURE_DOCUMENT, "FIX-1", identity, factory)
    report = compile_and_replay(FIXTURE_DOCUMENT, "FIX-1", identity, events)
    assert report["result"] == "REVIEW"
    assert report["release_allowed"] is False
    assert any(
        item["code"] in {"subject_unproven", "subject_lost"}
        for item in report["reviews"]
    )
    assert not any(item["code"] == "subject_mismatch" for item in report["failures"])


def test_r14_old_revision_and_missing_time_rejected_on_all_entries():
    identity, events = play_pack(DEMO_DOCUMENT, "DEMO-A")
    snapshot = compile_station(DEMO_DOCUMENT, "DEMO-A")
    old = dict(identity, template_revision="0" * 64)
    old_events = [
        dict(event, template_revision=old["template_revision"]) for event in events
    ]
    runtime = StationRuntime()
    runtime.load(DEMO_DOCUMENT, "DEMO-A")
    direct = replay_events(snapshot, old, old_events)
    compiled = compile_and_replay(DEMO_DOCUMENT, "DEMO-A", old, old_events)
    stationed = runtime.replay("DEMO-A", old, old_events)
    for report in (direct, compiled, stationed):
        assert report["result"] != "MATCH"
        assert any(item["code"] == "revision_mismatch" for item in report["reviews"])
        assert report["release_allowed"] is False

    missing = deepcopy(events)
    for event in missing:
        event.pop("captured_at", None)
    no_time = compile_and_replay(DEMO_DOCUMENT, "DEMO-A", identity, missing)
    assert no_time["result"] != "MATCH"

    incomplete = dict(identity)
    incomplete.pop("workorder_id", None)
    incomplete.pop("run_id", None)
    blank_events = deepcopy(events)
    for event in blank_events:
        event.pop("workorder_id", None)
        event.pop("run_id", None)
    missing_ids = compile_and_replay(DEMO_DOCUMENT, "DEMO-A", incomplete, blank_events)
    assert missing_ids["result"] != "MATCH"

    ok = compile_and_replay(DEMO_DOCUMENT, "DEMO-A", identity, events)
    assert ok["result"] == "MATCH", ok["reasons"]


def test_r14_stable_frames_must_be_positive():
    document = deepcopy(DEMO_DOCUMENT)
    document["process"]["steps"][0]["stable_frames"] = -1
    with pytest.raises(WorkflowValidationError) as err:
        validate_workflow(document)
    assert any(item["path"].endswith("stable_frames") for item in err.value.issues)


def test_r15_same_frame_order_is_independent_of_step_array():
    flow = deepcopy(DEMO_DOCUMENT)
    flow["process"]["steps"][1]["depends_on"] = ["load_a"]
    identity = new_identity("DEMO-A")
    factory = EventFactory(identity, "sim-a")
    factory.observe([])
    for tick in range(5):
        y = 0.1 if tick == 0 else 0.5
        factory.observe([_instance("a", "A", [0.2, y]), _instance("b", "B", [0.8, y])])
    factory.checkpoint("before_close")
    factory.end()
    identity, events, _ = _bind(flow, "DEMO-A", identity, factory)
    first = compile_and_replay(flow, "DEMO-A", identity, events)
    swapped = deepcopy(flow)
    swapped["process"]["steps"][0], swapped["process"]["steps"][1] = (
        swapped["process"]["steps"][1],
        swapped["process"]["steps"][0],
    )
    identity2, events2, _ = _bind(swapped, "DEMO-A", identity, events=events)
    second = compile_and_replay(swapped, "DEMO-A", identity2, events2)
    assert first["result"] == second["result"] == "REVIEW"
    assert first["result"] != "MATCH"

    ordered = deepcopy(DEMO_DOCUMENT)
    ordered["process"]["steps"][1]["depends_on"] = ["load_a"]
    identity_ok, events_ok = play_pack(ordered, "DEMO-A", order=("A", "B"))
    match = compile_and_replay(ordered, "DEMO-A", identity_ok, events_ok)
    assert match["result"] == "MATCH", match["reasons"]

    identity_bad, events_bad = play_pack(ordered, "DEMO-A", order=("B", "A"))
    late = compile_and_replay(ordered, "DEMO-A", identity_bad, events_bad)
    assert late["result"] == "NG"


def test_r16_checkpoint_only_requires_current_stage_slots():
    document = deepcopy(DEMO_DOCUMENT)
    document["process"]["steps"] = [
        {
            "step_id": "load_a",
            "capability": "place",
            "version": 1,
            "part_no": "A",
            "slot_id": "S1",
            "required_qty": 1,
            "depends_on": [],
        },
        {
            "step_id": "check_a",
            "capability": "inspect",
            "version": 1,
            "depends_on": ["load_a"],
            "require_current_slots": ["S1"],
        },
        {
            "step_id": "load_b",
            "capability": "place",
            "version": 1,
            "part_no": "B",
            "slot_id": "S2",
            "required_qty": 1,
            "depends_on": ["check_a"],
        },
        {
            "step_id": "check_ab",
            "capability": "inspect",
            "version": 1,
            "depends_on": ["load_b"],
            "require_current_slots": ["S1", "S2"],
        },
    ]
    identity = new_identity("DEMO-A")
    factory = EventFactory(identity, "sim-a")
    slots = station_slots(document, "DEMO-A")
    target_a, target_b = _center_of(slots["S1"]), _center_of(slots["S2"])
    factory.observe([])
    move_and_stable(factory, "a1", "A", [target_a[0], 0.1], target_a)
    factory.checkpoint("check_a")
    move_and_stable(
        factory,
        "b1",
        "B",
        [target_b[0], 0.1],
        target_b,
        hold=[_instance("a1", "A", target_a)],
    )
    factory.checkpoint("check_ab")
    factory.end()
    identity, events, _ = _bind(document, "DEMO-A", identity, factory)
    report = compile_and_replay(document, "DEMO-A", identity, events)
    assert report["result"] == "MATCH", report["reasons"]
    assert (
        next(step for step in report["steps"] if step["step_id"] == "check_a")["state"]
        == "passed"
    )


def _scan_document():
    document = deepcopy(DEMO_DOCUMENT)
    document["process"]["steps"].extend(
        [
            {
                "step_id": "scan_product",
                "capability": "scan",
                "version": 1,
                "code_role": "product",
                "depends_on": ["before_close"],
            },
            {
                "step_id": "scan_camera",
                "capability": "scan",
                "version": 1,
                "code_role": "camera",
                "expected_from": "camera_sn",
                "depends_on": ["before_close"],
            },
            {
                "step_id": "bind_pair",
                "capability": "bind",
                "version": 1,
                "bind_roles": ["product", "camera"],
                "depends_on": ["scan_product", "scan_camera"],
            },
        ]
    )
    for profile in document["station_profiles"]:
        profile["devices"] = {"scanner": "scan-1", "mes": "mes-shadow"}
    return document


def test_r17_dual_code_requires_independent_expected_values_and_one_receipt():
    document = _scan_document()
    identity, events = play_pack(DEMO_DOCUMENT, "DEMO-A")
    identity["camera_sn"] = "CAM-100"
    prefix = [event for event in events if event["kind"] in {"observe", "checkpoint"}]
    snapshot = compile_station(document, "DEMO-A")
    identity["template_revision"] = snapshot["config_revision"]
    identity["station_code"] = "DEMO-A"
    for event in prefix:
        event["template_revision"] = snapshot["config_revision"]
        event["work_order_sn"] = identity["work_order_sn"]

    def finish(
        order=("product", "camera"),
        camera="CAM-100",
        receipt_camera="CAM-100",
        source_scan="scan-1",
    ):
        factory = EventFactory(identity, source_scan)
        factory.clock = prefix[-1]["captured_at"]
        codes = {
            "product": identity["work_order_sn"],
            "camera": camera,
        }
        for role in order:
            factory.raw("scan", code=codes[role], trusted=True, code_role=role)
        factory.source_id = "mes-shadow"
        factory.raw(
            "bind",
            result="SUCCESS",
            work_order_sn=identity["work_order_sn"],
            camera_sn=receipt_camera,
            product=identity["work_order_sn"],
            camera=receipt_camera,
            binding_id="bind-1",
        )
        factory.source_id = "sim-a"
        factory._source_seq["sim-a"] = prefix[-1]["sequence"]
        factory.end()
        stamped = prefix + factory.events
        for event in stamped:
            event["template_revision"] = snapshot["config_revision"]
            event["run_id"] = identity["run_id"]
            event["attempt_id"] = identity["attempt_id"]
            event["workorder_id"] = identity["workorder_id"]
            event["station_code"] = "DEMO-A"
        return compile_and_replay(document, "DEMO-A", identity, stamped)

    ok = finish()
    assert ok["result"] == "MATCH", ok["reasons"]
    reverse = finish(order=("camera", "product"))
    assert reverse["result"] == "MATCH", reverse["reasons"]
    wrong_receipt = finish(receipt_camera="CAM-999")
    assert wrong_receipt["result"] != "MATCH"
    wrong_source = finish(source_scan="sim-a")
    assert wrong_source["result"] != "MATCH"


def test_r18_fasten_checks_each_hole_program_cycle_and_conflict():
    document = {
        "schema_version": "workflow.v1",
        "mode": "offline_shadow",
        "process": {
            "id": "fasten_demo",
            "revision": "f1",
            "steps": [
                {
                    "step_id": "hole_1",
                    "capability": "fasten",
                    "version": 1,
                    "hole_id": "H1",
                    "program": "P1",
                    "depends_on": [],
                },
                {
                    "step_id": "hole_2",
                    "capability": "fasten",
                    "version": 1,
                    "hole_id": "H2",
                    "program": "P2",
                    "depends_on": [],
                },
                {
                    "step_id": "final",
                    "capability": "inspect",
                    "version": 1,
                    "depends_on": ["hole_1", "hole_2"],
                    "require_current_slots": [],
                },
            ],
            "materials": [],
            "controlled_slots": [],
        },
        "station_profiles": [
            {
                "station_code": "FAST-1",
                "source": "tool-1",
                "slots": {"IDLE": [0.1, 0.1, 0.2, 0.2]},
                "devices": {"driver": "drv-1"},
            }
        ],
    }

    def run(receipts):
        identity = new_identity("FAST-1")
        factory = EventFactory(identity, "drv-1")
        for item in receipts:
            factory.raw("device_result", **item)
        factory.source_id = "tool-1"
        factory.checkpoint("final")
        factory.end()
        identity, events, _ = _bind(document, "FAST-1", identity, factory)
        return compile_and_replay(document, "FAST-1", identity, events)

    ok = run(
        [
            {
                "receipt_id": "r1",
                "hole_id": "H1",
                "program": "P1",
                "result": "OK",
                "tool_cycle": 1,
            },
            {
                "receipt_id": "r2",
                "hole_id": "H2",
                "program": "P2",
                "result": "OK",
                "tool_cycle": 2,
            },
        ]
    )
    assert ok["result"] == "MATCH", ok["reasons"]
    wrong_program = run(
        [
            {
                "receipt_id": "r1",
                "hole_id": "H1",
                "program": "P1",
                "result": "OK",
                "tool_cycle": 1,
            },
            {
                "receipt_id": "r2",
                "hole_id": "H2",
                "program": "P1",
                "result": "OK",
                "tool_cycle": 2,
            },
        ]
    )
    assert wrong_program["result"] == "NG"
    same_cycle = run(
        [
            {
                "receipt_id": "r1",
                "hole_id": "H1",
                "program": "P1",
                "result": "OK",
                "tool_cycle": 7,
            },
            {
                "receipt_id": "r2",
                "hole_id": "H2",
                "program": "P2",
                "result": "OK",
                "tool_cycle": 7,
            },
        ]
    )
    assert same_cycle["result"] != "MATCH"
    extra = run(
        [
            {
                "receipt_id": "r1",
                "hole_id": "H1",
                "program": "P1",
                "result": "OK",
                "tool_cycle": 1,
            },
            {
                "receipt_id": "r2",
                "hole_id": "H2",
                "program": "P2",
                "result": "OK",
                "tool_cycle": 2,
            },
            {
                "receipt_id": "r3",
                "hole_id": "H3",
                "program": "P1",
                "result": "OK",
                "tool_cycle": 3,
            },
        ]
    )
    assert extra["result"] == "NG"
    conflict = run(
        [
            {
                "receipt_id": "rx",
                "hole_id": "H1",
                "program": "P1",
                "result": "OK",
                "tool_cycle": 1,
            },
            {
                "receipt_id": "rx",
                "hole_id": "H1",
                "program": "P1",
                "result": "NG",
                "tool_cycle": 1,
            },
            {
                "receipt_id": "r2",
                "hole_id": "H2",
                "program": "P2",
                "result": "OK",
                "tool_cycle": 2,
            },
        ]
    )
    assert conflict["result"] != "MATCH"

    migrated = document_for(
        FASTEN_PROCESS,
        [
            {
                "station_code": "FAST-1",
                "source": "tool-1",
                "slots": {"IDLE": [0.1, 0.1, 0.2, 0.2]},
                "devices": {"driver": "drv-1"},
            }
        ],
    )
    identity = new_identity("FAST-1")
    factory = EventFactory(identity, "tool-1")
    factory.checkpoint("final")
    factory.end()
    identity, events, _ = _bind(migrated, "FAST-1", identity, factory)
    missing = compile_and_replay(migrated, "FAST-1", identity, events)
    assert missing["result"] != "MATCH"


def test_r19_events_after_end_cannot_complete_the_piece():
    document = deepcopy(DEMO_DOCUMENT)
    document["process"]["steps"].extend(
        [
            {
                "step_id": "scan_sn",
                "capability": "scan",
                "version": 1,
                "depends_on": ["before_close"],
            },
            {
                "step_id": "bind_sn",
                "capability": "bind",
                "version": 1,
                "depends_on": ["scan_sn"],
            },
        ]
    )
    for profile in document["station_profiles"]:
        profile["devices"] = {"scanner": "scan-1", "mes": "mes-shadow"}
    identity, events = play_pack(document, "DEMO-A")
    complete = compile_and_replay(document, "DEMO-A", identity, events)
    assert complete["result"] == "MATCH", complete["reasons"]

    visual = [
        event for event in events if event["kind"] in {"observe", "checkpoint", "end"}
    ]
    unfinished = compile_and_replay(document, "DEMO-A", identity, visual)
    assert unfinished["result"] != "MATCH"
    late = deepcopy(visual)
    clock = late[-1]["captured_at"]
    scan = deepcopy(late[-1])
    scan.update(
        kind="scan",
        event_id=uuid4().hex,
        evidence_id=uuid4().hex,
        sequence=1,
        captured_at=clock + 0.1,
        received_at=clock + 0.1,
        source_id="scan-1",
        code=identity["work_order_sn"],
        trusted=True,
    )
    bind = deepcopy(scan)
    bind.update(
        kind="bind",
        event_id=uuid4().hex,
        evidence_id=uuid4().hex,
        sequence=1,
        captured_at=clock + 0.2,
        received_at=clock + 0.2,
        source_id="mes-shadow",
        result="SUCCESS",
    )
    late.extend([scan, bind])
    after = compile_and_replay(document, "DEMO-A", identity, late)
    assert after["result"] != "MATCH"
    assert after["result"] == unfinished["result"]


def test_r20_review_compares_steps_revision_and_evidence():
    identity, events = play_pack(DEMO_DOCUMENT, "DEMO-A")
    snapshot = compile_station(DEMO_DOCUMENT, "DEMO-A")
    report = replay_events(snapshot, identity, events)
    matched = review_claimed_report(snapshot, identity, events, report)
    assert matched["matched"] is True
    claimed = dict(
        result="MATCH", release_allowed=False, config_revision="stale", steps=[]
    )
    rejected = review_claimed_report(snapshot, identity, events, claimed)
    assert rejected["matched"] is False
    assert rejected["diffs"]
    tampered = deepcopy(report)
    tampered["steps"] = []
    missing_steps = review_claimed_report(snapshot, identity, events, tampered)
    assert missing_steps["matched"] is False


def test_r21_copy_resets_site_fields_and_missing_source_errors():
    copied = copy_process_for_station(DEMO_DOCUMENT, "DEMO-A")
    codes = [item["station_code"] for item in copied["station_profiles"]]
    assert codes.count("DEMO-A") == 1
    clone = next(
        item
        for item in copied["station_profiles"]
        if item["station_code"] == "DEMO-A-COPY"
    )
    assert clone["needs_recalibration"] is True
    assert clone.get("devices") == {}
    assert not clone.get("camera_id")
    copied_again = copy_process_for_station(copied, "DEMO-A")
    codes_again = [item["station_code"] for item in copied_again["station_profiles"]]
    assert len(codes_again) == len(set(codes_again))
    with pytest.raises(WorkflowValidationError):
        copy_process_for_station(DEMO_DOCUMENT, "NO-SUCH")
    checked = validate_workflow(copied, draft=True)
    assert checked["ready"] is False


def test_r22_builtin_stations_match_and_custom_names_have_no_hardcoded_slots():
    for station in ("DEMO-A", "DEMO-B"):
        identity, events = play_pack(DEMO_DOCUMENT, station)
        report = compile_and_replay(DEMO_DOCUMENT, station, identity, events)
        assert report["result"] == "MATCH", report["reasons"]
        assert report["release_allowed"] is False
    identity, events = play_pack(FIXTURE_DOCUMENT, "FIX-1")
    fixture = compile_and_replay(FIXTURE_DOCUMENT, "FIX-1", identity, events)
    assert fixture["result"] == "MATCH", fixture["reasons"]
    instances = [
        evidence.get("instance_id")
        for step in fixture["steps"]
        for evidence in step["evidence"]
        if evidence.get("instance_id")
    ]
    assert len(set(instances)) == 1
