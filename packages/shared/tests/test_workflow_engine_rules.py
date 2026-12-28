"""核心规则引擎误判：每项含反例与正常对照。"""

import sys
from copy import deepcopy
from pathlib import Path
from subprocess import run
from uuid import uuid4

from shared.workflow.capabilities import CAPABILITIES
from shared.workflow.demo import (
    DEMO_DOCUMENT,
    EventFactory,
    _center_of,
    _instance,
    move_and_stable,
    new_identity,
    play_pack,
    station_slots,
)
from shared.workflow.engine import replay_events
from shared.workflow.schema import compile_station
from shared.workflow.teach import (
    candidates_from_legacy_steps,
    classify_reuse,
    copy_process_for_station,
)


ROOT = Path(__file__).resolve().parents[3]


def _run(document, station, identity, events):
    snapshot = compile_station(document, station)
    bound = {
        **identity,
        "template_revision": snapshot["config_revision"],
        "station_code": identity.get("station_code") or station,
        "source_id": identity.get("source_id") or snapshot["station"]["source"],
    }
    stamped = []
    for event in events:
        item = dict(event)
        item["template_revision"] = bound["template_revision"]
        item.setdefault("station_code", bound["station_code"])
        item.setdefault("workorder_id", bound.get("workorder_id"))
        item.setdefault("work_order_sn", bound.get("work_order_sn"))
        item.setdefault("run_id", bound.get("run_id"))
        item.setdefault("attempt_id", bound.get("attempt_id"))
        stamped.append(item)
    return replay_events(snapshot, bound, stamped), snapshot


def _qty_document() -> dict:
    document = deepcopy(DEMO_DOCUMENT)
    document["process"]["steps"][0]["required_qty"] = 2
    return document


def _same_part_document() -> dict:
    document = deepcopy(DEMO_DOCUMENT)
    document["process"]["steps"][1]["part_no"] = "A"
    document["process"]["materials"] = [{"part_no": "A", "allowed_slots": ["S1", "S2"]}]
    return document


def _place_two_a_and_b(document, station="DEMO-A"):
    identity = new_identity(station)
    factory = EventFactory(identity, station_slots and "sim-a")
    slots = station_slots(document, station)
    target_a, target_b = _center_of(slots["S1"]), _center_of(slots["S2"])
    factory.observe([])
    move_and_stable(factory, "a-1", "A", [target_a[0], 0.1], target_a)
    second = [target_a[0] + 0.03, target_a[1]]
    move_and_stable(
        factory,
        "a-2",
        "A",
        [second[0], 0.1],
        second,
        hold=[_instance("a-1", "A", target_a)],
    )
    held = [_instance("a-1", "A", target_a), _instance("a-2", "A", second)]
    move_and_stable(factory, "b-1", "B", [target_b[0], 0.1], target_b, hold=held)
    factory.checkpoint()
    factory.end()
    return identity, factory.events


def test_required_qty_two_needs_two_instance_evidence_and_one_is_not_enough():
    document = _qty_document()
    identity, events = _place_two_a_and_b(document)
    report, _ = _run(document, "DEMO-A", identity, events)
    assert report["result"] == "MATCH", report["reasons"]
    load_a = next(step for step in report["steps"] if step["step_id"] == "load_a")
    assert {item["instance_id"] for item in load_a["evidence"]} == {"a-1", "a-2"}
    assert report["release_allowed"] is False

    identity_one = new_identity("DEMO-A")
    factory = EventFactory(identity_one, "sim-a")
    slots = station_slots(document, "DEMO-A")
    target_a, target_b = _center_of(slots["S1"]), _center_of(slots["S2"])
    factory.observe([])
    move_and_stable(factory, "a-only", "A", [target_a[0], 0.1], target_a)
    move_and_stable(
        factory,
        "b-1",
        "B",
        [target_b[0], 0.1],
        target_b,
        hold=[_instance("a-only", "A", target_a)],
    )
    factory.checkpoint()
    factory.end()
    short, _ = _run(document, "DEMO-A", identity_one, factory.events)
    assert short["result"] == "NG"
    assert any(
        item["code"] in {"missing", "incomplete", "under_qty"}
        for item in short["failures"]
    )


