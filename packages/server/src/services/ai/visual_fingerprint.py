"""可执行视觉 SOP 的轻量指纹提取。

学习端将标准视频的每个步骤编译为与具体动作类别无关的特征：
- 动作开始/过程/结束的外观序列；
- 动作在画面中发生的粗粒度位置（运动图）；
- 标准持续时间与默认判定阈值。

当前特征只依赖 OpenCV/NumPy，便于在边缘端低延迟复现。特征结构带版本，
后续可在不改 SOP 业务接口的前提下替换为 DINOv2/蒸馏视频编码器。
"""

from __future__ import annotations

from collections.abc import Sequence

import cv2
import numpy as np


FINGERPRINT_VERSION = "1.1"
EXTRACTOR_NAME = "opencv-roi-grid-hist-transition-v2"
GRID_SIZE = 8
ROI_GRID_SIZE = 16
MAX_SEQUENCE_FRAMES = 8
WORKING_MAX_DIM = 256


def extract_frame_descriptor(
    frame_bgr: np.ndarray,
    roi: Sequence[float] | None = None,
) -> list[float]:
    """提取对固定机位友好的轻量外观特征。"""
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
    return _round_vector(vector)


def build_visual_fingerprint(
    frames_bgr: Sequence[np.ndarray],
    *,
    duration_sec: float,
) -> dict:
    """将一个标准动作段编译为 JSON 可持久化指纹。"""
    frames = [_validate_frame(frame) for frame in frames_bgr if isinstance(frame, np.ndarray) and frame.size]
    if not frames:
        return {}

    indices = _uniform_indices(len(frames), MAX_SEQUENCE_FRAMES)
    selected = [frames[index] for index in indices]
    if len(selected) == 1:
        selected.append(selected[0])
    roi = _infer_motion_roi(selected)
    sequence = [extract_frame_descriptor(frame, roi) for frame in selected]
    motion_map, motion_energy = _build_motion_profile(selected, roi)
    transition_maps, transition_delta_maps, transition_energies = _build_transition_profiles(selected, roi)
    milestone_separation = [
        round(1.0 - _descriptor_similarity(previous, current), 6)
        for previous, current in zip(sequence, sequence[1:])
    ]

    return {
        "version": FINGERPRINT_VERSION,
        "extractor": EXTRACTOR_NAME,
        "descriptor_dim": len(sequence[0]),
        "grid_size": GRID_SIZE,
        "roi": roi,
        "roi_source": "auto_motion",
        "sample_count": len(sequence),
        "duration_sec": round(max(0.0, float(duration_sec)), 3),
        "start_descriptor": sequence[0],
        "sequence_descriptors": sequence,
        "end_descriptor": sequence[-1],
        "motion_map": motion_map,
        "motion_energy": round(motion_energy, 6),
        "transition_motion_maps": transition_maps,
        "transition_delta_maps": transition_delta_maps,
        "transition_motion_energies": transition_energies,
        "milestone_separation": milestone_separation,
        "thresholds": {
            "start_similarity": 0.80,
            "sequence_similarity": 0.86,
            "end_similarity": 0.88,
            "location_similarity": 0.50,
            "transition_location_similarity": 0.35,
            "transition_direction_similarity": 0.65,
            "transition_motion_ratio": 0.05,
            "transition_motion_floor": 0.0005,
            "stable_frames": 2,
        },
    }


