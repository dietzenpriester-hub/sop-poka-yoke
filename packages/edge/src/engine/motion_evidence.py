"""手机/水杯等简单物体的低延迟轨迹证据。"""

from __future__ import annotations

import math
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Any, Sequence

from src.inference.yolo_detector import Detection


_PICK_TYPES = frozenset({"pick", "pickup", "pick_up", "take", "grab", "取件", "取起", "拿取", "拿起"})
_PLACE_TYPES = frozenset({"place", "put", "put_down", "release", "unload", "放置", "放下", "回放"})
_CLASS_ALIASES = {
    "手机": "cell phone",
    "智能手机": "cell phone",
    "cellphone": "cell phone",
    "水杯": "cup",
    "杯子": "cup",
    "保温杯": "cup",
    "黑色保温杯": "cup",
}


@dataclass(frozen=True)
class MotionEvidence:
    status: str
    reason: str
    confidence: float = 0.0
    track_id: int | None = None
    object_state: dict[str, bool | None] | None = None
    detection_confidence: float | None = None

    @property
    def verified(self) -> bool:
        return self.status == "verified"

    def as_action_result(self, *, step_elapsed_seconds: float) -> dict[str, Any]:
        return {
            "action": f"geometry:{self.reason}",
            "matches_expected": self.verified,
            "idle": self.status in {"observing", "unavailable"},
            "ng_violation": False,
            "violation_type": "none",
            "confidence": self.confidence,
            "object_state": self.object_state or {},
            "geometry_evidence": {
                "status": self.status,
                "reason": self.reason,
                "track_id": self.track_id,
                "detection_confidence": self.detection_confidence,
            },
            "evidence_source": "geometry",
            "_step_elapsed_seconds": max(0.0, step_elapsed_seconds),
        }