def test_same_part_in_two_slots_counts_independently():
    document = _same_part_document()
    identity = new_identity("DEMO-A")
    factory = EventFactory(identity, "sim-a")
    slots = station_slots(document, "DEMO-A")
    target_a, target_b = _center_of(slots["S1"]), _center_of(slots["S2"])
    factory.observe([])
    move_and_stable(factory, "a-left", "A", [target_a[0], 0.1], target_a)
    move_and_stable(
        factory,
        "a-right",
        "A",
        [target_b[0], 0.1],
        target_b,
        hold=[_instance("a-left", "A", target_a)],
    )
    factory.checkpoint()
    factory.end()
    report, _ = _run(document, "DEMO-A", identity, factory.events)
    assert report["result"] == "MATCH", report["reasons"]

    identity_dup = new_identity("DEMO-A")
    factory = EventFactory(identity_dup, "sim-a")
    factory.observe([])
    move_and_stable(factory, "a-left", "A", [target_a[0], 0.1], target_a)
    second = [target_a[0] + 0.03, target_a[1]]
    move_and_stable(
        factory,
        "a-extra",
        "A",
        [second[0], 0.1],
        second,
        hold=[_instance("a-left", "A", target_a)],
    )
    factory.checkpoint()
    factory.end()
    extra, _ = _run(document, "DEMO-A", identity_dup, factory.events)
    assert extra["result"] == "NG"
    assert any(item["code"] in {"over_qty", "missing"} for item in extra["failures"])


def test_removal_invalidates_even_without_inspect_retain_and_replace_cannot_repass():
    document = deepcopy(DEMO_DOCUMENT)
    document["process"]["steps"][2]["require_current_slots"] = []
    identity, events = play_pack(DEMO_DOCUMENT, "DEMO-A")
    slots = station_slots(DEMO_DOCUMENT, "DEMO-A")
    held_b = [item for item in events[-3]["instances"] if item["part_no"] == "B"]
    factory = EventFactory(identity, "sim-a")
    factory.sequence = events[-3]["sequence"]
    factory.clock = events[-3]["captured_at"]
    instance_a = events[-3]["instances"][0]["instance_id"]
    move_and_stable(
        factory,
        instance_a,
        "A",
        _center_of(slots["S1"]),
        [_center_of(slots["S1"])[0], 0.1],
        hold=held_b,
        stable_frames=2,
    )
    factory.checkpoint()
    factory.end()
    removed, _ = _run(document, "DEMO-A", identity, events[:-2] + factory.events)
    load_a = next(step for step in removed["steps"] if step["step_id"] == "load_a")
    inspect = next(
        step for step in removed["steps"] if step["step_id"] == "before_close"
    )
    assert load_a["state"] == "invalidated"
    assert inspect["state"] in {"invalidated", "ng"}
    assert removed["invalidations"]
    assert removed["result"] == "NG"

    factory = EventFactory(identity, "sim-a")
    factory.sequence = events[-3]["sequence"]
    factory.clock = events[-3]["captured_at"]
    move_and_stable(
        factory,
        instance_a,
        "A",
        _center_of(slots["S1"]),
        [_center_of(slots["S1"])[0], 0.1],
        hold=held_b,
        stable_frames=2,
    )
    move_and_stable(
        factory,
        instance_a,
        "A",
        [_center_of(slots["S1"])[0], 0.1],
        _center_of(slots["S1"]),
        hold=held_b,
    )
    factory.checkpoint()
    factory.end()
    replaced, _ = _run(DEMO_DOCUMENT, "DEMO-A", identity, events[:-2] + factory.events)
    assert replaced["result"] != "MATCH"
    assert (
        next(step for step in replaced["steps"] if step["step_id"] == "load_a")["state"]
        == "invalidated"
    )

    ok_identity, ok_events = play_pack(DEMO_DOCUMENT, "DEMO-A")
    ok, _ = _run(DEMO_DOCUMENT, "DEMO-A", ok_identity, ok_events)
    assert ok["result"] == "MATCH", ok["reasons"]


def test_workorder_and_sn_mismatch_cannot_splice_another_piece():
    identity, events = play_pack(DEMO_DOCUMENT, "DEMO-A")
    spliced = deepcopy(events)
    for event in spliced:
        event["workorder_id"] = int(identity["workorder_id"]) + 1
        event["work_order_sn"] = "OTHER-SN"
    report, _ = _run(DEMO_DOCUMENT, "DEMO-A", identity, spliced)
    assert report["result"] != "MATCH"
    assert report["foreign_events"] or report["reviews"] or report["failures"]

    ok, _ = _run(DEMO_DOCUMENT, "DEMO-A", identity, events)
    assert ok["result"] == "MATCH", ok["reasons"]