def _build_motion_profile(
    frames: Sequence[np.ndarray],
    roi: Sequence[float] | None = None,
) -> tuple[list[float], float]:
    if len(frames) < 2:
        return [0.0] * (GRID_SIZE * GRID_SIZE), 0.0

    grids = []
    for frame in frames:
        frame = _working_frame(_crop_normalized_roi(frame, roi))
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        grid = cv2.resize(gray, (GRID_SIZE, GRID_SIZE), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0
        grids.append(grid)

    diffs = [np.abs(current - previous) for previous, current in zip(grids, grids[1:])]
    mean_diff = np.mean(diffs, axis=0)
    energy = float(mean_diff.mean())
    norm = float(np.linalg.norm(mean_diff))
    if norm > 1e-8:
        mean_diff /= norm
    return _round_vector(mean_diff.reshape(-1)), energy


def _build_transition_profiles(
    frames: Sequence[np.ndarray],
    roi: Sequence[float],
) -> tuple[list[list[float]], list[list[float]], list[float]]:
    maps: list[list[float]] = []
    delta_maps: list[list[float]] = []
    energies: list[float] = []
    for previous, current in zip(frames, frames[1:]):
        motion_map, energy = _build_motion_profile((previous, current), roi)
        previous_grid = _gray_grid(previous, roi)
        current_grid = _gray_grid(current, roi)
        delta = current_grid - previous_grid
        delta_norm = float(np.linalg.norm(delta))
        if delta_norm > 1e-8:
            delta /= delta_norm
        maps.append(motion_map)
        delta_maps.append(_round_vector(delta.reshape(-1)))
        energies.append(round(float(energy), 6))
    return maps, delta_maps, energies


def _infer_motion_roi(frames: Sequence[np.ndarray]) -> list[float]:
    """从标准片段自动推导统一作业区，不依赖动作类别插件。"""
    if len(frames) < 2:
        return [0.0, 0.0, 1.0, 1.0]

    grids: list[np.ndarray] = []
    for frame in frames:
        gray = cv2.cvtColor(_validate_frame(frame), cv2.COLOR_BGR2GRAY)
        grid = cv2.resize(
            gray,
            (ROI_GRID_SIZE, ROI_GRID_SIZE),
            interpolation=cv2.INTER_AREA,
        ).astype(np.float32) / 255.0
        grids.append(grid)

    heat = np.mean(
        [np.abs(current - previous) for previous, current in zip(grids, grids[1:])],
        axis=0,
    )
    positive = heat[heat > 1e-5]
    if positive.size == 0 or float(heat.max()) < 1e-4:
        return [0.0, 0.0, 1.0, 1.0]

    # 不用所有运动像素的外接框，否则屏幕闪动和人员身体会把 ROI 拉回全画面。
    # 在若干安全尺寸中选择“强运动覆盖率高、面积较小”的窗口。
    weighted = np.square(heat)
    total = max(float(weighted.sum()), 1e-8)
    best: tuple[float, int, int, int, int] | None = None
    for window_w, window_h in ((12, 10), (10, 10), (12, 8), (8, 8)):
        area_ratio = (window_w * window_h) / (ROI_GRID_SIZE * ROI_GRID_SIZE)
        for y1 in range(0, ROI_GRID_SIZE - window_h + 1):
            for x1 in range(0, ROI_GRID_SIZE - window_w + 1):
                captured = float(weighted[y1:y1 + window_h, x1:x1 + window_w].sum()) / total
                score = captured - area_ratio * 0.22
                candidate = (score, x1, y1, x1 + window_w, y1 + window_h)
                if best is None or candidate[0] > best[0]:
                    best = candidate
    if best is None:
        return [0.0, 0.0, 1.0, 1.0]
    _, x1, y1, x2, y2 = best
    return [
        round(x1 / ROI_GRID_SIZE, 4),
        round(y1 / ROI_GRID_SIZE, 4),
        round(x2 / ROI_GRID_SIZE, 4),
        round(y2 / ROI_GRID_SIZE, 4),
    ]


def _gray_grid(frame: np.ndarray, roi: Sequence[float]) -> np.ndarray:
    cropped = _working_frame(_crop_normalized_roi(frame, roi))
    gray = cv2.cvtColor(cropped, cv2.COLOR_BGR2GRAY)
    return cv2.resize(gray, (GRID_SIZE, GRID_SIZE), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0


def _crop_normalized_roi(
    frame: np.ndarray,
    roi: Sequence[float] | None,
) -> np.ndarray:
    if not roi or len(roi) != 4:
        return frame
    try:
        x1, y1, x2, y2 = (float(value) for value in roi)
    except (TypeError, ValueError):
        return frame
    if not (0.0 <= x1 < x2 <= 1.0 and 0.0 <= y1 < y2 <= 1.0):
        return frame
    height, width = frame.shape[:2]
    left = min(width - 1, max(0, round(x1 * width)))
    top = min(height - 1, max(0, round(y1 * height)))
    right = min(width, max(left + 1, round(x2 * width)))
    bottom = min(height, max(top + 1, round(y2 * height)))
    return np.ascontiguousarray(frame[top:bottom, left:right])


def _descriptor_similarity(left: Sequence[float], right: Sequence[float]) -> float:
    left_arr = np.asarray(left, dtype=np.float32)
    right_arr = np.asarray(right, dtype=np.float32)
    denominator = float(np.linalg.norm(left_arr) * np.linalg.norm(right_arr))
    if denominator <= 1e-8:
        return 1.0 if np.array_equal(left_arr, right_arr) else 0.0
    cosine = float(np.dot(left_arr, right_arr) / denominator)
    return max(0.0, min(1.0, (cosine + 1.0) / 2.0))


def _uniform_indices(length: int, limit: int) -> list[int]:
    count = min(max(1, limit), length)
    if count == 1:
        return [0]
    return sorted({round(i * (length - 1) / (count - 1)) for i in range(count)})


def _validate_frame(frame: np.ndarray) -> np.ndarray:
    if not isinstance(frame, np.ndarray) or frame.size == 0:
        raise ValueError("视觉指纹不能接受空帧")
    if frame.ndim == 2:
        return cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR)
    if frame.ndim != 3 or frame.shape[2] < 3:
        raise ValueError("视觉指纹需要灰度或 BGR 图像")
    return frame[:, :, :3]


def _working_frame(frame: np.ndarray) -> np.ndarray:
    height, width = frame.shape[:2]
    longest = max(height, width)
    if longest <= WORKING_MAX_DIM:
        return frame
    stride = max(1, longest // WORKING_MAX_DIM)
    return np.ascontiguousarray(frame[::stride, ::stride])


def _round_vector(vector: np.ndarray) -> list[float]:
    return np.round(vector.astype(np.float32), 5).tolist()
