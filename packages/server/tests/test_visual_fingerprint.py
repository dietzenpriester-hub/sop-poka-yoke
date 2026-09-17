from __future__ import annotations

import numpy as np

from src.services.ai.analysis_pipeline import AnalysisPipeline
from src.services.ai.frame_extractor import ActionSegment, KeyFrame
from src.services.ai.visual_fingerprint import (
    EXTRACTOR_NAME,
    FINGERPRINT_VERSION,
    build_visual_fingerprint,
)


def _frame(x: int) -> np.ndarray:
    frame = np.zeros((96, 128, 3), dtype=np.uint8)
    frame[35:55, x : x + 20] = (30, 180, 240)
    return frame


def test_build_visual_fingerprint_contains_executable_sequence():
    fingerprint = build_visual_fingerprint(
        [_frame(8), _frame(40), _frame(88)],
        duration_sec=2.4,
    )

    assert fingerprint["version"] == FINGERPRINT_VERSION
    assert fingerprint["extractor"] == EXTRACTOR_NAME
    assert fingerprint["sample_count"] == 3
    assert len(fingerprint["sequence_descriptors"]) == 3
    assert len(fingerprint["start_descriptor"]) == fingerprint["descriptor_dim"]
    assert len(fingerprint["end_descriptor"]) == fingerprint["descriptor_dim"]
    assert len(fingerprint["motion_map"]) == 64
    assert fingerprint["motion_energy"] > 0
    assert len(fingerprint["roi"]) == 4
    assert fingerprint["roi_source"] == "auto_motion"
    assert len(fingerprint["transition_motion_maps"]) == 2
    assert len(fingerprint["transition_delta_maps"]) == 2
    assert len(fingerprint["transition_motion_energies"]) == 2
    assert all(len(item) == 64 for item in fingerprint["transition_motion_maps"])
    assert all(len(item) == 64 for item in fingerprint["transition_delta_maps"])


def test_single_frame_still_generates_compatible_sequence():
    fingerprint = build_visual_fingerprint([_frame(8)], duration_sec=0.0)

    assert fingerprint["sample_count"] == 2
    assert len(fingerprint["sequence_descriptors"]) == 2
    assert fingerprint["motion_energy"] == 0
    assert fingerprint["roi"] == [0.0, 0.0, 1.0, 1.0]


def test_auto_roi_focuses_on_motion_area():
    frames = [_frame(8), _frame(40), _frame(88)]

    fingerprint = build_visual_fingerprint(frames, duration_sec=2.4)

    x1, y1, x2, y2 = fingerprint["roi"]
    assert 0.0 <= x1 < x2 <= 1.0
    assert x2 - x1 <= 0.75
    assert 0.0 < y1 < y2 < 1.0


def test_pipeline_binds_fingerprint_and_reference_clip():
    segment = ActionSegment(
        segment_id=4,
        start_sec=1.0,
        end_sec=3.5,
        keyframes=[
            KeyFrame(index=10, timestamp_sec=1.0, frame_bgr=_frame(8), segment_id=4),
            KeyFrame(index=20, timestamp_sec=2.0, frame_bgr=_frame(40), segment_id=4),
            KeyFrame(index=35, timestamp_sec=3.5, frame_bgr=_frame(88), segment_id=4),
        ],
    )
    steps = [{"index": 0, "name": "通用示教步骤", "segment_ids": [4], "start_sec": 1.0, "end_sec": 3.5}]

    result = AnalysisPipeline._bind_visual_fingerprints(steps, [segment], "sop-videos/demo.mp4")

    assert result[0]["visual_fingerprint"]["sample_count"] == 3
    assert result[0]["reference_clip"] == {
        "video_path": "sop-videos/demo.mp4",
        "start_sec": 1.0,
        "end_sec": 3.5,
    }