class MotionEvidenceEngine:
    def __init__(
        self,
        *,
        max_stable_speed: float = 0.04,
        history_seconds: float = 3.0,
    ) -> None:
        self.max_stable_speed = max_stable_speed
        self.history_seconds = max(0.1, history_seconds)
        self._step_index: int | None = None
        self._active_track_id: int | None = None
        self._origin: tuple[int, int] | None = None
        self._precondition_seen = False
        self._source_observations = 0
        self._movement_seen = False
        self._candidate_frames = 0
        self._last_confidence = 0.0
        self._track_history: dict[int, deque[tuple[float, tuple[int, int]]]] = defaultdict(
            lambda: deque(maxlen=120)
        )

    def reset(self, *, keep_history: bool = False) -> None:
        self._step_index = None
        self._active_track_id = None
        self._origin = None
        self._precondition_seen = False
        self._source_observations = 0
        self._movement_seen = False
        self._candidate_frames = 0
        self._last_confidence = 0.0
        if not keep_history:
            self._track_history.clear()

    def update(
        self,
        *,
        step_index: int,
        step: Any,
        detections: list[Detection],
        frame_shape: Sequence[int],
        timestamp: float | None = None,
        motion_active: bool = False,
    ) -> MotionEvidence:
        observed_at = time.monotonic() if timestamp is None else float(timestamp)
        action_type = str(getattr(step, "action_type", "") or "").strip().lower()
        evidence_mode = str(getattr(step, "evidence_mode", "vlm") or "vlm").strip().lower()
        if evidence_mode not in {"geometry", "hybrid"}:
            return MotionEvidence("unavailable", "evidence_mode_vlm")
        if action_type not in _PICK_TYPES | _PLACE_TYPES:
            return MotionEvidence("unavailable", "action_type_not_supported")
        object_classes = self._resolve_detection_classes(step)
        if not object_classes:
            return MotionEvidence("unavailable", "object_class_missing")

        if self._step_index != step_index:
            self.reset(keep_history=True)
            self._step_index = step_index

        candidates = [d for d in detections if d.class_name.lower() in object_classes]
        detection = self._select_detection(candidates)
        if detection is None:
            if (
                action_type in _PICK_TYPES
                and bool(getattr(step, "allow_disappearance", False))
                and self._precondition_seen
                and self._active_track_id is not None
                and motion_active
                and self._source_observations >= 2
                and self._movement_seen
            ):
                self._candidate_frames += 1
                required = max(1, int(getattr(step, "stable_frames", 3) or 3))
                status = "verified" if self._candidate_frames >= required else "candidate"
                evidence_confidence = (
                    _verified_confidence(self._last_confidence, self._candidate_frames, required)
                    if status == "verified"
                    else self._last_confidence
                )
                return MotionEvidence(
                    status,
                    "source_cleared_during_motion",
                    evidence_confidence,
                    self._active_track_id,
                    _object_state(held=status == "verified", touching=status != "verified", visible=None),
                    self._last_confidence,
                )
            if (
                action_type in _PICK_TYPES
                and bool(getattr(step, "allow_disappearance", False))
                and self._precondition_seen
                and motion_active
                and not self._movement_seen
            ):
                return MotionEvidence(
                    "observing",
                    "waiting_departure_evidence",
                    self._last_confidence,
                    self._active_track_id,
                    _object_state(held=False, touching=True, visible=None),
                    self._last_confidence,
                )
            self._candidate_frames = 0
            return MotionEvidence("observing", "target_not_visible")
        if detection.track_id is None:
            return MotionEvidence("unavailable", "track_id_missing", detection.confidence)
        if self._active_track_id is None:
            self._active_track_id = detection.track_id
        elif detection.track_id != self._active_track_id:
            self._origin = None
            self._precondition_seen = False
            self._source_observations = 0
            self._movement_seen = False
            self._candidate_frames = 0
            self._active_track_id = detection.track_id

        history = self._track_history[detection.track_id]
        self._last_confidence = detection.confidence
        history.append((observed_at, detection.center))
        while history and observed_at - history[0][0] > self.history_seconds:
            history.popleft()

        if action_type in _PICK_TYPES:
            return self._evaluate_pick(step, detection, frame_shape)
        return self._evaluate_place(step, detection, frame_shape, observed_at)

    def _evaluate_pick(self, step: Any, detection: Detection, frame_shape: Sequence[int]) -> MotionEvidence:
        source_roi = _parse_roi(getattr(step, "source_roi", None))
        if source_roi is None:
            return MotionEvidence("unavailable", "source_roi_missing", detection.confidence, detection.track_id)
        in_source = _point_in_roi(detection.center, source_roi, frame_shape)
        if not self._precondition_seen and in_source:
            self._precondition_seen = True
            self._origin = detection.center
        if in_source:
            self._source_observations += 1
        if not self._precondition_seen or self._origin is None:
            return MotionEvidence(
                "observing",
                "waiting_source_state",
                detection.confidence,
                detection.track_id,
                _object_state(held=True, touching=False),
            )

        displacement = _normalized_distance(self._origin, detection.center, frame_shape)
        min_displacement = max(0.01, float(getattr(step, "min_displacement", 0.06) or 0.06))
        if displacement >= min_displacement:
            self._movement_seen = True
        departed = not in_source and displacement >= min_displacement
        self._candidate_frames = self._candidate_frames + 1 if departed else 0
        required = max(1, int(getattr(step, "stable_frames", 3) or 3))
        if self._candidate_frames >= required:
            return MotionEvidence(
                "verified",
                "source_departure_stable",
                _verified_confidence(detection.confidence, self._candidate_frames, required),
                detection.track_id,
                _object_state(held=True, touching=False),
                detection.confidence,
            )
        return MotionEvidence(
            "candidate" if departed else "observing",
            "source_departure_candidate" if departed else "waiting_departure",
            detection.confidence,
            detection.track_id,
            _object_state(held=False, touching=True),
        )

    def _evaluate_place(
        self,
        step: Any,
        detection: Detection,
        frame_shape: Sequence[int],
        observed_at: float,
    ) -> MotionEvidence:
        target_roi = _parse_roi(getattr(step, "target_roi", None))
        if target_roi is None:
            return MotionEvidence("unavailable", "target_roi_missing", detection.confidence, detection.track_id)
        in_target = _point_in_roi(detection.center, target_roi, frame_shape)
        speed = math.hypot(*detection.velocity) / max(math.hypot(frame_shape[1], frame_shape[0]), 1.0)
        recent_history = self._track_history.get(detection.track_id or -1, ())
        recently_outside = any(
            observed_at - seen_at <= self.history_seconds
            and not _point_in_roi(center, target_roi, frame_shape)
            for seen_at, center in recent_history
        )
        if in_target and recently_outside:
            self._precondition_seen = True
        if not in_target:
            self._precondition_seen = True
            self._candidate_frames = 0
            return MotionEvidence(
                "observing",
                "waiting_target_entry",
                detection.confidence,
                detection.track_id,
                _object_state(held=True, touching=False),
            )
        if not self._precondition_seen:
            return MotionEvidence(
                "observing",
                "preexisting_in_target",
                detection.confidence,
                detection.track_id,
                _object_state(held=False, touching=True, at_target=True),
            )
        stable = speed <= self.max_stable_speed
        self._candidate_frames = self._candidate_frames + 1 if stable else 0
        required = max(1, int(getattr(step, "stable_frames", 3) or 3))
        if self._candidate_frames >= required:
            return MotionEvidence(
                "verified",
                "target_stable",
                _verified_confidence(detection.confidence, self._candidate_frames, required),
                detection.track_id,
                _object_state(held=False, touching=True, at_target=True),
                detection.confidence,
            )
        return MotionEvidence(
            "candidate",
            "target_stability_candidate",
            detection.confidence,
            detection.track_id,
            _object_state(held=False, touching=True, at_target=True),
        )

    def _select_detection(self, detections: list[Detection]) -> Detection | None:
        if self._active_track_id is not None:
            for detection in detections:
                if detection.track_id == self._active_track_id:
                    return detection
        return max(detections, key=lambda d: d.confidence, default=None)

    @staticmethod
    def _resolve_detection_classes(step: Any) -> set[str]:
        configured_detections = {
            str(name).strip().lower()
            for name in (getattr(step, "detection_classes", []) or [])
            if str(name).strip()
        }
        if configured_detections:
            return {_CLASS_ALIASES.get(name, name) for name in configured_detections}
        configured = str(getattr(step, "object_class", "") or "").strip().lower()
        if configured:
            return {_CLASS_ALIASES.get(configured, configured)}
        for name in getattr(step, "required_objects", []) or []:
            normalized = str(name).strip().lower()
            mapped = _CLASS_ALIASES.get(normalized, normalized)
            if mapped in {"cell phone", "cup"}:
                return {mapped}
        return set()


