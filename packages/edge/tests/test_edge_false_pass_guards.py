"""边缘防误判与联锁：冲突待复核、全局闭锁、源帧时龄与 PLC 读寄存器。"""

import math

import numpy as np

from src.engine.capture_interlock import CaptureInterlock, block_positive_action
from src.engine.state_machine import SOPStateMachine, SOPStatus
from src.hardware.plc import PLCController
from src.inference.vlm_recognizer import VLMClient


def _template() -> dict:
    return {
        "name": "防误判 SOP",
        "steps": [
            {"name": "取料", "description": "取出物料"},
            {"name": "装配", "description": "装入治具"},
        ],
    }


def _started_machine(**kwargs) -> SOPStateMachine:
    machine = SOPStateMachine(_template(), debounce_seconds=0, **kwargs)
    machine.start("SN-GUARD")
    return machine


def test_match_and_ng_conflict_requires_review_and_does_not_accumulate():
    machine = _started_machine(min_consecutive_pass=3)
    machine.process_action({"matches_expected": True, "confidence": 0.95})
    machine.process_action({"matches_expected": True, "confidence": 0.95})
    assert machine._consecutive_ok == 2

    conflict = machine.process_action(
        {
            "matches_expected": True,
            "ng_violation": True,
            "violation_type": "dropped",
            "confidence": 0.96,
        }
    )

    assert conflict["event"] == "needs_review"
    assert conflict["needs_human_review"] is True
    assert machine._consecutive_ok == 0
    assert machine.current_step_index == 0
    assert machine.status == SOPStatus.RUNNING


def test_needs_human_review_does_not_advance_step():
    machine = _started_machine(min_consecutive_pass=1)
    result = machine.process_action(
        {
            "matches_expected": True,
            "confidence": 0.99,
            "needs_human_review": True,
        }
    )
    assert result["event"] == "needs_review"
    assert machine.current_step_index == 0
    assert machine.status == SOPStatus.RUNNING


def test_global_mode_interlock_and_review_cannot_pass_by_matched_step():
    machine = _started_machine(global_detect=True)
    blocked = machine.process_global_action(
        {
            "action": "取料",
            "matched_step": 0,
            "matches_expected": False,
            "idle": True,
            "confidence": 0.99,
            "needs_human_review": True,
            "interlock_reasons": ["frame_frozen"],
        }
    )
    assert blocked["event"] == "needs_review"
    assert machine.completed_indices == set()
    assert machine.status == SOPStatus.RUNNING

    idle_only = machine.process_global_action(
        {
            "action": "取料",
            "matched_step": 0,
            "matches_expected": False,
            "idle": True,
            "confidence": 0.99,
        }
    )
    assert idle_only["event"] == "observing"
    assert 0 not in machine.completed_indices

    conflict = machine.process_global_action(
        {
            "action": "取料",
            "matched_step": 1,
            "matches_expected": True,
            "ng_violation": True,
            "confidence": 0.99,
        }
    )
    assert conflict["event"] == "needs_review"
    assert machine.completed_indices == set()


def test_global_mode_still_completes_clean_match():
    machine = _started_machine(global_detect=True)
    result = machine.process_global_action(
        {"action": "装配", "matched_step": 1, "matches_expected": True, "confidence": 0.91}
    )
    assert result["event"] == "step_ok"
    assert machine.completed_indices == {1}


def test_vlm_match_ng_conflict_marks_review():
    sequential = VLMClient._validate_action_result(
        {
            "action": "正在装配",
            "matches_expected": True,
            "idle": False,
            "ng_violation": True,
            "violation_type": "wrong_location",
            "confidence": 0.93,
        }
    )
    assert sequential["matches_expected"] is False
    assert sequential["needs_human_review"] is True
    assert sequential["review_reason"] == "match_ng_conflict"
    assert sequential["ng_violation"] is True

    glob = VLMClient._validate_action_result(
        {
            "action": "装配",
            "matched_step": 1,
            "confidence": 0.94,
            "ng_violation": True,
        }
    )
    assert glob["matched_step"] == -1
    assert glob["matches_expected"] is False
    assert glob["needs_human_review"] is True


def test_block_positive_action_clears_matched_step():
    gate = CaptureInterlock(max_frame_age_s=1.0, freeze_seconds=5.0)
    gate.set_model_ready(True)
    gate.set_stream_open(False)
    blocked = block_positive_action(
        {"matched_step": 0, "matches_expected": True, "confidence": 0.99, "idle": False},
        gate.decide(now=10),
    )
    assert blocked["matched_step"] == -1
    assert blocked["matches_expected"] is False
    assert blocked["needs_human_review"] is True