def test_source_revision_and_missing_evidence_block_match():
    identity, events = play_pack(DEMO_DOCUMENT, "DEMO-A")
    wrong_source = deepcopy(events)
    for event in wrong_source:
        event["source_id"] = "other-cam"
    source_report, snapshot = _run(DEMO_DOCUMENT, "DEMO-A", identity, wrong_source)
    assert source_report["result"] != "MATCH"

    missing_evidence = deepcopy(events)
    for event in missing_evidence:
        event.pop("evidence_id", None)
    evidence_report, _ = _run(DEMO_DOCUMENT, "DEMO-A", identity, missing_evidence)
    assert evidence_report["result"] != "MATCH"
    assert evidence_report.get("invalid")

    stale = replay_events(
        snapshot,
        {
            **identity,
            "template_revision": "0" * 64,
            "station_code": "DEMO-A",
            "source_id": "sim-a",
        },
        events,
    )
    assert stale["result"] != "MATCH"

    ok, _ = _run(DEMO_DOCUMENT, "DEMO-A", identity, events)
    assert ok["result"] == "MATCH", ok["reasons"]


def test_allowed_lots_and_substitutes_follow_process_rules():
    document = deepcopy(DEMO_DOCUMENT)
    document["process"]["materials"][0]["allowed_lots"] = ["LOT-1"]
    document["process"]["materials"][0]["substitutes"] = ["A2"]
    document["process"]["materials"].append({"part_no": "A2", "allowed_slots": ["S1"]})

    identity, events = play_pack(document, "DEMO-A")
    no_lot, _ = _run(document, "DEMO-A", identity, events)
    assert no_lot["result"] != "MATCH"

    identity_ok = new_identity("DEMO-A")
    factory = EventFactory(identity_ok, "sim-a")
    slots = station_slots(document, "DEMO-A")
    target_a, target_b = _center_of(slots["S1"]), _center_of(slots["S2"])
    factory.observe([])
    move_and_stable(factory, "a-1", "A", [target_a[0], 0.1], target_a)
    for event in factory.events:
        for item in event.get("instances") or []:
            if item.get("part_no") == "A":
                item["lot"] = "LOT-1"
    move_and_stable(
        factory,
        "b-1",
        "B",
        [target_b[0], 0.1],
        target_b,
        hold=[_instance("a-1", "A", target_a, lot="LOT-1")],
    )
    factory.checkpoint()
    factory.end()
    lot_ok, _ = _run(document, "DEMO-A", identity_ok, factory.events)
    assert lot_ok["result"] == "MATCH", lot_ok["reasons"]

    identity_sub = new_identity("DEMO-A")
    factory = EventFactory(identity_sub, "sim-a")
    factory.observe([])
    move_and_stable(factory, "a2-1", "A2", [target_a[0], 0.1], target_a)
    for event in factory.events:
        for item in event.get("instances") or []:
            if item.get("part_no") == "A2":
                item["lot"] = "LOT-1"
    move_and_stable(
        factory,
        "b-1",
        "B",
        [target_b[0], 0.1],
        target_b,
        hold=[_instance("a2-1", "A2", target_a, lot="LOT-1")],
    )
    factory.checkpoint()
    factory.end()
    substituted, _ = _run(document, "DEMO-A", identity_sub, factory.events)
    assert substituted["result"] == "MATCH", substituted["reasons"]

    identity_bad = new_identity("DEMO-A")
    factory = EventFactory(identity_bad, "sim-a")
    factory.observe([])
    move_and_stable(factory, "a-1", "A", [target_a[0], 0.1], target_a)
    for event in factory.events:
        for item in event.get("instances") or []:
            if item.get("part_no") == "A":
                item["lot"] = "LOT-9"
    move_and_stable(
        factory,
        "b-1",
        "B",
        [target_b[0], 0.1],
        target_b,
        hold=[_instance("a-1", "A", target_a, lot="LOT-9")],
    )
    factory.checkpoint()
    factory.end()
    wrong_lot, _ = _run(document, "DEMO-A", identity_bad, factory.events)
    assert wrong_lot["result"] == "NG"


