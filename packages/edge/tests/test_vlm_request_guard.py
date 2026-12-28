"""异步 VLM 请求归属与几何主判检查。"""

from types import SimpleNamespace

from src.main import _is_current_vlm_result, _make_vlm_advisory_for_geometry


def test_accepts_result_for_current_workorder_step_and_generation():
    meta = {"work_order_sn": "SN-1", "step_index": 2, "perception_generation": 7, "run_id": "run-1"}

    assert _is_current_vlm_result(
        meta,
        work_order_sn="SN-1",
        step_index=2,
        perception_generation=7,
        run_id="run-1",
    )


def test_rejects_stale_step_or_generation():
    meta = {"work_order_sn": "SN-1", "step_index": 1, "perception_generation": 6, "run_id": "run-1"}

    assert not _is_current_vlm_result(
        meta,
        work_order_sn="SN-1",
        step_index=2,
        perception_generation=7,
        run_id="run-1",
    )


def test_rejects_legacy_result_without_metadata():
    assert not _is_current_vlm_result(
        {},
        work_order_sn="SN-1",
        step_index=0,
        perception_generation=1,
        run_id="run-1",
    )


def test_rejects_previous_run_result_even_when_sn_step_and_generation_match():
    meta = {"work_order_sn": "SN-1", "step_index": 0, "perception_generation": 1, "run_id": "old-run"}
    assert not _is_current_vlm_result(
        meta, work_order_sn="SN-1", step_index=0, perception_generation=1, run_id="new-run",
    )


def test_rejects_result_without_run_binding():
    meta = {"work_order_sn": "SN-1", "step_index": 0, "perception_generation": 1}
    assert not _is_current_vlm_result(
        meta, work_order_sn="SN-1", step_index=0, perception_generation=1, run_id="",
    )


def test_hybrid_step_keeps_vlm_as_advisory_only():
    action = {
        "matches_expected": True,
        "ng_violation": True,
        "confidence": 0.99,
    }

    reviewed = _make_vlm_advisory_for_geometry(
        action,
        SimpleNamespace(evidence_mode="hybrid"),
    )

    assert reviewed["vlm_matches_expected"] is True
    assert reviewed["matches_expected"] is False
    assert reviewed["ng_violation"] is False
    assert reviewed["needs_human_review"] is True
    assert action["matches_expected"] is True


def test_vlm_step_retains_normal_vlm_decision():
    action = {"matches_expected": True, "ng_violation": False}

    assert _make_vlm_advisory_for_geometry(
        action,
        SimpleNamespace(evidence_mode="vlm"),
    ) is action
