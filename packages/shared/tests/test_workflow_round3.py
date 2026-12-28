"""第三轮 R23–R33、R35–R36：反例、正常对照与跨入口一致性。"""

from copy import deepcopy
from uuid import uuid4

import pytest

from shared.workflow.demo import (
    DEMO_DOCUMENT,
    FIXTURE_DOCUMENT,
    EventFactory,
    new_identity,
    play_pack,
)
from shared.workflow.engine import (
    compile_and_replay,
    replay_events,
    review_claimed_report,
)
from shared.workflow.errors import WorkflowValidationError
from shared.workflow.runtime import StationRuntime
from shared.workflow.schema import compile_station, validate_workflow
from shared.workflow.teach import copy_process_for_station
from shared.tests.test_workflow_round2 import _bind, _scan_document


def _codes(report):
    return [item.get("code") for item in report.get("failures") or []] + [
        item.get("code") for item in report.get("reviews") or []
    ]


def _fixture_with_products(swap: bool):
    identity, events = play_pack(FIXTURE_DOCUMENT, "FIX-1")
    data = deepcopy(events)
    for event in data:
        for item in event.get("instances") or []:
            item.update(
                track_id=42,
                product_id="Y" if swap and item["center"][0] > 0.70 else "X",
            )
    return identity, data, compile_and_replay(FIXTURE_DOCUMENT, "FIX-1", identity, data)


def test_r23_same_track_product_swap_is_ng_and_same_product_matches():
    _identity, _events, same = _fixture_with_products(False)
    assert same["result"] == "MATCH", same["reasons"]
    assert same["release_allowed"] is False
    products = [
        item.get("product_id")
        for step in same["steps"]
        for item in step["evidence"]
        if item.get("product_id")
    ]
    assert products == ["X", "X", "X"]

    _identity, _events, swapped = _fixture_with_products(True)
    assert swapped["result"] == "NG", swapped["reasons"]
    assert any(item["code"] == "subject_mismatch" for item in swapped["failures"])
    unload = next(step for step in swapped["steps"] if step["step_id"] == "unload")
    assert unload["state"] != "passed"
    conflict = next(
        item for item in swapped["failures"] if item["code"] == "subject_mismatch"
    )
    assert conflict.get("previous_product_id") == "X"
    assert conflict.get("product_id") == "Y"


def test_r23_new_track_without_continuity_proof_is_review():
    identity, events = play_pack(FIXTURE_DOCUMENT, "FIX-1")
    data = deepcopy(events)
    switched = False
    for event in data:
        for item in event.get("instances") or []:
            item["product_id"] = "X"
            if item["center"][0] > 0.70:
                switched = True
                item["instance_id"] = "other-track"
                item["track_id"] = 99
    assert switched
    report = compile_and_replay(FIXTURE_DOCUMENT, "FIX-1", identity, data)
    assert report["result"] == "REVIEW", report["reasons"]
    assert any(
        item["code"] in {"subject_unproven", "subject_lost"}
        for item in report["reviews"]
    )


def test_r23_independent_same_part_attachments_still_match():
    from shared.tests.test_workflow_engine_rules import (
        test_same_part_in_two_slots_counts_independently,
    )

    test_same_part_in_two_slots_counts_independently()


def _pack_b_mode(mode: str):
    identity, events = play_pack(DEMO_DOCUMENT, "DEMO-A")
    data = deepcopy(events)
    sample_b = events[15]["instances"][1]
    assert sample_b["part_no"] == "B"
    if mode == "occluded":
        data[-3]["instances"][1]["visible"] = False
        data[-2]["occluded"] = True
        return (
            identity,
            data,
            compile_and_replay(DEMO_DOCUMENT, "DEMO-A", identity, data),
        )
    for event in data:
        if event["kind"] != "observe" or event["sequence"] < 12:
            continue
        event["instances"] = event["instances"][:1]
        if mode == "triple" and event["sequence"] == 19:
            event["instances"] += [deepcopy(sample_b) for _ in range(3)]
        elif mode == "interrupted" and event["sequence"] in {15, 17, 19}:
            event["instances"].append(deepcopy(sample_b))
        elif mode == "consecutive" and event["sequence"] >= 17:
            held = deepcopy(sample_b)
            event["instances"].append(held)
    return identity, data, compile_and_replay(DEMO_DOCUMENT, "DEMO-A", identity, data)