def _parse_roi(value: Any) -> tuple[float, float, float, float] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    try:
        roi = tuple(float(v) for v in value)
    except (TypeError, ValueError):
        return None
    x1, y1, x2, y2 = roi
    if not (0 <= x1 < x2 <= 1 and 0 <= y1 < y2 <= 1):
        return None
    return roi


def _point_in_roi(
    point: tuple[int, int],
    roi: tuple[float, float, float, float],
    frame_shape: Sequence[int],
) -> bool:
    height, width = frame_shape[:2]
    x, y = point
    return roi[0] * width <= x <= roi[2] * width and roi[1] * height <= y <= roi[3] * height


def _normalized_distance(
    start: tuple[int, int],
    end: tuple[int, int],
    frame_shape: Sequence[int],
) -> float:
    diagonal = max(math.hypot(frame_shape[1], frame_shape[0]), 1.0)
    return math.hypot(end[0] - start[0], end[1] - start[1]) / diagonal


def _verified_confidence(detection_confidence: float, candidate_frames: int, required_frames: int) -> float:
    """组合检测、轨迹和几何稳定性，避免将所有通过结果硬置为 0.9。"""
    detector = min(1.0, max(0.0, float(detection_confidence)))
    stability = min(1.0, candidate_frames / max(required_frames, 1))
    return round(min(0.99, 0.65 + 0.20 * stability + 0.15 * detector), 4)


def _object_state(
    *,
    held: bool,
    touching: bool,
    at_target: bool | None = None,
    visible: bool | None = True,
) -> dict[str, bool | None]:
    return {
        "visible": visible,
        "held": held,
        "touching_surface": touching,
        "at_target": at_target,
    }
