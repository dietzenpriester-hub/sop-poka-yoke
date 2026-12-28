"""起点锚点离线候选：默认关闭，负样本不放行，切步后旧证据作废。"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from src.engine.reference_alignment import ReferenceAlignmentEngine, extract_frame_descriptor

REPO_ROOT = Path(__file__).resolve().parents[3]
AB_SCRIPT = REPO_ROOT / "scripts" / "ab_reference_alignment.py"


def _load_ab():
    spec = importlib.util.spec_from_file_location("ab_reference_alignment_test", AB_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


AB = _load_ab()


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


def _v1_step(frames: list[np.ndarray]):
    descriptors = [extract_frame_descriptor(frame) for frame in frames]
    motion_map, motion_energy = _motion_map(frames)
    return SimpleNamespace(
        visual_fingerprint={
            "version": "1.0",
            "extractor": "opencv-grid-hist-motion-v1",
            "descriptor_dim": len(descriptors[0]),
            "sequence_descriptors": descriptors,
            "motion_map": motion_map,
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


def _statuses(engine: ReferenceAlignmentEngine, step, frames: list[np.ndarray]) -> list[tuple[str, str]]:
    rows = []
    for index, frame in enumerate(frames):
        evidence = engine.update(step_index=0, step=step, frame_bgr=frame, timestamp=index / 10)
        rows.append((evidence.status, evidence.reason))
    return rows


def _case(case_id: str) -> dict:
    return next(case for case in AB.build_fixed_cases(10.0) if case["case_id"] == case_id)


def _replay(case_id: str, offline_candidate: str | None):
    case = _case(case_id)
    return AB.VALIDATE.replay(
        AB.build_fingerprint(),
        case["samples"],
        offline_candidate=offline_candidate,
    )


def test_candidate_is_off_unless_explicit(monkeypatch):
    engine = ReferenceAlignmentEngine()
    assert engine.mode == "shadow"
    assert engine.offline_candidate is None

    monkeypatch.setenv("SOP_REFERENCE_ALIGNMENT_MODE", "active")
    monkeypatch.setenv("SOP_REFERENCE_ALIGNMENT_CANDIDATE", AB.CANDIDATE)
    from_env = ReferenceAlignmentEngine.from_env()
    assert from_env.mode == "active"
    assert from_env.offline_candidate is None

    with pytest.raises(ValueError):
        ReferenceAlignmentEngine("active", offline_candidate="lower_threshold")


def test_v1_fingerprint_ignores_offline_candidate():
    reference = [_frame(8), _frame(48), _frame(96)]
    replay = [*reference, reference[-1]]
    step = _v1_step(reference)
    baseline = _statuses(ReferenceAlignmentEngine("active"), step, replay)
    candidate = _statuses(
        ReferenceAlignmentEngine("active", offline_candidate=AB.CANDIDATE),
        step,
        replay,
    )
    assert baseline == candidate
    assert baseline[-1] == ("verified", "reference_sequence_complete")


def test_start_offset_reanchors_without_changing_thresholds():
    fingerprint = AB.build_fingerprint()
    original = json.dumps(fingerprint["thresholds"], sort_keys=True)
    assert fingerprint["thresholds"]["start_similarity"] == 0.8
    assert fingerprint["thresholds"]["sequence_similarity"] == 0.86
    assert fingerprint["thresholds"]["transition_direction_similarity"] == 0.65
    assert fingerprint["thresholds"]["stable_frames"] == 2

    samples = _case("synth_start_offset")["samples"]
    step = SimpleNamespace(visual_fingerprint=fingerprint)
    baseline = ReferenceAlignmentEngine("active")
    candidate = ReferenceAlignmentEngine("active", offline_candidate=AB.CANDIDATE)
    reanchor_at = None
    for index, (timestamp, frame) in enumerate(samples):
        base_evidence = baseline.update(step_index=0, step=step, frame_bgr=frame, timestamp=timestamp)
        cand_evidence = candidate.update(step_index=0, step=step, frame_bgr=frame, timestamp=timestamp)
        assert base_evidence.reason != "segment_start_reanchored"
        if cand_evidence.reason == "segment_start_reanchored" and reanchor_at is None:
            reanchor_at = index
            assert cand_evidence.transition_motion_energy == 0.0
            assert base_evidence.transition_motion_energy > 0.0
    assert reanchor_at is not None
    assert json.dumps(fingerprint["thresholds"], sort_keys=True) == original


def test_fixed_fixtures_keep_baseline_verdicts():
    fingerprint = AB.build_fingerprint()
    for case in AB.build_fixed_cases(10.0):
        if case["origin"] != "synthetic":
            assert case["samples"] == []
            continue
        baseline = AB.VALIDATE.replay(fingerprint, case["samples"])
        candidate = AB.VALIDATE.replay(
            fingerprint,
            case["samples"],
            offline_candidate=AB.CANDIDATE,
        )
        assert candidate.verified == baseline.verified
        if case["polarity"] == "negative":
            assert candidate.verified is False
        else:
            assert candidate.verified is True


def test_stable_end_frames_remain_required():
    fingerprint = AB.build_fingerprint()
    frames = [AB.blob(x, y) for x, y in AB.REFERENCE_POSITIONS]
    arriving = AB.timed(frames, 10.0)
    held = AB.timed([*frames, frames[-1]], 10.0)
    before = AB.VALIDATE.replay(fingerprint, arriving, offline_candidate=AB.CANDIDATE)
    after = AB.VALIDATE.replay(fingerprint, held, offline_candidate=AB.CANDIDATE)
    assert before.verified is False
    assert after.verified is True


def test_step_switch_and_reset_drop_old_evidence():
    fingerprint = AB.build_fingerprint()
    step = SimpleNamespace(visual_fingerprint=fingerprint)
    frames = [AB.blob(x, 40) for x in range(8, 101, 4)]
    engine = ReferenceAlignmentEngine("active", offline_candidate=AB.CANDIDATE)
    for index, frame in enumerate(frames):
        engine.update(step_index=0, step=step, frame_bgr=frame, timestamp=index / 10)
    assert engine._start_seen is True
    assert engine._reference_index > 0

    end = AB.blob(100, 40)
    switched = None
    for index in range(6):
        switched = engine.update(step_index=1, step=step, frame_bgr=end, timestamp=index / 10)
    assert switched is not None
    assert switched.verified is False
    assert switched.reason == "waiting_start_state"
    assert engine._reference_index == 0
    assert engine._pending_motion_energy == 0.0

    for index, frame in enumerate(frames[:8]):
        engine.update(step_index=1, step=step, frame_bgr=frame, timestamp=index / 10)
    assert engine._start_seen is True
    engine.reset()
    assert engine._segment_anchor_similarity == -1.0
    assert engine._pending_motion_energy == 0.0
    restarted = engine.update(step_index=1, step=step, frame_bgr=end, timestamp=0.0)
    assert restarted.verified is False
    assert restarted.reason == "waiting_start_state"


@pytest.mark.parametrize("token", ["nan", "NaN", "inf", "+inf", "-inf", "0", "-1"])
def test_ab_command_rejects_nonfinite_or_nonpositive_fps(tmp_path: Path, token: str):
    output = tmp_path / "nested" / "ab-invalid.json"
    completed = subprocess.run(
        [sys.executable, str(AB_SCRIPT), "--replay-fps", token, "--output", str(output)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode != 0
    assert not output.exists()
    assert not output.parent.exists()

    existing = tmp_path / "ab-invalid.json"
    existing.write_text("keep", encoding="utf-8")
    completed = subprocess.run(
        [sys.executable, str(AB_SCRIPT), "--replay-fps", token, "--output", str(existing)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode != 0
    assert existing.read_text(encoding="utf-8") == "keep"


def test_replay_fps_helper_rejects_nonfinite_and_keeps_default():
    assert AB.require_replay_fps(10) == 10.0
    assert AB.require_replay_fps(10.0) == 10.0
    for value in (float("nan"), float("inf"), float("-inf"), 0, -1, 0.0):
        with pytest.raises(ValueError):
            AB.require_replay_fps(value)


def test_ab_command_defaults_to_10hz(tmp_path: Path):
    output = tmp_path / "ab.json"
    completed = subprocess.run(
        [sys.executable, str(AB_SCRIPT), "--output", str(output)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["replay_fps"] == 10.0
    assert report["config"]["replay_fps"] == 10.0
    assert report["summary"]["keep_baseline"] is True
    assert report["summary"]["adopt_candidate"] is False
    assert report["summary"]["false_reject_removed_cases"] == []
    assert report["summary"]["false_reject_added_cases"] == []
    assert report["summary"]["new_false_pass_cases"] == []
    assert any("未通过样本的统计时长取回放窗口末尾" in item for item in report["limitations"])


def test_ab_command_reports_shadow_and_missing_samples(tmp_path: Path):
    output = tmp_path / "ab.json"
    blocked = tmp_path / "img_9821_e2e_summary.json"
    refused = subprocess.run(
        [sys.executable, str(AB_SCRIPT), "--output", str(blocked)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert refused.returncode == 1
    assert not blocked.exists()

    completed = subprocess.run(
        [sys.executable, str(AB_SCRIPT), "--replay-fps", "10", "--output", str(output)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["replay_fps"] == 10.0
    assert report["same_input"] is True
    assert report["production_alignment_mode"] == "shadow"
    assert report["config"]["runtime_default_candidate"] is None
    assert report["config"]["thresholds_unchanged"] is True
    assert report["config"]["thresholds"]["transition_direction_similarity"] == 0.65
    summary = report["summary"]
    assert summary["keep_baseline"] is True
    assert summary["adopt_candidate"] is False
    assert summary["false_reject_removed_cases"] == []
    assert summary["false_reject_added_cases"] == []
    assert summary["new_false_pass_cases"] == []
    assert summary["reanchor_frames"] > 0
    assert summary["baseline"]["normal_pass"] == {"count": 2, "total": 2, "rate": 1.0}
    assert summary["candidate"]["wrong_action_false_pass"] == {"count": 0, "total": 4, "rate": 0.0}
    assert summary["baseline"]["review_positive"]["count"] == 0
    assert summary["candidate"]["review_negative"]["count"] == 0
    assert summary["baseline"]["frame_latency_ms"]["samples"] > 0
    assert summary["candidate"]["decision_latency_sec"]["samples"] == 9
    missing = {case["case_id"] for case in report["cases"] if case["baseline"]["verdict"] == "missing"}
    assert "same_source_img9821_normal" in missing
    assert "field_blind_normal" in missing
    assert "field_blind_missed_step" in missing
    assert "field_blind_wrong_order" in missing
    assert "field_blind_similar_wrong" in missing
    assert "field_blind_speed" in missing
    assert "field_blind_occlusion" in missing
    assert all(not item["path"].startswith("eval/results/alignment_anchor_ab_") for item in report["historical_evidence"])
    assert all(item["role"] == "historical_evidence_not_ground_truth" for item in report["historical_evidence"])
