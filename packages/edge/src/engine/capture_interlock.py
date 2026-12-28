"""采集与模型闭锁：断流、冻结、帧龄或模型身份异常时禁止产出步骤合格。"""

from __future__ import annotations

import hashlib
import math
import time
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class InterlockDecision:
    locked: bool
    reasons: tuple[str, ...]

    def with_reasons(self, extra: tuple[str, ...]) -> "InterlockDecision":
        merged = tuple(dict.fromkeys((*self.reasons, *extra)))
        return InterlockDecision(locked=bool(merged), reasons=merged)


def _parse_finite_nonneg_ts(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        val = float(value)
    except (OverflowError, ValueError, TypeError, ArithmeticError):
        return None
    if not math.isfinite(val) or val < 0.0:
        return None
    return val


def frame_digest(frame: Any) -> str | None:
    """对下采样像素做摘要。实况画面有噪声，连续完全相同才视为冻结。"""
    if frame is None:
        return None
    size = getattr(frame, "size", None)
    if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
        return None
    shape = getattr(frame, "shape", None)
    if shape is not None:
        try:
            if len(shape) == 0 or any(isinstance(d, bool) or int(d) <= 0 for d in shape):
                return None
        except (TypeError, ValueError):
            return None
    try:
        sample = frame[::16, ::16]
        payload = sample.tobytes() if hasattr(sample, "tobytes") else bytes(sample)
    except Exception:
        return None
    if not payload:
        return None
    return hashlib.sha256(payload).hexdigest()


class CaptureInterlock:
    def __init__(
        self,
        *,
        max_frame_age_s: float = 1.5,
        freeze_seconds: float = 2.0,
        max_future_skew_s: float = 0.0,
    ) -> None:
        age_limit = _parse_finite_nonneg_ts(max_frame_age_s)
        freeze_limit = _parse_finite_nonneg_ts(freeze_seconds)
        future_skew = _parse_finite_nonneg_ts(max_future_skew_s)
        if age_limit is None or age_limit <= 0.0 or freeze_limit is None or freeze_limit <= 0.0:
            raise ValueError("帧龄和冻结窗口必须为大于 0 的有限数值")
        if future_skew is None:
            raise ValueError("未来时间容差必须为非负有限数值")
        self.max_frame_age_s = age_limit
        self.freeze_seconds = freeze_limit
        self.max_future_skew_s = future_skew
        self.stream_open = False
        self.model_ready = False
        self.model_reason = "model_unverified"
        self.last_frame_ts: float | None = None
        self.dropped_stale_results = 0
        self._digest: str | None = None
        self._same_since: float | None = None
        self._bad_frame_reason: str | None = None

    def set_stream_open(self, open_: bool) -> None:
        self.stream_open = bool(open_)

    def set_model_ready(self, ready: bool, reason: str = "") -> None:
        self.model_ready = bool(ready)
        self.model_reason = reason or ("" if ready else "model_unverified")

    def observe_frame(self, frame: Any, timestamp: float, now: float | None = None) -> None:
        raw_now = time.time() if now is None else now
        now_ts = _parse_finite_nonneg_ts(raw_now)
        frame_ts = _parse_finite_nonneg_ts(timestamp)
        if now_ts is None or frame_ts is None:
            self._bad_frame_reason = "frame_timestamp_invalid"
            return
        if frame_ts > now_ts + self.max_future_skew_s:
            self._bad_frame_reason = "frame_timestamp_future"
            return
        prev_ts = _parse_finite_nonneg_ts(self.last_frame_ts) if self.last_frame_ts is not None else None
        if prev_ts is not None and frame_ts < prev_ts:
            self._bad_frame_reason = "frame_timestamp_regressed"
            return

        digest = frame_digest(frame)
        if digest is None:
            self._bad_frame_reason = "frame_empty"
            return

        self._bad_frame_reason = None
        self.last_frame_ts = frame_ts
        if digest == self._digest:
            if self._same_since is None:
                self._same_since = now_ts
        else:
            self._digest = digest
            self._same_since = now_ts

    def note_stale_result(self) -> None:
        self.dropped_stale_results += 1

    def request_source_frame_usable(self, timestamp: Any, now: float | None = None) -> bool:
        """请求源帧时间戳必须存在、合法、非未来且未超过帧龄上限。"""
        raw_now = time.time() if now is None else now
        now_ts = _parse_finite_nonneg_ts(raw_now)
        frame_ts = _parse_finite_nonneg_ts(timestamp)
        if now_ts is None or frame_ts is None:
            return False
        if frame_ts > now_ts + self.max_future_skew_s:
            return False
        age = now_ts - frame_ts
        if not math.isfinite(age) or age > self.max_frame_age_s:
            return False
        return True

    def frame_age(self, now: float | None = None) -> float | None:
        last_ts = _parse_finite_nonneg_ts(self.last_frame_ts)
        if last_ts is None:
            return None
        raw_now = time.time() if now is None else now
        now_ts = _parse_finite_nonneg_ts(raw_now)
        if now_ts is None:
            return None
        diff = now_ts - last_ts
        if diff < -self.max_future_skew_s:
            return None
        return max(0.0, diff)

    def decide(self, now: float | None = None) -> InterlockDecision:
        raw_now = time.time() if now is None else now
        now_ts = _parse_finite_nonneg_ts(raw_now)
        reasons: list[str] = []
        if not self.stream_open:
            reasons.append("stream_down")
        if self._bad_frame_reason is not None:
            reasons.append(self._bad_frame_reason)
            reasons.append("frame_stale")
        if now_ts is None:
            reasons.append("frame_timestamp_invalid")
            reasons.append("frame_stale")
        else:
            age = self.frame_age(now_ts)
            if age is None or not math.isfinite(age) or age > self.max_frame_age_s:
                reasons.append("frame_stale")
            if (
                self._same_since is not None
                and self._digest is not None
                and (now_ts - self._same_since >= self.freeze_seconds or now_ts < self._same_since)
            ):
                reasons.append("frame_frozen")
        if not self.model_ready:
            reasons.append(self.model_reason or "model_unverified")
        deduped = tuple(dict.fromkeys(reasons))
        return InterlockDecision(locked=bool(deduped), reasons=deduped)



def block_positive_action(action: dict, decision: InterlockDecision) -> dict:
    """闭锁时把正向证据降为观察，不把冻结画面记成合格或缺陷。"""
    if not decision.locked:
        return action
    blocked = dict(action)
    blocked["matches_expected"] = False
    blocked["idle"] = True
    blocked["ng_violation"] = False
    blocked["matched_step"] = -1
    blocked["needs_human_review"] = True
    blocked["review_reason"] = "interlock"
    blocked["interlock_reasons"] = list(decision.reasons)
    return blocked
