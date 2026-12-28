"""合成图、模拟串口与工单证据；不依赖现场设备或用户视频。"""

import hashlib
import json
from pathlib import Path

import cv2
import numpy as np
import pytest

from src.engine.eyewear_final import FinalStandard, final_check, prepack_times
from src.engine.eyewear_receipts import order_template, reconcile
from src.engine.eyewear_review import blank_review, build_report


def standard_pair() -> tuple[dict, np.ndarray]:
    image = np.zeros((48, 96), dtype=np.uint8)
    regions = {}
    for index, key in enumerate(("anchor", "left", "right")):
        x = index * 32
        regions[key] = [x, 0, x + 32, 32]
        image[6:24, x + 5 : x + 18] = 190
    config = {"revision": "test", "min_correlation": 0.94, "max_mean_difference": 10, "regions": regions}
    return config, image


def make_case() -> tuple[dict, dict, dict]:
    windows, rows = [], []
    for i in range(2):
        t = i * 10
        w = {
            "id": f"C{i}",
            "start": t,
            "end": t + 10,
            "tray": {"start": t + 9},
            "patch": [{"end": t + 2}, {"end": t + 4}],
            "scanner": [{"start": t + 6, "end": t + 7}],
        }
        row = blank_review(w)
        row.update(reviewer="测试", packed_sec=t + 9.1)
        for side in row["sides"]:
            side.update(count=1, in_position=True, observed_sec=t + 8.6)
        windows.append(w)
        rows.append(row)
    identity = {"video_sha256": "a" * 64, "profile_sha256": "b" * 64}
    _, report = build_report(windows, identity, {**identity, "cycles": rows})
    report.update(standard_sha256="c" * 64, same_as_reference=False, duration_sec=20)
    config, image = standard_pair()
    standard = FinalStandard(config, image)
    for cycle in report["cycles"]:
        samples = [{"sec": t, "scores": standard.compare(image)} for t in prepack_times(cycle)]
        cycle["final_check"] = final_check(cycle, samples, standard)
    orders = order_template(report)
    ids = {"scanner_id": "R1", "station_id": "A", "session_id": "S"}
    orders.update(
        **ids, video_start_ms=10000, clock_sync_confirmed=True, scan_rule="one_sn_before_pack", tolerance_ms=300
    )
    events = []
    for i, row in enumerate(orders["cycles"]):
        row.update(run_id=f"r{i}", workorder_id=5, work_order_sn=f"SN{i}")
        events.append({"seq": i + 1, "at_ms": 16500 + i * 10000, "sn": f"SN{i}"})
    return report, orders, {**ids, "start_ms": 9000, "end_ms": 31000, "events": events}


def outcomes(report: dict, orders: dict | None, capture: dict | None) -> list[str]:
    reconcile(report, orders, capture)
    assert report["release_allowed"] is False
    return [c["assessment"]["disposition"] for c in report["cycles"]]


def test_shadow_pass_requires_independent_complete_evidence() -> None:
    report, orders, capture = make_case()
    assert outcomes(report, orders, capture) == ["PASS", "PASS"]
    assert "SN0" not in json.dumps(report)
    assert report["cycles"][0]["receipt"]["sequences"] == [1]


@pytest.mark.parametrize("key", ["left", "right", "anchor"])
def test_single_occluded_frame_keeps_review(key: str) -> None:
    config, image = standard_pair()
    standard = FinalStandard(config, image.copy())
    report, orders, capture = make_case()
    cycle = report["cycles"][0]
    samples = cycle["final_check"]["samples"]
    x, y, x2, y2 = config["regions"][key]
    image[y:y2, x:x2] = 0
    samples[-1]["scores"] = standard.compare(image)
    cycle["final_check"] = final_check(cycle, samples, standard)
    assert outcomes(report, orders, capture) == ["REVIEW", "PASS"]


def test_displaced_patch_cannot_be_realigned_to_pass() -> None:
    config, image = standard_pair()
    standard = FinalStandard(config, image.copy())
    image[:, 32:64] = 0
    image[6:24, 47:60] = 190
    result = standard.compare(image)
    assert result["anchor"]["consistent"] and not result["left"]["consistent"]


