"""循环缓冲录制器：持续缓存最近 N 秒，异常时保存前后文"""

from __future__ import annotations

import re
import threading
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path

import cv2
from loguru import logger

DEFAULT_JPEG_QUALITY = 85
# 约 10 秒 @30fps，防止高分辨率长缓冲占用过多内存
MAX_BUFFER_FRAMES = 300
# 工单号来自 MQTT / API，不能直接拼进文件名：`../` 会让写入逃出录像目录。
_UNSAFE_NAME_CHARS = re.compile(r"[^A-Za-z0-9_-]")
_MAX_NAME_SEGMENT = 64


def sanitize_name_segment(value: str, *, fallback: str = "unknown") -> str:
    """把任意业务标识规约为可安全用于文件名的单段字符串。"""
    cleaned = _UNSAFE_NAME_CHARS.sub("_", str(value or "")).strip("_")
    return cleaned[:_MAX_NAME_SEGMENT] or fallback


class VideoRecorder:

    def __init__(
        self,
        buffer_seconds: int = 10,
        fps: int = 25,
        resolution: tuple = (2560, 1440),
        output_dir: str = "./clips",
        on_clip_saved: Callable[[str], None] | None = None,
    ) -> None:
        self.buffer_seconds = buffer_seconds
        self.fps = fps
        self.resolution = resolution
        self.output_dir = Path(output_dir).resolve()
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self._on_clip_saved = on_clip_saved
        _maxlen = min(buffer_seconds * fps, MAX_BUFFER_FRAMES)
        self._buffer: deque = deque(maxlen=_maxlen)
        self._lock = threading.Lock()
        self._recording_post = False
        self._post_frames: list = []
        self._post_count = 0
        self._post_target = 0
        self._save_meta: dict = {}

    def feed(self, frame, timestamp: float) -> None:
        saved_path: str | None = None
        with self._lock:
            if self._buffer.maxlen is None:
                self._buffer = deque(
                    self._buffer,
                    maxlen=min(self.buffer_seconds * self.fps, MAX_BUFFER_FRAMES),
                )
            snapshot = frame.copy()
            self._buffer.append((snapshot, timestamp))
            if self._recording_post:
                self._post_frames.append(snapshot)
                self._post_count += 1
                if self._post_count >= self._post_target:
                    saved_path = self._do_save_clip()
        if saved_path and self._on_clip_saved:
            self._on_clip_saved(saved_path)

    def trigger_save(
        self, event_type: str, work_order_sn: str, step_index: int, post_seconds: int = 5
    ) -> str:
        with self._lock:
            self._recording_post = True
            self._post_frames = []
            self._post_count = 0
            self._post_target = post_seconds * self.fps
            self._save_meta = {
                "event_type": sanitize_name_segment(event_type, fallback="event"),
                "sn": sanitize_name_segment(work_order_sn, fallback="nosn"),
                "step": int(step_index),
                "timestamp": time.strftime("%Y%m%d_%H%M%S"),
            }
            clip_path = self._get_clip_path()
        logger.info("触发视频保存: {} SN={} step={}", event_type, work_order_sn, step_index)
        return clip_path

    def save_snapshot(self, frame, work_order_sn: str, step_index: int) -> str:
        sn = sanitize_name_segment(work_order_sn, fallback="nosn")
        filename = f"{sn}_step{int(step_index)}_{time.strftime('%Y%m%d_%H%M%S')}.jpg"
        filepath = self._contained_path(self.output_dir / "snapshots" / filename)
        filepath.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(filepath), frame, [cv2.IMWRITE_JPEG_QUALITY, DEFAULT_JPEG_QUALITY])
        return str(filepath)

    def _contained_path(self, candidate: Path) -> Path:
        """确保最终写入路径仍在录像目录内，否则直接拒绝。"""
        resolved = candidate.resolve()
        try:
            resolved.relative_to(self.output_dir)
        except ValueError as e:
            raise ValueError(f"拒绝写入录像目录之外的路径: {resolved}") from e
        return resolved

    def _get_clip_path(self) -> str:
        m = self._save_meta
        filename = f"{m['sn']}_step{m['step']}_{m['event_type']}_{m['timestamp']}.mp4"
        return str(self._contained_path(self.output_dir / filename))

    def _do_save_clip(self) -> str | None:
        """在持锁状态下调用；返回成功写入的本地路径，失败返回 None。"""
        self._recording_post = False
        clip_path = self._get_clip_path()
        pre_frames = list(self._buffer)
        all_frames = [f for f, _ in pre_frames] + self._post_frames
        self._post_frames = []
        if not all_frames:
            return None
        h, w = all_frames[0].shape[:2]
        fourcc = cv2.VideoWriter_fourcc(*"mp4v")
        writer = cv2.VideoWriter(clip_path, fourcc, self.fps, (w, h))
        if not writer.isOpened():
            logger.error("VideoWriter 无法打开，跳过保存: {}", clip_path)
            return None
        try:
            for frame in all_frames:
                writer.write(frame)
        finally:
            writer.release()
        logger.info("视频片段已保存: {} ({} 帧)", clip_path, len(all_frames))
        return clip_path
