"""固定机位合成帧和同步设备数据。测试逻辑不能代替独立现场盲测。"""

import numpy as np
import pytest

from src.engine.eyewear_cell import SideDetector, inspect_cycle
from src.engine.eyewear_receipts import order_template, reconcile
from src.engine.eyewear_review import build_report


def patterns() -> tuple[dict, dict]:
    config = {
        "revision": "test", "min_correlation": 0.9, "max_mean_difference": 18,
        "regions": {"anchor": [0, 0, 24, 24], "left": [24, 0, 48, 24], "right": [48, 0, 72, 24]},
    }
    images = {}
    for name, y in (("empty", 2), ("single", 9), ("double", 16)):
        image = np.zeros((24, 72), dtype=np.uint8)
        image[3:19, 4:14] = 210
        for x in (24, 48):
            image[y:y + 6, x + 4:x + 20] = 240
        images[name] = image
    return config, images


def run(left="single", right="single", scan=True, reference=False, order="either", change=None,
        *, second_end=1.5, has_duplicate=True, scanner=True):
    config, images = patterns()
    if not has_duplicate:
        del images["double"]
    detector = SideDetector(config, images)
    observations = []
    for i in range(40):
        image = images["empty"].copy()
        if i >= 7:
            image[:, 24:48] = images[left][:, 24:48]
        if i >= 16:
            image[:, 48:] = images[right][:, 48:]
        observations.append({"sec": i / 10, **detector.classify(image)})
    if change:
        change(observations)
    windows = [{
        "id": "C01", "start": 0, "end": 4.5, "tray": {"start": 4},
        "patch": [{"start": 0.4, "end": 0.6}, {"start": 1.4, "end": second_end}],
        "scanner": [{"start": 2.8, "end": 3.2}] if scanner else [],
    }]
    _, report = build_report(windows, dict(video_sha256="a"*64, profile_sha256="b"*64))
    report.update(standard_sha256="c"*64, duration_sec=4.5, same_as_reference=reference)
    report["cycles"][0]["final_check"] = {"result": "REVIEW", "reasons": []}
    ids = dict(station_id="A", scanner_id="B", session_id="S")
    orders = order_template(report)
    orders.update(**ids, video_start_ms=10000, clock_sync_confirmed=True, scan_rule="one_sn_before_pack", tolerance_ms=0)
    orders["cycles"][0].update(run_id="r", workorder_id=1, work_order_sn="unit")
    capture = dict(**ids, start_ms=9800, end_ms=14800,
                   events=[{"seq": 1, "sn": "unit", "at_ms": 13000}] if scan else [])
    reconcile(report, orders, capture)
    return inspect_cycle(report["cycles"][0], observations, order=order, reference=reference, has_duplicate=has_duplicate)


@pytest.mark.parametrize(("left", "right", "scan", "expected", "reason"), [
    ("empty", "single", True, "NG", "左侧"),
    ("single", "empty", True, "NG", "右侧"),
    ("empty", "empty", True, "NG", "空位"),
    ("double", "single", True, "NG", "多片"),
    ("single", "single", False, "REVIEW", "无读码"),
    ("single", "single", True, "MATCH", ""),
])
def test_six_scenarios(left, right, scan, expected, reason):
    result = run(left, right, scan)
    assert result["result"] == expected
    assert reason in "".join(result["pending"] + result["defects"])
    assert result["release_allowed"] is False
    if left == right == "empty":
        assert len(result["defects"]) == 2


def test_same_source_and_wrong_order_never_pass():
    assert run(reference=True)["result"] == "REVIEW"
    assert run(order="right_first")["result"] == "REVIEW"
    assert run(order="left_first")["result"] == "MATCH"
    assert run(second_end=2.8)["result"] == "REVIEW"
    assert run(has_duplicate=False)["result"] == "REVIEW"
    assert run(scanner=False, scan=False)["result"] == "REVIEW"
    assert run(scanner=False, scan=True)["result"] == "REVIEW"


@pytest.mark.parametrize("change", [
    lambda rows: rows[12].update(anchor=False),
    lambda rows: rows.pop(12),
    lambda rows: rows[3].update(anchor=False),  # 即使再次定位成功，也不能证明没有换件。
])
def test_interruption_blocks_joining_two_pieces(change):
    result = run(change=change)
    assert result["result"] == "REVIEW"
    assert "无法证明前后为同一件" in "".join(result["pending"])
    assert not result["defects"] and not result["release_allowed"]


def test_no_cross_piece_backfill_and_final_occlusion():
    def missing_before(rows):
        for row in rows[:7]:
            row["sec"] -= 1
    assert run(change=missing_before)["result"] == "REVIEW"
    for key in ("left", "right", "anchor"):
        result = run(change=lambda rows: rows[-2].update({key: False if key == "anchor" else "unknown"}))
        assert result["result"] == "REVIEW" and not result["final_match"]
    assert run(change=lambda rows: rows.pop(-2))["result"] == "REVIEW"
    with pytest.raises(ValueError, match="乱序"):
        run(change=lambda rows: rows.insert(1, rows[0]))


def test_ambiguous_standards_and_shifted_anchor():
    config, images = patterns()
    detector = SideDetector(config, images)
    shift = images["single"].copy()
    shift[:, :24] = 0
    assert detector.classify(shift) == {"anchor": False, "left": "unknown", "right": "unknown"}
    with pytest.raises(ValueError, match="无法区分"):
        SideDetector(config, {**images, "empty": images["single"]})
    config["regions"]["right"] = config["regions"]["left"]
    with pytest.raises(ValueError, match="重叠"):
        SideDetector(config, images)