def test_checkpoint_id_and_step_array_order_do_not_change_judgement():
    reversed_doc = deepcopy(DEMO_DOCUMENT)
    reversed_doc["process"]["steps"] = list(reversed(reversed_doc["process"]["steps"]))
    identity, events = play_pack(reversed_doc, "DEMO-A")
    reversed_report, _ = _run(reversed_doc, "DEMO-A", identity, events)
    assert reversed_report["result"] == "MATCH", reversed_report["reasons"]

    document = deepcopy(DEMO_DOCUMENT)
    document["process"]["steps"].append(
        {
            "step_id": "after_b",
            "capability": "inspect",
            "version": 1,
            "depends_on": ["load_b"],
            "require_current_slots": ["S2"],
        }
    )
    identity, events = play_pack(DEMO_DOCUMENT, "DEMO-A", order=("B", "A"))
    only_final = deepcopy(events)
    report, _ = _run(document, "DEMO-A", identity, only_final)
    after_b = next(step for step in report["steps"] if step["step_id"] == "after_b")
    assert after_b["state"] != "passed"
    assert report["result"] != "MATCH"

    identity_ok, events_ok = play_pack(DEMO_DOCUMENT, "DEMO-A", order=("B", "A"))
    head, checkpoint, end = (
        events_ok[:-2],
        deepcopy(events_ok[-2]),
        deepcopy(events_ok[-1]),
    )
    extra = deepcopy(checkpoint)
    extra["event_id"] = uuid4().hex
    extra["evidence_id"] = uuid4().hex
    extra["checkpoint_id"] = "after_b"
    extra["sequence"] = checkpoint["sequence"]
    extra["captured_at"] = checkpoint["captured_at"] - 0.05
    checkpoint["sequence"] = extra["sequence"] + 1
    end["sequence"] = checkpoint["sequence"] + 1
    both, _ = _run(document, "DEMO-A", identity_ok, head + [extra, checkpoint, end])
    assert both["result"] == "MATCH", both["reasons"]
    assert (
        next(step for step in both["steps"] if step["step_id"] == "after_b")["state"]
        == "passed"
    )


def _scan_document() -> dict:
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
    document["station_profiles"][0]["devices"] = {
        "scanner": "scan-1",
        "mes": "mes-shadow",
    }
    document["station_profiles"][1]["devices"] = {
        "scanner": "scan-1",
        "mes": "mes-shadow",
    }
    return document


