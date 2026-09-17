from __future__ import annotations

import cv2
import numpy as np

from src.services.ai.frame_extractor import FrameExtractor


def test_extract_keeps_only_resized_keyframes_and_marks_uniform_candidates(tmp_path):
    video_path = tmp_path / "continuous_motion.avi"
    writer = cv2.VideoWriter(
        str(video_path),
        cv2.VideoWriter_fourcc(*"MJPG"),
        10.0,
        (640, 480),
    )
    assert writer.isOpened()
    for index in range(100):
        frame = np.zeros((480, 640, 3), dtype=np.uint8)
        x = 20 + (index * 5) % 560
        frame[180:260, x:x + 60] = (40, 180, 240)
        writer.write(frame)
    writer.release()

    result = FrameExtractor(
        analysis_fps=3.0,
        analysis_max_dim=96,
        keyframe_max_dim=160,
        coarse_fallback_min_duration_sec=4.0,
    ).extract(str(video_path))

    assert result.sampled_frames_count < result.total_frames
    assert result.requires_manual_review is True
    assert result.segmentation_mode == "uniform_fallback"
    assert all(segment.avg_motion > 0 for segment in result.segments)
    assert all(segment.label == "uniform_candidate_review_required" for segment in result.segments)
    assert all(max(keyframe.frame_bgr.shape[:2]) <= 160 for keyframe in result.keyframes)