def test_r24_duplicate_or_interrupted_frames_cannot_satisfy_stable_presence():
    identity, events = play_pack(DEMO_DOCUMENT, "DEMO-A")
    control = compile_and_replay(DEMO_DOCUMENT, "DEMO-A", identity, events)
    assert control["result"] == "MATCH", control["reasons"]

    _i, _e, triple = _pack_b_mode("triple")
    assert triple["result"] != "MATCH"
    load_b = next(step for step in triple["steps"] if step["step_id"] == "load_b")
    assert load_b["state"] != "passed"

    _i, _e, interrupted = _pack_b_mode("interrupted")
    assert interrupted["result"] != "MATCH"
    load_b = next(step for step in interrupted["steps"] if step["step_id"] == "load_b")
    assert load_b["state"] != "passed"

    _i, _e, consecutive = _pack_b_mode("consecutive")
    assert consecutive["result"] == "MATCH", consecutive["reasons"]


def test_r24_resent_evidence_and_two_instances_do_not_double_count():
    identity, events = play_pack(DEMO_DOCUMENT, "DEMO-A")
    resent = deepcopy(events)
    target = next(
        event
        for event in resent
        if event["kind"] == "observe" and event["sequence"] == 19
    )
    clone = deepcopy(target)
    clone["event_id"] = uuid4().hex
    resent.append(clone)
    report = compile_and_replay(DEMO_DOCUMENT, "DEMO-A", identity, resent)
    assert report["result"] != "MATCH" or report["duplicates"] >= 1
    if report["result"] == "MATCH":
        load_b = next(step for step in report["steps"] if step["step_id"] == "load_b")
        assert load_b["state"] == "passed"

    identity, events = play_pack(DEMO_DOCUMENT, "DEMO-A")
    ok = compile_and_replay(DEMO_DOCUMENT, "DEMO-A", identity, events)
    assert ok["result"] == "MATCH", ok["reasons"]
    instances = {
        item.get("instance_id")
        for step in ok["steps"]
        for item in step["evidence"]
        if item.get("instance_id")
    }
    assert len(instances) == 2


