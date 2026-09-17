from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np

from src.engine.reference_alignment import ReferenceAlignmentEngine, extract_frame_descriptor


def _frame(x: int, *, y: int = 36) -> np.ndarray:
    frame = np.zeros((96, 128, 3), dtype=np.uint8)
    frame[y : y + 20, x : x + 20] = (30, 180, 240)
    return frame


def _motion_map(frames: list[np.ndarray]) -> tuple[list[float], float]:
    grids = []
    for frame in frames:
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        grids.append(cv2.resize(gray, (8, 8), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0)
    diffs = [np.abs(current - previous) for previous, current in zip(grids, grids[1:])]
    mean_diff = np.mean(diffs, axis=0)
    energy = float(mean_diff.mean())
    mean_diff /= max(float(np.linalg.norm(mean_diff)), 1e-8)
    return np.round(mean_diff.reshape(-1), 5).tolist(), energy


def _step(frames: list[np.ndarray], *, motion_map: list[float] | None = None):
    descriptors = [extract_frame_descriptor(frame) for frame in frames]
    inferred_motion_map, motion_energy = _motion_map(frames)
    return SimpleNamespace(
        visual_fingerprint={
            "version": "1.0",
            "extractor": "opencv-grid-hist-motion-v1",
            "descriptor_dim": len(descriptors[0]),
            "sequence_descriptors": descriptors,
            "motion_map": inferred_motion_map if motion_map is None else motion_map,
            "motion_energy": motion_energy,
            "duration_sec": 2.0,
            "thresholds": {
                "start_similarity": 0.90,
                "sequence_similarity": 0.82,
                "end_similarity": 0.90,
                "location_similarity": 0.75,
                "stable_frames": 2,
            },
        }
    )


def _transition_step(frames: list[np.ndarray]):
    server_module_path = (
        Path(__file__).resolve().parents[2]
        / "server"
        / "src"
        / "services"
        / "ai"
        / "visual_fingerprint.py"
    )
    spec = importlib.util.spec_from_file_location("server_visual_fingerprint_v2_test", server_module_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return SimpleNamespace(
        visual_fingerprint=module.build_visual_fingerprint(frames, duration_sec=2.0)
    )


def test_reference_alignment_verifies_unseen_action_without_action_plugin():
    frames = [_frame(8), _frame(48), _frame(96)]
    engine = ReferenceAlignmentEngine("active")
    step = _step(frames)

    statuses = [
        engine.update(step_index=0, step=step, frame_bgr=frame, timestamp=float(index)).status
        for index, frame in enumerate([*frames, frames[-1]])
    ]

    assert statuses[-1] == "verified"


def test_transition_alignment_verifies_each_fresh_milestone():
    frames = [_frame(8), _frame(48), _frame(96)]
    engine = ReferenceAlignmentEngine("active")
    step = _transition_step(frames)

    statuses = [
        engine.update(
            step_index=0,
            step=step,
            frame_bgr=frame,
            timestamp=float(index),
        ).status
        for index, frame in enumerate([*frames, frames[-1]])
    ]

    assert statuses[-1] == "verified"


def test_transition_alignment_blocks_start_to_end_skip():
    frames = [_frame(8), _frame(48), _frame(96)]
    engine = ReferenceAlignmentEngine("active")
    step = _transition_step(frames)

    evidence = None
    for index, frame in enumerate([frames[0], *([frames[-1]] * 8)]):
        evidence = engine.update(
            step_index=0,
            step=step,
            frame_bgr=frame,
            timestamp=float(index),
        )

    assert evidence is not None
    assert evidence.status != "verified"
    assert evidence.reference_index < evidence.reference_count - 1
    assert evidence.reason == "waiting_transition_evidence"


def test_reference_alignment_rejects_starting_from_end_state():
    frames = [_frame(8), _frame(48), _frame(96)]
    engine = ReferenceAlignmentEngine("shadow")

    evidence = engine.update(step_index=0, step=_step(frames), frame_bgr=frames[-1], timestamp=0.0)

    assert evidence.status == "observing"
    assert evidence.reason == "waiting_start_state"


def test_reference_alignment_does_not_pass_when_motion_location_is_wrong():
    reference_frames = [_frame(8, y=8), _frame(48, y=8), _frame(96, y=8)]
    live_frames = [_frame(8, y=68), _frame(48, y=68), _frame(96, y=68)]
    top_motion_map, _ = _motion_map(reference_frames)
    step = _step(live_frames, motion_map=top_motion_map)
    engine = ReferenceAlignmentEngine("active")

    evidence = None
    for index, frame in enumerate([*live_frames, live_frames[-1], live_frames[-1]]):
        evidence = engine.update(step_index=0, step=step, frame_bgr=frame, timestamp=float(index))

    assert evidence is not None
    assert evidence.status != "verified"
    assert evidence.location_similarity < 0.75


def test_missing_fingerprint_is_backward_compatible():
    engine = ReferenceAlignmentEngine("shadow")

    evidence = engine.update(
        step_index=0,
        step=SimpleNamespace(visual_fingerprint={}),
        frame_bgr=_frame(8),
        timestamp=0.0,
    )

    assert evidence.status == "unavailable"
    assert evidence.reason == "fingerprint_missing"


def test_server_and_edge_extractors_share_the_same_contract():
    server_module_path = (
        Path(__file__).resolve().parents[2]
        / "server"
        / "src"
        / "services"
        / "ai"
        / "visual_fingerprint.py"
    )
    spec = importlib.util.spec_from_file_location("server_visual_fingerprint_contract", server_module_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    frame = _frame(48, y=20)
    assert module.extract_frame_descriptor(frame) == extract_frame_descriptor(frame)