def test_frame_selection_excludes_after_pack_and_incomplete_cycle() -> None:
    report, _, _ = make_case()
    cycle = report["cycles"][0]
    cycle["manual"]["packed_sec"] = 8.18
    assert prepack_times(cycle) == [7.5, 7.7, 7.9]
    cycle["tray"] = None
    assert not prepack_times(cycle)
    assert final_check(cycle, [], None)["result"] == "REVIEW"


def test_reference_hash_and_geometry(tmp_path: Path) -> None:
    config, image = standard_pair()
    path = tmp_path / "standard.json"
    png = tmp_path / "finished.png"
    assert cv2.imwrite(str(png), image)
    config["image_sha256"] = hashlib.sha256(png.read_bytes()).hexdigest()
    path.write_text(json.dumps(config))
    assert FinalStandard.load(path, [96, 48]).revision == "test"
    png.write_bytes(b"changed")
    with pytest.raises(ValueError, match="指纹"):
        FinalStandard.load(path, [96, 48])
    config["regions"]["right"] = config["regions"]["left"]
    with pytest.raises(ValueError, match="重叠"):
        FinalStandard(config, image)


@pytest.mark.parametrize(
    "key,value",
    [
        ("video_sha256", "x"),
        ("profile_sha256", "x"),
        ("standard_sha256", "x"),
        ("clock_sync_confirmed", False),
        ("scan_rule", None),
        ("video_start_ms", None),
        ("tolerance_ms", 5000),
        ("station_id", "other"),
        ("scanner_id", "other"),
        ("session_id", "other"),
    ],
)
def test_wrong_binding_never_passes(key: str, value: object) -> None:
    report, orders, capture = make_case()
    orders[key] = value
    assert outcomes(report, orders, capture) == ["REVIEW", "REVIEW"]


@pytest.mark.parametrize("fault", ["missing", "restart", "duplicate", "reorder", "incomplete", "reuse", "misbound"])
def test_unreliable_capture_is_not_a_defect(fault: str) -> None:
    report, orders, capture = make_case()
    if fault == "missing":
        capture = None
    elif fault == "restart":
        capture["events"][1]["seq"] = 1
    elif fault == "duplicate":
        capture["events"][1]["sn"] = "SN0"
    elif fault == "reorder":
        capture["events"][1]["at_ms"] = 15000
    elif fault == "incomplete":
        capture["end_ms"] = 28000
    elif fault == "reuse":
        orders["cycles"][1]["work_order_sn"] = "SN0"
    else:
        orders["cycles"][1]["id"] = "C0"
    assert outcomes(report, orders, capture) == ["REVIEW", "REVIEW"]


def test_wrong_sn_and_explicit_bad_placement_are_ng() -> None:
    report, orders, capture = make_case()
    capture["events"][0]["sn"] = "WRONG"
    report["cycles"][1]["assessment"]["defects"].append("右侧漏贴")
    assert outcomes(report, orders, capture) == ["NG", "NG"]


@pytest.mark.parametrize("fault", ["timeout", "extra", "no_read", "no_motion", "no_standard"])
def test_conflict_is_local_to_cycle(fault: str) -> None:
    report, orders, capture = make_case()
    c = report["cycles"][1]
    if fault == "timeout":
        capture["events"][1]["at_ms"] = 29000
    elif fault == "extra":
        capture["events"].append({"seq": 3, "at_ms": 26700, "sn": "OTHER"})
    elif fault == "no_read":
        capture["events"].pop()
    elif fault == "no_motion":
        c["scanner"] = []
    else:
        c["final_check"] = final_check(c, [], None)
    assert outcomes(report, orders, capture) == ["PASS", "REVIEW"]


def test_calibration_video_cannot_pass() -> None:
    report, orders, capture = make_case()
    report["same_as_reference"] = True
    assert outcomes(report, orders, capture) == ["REVIEW", "REVIEW"]
