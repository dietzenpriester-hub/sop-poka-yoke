"""T01–T10 与治具严格顺序：同一内核、模拟观察输入。"""

from copy import deepcopy
from uuid import uuid4

from shared.workflow.demo import (
    DEMO_DOCUMENT,
    FIXTURE_DOCUMENT,
    EventFactory,
    _center_of,
    _instance,
    clone_events_for_run,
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
from shared.workflow.schema import compile_station


def _run(document, station, identity, events):
    snapshot = compile_station(document, station)
    identity = {
        **identity,
        "template_revision": snapshot["config_revision"],
        "station_code": identity.get("station_code") or station,
        "source_id": identity.get("source_id") or snapshot["station"]["source"],
    }
    stamped = []
    for event in events:
        item = dict(event)
        item["template_revision"] = identity["template_revision"]
        item.setdefault("station_code", identity["station_code"])
        item.setdefault("workorder_id", identity.get("workorder_id"))
        item.setdefault("work_order_sn", identity.get("work_order_sn"))
        item.setdefault("run_id", identity.get("run_id"))
        item.setdefault("attempt_id", identity.get("attempt_id"))
        stamped.append(item)
    return replay_events(snapshot, identity, stamped), snapshot


def test_t01_parallel_orders_match_on_station_a():
    for order in (("A", "B"), ("B", "A")):
        identity, events = play_pack(DEMO_DOCUMENT, "DEMO-A", order=order)
        report, _ = _run(DEMO_DOCUMENT, "DEMO-A", identity, events)
        assert report["result"] == "MATCH", report["reasons"]
        assert report["release_allowed"] is False
        passed = {step["step_id"]: step for step in report["steps"]}
        assert passed["load_a"]["state"] == "passed"
        assert passed["load_b"]["state"] == "passed"
        assert len(passed["load_a"]["evidence"]) == 1
        assert len(passed["load_b"]["evidence"]) == 1


def test_t02_replay_a_layout_on_b_is_mismatch_then_mirrored_match():
    identity, events = play_pack(DEMO_DOCUMENT, "DEMO-B", spatial_from="DEMO-A")
    report, _ = _run(DEMO_DOCUMENT, "DEMO-B", identity, events)
    assert report["result"] == "NG"
    assert any(item["code"] == "slot_mismatch" for item in report["failures"])

    identity_ok, events_ok = play_pack(DEMO_DOCUMENT, "DEMO-B")
    report_ok, _ = _run(DEMO_DOCUMENT, "DEMO-B", identity_ok, events_ok)
    assert report_ok["result"] == "MATCH", report_ok["reasons"]


def test_t03_repeated_a_frames_do_not_count_as_two_and_missing_b_is_ng():
    identity = new_identity("DEMO-A")
    factory = EventFactory(identity, "sim-a")
    slots = station_slots(DEMO_DOCUMENT, "DEMO-A")
    target_a = _center_of(slots["S1"])
    factory.observe([])
    move_and_stable(factory, "a-1", "A", [target_a[0], 0.1], target_a, stable_frames=8)
    factory.checkpoint()
    factory.end()
    report, _ = _run(DEMO_DOCUMENT, "DEMO-A", identity, factory.events)
    assert report["result"] == "NG"
    assert any(item["code"] == "missing" for item in report["failures"])
    load_a = next(step for step in report["steps"] if step["step_id"] == "load_a")
    assert len(load_a["evidence"]) == 1


def test_t04_extra_in_controlled_zone_vs_background():
    def run_extra(part_no: str, center: list[float], instance_id: str):
        identity, events = play_pack(DEMO_DOCUMENT, "DEMO-A")
        # 在检查点前插入额外观察
        extra_identity = identity
        factory_events = events[:-2]
        last = factory_events[-1]
        extra = deepcopy(last)
        extra["event_id"] = uuid4().hex
        extra["evidence_id"] = uuid4().hex
        extra["sequence"] = last["sequence"] + 1
        extra["captured_at"] = last["captured_at"] + 0.1
        extra["received_at"] = extra["captured_at"]
        extra["instances"] = list(last["instances"]) + [
            _instance(instance_id, part_no, center)
        ]
        checkpoint = deepcopy(events[-2])
        checkpoint["sequence"] = extra["sequence"] + 1
        checkpoint["event_id"] = uuid4().hex
        checkpoint["captured_at"] = extra["captured_at"] + 0.1
        checkpoint["received_at"] = checkpoint["captured_at"]
        end = deepcopy(events[-1])
        end["sequence"] = checkpoint["sequence"] + 1
        end["event_id"] = uuid4().hex
        end["captured_at"] = checkpoint["captured_at"] + 0.1
        end["received_at"] = end["captured_at"]
        report, _ = _run(
            DEMO_DOCUMENT,
            "DEMO-A",
            extra_identity,
            factory_events + [extra, checkpoint, end],
        )
        return report

    slots = station_slots(DEMO_DOCUMENT, "DEMO-A")
    second_a = run_extra("A", _center_of(slots["S1"]), "a-2")
    assert second_a["result"] == "NG"
    assert any(item["code"] == "over_qty" for item in second_a["failures"])

    mixed = run_extra("C", _center_of(slots["S2"]), "c-1")
    assert mixed["result"] == "NG"
    assert any(item["code"] == "mix" for item in mixed["failures"])

    background = run_extra("C", [0.5, 0.08], "c-bg")
    assert background["result"] == "MATCH", background["reasons"]


def test_t05_removal_invalidates_prior_pass():
    identity, events = play_pack(DEMO_DOCUMENT, "DEMO-A")
    slots = station_slots(DEMO_DOCUMENT, "DEMO-A")
    held_b = [item for item in events[-3]["instances"] if item["part_no"] == "B"]
    factory = EventFactory(identity, "sim-a")
    factory.sequence = events[-3]["sequence"]
    factory.clock = events[-3]["captured_at"]
    move_and_stable(
        factory,
        events[-3]["instances"][0]["instance_id"],
        "A",
        _center_of(slots["S1"]),
        [_center_of(slots["S1"])[0], 0.1],
        hold=held_b,
        stable_frames=2,
    )
    factory.checkpoint()
    factory.end()
    report, _ = _run(DEMO_DOCUMENT, "DEMO-A", identity, events[:-2] + factory.events)
    assert report["result"] == "NG"
    load_a = next(step for step in report["steps"] if step["step_id"] == "load_a")
    assert load_a["state"] == "invalidated"
    assert report["invalidations"]


def test_t06_occlusion_is_review_and_early_end_is_undecided():
    identity, events = play_pack(DEMO_DOCUMENT, "DEMO-A")
    occluded = deepcopy(events)
    occluded[-2]["occluded"] = True
    for item in occluded[-3]["instances"]:
        item["occluded"] = True
        item["visible"] = False
    report, _ = _run(DEMO_DOCUMENT, "DEMO-A", identity, occluded)
    assert report["result"] == "REVIEW"
    assert report["reviews"]

    identity2 = new_identity("DEMO-A")
    factory = EventFactory(identity2, "sim-a")
    slots = station_slots(DEMO_DOCUMENT, "DEMO-A")
    factory.observe([])
    placed = []
    for part, slot in (("A", "S1"), ("B", "S2")):
        target = _center_of(slots[slot])
        move_and_stable(
            factory, f"{part}-early", part, [target[0], 0.1], target, hold=placed
        )
        placed.append(_instance(f"{part}-early", part, target))
    factory.end()
    report2, _ = _run(DEMO_DOCUMENT, "DEMO-A", identity2, factory.events)
    assert report2["result"] == "UNDECIDED"


def test_t07_dedup_second_piece_conflict_and_cross_run():
    identity, events = play_pack(DEMO_DOCUMENT, "DEMO-A")
    resent = events[:5] + [deepcopy(events[4])] + events[5:]
    report, snapshot = _run(DEMO_DOCUMENT, "DEMO-A", identity, resent)
    assert report["result"] == "MATCH", report["reasons"]
    assert report["duplicates"] == 1

    conflicted = deepcopy(events)
    twin = deepcopy(conflicted[3])
    twin["instances"] = [_instance("other", "B", [0.2, 0.2])]
    conflicted.append(twin)
    report_conflict, _ = _run(DEMO_DOCUMENT, "DEMO-A", identity, conflicted)
    assert report_conflict["result"] == "REVIEW"
    assert report_conflict["conflicts"]

    other = new_identity("DEMO-A")
    foreign = deepcopy(events[4])
    foreign["event_id"] = uuid4().hex
    report_foreign, _ = _run(DEMO_DOCUMENT, "DEMO-A", other, [foreign])
    assert foreign["event_id"] in report_foreign["foreign_events"]
    assert report_foreign["result"] != "MATCH"

    identity_b, events_b = play_pack(DEMO_DOCUMENT, "DEMO-A")
    # 真实第二件在 T04 已覆盖；这里确认新件身份不会吃掉旧事件
    mixed = events + clone_events_for_run(events_b, identity_b, "sim-a")
    report_old, _ = _run(DEMO_DOCUMENT, "DEMO-A", identity, mixed)
    assert report_old["result"] == "MATCH"
    reviewed = review_claimed_report(
        snapshot,
        {
            **identity,
            "template_revision": snapshot["config_revision"],
            "source_id": snapshot["station"]["source"],
        },
        events,
        report,
    )
    assert reviewed["matched"] is True
    assert reviewed["release_allowed"] is False


def test_t08_sequence_violation_is_not_cured_by_later_precondition():
    document = deepcopy(DEMO_DOCUMENT)
    document["process"]["steps"][1]["depends_on"] = ["load_a"]
    identity, events = play_pack(document, "DEMO-A", order=("B", "A"))
    report, _ = _run(document, "DEMO-A", identity, events)
    assert report["result"] == "NG"
    assert any(item["code"] == "sequence_violation" for item in report["failures"])
    load_b = next(step for step in report["steps"] if step["step_id"] == "load_b")
    assert load_b["state"] == "ng"


def test_t09_gap_and_restart_cannot_match():
    identity, events = play_pack(DEMO_DOCUMENT, "DEMO-A")
    gapped = [event for event in events if event["sequence"] != 3]
    report, _ = _run(DEMO_DOCUMENT, "DEMO-A", identity, gapped)
    assert report["result"] != "MATCH"

    identity2, events2 = play_pack(DEMO_DOCUMENT, "DEMO-A")
    factory = EventFactory(identity2, "sim-a")
    factory.sequence = events2[-1]["sequence"]
    factory.clock = events2[-1]["captured_at"]
    factory.raw("restart", continuity_proven=False)
    factory.end()
    report2, _ = _run(DEMO_DOCUMENT, "DEMO-A", identity2, events2[:-1] + factory.events)
    assert report2["result"] != "MATCH"

    identity3, events3 = play_pack(DEMO_DOCUMENT, "DEMO-A")
    disordered = list(reversed(events3))
    report3, _ = _run(DEMO_DOCUMENT, "DEMO-A", identity3, disordered)
    assert report3["result"] == "MATCH", report3["reasons"]


def test_t10_two_stations_are_isolated_and_shadow_has_no_release():
    identity_a, events_a = play_pack(DEMO_DOCUMENT, "DEMO-A")
    identity_b, events_b = play_pack(DEMO_DOCUMENT, "DEMO-B")
    report_a, snap_a = _run(DEMO_DOCUMENT, "DEMO-A", identity_a, events_a)
    report_b, snap_b = _run(DEMO_DOCUMENT, "DEMO-B", identity_b, events_b)
    assert report_a["result"] == "MATCH"
    assert report_b["result"] == "MATCH"
    assert snap_a["config_revision"] != snap_b["config_revision"]
    rolled = deepcopy(DEMO_DOCUMENT)
    rolled["station_profiles"][0]["slots"]["S1"] = [0.12, 0.32, 0.42, 0.82]
    snap_a2 = compile_station(rolled, "DEMO-A")
    snap_b2 = compile_station(rolled, "DEMO-B")
    assert snap_a2["config_revision"] != snap_a["config_revision"]
    assert snap_b2["config_revision"] == snap_b["config_revision"]
    crossed = replay_events(
        snap_a, {**identity_a, "template_revision": snap_a["config_revision"]}, events_b
    )
    assert crossed["result"] != "MATCH"
    assert report_a["release_allowed"] is False
    assert report_b["release_allowed"] is False


def test_changing_slot_binding_changes_judgement():
    identity, events = play_pack(DEMO_DOCUMENT, "DEMO-A")
    report, _ = _run(DEMO_DOCUMENT, "DEMO-A", identity, events)
    assert report["result"] == "MATCH"
    swapped = deepcopy(DEMO_DOCUMENT)
    swapped["station_profiles"][0]["slots"] = {
        "S1": [0.6, 0.3, 0.9, 0.8],
        "S2": [0.1, 0.3, 0.4, 0.8],
    }
    report_swapped, _ = _run(swapped, "DEMO-A", identity, events)
    assert report_swapped["result"] == "NG"


def test_fixture_skip_cannot_pass_and_ordered_path_matches():
    identity = new_identity("FIX-1")
    factory = EventFactory(identity, "sim-fix")
    slots = station_slots(FIXTURE_DOCUMENT, "FIX-1")
    src, fix, out = (
        _center_of(slots["SRC"]),
        _center_of(slots["FIX"]),
        _center_of(slots["OUT"]),
    )
    factory.observe([_instance("p-1", "P", src)])
    for _ in range(3):
        factory.observe([_instance("p-1", "P", src)])
    move_and_stable(factory, "p-1", "P", src, fix)
    move_and_stable(factory, "p-1", "P", fix, out)
    factory.checkpoint("final")
    factory.end()
    report, _ = _run(FIXTURE_DOCUMENT, "FIX-1", identity, factory.events)
    assert report["result"] == "MATCH", report["reasons"]

    identity2 = new_identity("FIX-1")
    skip = EventFactory(identity2, "sim-fix")
    skip.observe([_instance("p-2", "P", src)])
    for _ in range(3):
        skip.observe([_instance("p-2", "P", src)])
    move_and_stable(skip, "p-2", "P", src, out)
    skip.checkpoint("final")
    skip.end()
    skipped, _ = _run(FIXTURE_DOCUMENT, "FIX-1", identity2, skip.events)
    assert skipped["result"] != "MATCH"


def test_compile_and_replay_helper_keeps_shadow_flag():
    identity, events = play_pack(DEMO_DOCUMENT, "DEMO-A")
    report = compile_and_replay(DEMO_DOCUMENT, "DEMO-A", identity, events)
    assert report["simulated_detector"] is True
    assert report["release_allowed"] is False