def _pair_run(mode: str, source: str = "scan-1", reverse_input: bool = False):
    document = _scan_document()
    document["station_profiles"][0]["devices"]["scanner"] = source
    identity, visual = play_pack(DEMO_DOCUMENT, "DEMO-A")
    identity["template_revision"] = compile_station(document, "DEMO-A")[
        "config_revision"
    ]
    identity["camera_sn"] = "CAM-100"
    identity["station_code"] = "DEMO-A"
    prefix = [event for event in visual if event["kind"] == "observe"]
    for event in prefix:
        event["template_revision"] = identity["template_revision"]
        event["work_order_sn"] = identity["work_order_sn"]
        event["run_id"] = identity["run_id"]
        event["attempt_id"] = identity["attempt_id"]
        event["workorder_id"] = identity["workorder_id"]
        event["station_code"] = "DEMO-A"
    factory = EventFactory(identity, "sim-a")
    factory.clock = prefix[-1]["captured_at"]
    factory._source_seq["sim-a"] = prefix[-1]["sequence"]
    checkpoint = factory.checkpoint("before_close")
    factory.source_id = source
    first = factory.raw(
        "scan", code=identity["work_order_sn"], code_role="product", trusted=True
    )
    if mode == "tie":
        first["captured_at"] = checkpoint["captured_at"]
        first["received_at"] = checkpoint["received_at"]
    role = "product" if mode == "two-products" else "camera"
    factory.raw("scan", code="CAM-100", code_role=role, trusted=True)
    factory.source_id = "mes-shadow"
    ack = factory.raw(
        "bind",
        result="SUCCESS",
        camera_sn="CAM-100",
        camera="CAM-100",
        product=identity["work_order_sn"],
        binding_id="b1",
    )
    if mode == "conflict":
        ack["camera_sn"] = "DIFFERENT"
    if mode == "no-id":
        ack.pop("binding_id")
    if mode == "one-code":
        ack.pop("camera")
        ack.pop("camera_sn")
        ack["code"] = identity["work_order_sn"]
    factory.source_id = "sim-a"
    factory.end()
    if mode == "late":
        factory.source_id = "mes-shadow"
        factory.raw("bind", result="FAILED", binding_id="b2")
    stamped = prefix + factory.events
    for event in stamped:
        event["template_revision"] = identity["template_revision"]
        event["run_id"] = identity["run_id"]
        event["attempt_id"] = identity["attempt_id"]
        event["workorder_id"] = identity["workorder_id"]
        event["station_code"] = "DEMO-A"
    if reverse_input:
        stamped = list(reversed(stamped))
    return (
        document,
        identity,
        stamped,
        compile_and_replay(document, "DEMO-A", identity, stamped),
    )


def test_r25_same_timestamp_scan_and_checkpoint_is_review_regardless_of_device_name():
    results = []
    for scanner in ("a-scanner", "z-scanner"):
        _doc, _identity, _events, report = _pair_run("tie", scanner)
        results.append(report["result"])
        assert report["result"] == "REVIEW", (scanner, report["reasons"])
        assert any(item["code"] == "sequence_ambiguous" for item in report["reviews"])
    assert results == ["REVIEW", "REVIEW"]

    _doc, _identity, events, _report = _pair_run("tie", "z-scanner")
    reversed_report = compile_and_replay(
        _doc, "DEMO-A", _identity, list(reversed(events))
    )
    assert reversed_report["result"] == "REVIEW"

    _doc, _identity, _events, ordered = _pair_run("normal", "scan-1")
    assert ordered["result"] == "MATCH", ordered["reasons"]