def test_scan_bind_and_fasten_receipts_are_consumed_and_conflicts_block_match():
    document = _scan_document()

    def _visual_prefix(events):
        return [event for event in events if event["kind"] in {"observe", "checkpoint"}]

    identity, events = play_pack(document, "DEMO-A")
    prefix = _visual_prefix(events)
    factory = EventFactory(identity, "scan-1")
    factory.clock = prefix[-1]["captured_at"]
    factory.raw("scan", code=identity["work_order_sn"], trusted=True)
    factory.source_id = "mes-shadow"
    factory.raw(
        "bind",
        result="SUCCESS",
        work_order_sn=identity["work_order_sn"],
        binding_id="bind-ok",
    )
    factory.source_id = "sim-a"
    factory._source_seq["sim-a"] = prefix[-1]["sequence"]
    factory.end()
    ok, _ = _run(document, "DEMO-A", identity, prefix + factory.events)
    assert ok["result"] == "MATCH", ok["reasons"]

    identity_bad, events_bad = play_pack(document, "DEMO-A")
    prefix_bad = _visual_prefix(events_bad)
    factory = EventFactory(identity_bad, "scan-1")
    factory.clock = prefix_bad[-1]["captured_at"]
    factory.raw("scan", code="WRONG", trusted=True)
    factory.source_id = "mes-shadow"
    factory.raw("bind", result="SUCCESS", work_order_sn=identity_bad["work_order_sn"])
    factory.source_id = "sim-a"
    factory._source_seq["sim-a"] = prefix_bad[-1]["sequence"]
    factory.end()
    wrong, _ = _run(document, "DEMO-A", identity_bad, prefix_bad + factory.events)
    assert wrong["result"] == "NG"

    identity_miss, events_miss = play_pack(document, "DEMO-A")
    missing, _ = _run(
        document,
        "DEMO-A",
        identity_miss,
        _visual_prefix(events_miss) + [events_miss[-1]],
    )
    assert missing["result"] != "MATCH"

    fasten_doc = {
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
                    "step_id": "final",
                    "capability": "inspect",
                    "version": 1,
                    "depends_on": ["hole_1"],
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
    identity = new_identity("FAST-1")
    factory = EventFactory(identity, "drv-1")
    fastened_event = factory.raw(
        "device_result",
        receipt_id="r1",
        hole_id="H1",
        program="P1",
        result="OK",
        tool_cycle=1,
    )
    fastened_event["source_id"] = "drv-1"
    factory.source_id = "tool-1"
    factory.checkpoint("final")
    factory.end()
    fastened, _ = _run(fasten_doc, "FAST-1", identity, factory.events)
    assert fastened["result"] == "MATCH", fastened["reasons"]

    identity_dup = new_identity("FAST-1")
    factory = EventFactory(identity_dup, "drv-1")
    first = factory.raw(
        "device_result",
        receipt_id="r1",
        hole_id="H1",
        program="P1",
        result="OK",
        tool_cycle=1,
    )
    first["source_id"] = "drv-1"
    second = factory.raw(
        "device_result",
        receipt_id="r2",
        hole_id="H1",
        program="P1",
        result="OK",
        tool_cycle=2,
    )
    second["source_id"] = "drv-1"
    factory.source_id = "tool-1"
    factory.checkpoint("final")
    factory.end()
    duplicated, _ = _run(fasten_doc, "FAST-1", identity_dup, factory.events)
    assert duplicated["result"] == "NG"


def test_copy_station_keeps_originals_and_adds_unbound_copy():
    copied = copy_process_for_station(DEMO_DOCUMENT, "DEMO-A")
    codes = [item["station_code"] for item in copied["station_profiles"]]
    assert codes[:2] == ["DEMO-A", "DEMO-B"]
    assert "DEMO-A-COPY" in codes
    original = next(
        item for item in copied["station_profiles"] if item["station_code"] == "DEMO-A"
    )
    clone = next(
        item
        for item in copied["station_profiles"]
        if item["station_code"] == "DEMO-A-COPY"
    )
    assert original["slots"] == DEMO_DOCUMENT["station_profiles"][0]["slots"]
    assert clone["slots"] == original["slots"]
    assert clone.get("needs_recalibration") is True
    assert not clone.get("camera_id")
    assert clone.get("source") != original["source"]


def test_generic_replay_does_not_require_a_b_or_s1_s2():
    document = deepcopy(DEMO_DOCUMENT)
    document["process"]["id"] = "custom_pack"
    document["process"]["steps"][0].update({"part_no": "LEFT", "slot_id": "BOX-L"})
    document["process"]["steps"][1].update({"part_no": "RIGHT", "slot_id": "BOX-R"})
    document["process"]["steps"][2]["require_current_slots"] = ["BOX-L", "BOX-R"]
    document["process"]["materials"] = [
        {"part_no": "LEFT", "allowed_slots": ["BOX-L"]},
        {"part_no": "RIGHT", "allowed_slots": ["BOX-R"]},
    ]
    document["process"]["controlled_slots"] = ["BOX-L", "BOX-R"]
    document["station_profiles"] = [
        {
            "station_code": "CELL-9",
            "source": "cam-9",
            "slots": {"BOX-L": [0.1, 0.3, 0.4, 0.8], "BOX-R": [0.6, 0.3, 0.9, 0.8]},
        }
    ]
    identity, events = play_pack(document, "CELL-9")
    report, _ = _run(document, "CELL-9", identity, events)
    assert report["result"] == "MATCH", report["reasons"]

    swapped = deepcopy(document)
    swapped["station_profiles"][0]["slots"] = {
        "BOX-L": [0.6, 0.3, 0.9, 0.8],
        "BOX-R": [0.1, 0.3, 0.4, 0.8],
    }
    identity_bad, events_bad = play_pack(document, "CELL-9")
    bad, _ = _run(swapped, "CELL-9", identity_bad, events_bad)
    assert bad["result"] != "MATCH"


def test_missing_config_file_fails_instead_of_demo_fallback():
    missing = ROOT / "eval" / "workflow_missing_should_not_exist.v1.json"
    completed = run(
        [
            sys.executable,
            "-B",
            str(ROOT / "scripts/replay_workflow.py"),
            "--config",
            str(missing),
            "--station",
            "DEMO-A",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode != 0
    assert "MATCH" not in completed.stdout
    present = run(
        [
            sys.executable,
            "-B",
            str(ROOT / "scripts/replay_workflow.py"),
            "--config",
            str(ROOT / "eval/workflow_demo.v1.json"),
            "--station",
            "DEMO-A",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert present.returncode == 0
    assert "MATCH" in present.stdout


def test_unimplemented_capability_is_not_marked_reusable():
    assert classify_reuse("place") == "REUSED"
    assert classify_reuse("scan") == "REUSED"
    assert classify_reuse("fasten") == "REUSED"
    assert classify_reuse("orientation") == "UNRESOLVED"
    assert classify_reuse("install") == "UNRESOLVED"
    rows = candidates_from_legacy_steps(
        [
            {"name": "扫码", "action_type": "scan"},
            {"name": "锁付", "action_type": "fasten"},
            {"name": "点胶", "action_type": "dispense"},
        ]
    )
    assert rows[0]["status"] == "REUSED"
    assert rows[1]["status"] == "REUSED"
    assert rows[2]["status"] == "UNRESOLVED"
    assert "fasten" in CAPABILITIES
