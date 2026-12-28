"""合成证据只验证规则，不代表现场识别率。"""

import pytest

from src.engine.eyewear_review import assess, blank_review, build_report, group_hits, segment


def event(t):
    return {"peak_sec": t, "start": t - 0.1, "end": t + 0.1}


def sample():
    return segment({"patch": [event(2), event(5)], "scanner": [event(7)], "tray": [event(9)]}, 10)[0]


def manual(window, left=2, right=5):
    review = blank_review(window)
    review.update(reviewer="测试员", packed_sec=9)
    for row, t in zip(review["sides"], (left, right)):
        if t is not None:
            row.update(count=1, observed_sec=t, in_position=True)
    return review


@pytest.mark.parametrize("times", [(2, 5), (5, 2)])
def test_either_order_is_valid_only_for_placement(times):
    window = sample()
    result = assess(window, manual(window, *times))
    assert result["placement"] == "verified_by_reviewer"
    assert result["scan_action"] == "candidate_only"
    assert result["scan_success"] is None
    assert result["disposition"] == "REVIEW"


def test_two_tool_actions_are_not_two_placed_patches():
    window = sample()
    assert assess(window)["sides"] == {"left": "unknown", "right": "unknown"}
    assert assess(window, blank_review(window)) == assess(window)


def test_occlusion_is_not_confirmed_missing():
    window = sample()
    result = assess(window, manual(window, right=None))
    assert result["placement"] == "REVIEW" and not result["defects"]
    assert result["sides"]["right"] == "unknown"


@pytest.mark.parametrize("count,placed,reason", [(0, None, "漏贴"), (2, True, "多贴"), (1, False, "未到位")])
def test_defect_not_overridden_by_later_good_side(count, placed, reason):
    window = sample()
    review = manual(window)
    review["sides"][0].update(count=count, in_position=placed)
    result = assess(window, review)
    assert result["disposition"] == "NG"
    assert reason in result["defects"][0]


def test_same_side_cannot_substitute_for_other():
    window = sample()
    review = manual(window)
    review["sides"][1]["side"] = "left"
    with pytest.raises(ValueError, match="重复同一侧"):
        assess(window, review)


def test_scan_and_patch_absence_only_request_review():
    window = sample()
    window["scanner"].clear()
    window["patch"].pop()
    result = assess(window)
    assert result["scan_action"] == "not_observed" and result["scan_success"] is None
    assert result["disposition"] == "REVIEW"
    assert any("不足" in item for item in result["warnings"])


def test_no_transfer_between_cycles_or_loss_of_unfinished_work():
    windows = segment({"patch": [event(1), event(7)], "scanner": [], "tray": [event(4)]}, 10)
    assert [len(w["patch"]) for w in windows] == [1, 1]
    assert windows[1]["tray"] is None
    with pytest.raises(ValueError, match="不属于"):
        assess(windows[1], manual(windows[0]))
    with pytest.raises(ValueError, match="证据时间"):
        assess(windows[1], manual(windows[1], 1, 7))


def test_empty_clip_stays_unknown():
    window, = segment({"patch": [], "scanner": [], "tray": []}, 20)
    assert assess(window)["disposition"] == "REVIEW"


@pytest.mark.parametrize("packed", [None, 4, 5])
def test_missing_or_early_packing_cannot_verify_both_sides(packed):
    window = sample()
    review = manual(window)
    review["packed_sec"] = packed
    assert assess(window, review)["placement"] == "REVIEW"


@pytest.mark.parametrize("field,value", [("count", True), ("count", -1), ("observed_sec", float("nan")),
                                         ("observed_sec", 9.1), ("in_position", "false")])
def test_invalid_evidence_rejected(field, value):
    window = sample()
    review = manual(window)
    review["sides"][0][field] = value
    with pytest.raises(ValueError):
        assess(window, review)


def test_multiframe_action_and_spurious_single_frame():
    hits = [{"sec": t, "box": [1, 2, 3, 4], "score": s}
            for t, s in [(0.1, .8), (0.3, .95), (0.4, .9), (2, .99)]]
    event_row, = group_hits(hits, max_gap_sec=.2, min_hits=3)
    assert event_row["hits"] == 3 and event_row["peak_sec"] == .3
    with pytest.raises(ValueError):
        group_hits(hits[:1] * 3, max_gap_sec=.2, min_hits=3)


@pytest.mark.parametrize("field", ["video_sha256", "profile_sha256", "cycles"])
def test_review_bound_to_exact_replay(field):
    identity = {"video_sha256": "a" * 64, "profile_sha256": "b" * 64}
    window = sample()
    template, report = build_report([window], identity)
    assert not report["release_allowed"]
    assert report["mode"] == "offline_shadow"
    assert build_report([window], identity, template)[1] == report
    template[field] = [] if field == "cycles" else "c" * 64
    with pytest.raises(ValueError, match="不匹配"):
        build_report([window], identity, template)


def test_manual_evidence_needs_reviewer():
    window = sample()
    review = manual(window)
    review["reviewer"] = "  "
    with pytest.raises(ValueError, match="复核人员"):
        assess(window, review)


def test_extra_candidate_overlapping_tray_triggers_review():
    window = sample()
    window["patch"].append(event(9))
    result = assess(window)
    assert any("重叠" in item for item in result["warnings"])
    assert any("超过两段" in item for item in result["warnings"])
    assert result["placement"] == "REVIEW"