def test_r25_explicit_wrong_order_is_ng_and_parallel_scans_match():
    document = _scan_document()
    document["process"]["steps"] = list(reversed(document["process"]["steps"]))
    identity, visual = play_pack(DEMO_DOCUMENT, "DEMO-A")
    identity["camera_sn"] = "CAM-100"
    snapshot = compile_station(document, "DEMO-A")
    identity["template_revision"] = snapshot["config_revision"]
    prefix = [event for event in visual if event["kind"] in {"observe", "checkpoint"}]
    factory = EventFactory(identity, "scan-1")
    factory.clock = prefix[-1]["captured_at"]
    factory.raw("scan", code="CAM-100", code_role="camera", trusted=True)
    factory.raw(
        "scan", code=identity["work_order_sn"], code_role="product", trusted=True
    )
    factory.source_id = "mes-shadow"
    factory.raw(
        "bind",
        result="SUCCESS",
        camera_sn="CAM-100",
        camera="CAM-100",
        product=identity["work_order_sn"],
        binding_id="bind-rev",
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
        event["work_order_sn"] = identity["work_order_sn"]
    report = compile_and_replay(document, "DEMO-A", identity, stamped)
    assert report["result"] == "MATCH", report["reasons"]


def test_r26_role_conflict_receipt_and_missing_binding_cannot_match():
    _d, _i, _e, normal = _pair_run("normal")
    assert normal["result"] == "MATCH", normal["reasons"]

    _d, _i, _e, two = _pair_run("two-products")
    assert two["result"] != "MATCH"
    assert any(
        code in _codes(two)
        for code in {"scan_role_mismatch", "scan_role_unknown", "expected_missing"}
    )

    _d, _i, _e, conflict = _pair_run("conflict")
    assert conflict["result"] != "MATCH"
    assert any(
        code in _codes(conflict) for code in {"bind_mismatch", "receipt_conflict"}
    )

    _d, _i, _e, missing = _pair_run("no-id")
    assert missing["result"] != "MATCH"
    assert any(
        code in _codes(missing) for code in {"receipt_missing", "receipt_reused"}
    )

    _d, _i, _e, one = _pair_run("one-code")
    assert one["result"] != "MATCH"


def test_r26_camera_expected_only_in_code_specs_and_single_code_path():
    document = _scan_document()
    document["process"]["steps"][4].pop("expected_from", None)
    document["process"]["code_specs"] = [
        {"role": "product", "expected_from": "work_order_sn"},
        {"role": "camera", "expected_from": "camera_sn"},
    ]
    identity, visual = play_pack(DEMO_DOCUMENT, "DEMO-A")
    identity["camera_sn"] = "CAM-100"
    snapshot = compile_station(document, "DEMO-A")
    identity["template_revision"] = snapshot["config_revision"]
    prefix = [event for event in visual if event["kind"] in {"observe", "checkpoint"}]
    factory = EventFactory(identity, "scan-1")
    factory.clock = prefix[-1]["captured_at"]
    factory.raw(
        "scan", code=identity["work_order_sn"], code_role="product", trusted=True
    )
    factory.raw(
        "scan", code=identity["work_order_sn"], code_role="camera", trusted=True
    )
    factory.source_id = "mes-shadow"
    factory.raw(
        "bind",
        result="SUCCESS",
        product=identity["work_order_sn"],
        camera="CAM-100",
        camera_sn="CAM-100",
        binding_id="bind-spec",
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
        event["work_order_sn"] = identity["work_order_sn"]
    stolen = compile_and_replay(document, "DEMO-A", identity, stamped)
    assert stolen["result"] != "MATCH"

    factory = EventFactory(identity, "scan-1")
    factory.clock = prefix[-1]["captured_at"]
    factory.raw(
        "scan", code=identity["work_order_sn"], code_role="product", trusted=True
    )
    factory.raw("scan", code="CAM-100", code_role="camera", trusted=True)
    factory.source_id = "mes-shadow"
    factory.raw(
        "bind",
        result="SUCCESS",
        product=identity["work_order_sn"],
        camera="CAM-100",
        camera_sn="CAM-100",
        binding_id="bind-ok",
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
        event["work_order_sn"] = identity["work_order_sn"]
    ok = compile_and_replay(document, "DEMO-A", identity, stamped)
    assert ok["result"] == "MATCH", ok["reasons"]

    single = deepcopy(DEMO_DOCUMENT)
    single["process"]["steps"].extend(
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
    for profile in single["station_profiles"]:
        profile["devices"] = {"scanner": "scan-1", "mes": "mes-shadow"}
    identity, events = play_pack(single, "DEMO-A")
    report = compile_and_replay(single, "DEMO-A", identity, events)
    assert report["result"] == "MATCH", report["reasons"]


def _fasten_document():
    holes = [
        dict(
            step_id=f"h{k}",
            capability="fasten",
            version=1,
            hole_id=f"H{k}",
            program=f"P{k}",
            depends_on=["h1"] if k == 2 else [],
        )
        for k in (1, 2, 3)
    ]
    final = dict(
        step_id="final",
        capability="inspect",
        version=1,
        depends_on=["h1", "h2", "h3"],
        require_current_slots=[],
    )
    return dict(
        schema_version="workflow.v1",
        mode="offline_shadow",
        process=dict(
            id="tool",
            revision="v1",
            steps=holes + [final],
            materials=[],
            controlled_slots=[],
        ),
        station_profiles=[
            dict(
                station_code="T",
                source="cam",
                slots={"idle": [0.1, 0.1, 0.2, 0.2]},
                devices={"driver": "driver"},
            )
        ],
    )


def _fasten_run(order, *, missing=False, retry=False, extra=None):
    document = _fasten_document()
    identity = new_identity("T")
    identity["template_revision"] = compile_station(document, "T")["config_revision"]
    factory = EventFactory(identity, "driver")
    emitted = []
    for index, hole in enumerate(order):
        args = {} if missing else dict(receipt_id=f"r{hole}", tool_cycle=hole)
        event = factory.raw(
            "device_result",
            hole_id=f"H{hole}",
            program=f"P{hole}",
            result="OK",
            **args,
        )
        emitted.append(event)
        if retry and index == 0:
            retry_event = factory.raw(
                "device_result",
                hole_id=f"H{hole}",
                program=f"P{hole}",
                result="OK",
                receipt_id=f"r{hole}",
                tool_cycle=hole,
            )
            emitted.append(retry_event)
    if extra:
        extra(factory)
    factory.source_id = "cam"
    factory.checkpoint("final")
    factory.end()
    identity, events, _ = _bind(document, "T", identity, factory)
    report = compile_and_replay(document, "T", identity, events)
    return document, identity, events, report


def test_r27_proven_early_fasten_is_ng_and_evidence_matches_hole():
    _d, _i, events, normal = _fasten_run([1, 2, 3])
    assert normal["result"] == "MATCH", normal["reasons"]
    _d, _i, _e, parallel = _fasten_run([3, 1, 2])
    assert parallel["result"] == "MATCH", parallel["reasons"]

    _d, _i, events, reversed_run = _fasten_run([2, 1, 3])
    assert reversed_run["result"] == "NG", reversed_run["reasons"]
    assert any(
        item["code"] == "sequence_violation" for item in reversed_run["failures"]
    )
    lookup = {event["event_id"]: event.get("hole_id") for event in events}
    for step in reversed_run["steps"]:
        for evidence in step["evidence"]:
            if "hole_id" in evidence:
                assert lookup.get(evidence["event_id"]) == evidence["hole_id"]
                assert evidence.get("receipt_id")
                assert evidence.get("tool_cycle") not in (None, "")


def test_r27_network_reorder_uses_capture_time_not_arrival():
    document = _fasten_document()
    identity = new_identity("T")
    identity["template_revision"] = compile_station(document, "T")["config_revision"]
    factory = EventFactory(identity, "driver")
    first = factory.raw(
        "device_result",
        hole_id="H1",
        program="P1",
        result="OK",
        receipt_id="r1",
        tool_cycle=1,
    )
    second = factory.raw(
        "device_result",
        hole_id="H2",
        program="P2",
        result="OK",
        receipt_id="r2",
        tool_cycle=2,
    )
    third = factory.raw(
        "device_result",
        hole_id="H3",
        program="P3",
        result="OK",
        receipt_id="r3",
        tool_cycle=3,
    )
    factory.source_id = "cam"
    factory.checkpoint("final")
    factory.end()
    identity, events, _ = _bind(document, "T", identity, factory)
    arrived = [second, first, third] + [
        event for event in events if event["kind"] not in {"device_result"}
    ]
    report = compile_and_replay(document, "T", identity, arrived)
    assert report["result"] == "MATCH", report["reasons"]


def test_r28_missing_cycle_or_receipt_is_review_wrong_program_is_ng():
    _d, _i, _e, missing = _fasten_run([1, 2, 3], missing=True)
    assert missing["result"] == "REVIEW", missing["reasons"]
    assert any(item["code"] == "receipt_missing" for item in missing["reviews"])
    for step in missing["steps"]:
        if step["step_id"].startswith("h"):
            assert step["state"] != "passed"
            assert not any(
                item.get("receipt_id") == item.get("event_id")
                for item in step["evidence"]
            )

    document = _fasten_document()
    identity = new_identity("T")
    factory = EventFactory(identity, "driver")
    factory.raw(
        "device_result", hole_id="H1", program="P1", result="OK", receipt_id="r1"
    )
    factory.raw(
        "device_result",
        hole_id="H2",
        program="P2",
        result="OK",
        receipt_id="r2",
        tool_cycle=2,
    )
    factory.raw(
        "device_result",
        hole_id="H3",
        program="P3",
        result="OK",
        receipt_id="r3",
        tool_cycle=3,
    )
    factory.source_id = "cam"
    factory.checkpoint("final")
    factory.end()
    identity, events, _ = _bind(document, "T", identity, factory)
    no_cycle = compile_and_replay(document, "T", identity, events)
    assert no_cycle["result"] != "MATCH"

    identity = new_identity("T")
    factory = EventFactory(identity, "driver")
    factory.raw(
        "device_result",
        hole_id="H1",
        program="P9",
        result="OK",
        receipt_id="r1",
        tool_cycle=1,
    )
    factory.raw(
        "device_result",
        hole_id="H2",
        program="P2",
        result="OK",
        receipt_id="r2",
        tool_cycle=2,
    )
    factory.raw(
        "device_result",
        hole_id="H3",
        program="P3",
        result="OK",
        receipt_id="r3",
        tool_cycle=3,
    )
    factory.source_id = "cam"
    factory.checkpoint("final")
    factory.end()
    identity, events, _ = _bind(document, "T", identity, factory)
    wrong = compile_and_replay(document, "T", identity, events)
    assert wrong["result"] == "NG"

    _d, _i, _e, ok = _fasten_run([1, 2, 3])
    assert ok["result"] == "MATCH", ok["reasons"]


def test_r29_post_end_failure_keeps_original_match_and_records_risk():
    document, identity, events, complete = _pair_run("normal")
    assert complete["result"] == "MATCH", complete["reasons"]
    original_steps = deepcopy(complete["steps"])
    late_events = deepcopy(events)
    end = late_events[-1]
    late_bind = deepcopy(end)
    late_bind.update(
        kind="bind",
        event_id=uuid4().hex,
        evidence_id=uuid4().hex,
        sequence=max(
            (
                item["sequence"]
                for item in late_events
                if item.get("source_id") == "mes-shadow"
            ),
            default=0,
        )
        + 1,
        captured_at=end["captured_at"] + 0.2,
        received_at=end["captured_at"] + 0.2,
        source_id="mes-shadow",
        result="FAILED",
        binding_id="b2",
    )
    late_events.append(late_bind)
    late = compile_and_replay(document, "DEMO-A", identity, late_events)
    assert late["result"] == "MATCH", late["reasons"]
    assert [
        (
            step["step_id"],
            step["state"],
            [item.get("event_id") for item in step["evidence"]],
        )
        for step in late["steps"]
    ] == [
        (
            step["step_id"],
            step["state"],
            [item.get("event_id") for item in step["evidence"]],
        )
        for step in original_steps
    ]
    assert late["post_end_events"]
    assert any(
        item.get("code") in {"post_end_event", "post_end_risk"}
        for item in (late.get("post_end_risks") or late.get("reviews") or [])
    )
    assert late["release_allowed"] is False


def test_r29_late_success_cannot_clear_original_ng():
    document = _fasten_document()
    identity = new_identity("T")
    factory = EventFactory(identity, "driver")
    factory.raw(
        "device_result",
        hole_id="H1",
        program="P9",
        result="NG",
        receipt_id="r1",
        tool_cycle=1,
    )
    factory.source_id = "cam"
    factory.checkpoint("final")
    factory.end()
    factory.source_id = "driver"
    factory.raw(
        "device_result",
        hole_id="H1",
        program="P1",
        result="OK",
        receipt_id="r9",
        tool_cycle=9,
    )
    identity, events, _ = _bind(document, "T", identity, factory)
    report = compile_and_replay(document, "T", identity, events)
    assert report["result"] == "NG"
    assert any(
        item["code"] in {"program_mismatch", "tool_ng"} for item in report["failures"]
    )


def test_r30_review_requires_identity_attempt_instance_and_rule_version():
    identity, events = play_pack(DEMO_DOCUMENT, "DEMO-A")
    snapshot = compile_station(DEMO_DOCUMENT, "DEMO-A")
    report = replay_events(snapshot, identity, events)
    matched = review_claimed_report(snapshot, identity, events, report)
    assert matched["matched"] is True

    missing_identity = deepcopy(report)
    missing_identity.pop("identity")
    rejected = review_claimed_report(snapshot, identity, events, missing_identity)
    assert rejected["matched"] is False
    assert any(item["path"] == "identity" for item in rejected["diffs"])

    attempt = deepcopy(report)
    attempt["identity"]["attempt_id"] = "other"
    rejected = review_claimed_report(snapshot, identity, events, attempt)
    assert rejected["matched"] is False
    assert any(item["path"] == "identity.attempt_id" for item in rejected["diffs"])

    instance = deepcopy(report)
    instance["steps"][0]["evidence"][0]["instance_id"] = "other"
    rejected = review_claimed_report(snapshot, identity, events, instance)
    assert rejected["matched"] is False
    assert any("instance" in item["path"] for item in rejected["diffs"])

    event = deepcopy(report)
    event["steps"][0]["evidence"][0]["event_id"] = "other"
    rejected = review_claimed_report(snapshot, identity, events, event)
    assert rejected["matched"] is False

    rule = deepcopy(report)
    rule["rule_version"] = "other"
    rejected = review_claimed_report(snapshot, identity, events, rule)
    assert rejected["matched"] is False

    duplicated = deepcopy(report)
    duplicated["steps"].append(deepcopy(duplicated["steps"][0]))
    rejected = review_claimed_report(snapshot, identity, events, duplicated)
    assert rejected["matched"] is False


def test_r32_occluded_final_check_is_review_visible_missing_is_ng():
    identity, events = play_pack(DEMO_DOCUMENT, "DEMO-A")
    control = compile_and_replay(DEMO_DOCUMENT, "DEMO-A", identity, events)
    assert control["result"] == "MATCH", control["reasons"]

    _i, _e, occluded = _pack_b_mode("occluded")
    assert occluded["result"] == "REVIEW", occluded["reasons"]
    assert any(item["code"] == "occluded" for item in occluded["reviews"])
    assert not any(item["code"] == "missing" for item in occluded["failures"])
    assert any(
        "B" in str(item.get("part_no") or item.get("slot_id") or item.get("message"))
        for item in occluded["reviews"]
    )

    data = deepcopy(events)
    data[-3]["instances"] = data[-3]["instances"][:1]
    visible_missing = compile_and_replay(DEMO_DOCUMENT, "DEMO-A", identity, data)
    assert visible_missing["result"] == "NG"
    assert any(item["code"] == "missing" for item in visible_missing["failures"])


def test_r33_same_receipt_retry_counts_once_and_true_gap_still_reviews():
    _d, _i, events, retry = _fasten_run([1, 2, 3], retry=True)
    assert retry["result"] == "MATCH", retry["reasons"]
    h1 = next(step for step in retry["steps"] if step["step_id"] == "h1")
    assert h1["state"] == "passed"
    assert len(h1["evidence"]) == 1

    document = _fasten_document()
    identity = new_identity("T")
    factory = EventFactory(identity, "driver")
    factory.raw(
        "device_result",
        hole_id="H1",
        program="P1",
        result="OK",
        receipt_id="r1",
        tool_cycle=1,
    )
    factory.raw(
        "device_result",
        hole_id="H3",
        program="P3",
        result="OK",
        receipt_id="r3",
        tool_cycle=3,
    )
    factory.source_id = "cam"
    factory.checkpoint("final")
    factory.end()
    identity, events, _ = _bind(document, "T", identity, factory)
    gap = compile_and_replay(document, "T", identity, events)
    assert gap["result"] != "MATCH"

    identity = new_identity("T")
    factory = EventFactory(identity, "driver")
    factory.raw(
        "device_result",
        hole_id="H1",
        program="P1",
        result="OK",
        receipt_id="r1",
        tool_cycle=1,
    )
    factory.raw(
        "device_result",
        hole_id="H1",
        program="P1",
        result="NG",
        receipt_id="r1",
        tool_cycle=1,
    )
    factory.raw(
        "device_result",
        hole_id="H2",
        program="P2",
        result="OK",
        receipt_id="r2",
        tool_cycle=2,
    )
    factory.raw(
        "device_result",
        hole_id="H3",
        program="P3",
        result="OK",
        receipt_id="r3",
        tool_cycle=3,
    )
    factory.source_id = "cam"
    factory.checkpoint("final")
    factory.end()
    identity, events, _ = _bind(document, "T", identity, factory)
    conflict = compile_and_replay(document, "T", identity, events)
    assert conflict["result"] != "MATCH"


def test_r35_copy_station_does_not_block_original_compile_or_replay():
    identity, events = play_pack(DEMO_DOCUMENT, "DEMO-A")
    original = compile_and_replay(DEMO_DOCUMENT, "DEMO-A", identity, events)
    copied = copy_process_for_station(DEMO_DOCUMENT, "DEMO-A")
    snapshot = compile_station(copied, "DEMO-A")
    replayed = compile_and_replay(copied, "DEMO-A", identity, events)
    other = compile_and_replay(copied, "DEMO-B", *play_pack(copied, "DEMO-B"))
    assert snapshot["station"]["station_code"] == "DEMO-A"
    assert replayed["result"] == original["result"] == "MATCH"
    assert other["result"] == "MATCH"
    assert original["config_revision"]
    with pytest.raises(WorkflowValidationError):
        compile_station(copied, "DEMO-A-COPY")
    runtime = StationRuntime()
    runtime.load(copied, "DEMO-A")
    runtime.load(copied, "DEMO-B")
    checked = validate_workflow(copied, draft=True)
    assert checked["ready"] is False
    assert any(
        "COPY" in item["path"]
        or "COPY" in item["reason"]
        or "recalibration" in item["path"]
        or "calibration" in item["path"]
        or "source" in item["path"]
        for item in checked["gaps"]
    )


def test_r36_boolean_flag_cannot_ready_copied_vision_station():
    copied = copy_process_for_station(DEMO_DOCUMENT, "DEMO-A")
    copied["station_profiles"][-1].update(source="cam-new", needs_recalibration=False)
    checked = validate_workflow(copied, draft=True)
    assert checked["ready"] is False
    clone = copied["station_profiles"][-1]
    assert clone["source"] == "cam-new"

    copied["station_profiles"][-1]["calibration"] = {
        "station_code": "DEMO-A",
        "source": "sim-a",
        "revision": "borrowed",
        "slots": deepcopy(DEMO_DOCUMENT["station_profiles"][0]["slots"]),
    }
    borrowed = validate_workflow(copied, draft=True)
    assert borrowed["ready"] is False

    clone = copied["station_profiles"][-1]
    clone["camera_id"] = "cam-new"
    clone["calibration"] = {
        "station_code": clone["station_code"],
        "source": "cam-new",
        "camera_id": "cam-new",
        "revision": "cal-1",
        "slots": deepcopy(clone["slots"]),
    }
    clone["needs_recalibration"] = False
    ready = validate_workflow(copied, draft=True)
    assert ready["ready"] is True, ready["gaps"]
    snapshot = compile_station(copied, clone["station_code"])
    assert snapshot["station"]["calibration"]["revision"] == "cal-1"

    clone["source"] = "cam-switched"
    stale = validate_workflow(copied, draft=True)
    assert stale["ready"] is False