def test_source_frame_timestamp_missing_invalid_future_or_stale_unusable():
    gate = CaptureInterlock(max_frame_age_s=1.5, freeze_seconds=2.0)
    assert gate.request_source_frame_usable(10.0, now=10.4) is True
    assert gate.request_source_frame_usable(None, now=10.0) is False
    assert gate.request_source_frame_usable(math.nan, now=10.0) is False
    assert gate.request_source_frame_usable(math.inf, now=10.0) is False
    assert gate.request_source_frame_usable(-0.1, now=10.0) is False
    assert gate.request_source_frame_usable(True, now=10.0) is False
    assert gate.request_source_frame_usable("10.0", now=10.0) is False
    assert gate.request_source_frame_usable(12.0, now=10.0) is False
    assert gate.request_source_frame_usable(8.0, now=10.0) is False


def test_online_vlm_accept_requires_identity_and_fresh_source_frame():
    from src import main

    gate = CaptureInterlock(max_frame_age_s=1.5, freeze_seconds=2.0)
    meta = {
        "work_order_sn": "SN-1",
        "step_index": 0,
        "perception_generation": 3,
        "run_id": "run-1",
        "frame_timestamp": 20.0,
    }
    kwargs = dict(
        work_order_sn="SN-1",
        step_index=0,
        perception_generation=3,
        run_id="run-1",
        interlock=gate,
        now=20.4,
    )
    assert main._is_current_vlm_result(
        {k: v for k, v in meta.items() if k != "frame_timestamp"},
        work_order_sn="SN-1",
        step_index=0,
        perception_generation=3,
        run_id="run-1",
    )
    assert main._accept_online_vlm_result(meta, **kwargs) is True

    missing_ts = dict(meta)
    missing_ts.pop("frame_timestamp")
    assert main._accept_online_vlm_result(missing_ts, **kwargs) is False
    assert main._accept_online_vlm_result({**meta, "frame_timestamp": 18.0}, **kwargs) is False
    assert main._accept_online_vlm_result({**meta, "frame_timestamp": 21.0}, **kwargs) is False
    assert main._accept_online_vlm_result({**meta, "run_id": "other"}, **kwargs) is False


def test_fresh_stream_without_new_frame_is_not_locked():
    gate = CaptureInterlock(max_frame_age_s=1.5, freeze_seconds=2.0)
    gate.set_model_ready(True)
    gate.set_stream_open(True)
    frame = np.arange(32 * 32 * 3, dtype=np.uint8).reshape(32, 32, 3)
    gate.observe_frame(frame, timestamp=10.0, now=10.0)
    decision = gate.decide(now=10.4)
    assert decision.locked is False

    gate.set_stream_open(False)
    assert "stream_down" in gate.decide(now=10.4).reasons

    gate.set_stream_open(True)
    frozen = np.zeros((32, 32, 3), dtype=np.uint8)
    gate.observe_frame(frozen, timestamp=11.0, now=11.0)
    gate.observe_frame(frozen, timestamp=13.1, now=13.1)
    frozen_decision = gate.decide(now=13.1)
    assert frozen_decision.locked is True
    assert "frame_frozen" in frozen_decision.reasons


def test_plc_read_holding_registers_uses_count_keyword():
    class FakeClient:
        def __init__(self):
            self.calls: list[tuple] = []

        def read_holding_registers(self, address, *args, count=None, **kwargs):
            if args:
                raise AssertionError("read_holding_registers 必须使用 count 关键字")
            self.calls.append((address, count, kwargs))

            class Result:
                registers = [4, 5]

                def isError(self):
                    return False

            return Result()

    plc = PLCController()
    plc._client = FakeClient()
    assert plc.read_register(10, 2) == [4, 5]
    assert plc._client.calls == [(10, 2, {})]


def test_clean_match_still_requires_consecutive_passes():
    machine = _started_machine(min_consecutive_pass=3)
    first = machine.process_action({"matches_expected": True, "confidence": 0.9})
    assert first["event"] == "matching"
    machine.process_action({"matches_expected": True, "confidence": 0.9})
    done = machine.process_action({"matches_expected": True, "confidence": 0.9})
    assert done["event"] == "step_ok"
    assert machine.current_step_index == 1


def test_global_malformed_flags_or_score_never_advance():
    machine = _started_machine(global_detect=True)
    for invalid in [
        {"confidence": math.nan},
        {"matched_step": False},
        {"matches_expected": "false"},
        {"matches_expected": False},
        {"ng_violation": "false"},
    ]:
        raw = {"action": "检查", "matched_step": 0, "confidence": 0.99, **invalid}
        machine.process_global_action(VLMClient._validate_action_result(raw))
        assert machine.completed_indices == set()
