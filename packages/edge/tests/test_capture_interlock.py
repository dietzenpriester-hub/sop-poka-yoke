import math
import numpy as np
import pytest

from src.engine.capture_interlock import CaptureInterlock, block_positive_action


def test_stale_or_down_stream_blocks_positive_evidence():
    gate = CaptureInterlock(max_frame_age_s=1.0, freeze_seconds=5.0)
    gate.set_model_ready(True)
    gate.set_stream_open(False)
    decision = gate.decide(now=10)
    assert decision.locked
    assert "stream_down" in decision.reasons
    blocked = block_positive_action({"matches_expected": True, "idle": False, "ng_violation": True}, decision)
    assert blocked["matches_expected"] is False
    assert blocked["ng_violation"] is False


def test_identical_frames_freeze_after_window():
    gate = CaptureInterlock(max_frame_age_s=5.0, freeze_seconds=2.0)
    gate.set_model_ready(True)
    gate.set_stream_open(True)
    frame = np.zeros((32, 32, 3), dtype=np.uint8)
    gate.observe_frame(frame, timestamp=10, now=10)
    gate.observe_frame(frame, timestamp=12, now=12)
    decision = gate.decide(now=12)
    assert "frame_frozen" in decision.reasons


def test_model_mismatch_reason_is_kept():
    gate = CaptureInterlock()
    gate.set_stream_open(True)
    gate.observe_frame(np.zeros((8, 8), dtype=np.uint8), timestamp=1, now=1)
    gate.set_model_ready(False, "hash_mismatch")
    assert "hash_mismatch" in gate.decide(now=1).reasons


def test_empty_frame_and_nan_timestamp_stay_locked_and_recover_on_valid_frame():
    gate = CaptureInterlock(max_frame_age_s=1.5, freeze_seconds=2.0)
    gate.set_stream_open(True)
    gate.set_model_ready(True)

    # 空帧必须保持闭锁
    gate.observe_frame(None, timestamp=10.0, now=10.0)
    d_none = gate.decide(now=10.0)
    assert d_none.locked is True
    assert "frame_empty" in d_none.reasons

    gate.observe_frame(np.zeros((0, 0, 3), dtype=np.uint8), timestamp=10.2, now=10.2)
    d_zero = gate.decide(now=10.2)
    assert d_zero.locked is True
    assert "frame_empty" in d_zero.reasons

    # NaN / Inf 时间戳必须保持闭锁
    valid_frame = np.ones((32, 32, 3), dtype=np.uint8)
    gate.observe_frame(valid_frame, timestamp=math.nan, now=10.5)
    d_nan = gate.decide(now=10.5)
    assert d_nan.locked is True
    assert "frame_timestamp_invalid" in d_nan.reasons

    gate.observe_frame(valid_frame, timestamp=math.inf, now=10.6)
    assert gate.decide(now=10.6).locked is True

    # 后续有效新帧到达后恢复解锁
    gate.observe_frame(valid_frame, timestamp=11.0, now=11.0)
    d_recovered = gate.decide(now=11.0)
    assert d_recovered.locked is False
    assert d_recovered.reasons == ()


def test_future_timestamp_and_clock_regression_stay_locked():
    gate = CaptureInterlock(max_frame_age_s=1.5, freeze_seconds=2.0)
    gate.set_stream_open(True)
    gate.set_model_ready(True)
    f1 = np.zeros((32, 32, 3), dtype=np.uint8)
    f2 = np.ones((32, 32, 3), dtype=np.uint8) * 128
    f3 = np.ones((32, 32, 3), dtype=np.uint8) * 255

    # 未来时间戳不得被 max(0, age) 掩盖
    gate.observe_frame(f1, timestamp=20.0, now=10.0)
    d_future = gate.decide(now=10.0)
    assert d_future.locked is True
    assert "frame_timestamp_future" in d_future.reasons

    # 正常帧解锁
    gate.observe_frame(f1, timestamp=10.0, now=10.0)
    assert gate.decide(now=10.0).locked is False

    # decide 查询时间早于 last_frame_ts（相对未来）也必须闭锁
    assert gate.frame_age(now=9.0) is None
    assert gate.decide(now=9.0).locked is True

    # 时间倒退必须闭锁
    gate.observe_frame(f2, timestamp=9.5, now=10.5)
    d_regress = gate.decide(now=10.5)
    assert d_regress.locked is True
    assert "frame_timestamp_regressed" in d_regress.reasons

    # 后续单调递增新帧可恢复
    gate.observe_frame(f3, timestamp=11.0, now=11.0)
    assert gate.decide(now=11.0).locked is False


def test_bad_frame_does_not_erase_frozen_evidence():
    gate = CaptureInterlock(max_frame_age_s=5.0, freeze_seconds=2.0)
    gate.set_stream_open(True)
    gate.set_model_ready(True)
    frozen_frame = np.zeros((32, 32, 3), dtype=np.uint8)

    gate.observe_frame(frozen_frame, timestamp=10.0, now=10.0)
    gate.observe_frame(frozen_frame, timestamp=12.5, now=12.5)
    assert "frame_frozen" in gate.decide(now=12.5).reasons

    # 穿插空帧或非法时间戳不能擦除已有的冻结状态，更不能在下一次相同画面时伪装成刚刷新
    gate.observe_frame(None, timestamp=12.6, now=12.6)
    d_after_empty = gate.decide(now=12.6)
    assert d_after_empty.locked is True
    assert "frame_frozen" in d_after_empty.reasons

    gate.observe_frame(frozen_frame, timestamp=12.8, now=12.8)
    assert "frame_frozen" in gate.decide(now=12.8).reasons


def test_unconvertible_timestamp_stays_locked_without_overflow():
    gate = CaptureInterlock(max_frame_age_s=1.5, freeze_seconds=2.0)
    gate.set_stream_open(True)
    gate.set_model_ready(True)
    frame = np.zeros((16, 16, 3), dtype=np.uint8)
    gate.observe_frame(frame, timestamp=10.0, now=10.0)
    gate.observe_frame(frame, timestamp=10**400, now=10.2)
    decision = gate.decide(now=10.2)
    assert decision.locked is True
    assert "frame_timestamp_invalid" in decision.reasons
    assert gate.last_frame_ts == 10.0
    assert gate.frame_age(now=10**400) is None
    assert gate.decide(now=10**400).locked is True
    gate.observe_frame(np.ones((16, 16, 3), dtype=np.uint8), timestamp=11.0, now=11.0)
    assert gate.decide(now=11.0).locked is False


def test_invalid_interlock_config_rejected():
    for bad_kw in (
        {"max_frame_age_s": 0},
        {"max_frame_age_s": -1.0},
        {"max_frame_age_s": math.nan},
        {"freeze_seconds": math.inf},
        {"freeze_seconds": False},
        {"max_future_skew_s": -0.1},
        {"max_frame_age_s": 10**400},
        {"freeze_seconds": 10**400},
    ):
        with pytest.raises(ValueError):
            CaptureInterlock(**bad_kw)  # type: ignore[arg-type]
