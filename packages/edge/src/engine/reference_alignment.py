"""通用标准视频实时对齐引擎。

该引擎不区分取放、拧紧或贴辅料，只验证实时画面是否按照标准
视频的开始态 -> 过程序列 -> 结束态单向推进，并校验动作发生区域。

离线对照可以显式传入 ``offline_candidate="segment_start_anchor"``。
默认不启用，阈值和在线判定路径保持不变。
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Any

import cv2
import numpy as np


SUPPORTED_FINGERPRINTS = {
    ("1.0", "opencv-grid-hist-motion-v1"),
    ("1.1", "opencv-roi-grid-hist-transition-v2"),
}
# 离线候选：每个里程碑改用「对齐该段参考起点的锚点」之后的新鲜运动。
# 在线默认关闭；只有调用方显式传入 offline_candidate 才启用。
SEGMENT_START_ANCHOR = "segment_start_anchor"
GRID_SIZE = 8
WORKING_MAX_DIM = 256


@dataclass(frozen=True)
class ReferenceAlignmentEvidence:
    status: str
    reason: str
    confidence: float = 0.0
    reference_index: int = 0
    reference_count: int = 0
    start_similarity: float = 0.0
    sequence_similarity: float = 0.0
    end_similarity: float = 0.0
    location_similarity: float = 0.0
    transition_location_similarity: float = 0.0
    transition_direction_similarity: float = 0.0
    transition_motion_energy: float = 0.0

    @property
    def verified(self) -> bool:
        return self.status == "verified"

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reason": self.reason,
            "confidence": round(self.confidence, 4),
            "reference_index": self.reference_index,
            "reference_count": self.reference_count,
            "start_similarity": round(self.start_similarity, 4),
            "sequence_similarity": round(self.sequence_similarity, 4),
            "end_similarity": round(self.end_similarity, 4),
            "location_similarity": round(self.location_similarity, 4),
            "transition_location_similarity": round(self.transition_location_similarity, 4),
            "transition_direction_similarity": round(self.transition_direction_similarity, 4),
            "transition_motion_energy": round(self.transition_motion_energy, 6),
        }

    def as_action_result(self, *, step_elapsed_seconds: float) -> dict[str, Any]:
        return {
            "action": f"reference_alignment:{self.reason}",
            "matches_expected": self.verified,
            "idle": self.status in {"observing", "unavailable", "review"},
            "ng_violation": False,
            "violation_type": "none",
            "confidence": self.confidence,
            "reference_alignment": self.as_dict(),
            "evidence_source": "reference_alignment",
            "_step_elapsed_seconds": max(0.0, float(step_elapsed_seconds)),
        }


class ReferenceAlignmentEngine:
    """将实时帧在标准步骤特征序列上做受约束单向对齐。"""

    def __init__(self, mode: str = "shadow", *, offline_candidate: str | None = None) -> None:
        normalized_mode = str(mode or "shadow").strip().lower()
        self.mode = normalized_mode if normalized_mode in {"off", "shadow", "active"} else "shadow"
        if offline_candidate not in (None, "", SEGMENT_START_ANCHOR):
            raise ValueError(f"未知的离线对齐候选: {offline_candidate}")
        # from_env 与在线构造不会传入该参数，运行时路径保持原判定。
        self.offline_candidate = SEGMENT_START_ANCHOR if offline_candidate == SEGMENT_START_ANCHOR else None
        self.reset()

    @classmethod
    def from_env(cls) -> "ReferenceAlignmentEngine":
        return cls(os.environ.get("SOP_REFERENCE_ALIGNMENT_MODE", "shadow"))

    @property
    def enabled(self) -> bool:
        return self.mode != "off"

    @property
    def active(self) -> bool:
        return self.mode == "active"

    def reset(self) -> None:
        self._step_index: int | None = None
        self._reference_index = 0
        self._start_seen = False
        self._stable_end_frames = 0
        self._previous_grid: np.ndarray | None = None
        self._live_motion_map = np.zeros((GRID_SIZE, GRID_SIZE), dtype=np.float32)
        self._live_motion_energy = 0.0
        self._pending_motion_map = np.zeros((GRID_SIZE, GRID_SIZE), dtype=np.float32)
        self._pending_delta_map = np.zeros((GRID_SIZE, GRID_SIZE), dtype=np.float32)
        self._pending_motion_energy = 0.0
        self._transition_location_similarity = 0.0
        self._transition_direction_similarity = 0.0
        self._segment_anchor_similarity = -1.0
        self._started_at: float | None = None

    def update(
        self,
        *,
        step_index: int,
        step: Any,
        frame_bgr: np.ndarray,
        timestamp: float | None = None,
    ) -> ReferenceAlignmentEvidence:
        if not self.enabled:
            return ReferenceAlignmentEvidence("unavailable", "disabled")

        fingerprint = getattr(step, "visual_fingerprint", None) or {}
        validation_error = _validate_fingerprint(fingerprint)
        if validation_error:
            return ReferenceAlignmentEvidence("unavailable", validation_error)

        if self._step_index != step_index:
            self.reset()
            self._step_index = step_index
            self._started_at = time.monotonic() if timestamp is None else float(timestamp)

        observed_at = time.monotonic() if timestamp is None else float(timestamp)
        is_transition_v2 = (
            fingerprint.get("version"), fingerprint.get("extractor")
        ) == ("1.1", "opencv-roi-grid-hist-transition-v2")
        roi = fingerprint.get("roi") if is_transition_v2 else None
        descriptor = np.asarray(extract_frame_descriptor(frame_bgr, roi=roi), dtype=np.float32)
        sequence = [np.asarray(vector, dtype=np.float32) for vector in fingerprint["sequence_descriptors"]]
        thresholds = fingerprint.get("thresholds") or {}
        start_threshold = float(thresholds.get("start_similarity", 0.78))
        sequence_threshold = float(thresholds.get("sequence_similarity", 0.76))
        end_threshold = float(thresholds.get("end_similarity", 0.82))
        location_threshold = float(thresholds.get("location_similarity", 0.45))
        transition_location_threshold = float(thresholds.get("transition_location_similarity", 0.35))
        transition_direction_threshold = float(thresholds.get("transition_direction_similarity", 0.65))
        transition_motion_ratio = max(0.0, float(thresholds.get("transition_motion_ratio", 0.05)))
        transition_motion_floor = max(0.0, float(thresholds.get("transition_motion_floor", 0.0005)))
        stable_required = max(1, int(thresholds.get("stable_frames", 2)))

        start_similarity = _cosine_similarity(descriptor, sequence[0])
        end_similarity = _cosine_similarity(descriptor, sequence[-1])
        self._accumulate_motion(frame_bgr, roi=roi)
        reference_motion = np.asarray(fingerprint.get("motion_map") or [], dtype=np.float32)
        location_similarity = self._location_similarity(reference_motion)

        if not self._start_seen:
            if start_similarity >= start_threshold:
                self._start_seen = True
                self._reference_index = 0
                self._reset_pending_motion()
                if self.offline_candidate == SEGMENT_START_ANCHOR:
                    self._segment_anchor_similarity = start_similarity
                return self._evidence(
                    "candidate",
                    "start_state_seen",
                    sequence,
                    start_similarity,
                    start_similarity,
                    end_similarity,
                    location_similarity,
                )
            return self._evidence(
                "observing",
                "waiting_start_state",
                sequence,
                start_similarity,
                start_similarity,
                end_similarity,
                location_similarity,
            )

        progressed = False
        reanchored = False
        if is_transition_v2:
            sequence_similarity, progressed = self._advance_transition_milestone(
                descriptor=descriptor,
                sequence=sequence,
                fingerprint=fingerprint,
                sequence_threshold=sequence_threshold,
                location_threshold=transition_location_threshold,
                direction_threshold=transition_direction_threshold,
                motion_ratio=transition_motion_ratio,
                motion_floor=transition_motion_floor,
            )
            if self.offline_candidate == SEGMENT_START_ANCHOR:
                if progressed:
                    self._segment_anchor_similarity = sequence_similarity
                else:
                    reanchored = self._reanchor_segment_start(
                        descriptor,
                        sequence,
                        start_threshold=start_threshold,
                        sequence_threshold=sequence_threshold,
                    )
        else:
            window_end = min(len(sequence), self._reference_index + 3)
            candidate_indices = range(self._reference_index, window_end)
            similarities = [(index, _cosine_similarity(descriptor, sequence[index])) for index in candidate_indices]
            best_index, sequence_similarity = max(similarities, key=lambda item: item[1])
            if sequence_similarity >= sequence_threshold:
                # 旧版指纹兼容：一次最多前进一个参考槽。
                next_index = max(self._reference_index, min(best_index, self._reference_index + 1))
                progressed = next_index > self._reference_index
                self._reference_index = next_index

        reference_motion_energy = float(fingerprint.get("motion_energy") or 0.0)
        motion_required = reference_motion_energy >= 0.002
        motion_seen = (not motion_required) or self._live_motion_energy >= max(0.002, reference_motion_energy * 0.15)
        location_ok = (not motion_required) or location_similarity >= location_threshold
        at_end = self._reference_index >= len(sequence) - 1 and end_similarity >= end_threshold

        if at_end and motion_seen and location_ok:
            self._stable_end_frames += 1
        else:
            self._stable_end_frames = 0

        confidence = _weighted_confidence(sequence_similarity, end_similarity, location_similarity)
        if self._stable_end_frames >= stable_required:
            return self._evidence(
                "verified",
                "reference_sequence_complete",
                sequence,
                start_similarity,
                sequence_similarity,
                end_similarity,
                location_similarity,
                confidence=confidence,
            )

        duration = max(0.0, float(fingerprint.get("duration_sec") or 0.0))
        elapsed = max(0.0, observed_at - (self._started_at or observed_at))
        if duration > 0 and elapsed > max(duration * 3.0, duration + 5.0):
            return self._evidence(
                "review",
                "alignment_timeout",
                sequence,
                start_similarity,
                sequence_similarity,
                end_similarity,
                location_similarity,
                confidence=confidence,
            )

        if at_end and (not motion_seen or not location_ok):
            reason = "waiting_motion_location"
        elif reanchored:
            reason = "segment_start_reanchored"
        elif is_transition_v2 and not progressed and self._reference_index < len(sequence) - 1:
            reason = "waiting_transition_evidence"
        else:
            reason = "sequence_progressing"
        return self._evidence(
            "candidate",
            reason,
            sequence,
            start_similarity,
            sequence_similarity,
            end_similarity,
            location_similarity,
            confidence=confidence,
        )

    def _advance_transition_milestone(
        self,
        *,
        descriptor: np.ndarray,
        sequence: list[np.ndarray],
        fingerprint: dict[str, Any],
        sequence_threshold: float,
        location_threshold: float,
        direction_threshold: float,
        motion_ratio: float,
        motion_floor: float,
    ) -> tuple[float, bool]:
        """只允许逐个里程碑推进，并要求每一段都有新的运动证据。"""
        if self._reference_index >= len(sequence) - 1:
            return _cosine_similarity(descriptor, sequence[-1]), False

        next_index = self._reference_index + 1
        similarity = _cosine_similarity(descriptor, sequence[next_index])
        transition_index = next_index - 1
        maps = fingerprint.get("transition_motion_maps") or []
        delta_maps = fingerprint.get("transition_delta_maps") or []
        energies = fingerprint.get("transition_motion_energies") or []
        if (
            transition_index >= len(maps)
            or transition_index >= len(delta_maps)
            or transition_index >= len(energies)
        ):
            return similarity, False

        reference_map = np.asarray(maps[transition_index], dtype=np.float32)
        reference_energy = max(0.0, float(energies[transition_index] or 0.0))
        motion_required = reference_energy >= motion_floor
        required_energy = max(motion_floor, reference_energy * motion_ratio)
        motion_ok = (not motion_required) or self._pending_motion_energy >= required_energy
        self._transition_location_similarity = self._pending_location_similarity(reference_map)
        reference_delta = np.asarray(delta_maps[transition_index], dtype=np.float32)
        self._transition_direction_similarity = self._pending_direction_similarity(reference_delta)
        location_ok = (not motion_required) or self._transition_location_similarity >= location_threshold
        direction_ok = (not motion_required) or self._transition_direction_similarity >= direction_threshold

        if similarity >= sequence_threshold and motion_ok and location_ok and direction_ok:
            self._reference_index = next_index
            self._reset_pending_motion()
            return similarity, True
        return similarity, False

    def _reanchor_segment_start(
        self,
        descriptor: np.ndarray,
        sequence: list[np.ndarray],
        *,
        start_threshold: float,
        sequence_threshold: float,
    ) -> bool:
        """把当前里程碑的锚点移到更接近该段参考起点的帧，并丢弃这帧之前的运动证据。

        门槛使用指纹里原有的开始态 / 序列相似度，不另设更低阈值。
        只在当前帧比下一里程碑更像本段参考起点、且优于已有锚点时重置。
        """
        if not self._start_seen or self._reference_index >= len(sequence) - 1:
            return False
        threshold = start_threshold if self._reference_index == 0 else sequence_threshold
        similarity = _cosine_similarity(descriptor, sequence[self._reference_index])
        next_similarity = _cosine_similarity(descriptor, sequence[self._reference_index + 1])
        if similarity < threshold or similarity <= next_similarity:
            return False
        if similarity <= self._segment_anchor_similarity + 1e-9:
            return False
        self._reset_pending_motion()
        self._segment_anchor_similarity = float(similarity)
        return True

    def _accumulate_motion(
        self,
        frame_bgr: np.ndarray,
        *,
        roi: list[float] | tuple[float, ...] | None = None,
    ) -> None:
        grid = _gray_grid(frame_bgr, roi=roi)
        if self._previous_grid is not None:
            diff = np.abs(grid - self._previous_grid)
            self._live_motion_map += diff
            self._live_motion_energy += float(diff.mean())
            self._pending_motion_map += diff
            self._pending_delta_map += grid - self._previous_grid
            self._pending_motion_energy += float(diff.mean())
        self._previous_grid = grid

    def _reset_pending_motion(self) -> None:
        self._pending_motion_map.fill(0.0)
        self._pending_delta_map.fill(0.0)
        self._pending_motion_energy = 0.0
        self._transition_location_similarity = 0.0
        self._transition_direction_similarity = 0.0

    def _pending_location_similarity(self, reference_motion: np.ndarray) -> float:
        if reference_motion.size != GRID_SIZE * GRID_SIZE:
            return 0.0
        return _cosine_similarity(self._pending_motion_map.reshape(-1), reference_motion.reshape(-1))

    def _pending_direction_similarity(self, reference_delta: np.ndarray) -> float:
        if reference_delta.size != GRID_SIZE * GRID_SIZE:
            return 0.0
        return _cosine_similarity(self._pending_delta_map.reshape(-1), reference_delta.reshape(-1))

    def _location_similarity(self, reference_motion: np.ndarray) -> float:
        if reference_motion.size != GRID_SIZE * GRID_SIZE:
            return 0.0
        live = self._live_motion_map.reshape(-1)
        return _cosine_similarity(live, reference_motion.reshape(-1))

    def _evidence(
        self,
        status: str,
        reason: str,
        sequence: list[np.ndarray],
        start_similarity: float,
        sequence_similarity: float,
        end_similarity: float,
        location_similarity: float,
        *,
        confidence: float | None = None,
    ) -> ReferenceAlignmentEvidence:
        return ReferenceAlignmentEvidence(
            status=status,
            reason=reason,
            confidence=(
                _weighted_confidence(sequence_similarity, end_similarity, location_similarity)
                if confidence is None
                else confidence
            ),
            reference_index=self._reference_index,
            reference_count=len(sequence),
            start_similarity=start_similarity,
            sequence_similarity=sequence_similarity,
            end_similarity=end_similarity,
            location_similarity=location_similarity,
            transition_location_similarity=self._transition_location_similarity,
            transition_direction_similarity=self._transition_direction_similarity,
            transition_motion_energy=self._pending_motion_energy,
        )


def extract_frame_descriptor(
    frame_bgr: np.ndarray,
    roi: list[float] | tuple[float, ...] | None = None,
) -> list[float]:
    """与学习端同版本的 OpenCV 描述子。"""
    frame = _crop_normalized_roi(_validate_frame(frame_bgr), roi)
    frame = _working_frame(frame)
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    grid = cv2.resize(gray, (GRID_SIZE, GRID_SIZE), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0
    grid = (grid - float(grid.mean())) / max(float(grid.std()), 0.05)

    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    hist_parts: list[np.ndarray] = []
    for channel, bins, value_range in ((0, 8, (0, 180)), (1, 4, (0, 256)), (2, 4, (0, 256))):
        hist = cv2.calcHist([hsv], [channel], None, [bins], list(value_range)).reshape(-1).astype(np.float32)
        hist /= max(float(hist.sum()), 1.0)
        hist_parts.append(hist)

    vector = np.concatenate((grid.reshape(-1), *hist_parts))
    norm = float(np.linalg.norm(vector))
    if norm > 1e-8:
        vector /= norm
    return np.round(vector.astype(np.float32), 5).tolist()


def _validate_fingerprint(fingerprint: dict[str, Any]) -> str:
    if not isinstance(fingerprint, dict) or not fingerprint:
        return "fingerprint_missing"
    identity = (fingerprint.get("version"), fingerprint.get("extractor"))
    if identity not in SUPPORTED_FINGERPRINTS:
        return "fingerprint_extractor_unsupported"
    sequence = fingerprint.get("sequence_descriptors")
    if not isinstance(sequence, list) or len(sequence) < 2:
        return "fingerprint_sequence_too_short"
    descriptor_dim = int(fingerprint.get("descriptor_dim") or 0)
    if descriptor_dim <= 0 or any(not isinstance(item, list) or len(item) != descriptor_dim for item in sequence):
        return "fingerprint_descriptor_invalid"
    if identity[0] == "1.1":
        roi = fingerprint.get("roi")
        if not _valid_normalized_roi(roi):
            return "fingerprint_roi_invalid"
        transition_maps = fingerprint.get("transition_motion_maps")
        transition_delta_maps = fingerprint.get("transition_delta_maps")
        transition_energies = fingerprint.get("transition_motion_energies")
        if not isinstance(transition_maps, list) or len(transition_maps) != len(sequence) - 1:
            return "fingerprint_transition_maps_invalid"
        if any(not isinstance(item, list) or len(item) != GRID_SIZE * GRID_SIZE for item in transition_maps):
            return "fingerprint_transition_maps_invalid"
        if not isinstance(transition_delta_maps, list) or len(transition_delta_maps) != len(sequence) - 1:
            return "fingerprint_transition_delta_maps_invalid"
        if any(not isinstance(item, list) or len(item) != GRID_SIZE * GRID_SIZE for item in transition_delta_maps):
            return "fingerprint_transition_delta_maps_invalid"
        if not isinstance(transition_energies, list) or len(transition_energies) != len(sequence) - 1:
            return "fingerprint_transition_energies_invalid"
    return ""


def _weighted_confidence(sequence: float, end: float, location: float) -> float:
    return max(0.0, min(1.0, sequence * 0.45 + end * 0.35 + location * 0.20))


def _cosine_similarity(left: np.ndarray, right: np.ndarray) -> float:
    if left.size == 0 or left.shape != right.shape:
        return 0.0
    denominator = float(np.linalg.norm(left) * np.linalg.norm(right))
    if denominator <= 1e-8:
        return 1.0 if float(np.linalg.norm(left - right)) <= 1e-8 else 0.0
    cosine = float(np.dot(left.reshape(-1), right.reshape(-1)) / denominator)
    return max(0.0, min(1.0, (cosine + 1.0) / 2.0))


def _gray_grid(
    frame_bgr: np.ndarray,
    *,
    roi: list[float] | tuple[float, ...] | None = None,
) -> np.ndarray:
    frame = _crop_normalized_roi(_validate_frame(frame_bgr), roi)
    frame = _working_frame(frame)
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    return cv2.resize(gray, (GRID_SIZE, GRID_SIZE), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0


def _validate_frame(frame: np.ndarray) -> np.ndarray:
    if not isinstance(frame, np.ndarray) or frame.size == 0:
        raise ValueError("参考对齐不能接受空帧")
    if frame.ndim == 2:
        return cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR)
    if frame.ndim != 3 or frame.shape[2] < 3:
        raise ValueError("参考对齐需要灰度或 BGR 图像")
    return frame[:, :, :3]


def _working_frame(frame: np.ndarray) -> np.ndarray:
    height, width = frame.shape[:2]
    longest = max(height, width)
    if longest <= WORKING_MAX_DIM:
        return frame
    stride = max(1, longest // WORKING_MAX_DIM)
    return np.ascontiguousarray(frame[::stride, ::stride])


def _valid_normalized_roi(value: Any) -> bool:
    if not isinstance(value, list | tuple) or len(value) != 4:
        return False
    try:
        x1, y1, x2, y2 = (float(item) for item in value)
    except (TypeError, ValueError):
        return False
    return 0.0 <= x1 < x2 <= 1.0 and 0.0 <= y1 < y2 <= 1.0


def _crop_normalized_roi(
    frame: np.ndarray,
    roi: list[float] | tuple[float, ...] | None,
) -> np.ndarray:
    if not _valid_normalized_roi(roi):
        return frame
    x1, y1, x2, y2 = (float(value) for value in roi)
    height, width = frame.shape[:2]
    left = min(width - 1, max(0, round(x1 * width)))
    top = min(height - 1, max(0, round(y1 * height)))
    right = min(width, max(left + 1, round(x2 * width)))
    bottom = min(height, max(top + 1, round(y2 * height)))
    return np.ascontiguousarray(frame[top:bottom, left:right])
