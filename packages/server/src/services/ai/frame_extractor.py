"""视频关键帧提取与时序动作分割 — 基于 OpenCV 运动分析"""

from dataclasses import dataclass, field
from statistics import median

import cv2
import numpy as np
from loguru import logger


@dataclass
class KeyFrame:
    index: int
    timestamp_sec: float
    frame_bgr: np.ndarray
    is_scene_change: bool = False
    segment_id: int = -1


@dataclass
class ActionSegment:
    """一个时序动作片段，包含起止时间和代表帧。"""
    segment_id: int
    start_sec: float
    end_sec: float
    keyframes: list[KeyFrame] = field(default_factory=list)
    avg_motion: float = 0.0
    label: str = ""
    cycle_no: int = 1

    @property
    def duration_sec(self) -> float:
        return self.end_sec - self.start_sec

    @property
    def representative_frame(self) -> KeyFrame | None:
        if not self.keyframes:
            return None
        mid = len(self.keyframes) // 2
        return self.keyframes[mid]


@dataclass
class ExtractionResult:
    keyframes: list[KeyFrame] = field(default_factory=list)
    segments: list[ActionSegment] = field(default_factory=list)
    total_frames: int = 0
    fps: float = 0.0
    duration_sec: float = 0.0
    sampled_frames_count: int = 0
    motion_profile: list[float] = field(default_factory=list)
    segmentation_mode: str = "motion"
    requires_manual_review: bool = False
    cycle_cuts: list[float] = field(default_factory=list)
    cycle_error: str = ""


def tray_boundaries(levels: list[float], times: list[float]) -> list[int]:
    """固定机位、浅色台面上的深色托盘。持续暗化只产生分界候选，不代表装盘完成。"""
    if len(levels) < 6:
        return []
    base = median(levels)
    threshold = base - max(30.0, 4 * median(abs(x - base) for x in levels))
    ends = []
    start = None
    for i, level in enumerate(levels):
        if level < threshold:
            if start is None:
                start = i
        elif start is not None:
            if times[i] - times[start] >= 0.6:
                if ends and times[start] - times[ends[-1]] < 2:
                    ends[-1] = i
                else:
                    ends.append(i)
            start = None
    if start is not None and times[-1] - times[start] >= 0.6:
        ends.append(len(times) - 1)
    return ends


