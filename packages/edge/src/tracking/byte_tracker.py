"""轻量两阶段 IoU 跟踪器。

设计采用 ByteTrack 的核心思想：先关联高置信度检测，再用低置信度检测找回暂时
变弱的轨迹。代码为本项目独立实现，不复制第三方源码；用于手机/水杯等简单工位。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from src.inference.yolo_detector import Detection


_HANDLED_OBJECT_CLASSES = frozenset({"cup", "bottle", "cell phone", "remote"})


@dataclass
class _Track:
    track_id: int
    class_name: str
    bbox: tuple[int, int, int, int]
    center: tuple[int, int]
    last_timestamp: float
    velocity: tuple[float, float] = (0.0, 0.0)
    missed: int = 0


class ByteTrackLite:
    def __init__(
        self,
        *,
        high_threshold: float = 0.5,
        low_threshold: float = 0.1,
        match_iou: float = 0.25,
        lost_buffer: int = 15,
        class_agnostic: bool = True,
    ) -> None:
        self.high_threshold = high_threshold
        self.low_threshold = low_threshold
        self.match_iou = match_iou
        self.lost_buffer = max(1, lost_buffer)
        self.class_agnostic = class_agnostic
        self._tracks: dict[int, _Track] = {}
        self._next_id = 1

    def update(self, detections: list[Detection], *, timestamp: float) -> list[Detection]:
        eligible = [d for d in detections if d.confidence >= self.low_threshold]
        high = [d for d in eligible if d.confidence >= self.high_threshold]
        low = [d for d in eligible if d.confidence < self.high_threshold]
        unmatched_tracks = set(self._tracks)

        matched_high = self._associate(unmatched_tracks, high, timestamp)
        unmatched_tracks -= matched_high
        matched_low = self._associate(unmatched_tracks, low, timestamp)
        unmatched_tracks -= matched_low

        for track_id in unmatched_tracks:
            self._tracks[track_id].missed += 1
        self._tracks = {
            track_id: track
            for track_id, track in self._tracks.items()
            if track.missed <= self.lost_buffer
        }

        for detection in high:
            if detection.track_id is None:
                self._start_track(detection, timestamp)
        return eligible

    def reset(self) -> None:
        self._tracks.clear()
        self._next_id = 1

    def _associate(
        self,
        track_ids: set[int],
        detections: list[Detection],
        timestamp: float,
    ) -> set[int]:
        candidates: list[tuple[float, int, int]] = []
        for track_id in track_ids:
            track = self._tracks[track_id]
            for detection_index, detection in enumerate(detections):
                if detection.track_id is not None:
                    continue
                same_class = detection.class_name == track.class_name
                same_handled_family = (
                    self.class_agnostic
                    and detection.class_name in _HANDLED_OBJECT_CLASSES
                    and track.class_name in _HANDLED_OBJECT_CLASSES
                )
                if not same_class and not same_handled_family:
                    continue
                elapsed = max(timestamp - track.last_timestamp, 0.0)
                predicted = _translate_box(
                    track.bbox,
                    track.velocity[0] * elapsed,
                    track.velocity[1] * elapsed,
                )
                score = _association_score(
                    predicted,
                    detection.bbox,
                    # 类别抖动只允许在空间上紧邻的框续接，避免被远处
                    # 的低置信度 cup/phone 误检抢走轨迹。
                    proximity_radius=1.0 if not same_class else 3.0,
                )
                if score >= self.match_iou:
                    candidates.append((score, track_id, detection_index))

        used_tracks: set[int] = set()
        used_detections: set[int] = set()
        for _, track_id, detection_index in sorted(candidates, reverse=True):
            if track_id in used_tracks or detection_index in used_detections:
                continue
            detection = detections[detection_index]
            track = self._tracks[track_id]
            elapsed = max(timestamp - track.last_timestamp, 1e-6)
            detection.track_id = track_id
            detection.velocity = (
                (detection.center[0] - track.center[0]) / elapsed,
                (detection.center[1] - track.center[1]) / elapsed,
            )
            track.bbox = tuple(int(v) for v in detection.bbox)
            track.center = tuple(int(v) for v in detection.center)
            track.last_timestamp = timestamp
            track.velocity = detection.velocity
            track.missed = 0
            used_tracks.add(track_id)
            used_detections.add(detection_index)
        return used_tracks

    def _start_track(self, detection: Detection, timestamp: float) -> None:
        track_id = self._next_id
        self._next_id += 1
        detection.track_id = track_id
        self._tracks[track_id] = _Track(
            track_id=track_id,
            class_name=detection.class_name,
            bbox=tuple(int(v) for v in detection.bbox),
            center=tuple(int(v) for v in detection.center),
            last_timestamp=timestamp,
        )


def _iou(a: Iterable[int], b: Iterable[int]) -> float:
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    intersection = max(0, ix2 - ix1) * max(0, iy2 - iy1)
    area_a = max(0, ax2 - ax1) * max(0, ay2 - ay1)
    area_b = max(0, bx2 - bx1) * max(0, by2 - by1)
    union = area_a + area_b - intersection
    return intersection / union if union else 0.0


def _translate_box(box: Iterable[int], dx: float, dy: float) -> tuple[float, float, float, float]:
    x1, y1, x2, y2 = box
    return x1 + dx, y1 + dy, x2 + dx, y2 + dy


def _association_score(
    a: Iterable[int],
    b: Iterable[int],
    *,
    proximity_radius: float = 3.0,
) -> float:
    """IoU 为主，中心距离用于快速移动时保持同一简单物体的轨迹。"""
    overlap = _iou(a, b)
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    acx, acy = (ax1 + ax2) / 2, (ay1 + ay2) / 2
    bcx, bcy = (bx1 + bx2) / 2, (by1 + by2) / 2
    scale = max(ax2 - ax1, ay2 - ay1, bx2 - bx1, by2 - by1, 1.0)
    normalized_distance = ((acx - bcx) ** 2 + (acy - bcy) ** 2) ** 0.5 / scale
    proximity = max(0.0, 1.0 - normalized_distance / max(proximity_radius, 1e-6))
    return max(overlap, proximity * 0.5)
