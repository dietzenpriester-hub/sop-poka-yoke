"""工序 9：合成时序和过站记录，不是现场盲测。"""

import json

import pytest

from src.engine.eyewear_ai112 import CHECKS, assess_steps, binding_template, reconcile_pair
from src.engine.eyewear_cell import inspect_cycle


def fixture_data() -> tuple[dict, dict, dict]:
    report = {
        "video_sha256": "a" * 64,
        "profile_sha256": "b" * 64,
        "standard_sha256": "c" * 64,
        "duration_sec": 20,
        "config": {"station": "A"},
        "cycles": [],
    }
    for i in range(2):
        t = i * 10
        report["cycles"].append(
            {
                "id": f"C0{i + 1}",
                "start": t,
                "end": t + 10,
                "tray": None,
                "patch": [{"start": t + 0.7, "end": t + 0.9}, {"start": t + 1.4, "end": t + 1.6}],
                "scanner": [{"start": t + 7, "end": t + 7.8}],
            }
        )
    orders = binding_template(report)
    orders.update(scanner_id="R", session_id="local", clock_sync_confirmed=True, video_start_ms=10000)
    capture = dict(
        station_id="A", scanner_id="R", session_id="local", start_ms=9000, end_ms=31000, events=[], bindings=[]
    )
    for i, row in enumerate(orders["cycles"]):
        identity = dict(run_id=f"r{i}", workorder_id=7, work_order_sn=f"unit-{i}", camera_sn=f"lens-{i}")
        row.update(identity)
        for j, key in enumerate(("camera_sn", "work_order_sn")):
            capture["events"].append(dict(seq=i * 2 + j + 1, at_ms=17000 + i * 10000 + j * 500, sn=row[key]))
        capture["bindings"].append(dict(**identity, binding_id=f"B{i}", at_ms=18000 + i * 10000, result="SUCCESS"))
    return report, orders, capture


def inspect(report: dict, orders: dict, capture: dict, *, change=None) -> dict:
    reconcile_pair(report, orders, capture)
    cycle = report["cycles"][0]
    frames = [
        {
            "sec": t / 10,
            "left": "single" if t >= 10 else "empty",
            "right": "single" if t >= 17 else "empty",
            "anchor": True,
        }
        for t in range(70)
    ]
    if change:
        change(frames)
    result = inspect_cycle(cycle, frames, order="either", reference=False, has_duplicate=True)
    cycle.update(result)
    cycle["automatic"] = {"pending": result["pending"], "defects": result["defects"]}
    assess_steps(cycle, {})
    assert cycle["result"] != "MATCH"
    assert not cycle["release_allowed"] and not report["release_allowed"]
    return cycle


def evidence() -> dict:
    return {
        key: {"status": "OK", "sec": sec}
        for (key, *_), sec in zip(CHECKS, [0, 0.5, 2, 2.2, 2.8, 3, 4.1, 4, 4.5, 5, 6], strict=True)
    }


@pytest.mark.parametrize("guns", [0, 1, 2])
def test_two_scans_are_independent_of_visual_gun_count(guns: int) -> None:
    report, orders, capture = fixture_data()
    report["cycles"][0]["scanner"] *= guns
    cycle = inspect(report, orders, capture)
    assert cycle["receipt"]["result"] == "MATCH"
    assert cycle["receipt"]["bound_sec"] == 8
    assert len(cycle["steps"]) == 11
    assess_steps(cycle, evidence())
    assert cycle["result"] == "MATCH" and not cycle["release_allowed"]
    assert "lens-0" not in json.dumps(report) and "unit-0" not in json.dumps(report)


@pytest.mark.parametrize(
    ("mutation", "status"),
    [
        (lambda o, c: c.pop("bindings"), "REVIEW"),
        (lambda o, c: c["events"].pop(0), "REVIEW"),
        (lambda o, c: c["events"][1].update(sn="lens-0"), "REVIEW"),
        (lambda o, c: c["events"][0].update(sn="lens-1"), "REVIEW"),
        (lambda o, c: c["events"][0].update(sn="bad"), "MISMATCH"),
        (lambda o, c: c["events"][1].update(at_ms=20000), "REVIEW"),
        (lambda o, c: c["bindings"][0].update(result="FAILED"), "MISMATCH"),
        (lambda o, c: c["bindings"][0].update(camera_sn="bad"), "MISMATCH"),
        (lambda o, c: c["bindings"][0].update(at_ms=17500), "REVIEW"),
        (lambda o, c: c["bindings"][0].update(run_id="r1"), "REVIEW"),
        (lambda o, c: c["bindings"][1].update(binding_id="B0"), "REVIEW"),
        (lambda o, c: c.update(session_id="other"), "REVIEW"),
        (lambda o, c: o.update(scan_rule="one_sn_before_pack"), "REVIEW"),
        (lambda o, c: o.update(clock_sync_confirmed=False), "REVIEW"),
        (lambda o, c: o["cycles"][0].update(camera_sn="lens-1"), "REVIEW"),
    ],
)
def test_no_manual_override_of_invalid_receipt(mutation, status: str) -> None:
    report, orders, capture = fixture_data()
    mutation(orders, capture)
    cycle = inspect(report, orders, capture)
    assert cycle["receipt"]["result"] == status
    assess_steps(cycle, evidence())
    assert cycle["result"] == ("NG" if status == "MISMATCH" else "REVIEW")


def test_missed_operations_timing_and_defects() -> None:
    cycle = inspect(*fixture_data())
    for key in evidence():
        partial = evidence()
        partial.pop(key)
        assess_steps(cycle, partial)
        assert cycle["result"] == "REVIEW"
    for key, sec in [("connector", 1.9), ("camera_liner", 4.8), ("final_check", 7.0)]:
        partial = evidence()
        partial[key]["sec"] = sec
        assess_steps(cycle, partial)
        assert cycle["result"] == "REVIEW"
    assess_steps(cycle, {"connector": {"sec": 2.8, "status": "NG"}})
    assert cycle["result"] == "NG"
    with pytest.raises(ValueError):
        assess_steps(cycle, {"binding": {"sec": 6, "status": "OK"}})
    with pytest.raises(ValueError):
        assess_steps(cycle, {"route": {"sec": 10, "status": "OK"}})


@pytest.mark.parametrize(
    "change",
    [
        lambda rows: rows[30].update(anchor=False),
        lambda rows: rows.pop(32),
        lambda rows: [r.update(left="double") for r in rows[30:34]],
        lambda rows: [r.update(right="empty") for r in rows],
    ],
)
def test_invalid_tape_evidence_blocks_manual_match(change) -> None:
    cycle = inspect(*fixture_data(), change=change)
    assess_steps(cycle, evidence())
    assert cycle["result"] != "MATCH"