class FrameExtractor:
    """从视频中提取关键帧，结合运动分析与时序动作分割。

    与 ActionInsight 对标的核心改进：
    - 全视频运动强度分析（以 analysis_fps 采样）
    - 基于运动谷值自动分割动作段（ActionSegment）
    - 每段内提取代表帧，保留时间上下文
    - 支持 20 分钟以上长视频
    """

    def __init__(
        self,
        max_keyframes: int = 30,
        scene_threshold: float = 30.0,
        min_interval_sec: float = 0.5,
        analysis_fps: float = 3.0,
        motion_smooth_window: int = 5,
        min_segment_sec: float = 1.5,
        pause_threshold_ratio: float = 0.3,
        frames_per_segment: int = 4,
        coarse_fallback_min_duration_sec: float = 4.0,
        analysis_max_dim: int = 320,
        keyframe_max_dim: int = 960,
    ):
        self.max_keyframes = max_keyframes
        self.scene_threshold = scene_threshold
        self.min_interval_sec = min_interval_sec
        self.analysis_fps = analysis_fps
        self.motion_smooth_window = motion_smooth_window
        self.min_segment_sec = min_segment_sec
        self.pause_threshold_ratio = pause_threshold_ratio
        self.frames_per_segment = frames_per_segment
        self.coarse_fallback_min_duration_sec = coarse_fallback_min_duration_sec
        self.analysis_max_dim = max(64, int(analysis_max_dim))
        self.keyframe_max_dim = max(self.analysis_max_dim, int(keyframe_max_dim))

    def extract(self, video_path: str, guide: dict | None = None) -> ExtractionResult:
        guide = guide or {}
        cap = cv2.VideoCapture(video_path)
        if not cap.isOpened():
            raise ValueError(f"无法打开视频文件: {video_path}")

        fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        duration_sec = total_frames / fps if fps > 0 else 0.0

        logger.info("视频信息: {}帧, {:.1f}fps, {:.1f}秒", total_frames, fps, duration_sec)

        result = ExtractionResult(
            total_frames=total_frames,
            fps=fps,
            duration_sec=duration_sec,
        )

        if total_frames == 0:
            cap.release()
            return result

        sample_interval = max(1, int(fps / self.analysis_fps))

        motion_values: list[float] = []
        sampled_frames: list[tuple[int, float, np.ndarray]] = []
        prev_gray = None
        frame_idx = 0

        try:
            while True:
                ret, frame = cap.read()
                if not ret:
                    break

                if frame_idx % sample_interval == 0:
                    timestamp = frame_idx / fps
                    # 第一遍只保存低分辨率分析帧，避免 4K 视频按 3fps 采样时
                    # 把数 GB 的全分辨率帧常驻内存。最终关键帧在分段后按需回读。
                    small = _resize_max_dim(frame, self.analysis_max_dim)
                    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)

                    if prev_gray is not None:
                        diff = cv2.absdiff(gray, prev_gray)
                        motion = float(np.mean(diff))
                    else:
                        motion = 0.0

                    motion_values.append(motion)
                    sampled_frames.append((frame_idx, timestamp, small))
                    prev_gray = gray

                frame_idx += 1
        finally:
            cap.release()

        if not sampled_frames:
            return result

        result.sampled_frames_count = len(sampled_frames)

        smoothed = self._smooth_motion(motion_values)
        result.motion_profile = smoothed

        boundaries, segmentation_mode = self._detect_segment_boundaries(
            smoothed,
            timestamps=[t for _, t, _ in sampled_frames],
        )

        segments = self._build_segments(sampled_frames, boundaries, fps, smoothed)
        if segmentation_mode == "motion_adaptive":
            result.requires_manual_review = True
            for segment in segments:
                segment.label = "adaptive_motion_candidate_review_required"
        if self._should_use_uniform_fallback(segments, duration_sec, len(sampled_frames)):
            logger.warning(
                "运动分割过粗: {}秒视频仅 {} 段，切换为均匀细分兜底",
                round(duration_sec, 1),
                len(segments),
            )
            segments = self._fallback_uniform_segments(sampled_frames, smoothed)
            segmentation_mode = "uniform_fallback"
            result.requires_manual_review = True

        if guide.get("cycle_cuts") or guide.get("tray_roi"):
            times = [t for _, t, _ in sampled_frames]
            if guide.get("cycle_cuts"):
                cuts = [min(range(len(times)), key=lambda i: abs(times[i] - t)) for t in guide["cycle_cuts"]]
                if any(t >= duration_sec - 0.5 for t in guide["cycle_cuts"]) or len(set(cuts)) != len(cuts):
                    raise ValueError("分界时间应位于视频内，最后一件须保留完整片段")
            else:
                h, w = sampled_frames[0][2].shape[:2]
                x1, y1, x2, y2 = [round(p * size / 100) for p, size in zip(guide["tray_roi"], (w, h, w, h))]
                if x2 - x1 < 3 or y2 - y1 < 3:
                    raise ValueError("托盘检测区域过小，请扩大区域")
                levels = [float(np.mean(frame[y1:y2, x1:x2])) for _, _, frame in sampled_frames]
                events = tray_boundaries(levels, times)
                # 最后一次放盘只封闭末件；长尾或缺失结束事件不能推断为完整周期。
                if not 2 <= len(events) <= 20 or times[-1] - times[events[-1]] > 5:
                    result.cycle_error = "未检测到可靠的重复装盘和末件边界，请改用手动分界重新学习"
                    cuts = []
                else:
                    cuts = events[:-1]
            result.cycle_cuts = [round(times[i], 2) for i in cuts]
            result.requires_manual_review = True
            # 在抽取高清帧之前按周期重新建段，避免前件的结束帧进入后件或反向串用。
            starts = {s.start_sec for s in segments}
            indices = {i for i, t in enumerate(times) if round(t, 2) in starts}
            parts = []
            for cycle, (lo, hi) in enumerate(zip([0, *cuts], [*cuts, len(times)]), 1):
                if hi - lo < 2:
                    raise ValueError("候选周期过短，请手动校正分界")
                edges = [0, *sorted(i - lo for i in indices if lo + 1 < i < hi - 2), hi - lo - 1]
                group = self._build_segments(sampled_frames[lo:hi], edges, fps, smoothed[lo:hi])
                for segment in group:
                    segment.cycle_no = cycle
                    segment.segment_id = len(parts)
                    for frame in segment.keyframes:
                        frame.segment_id = segment.segment_id
                    parts.append(segment)
            segments = parts
        self._hydrate_keyframes(video_path, segments)
        result.segments = segments
        result.segmentation_mode = segmentation_mode

        all_keyframes: list[KeyFrame] = []
        for seg in segments:
            all_keyframes.extend(seg.keyframes)
        result.keyframes = all_keyframes

        logger.info(
            "时序分割完成: {} 个动作段, {} 个关键帧, 视频时长 {:.1f}s",
            len(segments),
            len(all_keyframes),
            duration_sec,
        )
        return result

    def _should_use_uniform_fallback(
        self,
        segments: list[ActionSegment],
        duration_sec: float,
        sampled_count: int,
    ) -> bool:
        """当运动谷值无法切开视频时，用均匀分段避免整段合成一个步骤。"""
        min_duration = max(self.coarse_fallback_min_duration_sec, self.min_segment_sec * 2)
        return (
            len(segments) <= 1
            and duration_sec >= min_duration
            and sampled_count >= max(8, self.frames_per_segment * 2)
        )

    def _smooth_motion(self, motion: list[float]) -> list[float]:
        if len(motion) <= self.motion_smooth_window:
            return motion

        kernel = np.ones(self.motion_smooth_window) / self.motion_smooth_window
        padded = np.pad(motion, (self.motion_smooth_window // 2,) * 2, mode="edge")
        smoothed = np.convolve(padded, kernel, mode="valid")
        return smoothed[: len(motion)].tolist()

    def _detect_segment_boundaries(
        self,
        motion: list[float],
        timestamps: list[float],
    ) -> tuple[list[int], str]:
        """检测动作段的分割边界（基于运动谷值）。

        原理：人在执行 SOP 时，动作之间通常有短暂停顿（运动强度下降），
        这些谷值就是动作段的自然边界。
        """
        if len(motion) < 3:
            return [], "motion"

        motion_arr = np.array(motion)
        median_motion = float(np.median(motion_arr[motion_arr > 0])) if np.any(motion_arr > 0) else 1.0
        pause_threshold = median_motion * self.pause_threshold_ratio

        boundaries: list[int] = [0]
        in_pause = False
        pause_start_idx = 0

        for i in range(1, len(motion)):
            if motion[i] < pause_threshold:
                if not in_pause:
                    in_pause = True
                    pause_start_idx = i
            else:
                if in_pause:
                    in_pause = False
                    boundary_idx = (pause_start_idx + i) // 2
                    if timestamps[boundary_idx] - timestamps[boundaries[-1]] >= self.min_segment_sec:
                        boundaries.append(boundary_idx)

        if boundaries[-1] != len(motion) - 1:
            boundaries.append(len(motion) - 1)

        if len(boundaries) > 2:
            return boundaries, "motion_pause"

        adaptive = self._detect_adaptive_valleys(motion, timestamps)
        if len(adaptive) > 2:
            logger.warning("未发现明确停顿，改用局部运动谷值生成 {} 个待复核候选段", len(adaptive) - 1)
            return adaptive, "motion_adaptive"
        return boundaries, "motion"

    def _detect_adaptive_valleys(
        self,
        motion: list[float],
        timestamps: list[float],
    ) -> list[int]:
        """连续作业无静止段时，用显著局部谷值生成候选边界。"""
        if len(motion) < 7 or len(timestamps) != len(motion):
            return [0, max(0, len(motion) - 1)]
        values = np.asarray(motion, dtype=np.float32)
        threshold = float(np.percentile(values[1:], 20))
        prominence = max(0.5, float(np.median(values[1:])) * 0.04)
        minimum_gap = max(3.0, self.min_segment_sec)
        candidates: list[int] = []
        last_timestamp = float("-inf")
        for index in range(2, len(values) - 2):
            window = values[index - 2:index + 3]
            is_valley = values[index] <= float(window.min())
            is_prominent = float(window.max() - values[index]) >= prominence
            if (
                values[index] <= threshold
                and is_valley
                and is_prominent
                and timestamps[index] - last_timestamp >= minimum_gap
            ):
                candidates.append(index)
                last_timestamp = timestamps[index]

        while candidates and timestamps[-1] - timestamps[candidates[-1]] < self.min_segment_sec:
            candidates.pop()
        return [0, *candidates, len(motion) - 1]

    def _build_segments(
        self,
        sampled_frames: list[tuple[int, float, np.ndarray]],
        boundaries: list[int],
        fps: float,
        motion_values: list[float] | None = None,
    ) -> list[ActionSegment]:
        """构建动作段，每段内提取代表性关键帧。"""
        if len(boundaries) < 2:
            n_kf = min(self.frames_per_segment, len(sampled_frames))
            if n_kf <= 1:
                selected_indices = [0]
            else:
                selected_indices = [
                    round(i * (len(sampled_frames) - 1) / (n_kf - 1))
                    for i in range(n_kf)
                ]
            keyframes = [
                KeyFrame(
                    index=sampled_frames[i][0],
                    timestamp_sec=sampled_frames[i][1],
                    frame_bgr=sampled_frames[i][2],
                    segment_id=0,
                )
                for i in sorted(set(selected_indices))
            ]
            seg = ActionSegment(
                segment_id=0,
                start_sec=sampled_frames[0][1],
                end_sec=sampled_frames[-1][1],
                keyframes=keyframes,
                avg_motion=_mean_motion(motion_values, 0, len(sampled_frames)),
            )
            return [seg]

        segments: list[ActionSegment] = []
        for seg_idx in range(len(boundaries) - 1):
            start_i = boundaries[seg_idx]
            end_i = boundaries[seg_idx + 1]

            seg_frames = sampled_frames[start_i:end_i + 1]
            if not seg_frames:
                continue

            start_sec = seg_frames[0][1]
            end_sec = seg_frames[-1][1]

            n_kf = min(self.frames_per_segment, len(seg_frames))
            if n_kf <= 1:
                selected_indices = [0]
            else:
                selected_indices = [
                    round(i * (len(seg_frames) - 1) / (n_kf - 1))
                    for i in range(n_kf)
                ]
                selected_indices = sorted(set(selected_indices))

            keyframes: list[KeyFrame] = []
            for ki in selected_indices:
                frame_idx, ts, frame_bgr = seg_frames[ki]
                kf = KeyFrame(
                    index=frame_idx,
                    timestamp_sec=ts,
                    frame_bgr=frame_bgr,
                    is_scene_change=(ki == 0),
                    segment_id=seg_idx,
                )
                keyframes.append(kf)

            seg = ActionSegment(
                segment_id=seg_idx,
                start_sec=round(start_sec, 2),
                end_sec=round(end_sec, 2),
                keyframes=keyframes,
                avg_motion=_mean_motion(motion_values, start_i, end_i + 1),
            )
            segments.append(seg)

        if not segments:
            return self._fallback_uniform_segments(sampled_frames, motion_values)

        return segments

    def _fallback_uniform_segments(
        self,
        sampled_frames: list[tuple[int, float, np.ndarray]],
        motion_values: list[float] | None = None,
    ) -> list[ActionSegment]:
        """回退：生成待人工复核的均匀候选段，而不是宣称已识别动作。"""
        n_segments = min(10, max(3, len(sampled_frames) // 5))
        seg_size = max(1, len(sampled_frames) // n_segments)

        segments: list[ActionSegment] = []
        for seg_idx in range(n_segments):
            start = seg_idx * seg_size
            end = min(start + seg_size, len(sampled_frames))
            if start >= len(sampled_frames):
                break

            seg_frames = sampled_frames[start:end]
            n_kf = min(self.frames_per_segment, len(seg_frames))
            if n_kf <= 1:
                selected = [0]
            else:
                selected = [round(i * (len(seg_frames) - 1) / (n_kf - 1)) for i in range(n_kf)]

            keyframes = [
                KeyFrame(
                    index=seg_frames[ki][0],
                    timestamp_sec=seg_frames[ki][1],
                    frame_bgr=seg_frames[ki][2],
                    segment_id=seg_idx,
                )
                for ki in sorted(set(selected))
            ]

            segments.append(ActionSegment(
                segment_id=seg_idx,
                start_sec=round(seg_frames[0][1], 2),
                end_sec=round(seg_frames[-1][1], 2),
                keyframes=keyframes,
                avg_motion=_mean_motion(motion_values, start, end),
                label="uniform_candidate_review_required",
            ))

        return segments

    def _hydrate_keyframes(self, video_path: str, segments: list[ActionSegment]) -> None:
        """第二遍只回读最终关键帧，并限制尺寸以控制 VLM/指纹内存。"""
        by_index: dict[int, list[KeyFrame]] = {}
        for segment in segments:
            for keyframe in segment.keyframes:
                by_index.setdefault(keyframe.index, []).append(keyframe)
        if not by_index:
            return

        cap = cv2.VideoCapture(video_path)
        if not cap.isOpened():
            logger.warning("无法重新打开视频回读关键帧，继续使用低分辨率分析帧")
            return
        try:
            for frame_index in sorted(by_index):
                cap.set(cv2.CAP_PROP_POS_FRAMES, frame_index)
                ok, frame = cap.read()
                if not ok:
                    logger.warning("关键帧回读失败: frame={}", frame_index)
                    continue
                hydrated = _resize_max_dim(frame, self.keyframe_max_dim)
                for keyframe in by_index[frame_index]:
                    keyframe.frame_bgr = hydrated.copy()
        finally:
            cap.release()


def _resize_max_dim(frame: np.ndarray, max_dim: int) -> np.ndarray:
    height, width = frame.shape[:2]
    longest = max(height, width)
    if longest <= max_dim:
        return frame.copy()
    scale = max_dim / longest
    size = (max(1, round(width * scale)), max(1, round(height * scale)))
    return cv2.resize(frame, size, interpolation=cv2.INTER_AREA)


def _mean_motion(values: list[float] | None, start: int, end: int) -> float:
    if not values:
        return 0.0
    window = values[max(0, start):max(0, end)]
    return round(float(np.mean(window)), 4) if window else 0.0
