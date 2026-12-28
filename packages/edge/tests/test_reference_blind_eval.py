"""独立现场盲测入口：泄漏拒绝、指标和一次本地回放。"""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import cv2

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "eval_reference_blind.py"
PYTHON = REPO_ROOT / "packages" / "edge" / ".venv" / "bin" / "python"


def _load_blind():
    spec = importlib.util.spec_from_file_location("eval_reference_blind_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


BLIND = _load_blind()


def _write_avi(path: Path, frames: list, fps: float = 10.0) -> None:
    height, width = frames[0].shape[:2]
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), fps, (width, height))
    assert writer.isOpened()
    for frame in frames:
        writer.write(frame)
    writer.release()


def _sha(path: Path) -> str:
    return BLIND.file_sha256(path)


def _media(path: Path, group: str) -> dict:
    digest = _sha(path)
    relative = path.name
    return {
        "recording_group": group,
        "source_path": relative,
        "source_sha256": digest,
        "clip_path": relative,
        "clip_sha256": digest,
    }


def _reference(path: Path, group: str, *, mode: str = "fixed_segment", fingerprint: dict | None = None) -> dict:
    body = {
        "reference_id": "REF-1",
        "sop_version": "sop-test",
        "sop_step_id": "STEP-01",
        "sop_step_index": 0,
        "station_id": "工位-测试",
        "camera_id": "机位-测试",
        "window": {"start_sec": 0.0, "end_sec": 2.0},
        "sample_times_sec": [0.0, 0.5, 1.0, 1.5],
        "fingerprint": {"mode": mode},
        **_media(path, group),
    }
    if fingerprint is not None:
        fingerprint_path = path.parent / "fingerprint.json"
        fingerprint_path.write_text(json.dumps(fingerprint), encoding="utf-8")
        body["fingerprint"] = {
            "mode": "provided",
            "path": fingerprint_path.name,
            "sha256": BLIND.canonical_sha256(fingerprint),
            "confirmed_by": "本地夹具",
        }
    return body


def _case(
    path: Path,
    group: str,
    *,
    case_id: str,
    scene: str,
    truth: str,
    end_sec: float,
    completion: float | None,
) -> dict:
    return {
        "case_id": case_id,
        "scene": scene,
        "ground_truth": truth,
        "ground_truth_source": "human_annotation",
        "human_confirmed": True,
        "confirmed_by": "本地夹具",
        "sop_version": "sop-test",
        "sop_step_id": "STEP-01",
        "sop_step_index": 0,
        "reference_id": "REF-1",
        "station_id": "工位-测试",
        "camera_id": "机位-测试",
        "window": {"start_sec": 0.0, "end_sec": end_sec},
        "completion_sec": completion,
        **_media(path, group),
    }


def _manifest(directory: Path, references: list, cases: list, tuning: list | None = None) -> dict:
    return {
        "manifest_version": "reference_blind.v1",
        "manifest_role": "ready",
        "evidence_domain": "local_synthetic",
        "replay_fps": 10,
        "offline_candidate": "segment_start_anchor",
        "isolation": {
            "reference_recording_groups": ["REC-REF"],
            "tuning_recording_groups": ["REC-TUNE"],
        },
        "references": references,
        "tuning_materials": tuning or [],
        "cases": cases,
    }


def _evaluate(directory: Path, payload: dict, *, replay: bool = True) -> dict:
    return BLIND.evaluate_manifest(
        payload,
        directory,
        execute_replay=replay,
        manifest_label="local-synthetic.json",
    )


def _blob_video(path: Path, frames: list) -> None:
    _write_avi(path, frames)


def _still(path: Path, x: int = 8) -> None:
    _write_avi(path, [BLIND.AB.blob(x, 40)] * 8)


def test_example_check_has_no_field_conclusion() -> None:
    completed = subprocess.run(
        [
            str(PYTHON),
            str(SCRIPT),
            "--manifest",
            "eval/reference_blind_manifest.example.json",
            "--check",
        ],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0
    assert "不能生成现场通过结论" in completed.stdout
    assert "现场通过率: 无" in completed.stdout
    assert "shadow" in completed.stdout
    refused = subprocess.run(
        [str(PYTHON), str(SCRIPT), "--manifest", "eval/reference_blind_manifest.example.json"],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert refused.returncode == 2
    assert "不能生成现场通过结论" in refused.stdout


def test_empty_ready_manifest_explains_missing_cases(tmp_path: Path) -> None:
    report = _evaluate(tmp_path, _manifest(tmp_path, [], []), replay=True)
    assert report["status"] == "not_ready"
    assert report["replay_executed"] is False
    assert report["field_acceptance"] is False
    assert report["field_pass_rate"] is None
    assert any("无现场案例" in reason for reason in report["reasons"])


def test_rejects_same_recording_group(tmp_path: Path) -> None:
    _still(tmp_path / "ref.avi", 8)
    _still(tmp_path / "blind.avi", 70)
    reference = _reference(tmp_path / "ref.avi", "REC-SAME")
    case = _case(
        tmp_path / "blind.avi",
        "REC-SAME",
        case_id="CASE-1",
        scene="normal_speed",
        truth="操作正确",
        end_sec=0.8,
        completion=0.4,
    )
    payload = _manifest(tmp_path, [reference], [case])
    payload["isolation"]["reference_recording_groups"] = ["REC-SAME"]
    report = _evaluate(tmp_path, payload)
    assert report["replay_executed"] is False
    assert report["field_pass_rate"] is None
    assert any("原始录制分组重叠" in error for error in report["errors"])


def test_rejects_renamed_copy_with_same_sha256(tmp_path: Path) -> None:
    _still(tmp_path / "ref.avi", 8)
    shutil.copyfile(tmp_path / "ref.avi", tmp_path / "blind_renamed.avi")
    reference = _reference(tmp_path / "ref.avi", "REC-REF")
    case = _case(
        tmp_path / "blind_renamed.avi",
        "REC-BLIND",
        case_id="CASE-1",
        scene="normal_speed",
        truth="操作正确",
        end_sec=0.8,
        completion=0.4,
    )
    report = _evaluate(tmp_path, _manifest(tmp_path, [reference], [case]))
    assert report["replay_executed"] is False
    assert any("SHA256 重叠" in error for error in report["errors"])


def test_rejects_same_source_split_into_different_groups(tmp_path: Path) -> None:
    _still(tmp_path / "master.avi", 8)
    _still(tmp_path / "ref_part.avi", 20)
    _still(tmp_path / "blind_part.avi", 80)
    master_sha = _sha(tmp_path / "master.avi")
    reference = _reference(tmp_path / "ref_part.avi", "REC-REF")
    reference["source_path"] = "master.avi"
    reference["source_sha256"] = master_sha
    case = _case(
        tmp_path / "blind_part.avi",
        "REC-BLIND",
        case_id="CASE-1",
        scene="wrong_order",
        truth="操作错误",
        end_sec=0.8,
        completion=None,
    )
    case["source_path"] = "master.avi"
    case["source_sha256"] = master_sha
    report = _evaluate(tmp_path, _manifest(tmp_path, [reference], [case]))
    assert report["replay_executed"] is False
    assert any("数据提供方" in error for error in report["errors"])


def test_rejects_duplicate_case_and_historical_alarm(tmp_path: Path) -> None:
    _still(tmp_path / "ref.avi", 8)
    _still(tmp_path / "blind.avi", 30)
    reference = _reference(tmp_path / "ref.avi", "REC-REF")
    first = _case(
        tmp_path / "blind.avi",
        "REC-BLIND",
        case_id="CASE-1",
        scene="normal_speed",
        truth="操作正确",
        end_sec=0.8,
        completion=0.4,
    )
    second = dict(first)
    payload = _manifest(tmp_path, [reference], [first, second])
    report = _evaluate(tmp_path, payload)
    assert any("重复案例" in error for error in report["errors"])

    alarmed = dict(first)
    alarmed["ground_truth_source"] = "历史报警"
    report = _evaluate(tmp_path, _manifest(tmp_path, [reference], [alarmed]))
    assert report["replay_executed"] is False
    assert any("历史报警" in error for error in report["errors"])


def test_rejects_bad_windows_and_missing_media(tmp_path: Path) -> None:
    _still(tmp_path / "ref.avi", 8)
    _still(tmp_path / "blind.avi", 40)
    reference = _reference(tmp_path / "ref.avi", "REC-REF")

    def one_case(**window_changes) -> dict:
        case = _case(
            tmp_path / "blind.avi",
            "REC-BLIND",
            case_id="CASE-1",
            scene="normal_speed",
            truth="操作正确",
            end_sec=0.8,
            completion=0.4,
        )
        case.update(window_changes)
        return _evaluate(tmp_path, _manifest(tmp_path, [reference], [case]))

    reversed_window = one_case(window={"start_sec": 2.0, "end_sec": 1.0})
    assert any("时间窗起止反了" in error for error in reversed_window["errors"])
    assert reversed_window["replay_executed"] is False

    nan_window = one_case(window={"start_sec": float("nan"), "end_sec": 1.0})
    assert any("时间窗不是有限区间" in error for error in nan_window["errors"])

    beyond = one_case(window={"start_sec": 0.0, "end_sec": 50.0}, completion_sec=1.0)
    assert any("时间窗超出视频" in error for error in beyond["errors"])

    empty = one_case(window={"start_sec": 0.01, "end_sec": 0.02}, completion_sec=0.015)
    assert any("没有有效帧" in error for error in empty["errors"])

    huge = json.loads('{"start_sec": ' + ("9" * 400) + ', "end_sec": 1.0}')
    huge_window = one_case(window=huge, completion_sec=0.4)
    assert any("时间窗不是有限区间" in error for error in huge_window["errors"])
    assert BLIND.as_finite_number(10**400) is None

    missing = {
        "case_id": "CASE-MISSING",
        "scene": "normal_speed",
        "ground_truth": "操作正确",
        "ground_truth_source": "human_annotation",
        "human_confirmed": True,
        "confirmed_by": "本地夹具",
        "sop_version": "sop-test",
        "sop_step_id": "STEP-01",
        "sop_step_index": 0,
        "reference_id": "REF-1",
        "station_id": "工位-测试",
        "camera_id": "机位-测试",
        "recording_group": "REC-BLIND",
        "source_path": "missing.avi",
        "source_sha256": "a" * 64,
        "clip_path": "missing.avi",
        "clip_sha256": "b" * 64,
        "window": {"start_sec": 0.0, "end_sec": 0.8},
        "completion_sec": 0.4,
    }
    report = _evaluate(tmp_path, _manifest(tmp_path, [reference], [missing]))
    assert report["replay_executed"] is False
    assert report["field_pass_rate"] is None
    assert any("缺失素材" in error for error in report["errors"])


def test_metric_rules_keep_early_pass_out_of_correct_pass() -> None:
    assert (
        BLIND.classify_observation(
            ground_truth="correct",
            verified=True,
            verified_at_sec=2.0,
            final_status="verified",
            completion_sec=2.0,
        )
        == "correct_pass"
    )
    assert (
        BLIND.classify_observation(
            ground_truth="correct",
            verified=True,
            verified_at_sec=1.9,
            final_status="verified",
            completion_sec=2.0,
        )
        == "early_pass"
    )
    assert (
        BLIND.classify_observation(
            ground_truth="incorrect",
            verified=True,
            verified_at_sec=1.0,
            final_status="verified",
            completion_sec=None,
        )
        == "false_accept"
    )
    assert (
        BLIND.classify_observation(
            ground_truth="incorrect",
            verified=False,
            verified_at_sec=None,
            final_status="candidate",
            completion_sec=None,
        )
        == "undecided"
    )
    assert (
        BLIND.classify_observation(
            ground_truth="correct",
            verified=False,
            verified_at_sec=None,
            final_status="review",
            completion_sec=2.0,
        )
        == "review"
    )

    def row(case_id: str, truth: str, baseline: str, candidate: str, latency: float | None = None) -> dict:
        def arm(verdict: str) -> dict:
            return {
                "verdict": verdict,
                "confirm_latency_sec": latency if verdict == "correct_pass" else None,
                "rejection_latency_sec": None,
            }

        return {
            "case_id": case_id,
            "ground_truth": truth,
            "baseline": arm(baseline),
            "candidate": arm(candidate),
        }

    cases = [
        row("on-time", "correct", "correct_pass", "correct_pass", 0.2),
        row("early", "correct", "early_pass", "early_pass"),
        row("opened", "correct", "undecided", "correct_pass", 0.4),
        row("too-soon", "correct", "undecided", "early_pass"),
        row("review", "correct", "review", "review"),
        row("wrong-pass", "incorrect", "undecided", "false_accept"),
        row("wrong-open", "incorrect", "undecided", "undecided"),
    ]
    summary = BLIND.summarize_version(cases, "baseline")
    assert summary["correct_pass"] == {"count": 1, "total": 5, "rate": 0.2}
    assert summary["early_pass"]["count"] == 1
    assert summary["false_accept"] == {"count": 0, "total": 2, "rate": 0.0}
    assert summary["review_positive"]["count"] == 1
    assert summary["undecided_positive"]["count"] == 2
    assert summary["undecided_negative"]["count"] == 2
    assert summary["confirm_latency_sec"]["samples"] == 1
    assert summary["rejection_latency_sec"] is None
    candidate = BLIND.summarize_version(cases, "candidate")
    assert candidate["correct_pass"]["count"] == 2
    assert candidate["early_pass"]["count"] == 2
    assert candidate["false_accept"]["count"] == 1
    compared = BLIND.compare_cases(cases)
    assert compared["new_false_accept_cases"] == ["wrong-pass"]
    assert compared["new_early_pass_cases"] == ["too-soon"]
    assert compared["false_reject_reduced_cases"] == ["opened"]


def test_end_to_end_local_replay_scores_early_pass_without_field_claim(tmp_path: Path) -> None:
    reference_frames = [BLIND.AB.blob(x, y) for x, y in BLIND.AB.REFERENCE_POSITIONS for _ in range(5)]
    motion = BLIND.AB.horizontal_motion(4)
    _blob_video(tmp_path / "reference.avi", reference_frames)
    _blob_video(tmp_path / "on_time.avi", motion)
    _blob_video(tmp_path / "early.avi", motion + [motion[-1]] * 20)
    _blob_video(tmp_path / "skip.avi", [BLIND.AB.blob(8, 40)] * 3 + [BLIND.AB.blob(100, 40)] * 6)
    _blob_video(tmp_path / "tune.avi", [BLIND.AB.blob(8, 70)] * 8)

    reference_frames_loaded = BLIND.sample_replay_frames(tmp_path / "reference.avi", 10.0)
    early_frames = BLIND.sample_replay_frames(tmp_path / "early.avi", 10.0)
    on_time_frames = BLIND.sample_replay_frames(tmp_path / "on_time.avi", 10.0)
    skip_frames = BLIND.sample_replay_frames(tmp_path / "skip.avi", 10.0)
    reference = _reference(tmp_path / "reference.avi", "REC-REF")
    reference["window"] = {"start_sec": 0.0, "end_sec": reference_frames_loaded[-1][0] + 0.1}
    tuning = {
        "material_id": "TUNE-1",
        "recording_group": "REC-TUNE",
        **_media(tmp_path / "tune.avi", "REC-TUNE"),
    }
    cases = [
        _case(
            tmp_path / "on_time.avi",
            "REC-ONTIME",
            case_id="LOCAL-ONTIME",
            scene="normal_speed",
            truth="操作正确",
            end_sec=on_time_frames[-1][0] + 0.1,
            completion=0.0,
        ),
        _case(
            tmp_path / "early.avi",
            "REC-EARLY",
            case_id="LOCAL-EARLY",
            scene="normal_blocked",
            truth="操作正确",
            end_sec=early_frames[-1][0] + 0.1,
            completion=early_frames[-1][0],
        ),
        _case(
            tmp_path / "skip.avi",
            "REC-SKIP",
            case_id="LOCAL-SKIP",
            scene="missed_similar_end",
            truth="操作错误",
            end_sec=skip_frames[-1][0] + 0.1,
            completion=None,
        ),
    ]
    payload = _manifest(tmp_path, [reference], cases, [tuning])
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(payload), encoding="utf-8")
    output = tmp_path / "report.json"
    before = sorted(path.name for path in (REPO_ROOT / "eval" / "results").glob("*"))
    completed = subprocess.run(
        [str(PYTHON), str(SCRIPT), "--manifest", str(manifest_path), "--output", str(output)],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    after = sorted(path.name for path in (REPO_ROOT / "eval" / "results").glob("*"))
    assert before == after
    assert completed.returncode == 0, completed.stderr + completed.stdout
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["replay_executed"] is True
    assert report["field_acceptance"] is False
    assert report["field_pass_rate"] is None
    assert report["candidate_disposition"] == "shadow"
    assert report["evidence_domain"] == "local_synthetic"
    assert "不是现场验收" in report["conclusion"]
    assert report["config"]["replay_fps"] == 10.0
    assert report["config"]["offline_candidate"] == "segment_start_anchor"
    assert report["config"]["runtime_default_candidate"] is None
    assert report["config"]["thresholds_unchanged"] is True
    fingerprint = report["config"]["fingerprints"][0]
    assert fingerprint["mode"] == "fixed_segment"
    assert fingerprint["source_path"] == "reference.avi"
    assert fingerprint["clip_sha256"] == _sha(tmp_path / "reference.avi")
    assert fingerprint["sample_times_sec"] == [0.0, 0.5, 1.0, 1.5]
    assert len(fingerprint["fingerprint_sha256"]) == 64

    by_id = {case["case_id"]: case for case in report["cases"]}
    on_time = by_id["LOCAL-ONTIME"]
    early = by_id["LOCAL-EARLY"]
    skip = by_id["LOCAL-SKIP"]
    for case in (on_time, early, skip):
        assert case["samples_sha256"]
        assert case["baseline"]["offline_candidate"] is None
        assert case["candidate"]["offline_candidate"] == "segment_start_anchor"
        assert case["same_samples_for_baseline_and_candidate"] is True
        assert case["sample_rate_hz"] == 10.0
    assert on_time["candidate"]["verdict"] == on_time["baseline"]["verdict"]
    assert early["candidate"]["verdict"] == early["baseline"]["verdict"]
    assert skip["candidate"]["verdict"] == skip["baseline"]["verdict"]
    assert on_time["baseline"]["verdict"] == "correct_pass"
    for arm_name in ("baseline", "candidate"):
        verified = on_time[arm_name]["verified_at_sec"]
        assert verified is not None
        assert min(abs(verified - item) for item in on_time["sample_timestamps_sec"]) < 1e-4
    assert on_time["baseline"]["confirm_latency_sec"] is not None
    assert on_time["baseline"]["confirm_latency_sec"] >= 0
    assert early["baseline"]["verdict"] == "early_pass"
    assert early["baseline"]["confirm_latency_sec"] is None
    assert early["baseline"]["early_by_sec"] > 0
    assert early["ground_truth_label"] == "操作正确"
    assert skip["baseline"]["verdict"] == "undecided"
    assert skip["baseline"]["verified"] is False
    assert skip["baseline"]["rejection_latency_sec"] is None
    assert skip["ground_truth_label"] == "操作错误"
    summary = report["summary"]["baseline"]
    assert summary["correct_pass"] == {"count": 1, "total": 2, "rate": 0.5}
    assert summary["early_pass"] == {"count": 1, "total": 2, "rate": 0.5}
    assert summary["false_accept"] == {"count": 0, "total": 1, "rate": 0.0}
    assert summary["undecided_negative"]["count"] == 1
    assert summary["rejection_latency_sec"] is None
    assert "LOCAL-EARLY" not in report["summary"]["new_early_pass_cases"]
    assert report["summary"]["new_false_accept_cases"] == []
    assert "本地合成" in completed.stdout
    assert "现场通过率: 无" in completed.stdout


def test_provided_fingerprint_is_hashed_and_not_rebuilt(tmp_path: Path) -> None:
    motion = BLIND.AB.horizontal_motion(4)
    _blob_video(tmp_path / "reference.avi", [BLIND.AB.blob(8, 40)] * 8)
    _blob_video(tmp_path / "blind.avi", motion + [motion[-1]] * 20)
    fingerprint = BLIND.AB.build_fingerprint()
    reference = _reference(tmp_path / "reference.avi", "REC-REF", fingerprint=fingerprint)
    reference["window"] = {"start_sec": 0.0, "end_sec": 0.8}
    frames = BLIND.sample_replay_frames(tmp_path / "blind.avi", 10.0)
    case = _case(
        tmp_path / "blind.avi",
        "REC-BLIND",
        case_id="LOCAL-PROVIDED",
        scene="fast",
        truth="操作正确",
        end_sec=frames[-1][0] + 0.1,
        completion=frames[-1][0],
    )
    report = _evaluate(tmp_path, _manifest(tmp_path, [reference], [case]))
    assert report["status"] == "replayed"
    assert report["field_pass_rate"] is None
    built = report["config"]["fingerprints"][0]
    assert built["mode"] == "provided"
    assert built["fingerprint_sha256"] == BLIND.canonical_sha256(fingerprint)
    assert built["sample_times_sec"] is None
    assert report["cases"][0]["baseline"]["verdict"] == "early_pass"
    assert report["cases"][0]["candidate"]["verdict"] == "early_pass"


def test_refuses_to_write_into_historical_results(tmp_path: Path) -> None:
    historical = REPO_ROOT / "eval" / "results"
    existing = next(historical.glob("*.json"))
    assert BLIND.assert_output_allowed(historical / "new_blind_report.json")
    assert BLIND.assert_output_allowed(existing)
    completed = subprocess.run(
        [
            str(PYTHON),
            str(SCRIPT),
            "--manifest",
            "eval/reference_blind_manifest.example.json",
            "--check",
            "--output",
            "eval/results/reference_blind_should_not_exist.json",
        ],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 2
    assert "eval/results" in completed.stderr
    assert not (historical / "reference_blind_should_not_exist.json").exists()
    allowed = tmp_path / "fresh.json"
    assert BLIND.assert_output_allowed(allowed) is None


def test_samples_25fps_second_at_ten_slots_without_padding(tmp_path: Path) -> None:
    indices = BLIND.select_replay_indices(25.0, 25, 0.0, 1.0)
    assert indices == [0, 2, 5, 7, 10, 12, 15, 17, 20, 22]
    timestamps = [index / 25.0 for index in indices]
    assert [round(item, 2) for item in timestamps] == [
        0.00,
        0.08,
        0.20,
        0.28,
        0.40,
        0.48,
        0.60,
        0.68,
        0.80,
        0.88,
    ]
    short = BLIND.select_replay_indices(10.0, 2, 0.0, 1.0)
    assert short == [0, 1]

    frames = [BLIND.AB.blob(8 + index, 40) for index in range(25)]
    path = tmp_path / "twentyfive.avi"
    _write_avi(path, frames, fps=25)
    probed = BLIND.probe_source(path)
    assert not isinstance(probed, str), probed
    fps, count, duration = probed
    assert abs(fps - 25.0) < 0.05
    assert count == 25
    assert abs(duration - 1.0) < 0.05
    sampled = BLIND.sample_replay_frames(path, 10.0)
    assert len(sampled) == 10
    assert len({id(frame) for _, frame in sampled}) == 10
    assert [round(timestamp, 2) for timestamp, _ in sampled] == [round(item, 2) for item in timestamps]
    library = BLIND.MediaLibrary()
    window = library.load_window(path, 0.0, 1.0)
    assert isinstance(window, list) and len(window) == 10
    assert library.retained_frames == 0

    assert "缺失或无效" in (BLIND.source_rate_problem(0) or "")
    assert "缺失或无效" in (BLIND.source_rate_problem(float("nan")) or "")
    assert "低于" in (BLIND.source_rate_problem(8) or "")


def test_rejects_source_slower_than_10hz(tmp_path: Path) -> None:
    _still(tmp_path / "ref.avi")
    slow = tmp_path / "slow.avi"
    _write_avi(slow, [BLIND.AB.blob(8, 40)] * 10, fps=5)
    probed = BLIND.probe_source(slow)
    assert isinstance(probed, str)
    assert "低于" in probed
    reference = _reference(tmp_path / "ref.avi", "REC-REF", fingerprint=BLIND.AB.build_fingerprint())
    reference["window"] = {"start_sec": 0.0, "end_sec": 0.8}
    case = _case(
        slow,
        "REC-BLIND",
        case_id="SLOW-FPS",
        scene="normal_speed",
        truth="操作正确",
        end_sec=1.0,
        completion=0.4,
    )
    report = _evaluate(tmp_path, _manifest(tmp_path, [reference], [case]))
    assert report["status"] != "replayed"
    assert report["replay_executed"] is False
    assert any("低于" in error and "10 Hz" in error for error in report["errors"])


def test_zero_and_shifted_origins_time_out_the_same() -> None:
    fingerprint = {**BLIND.AB.build_fingerprint(), "duration_sec": 1.0}
    held = BLIND.AB.blob(*BLIND.AB.REFERENCE_POSITIONS[0])
    origin = [(index * 0.1, held) for index in range(65)]
    later = [(timestamp + 1.0, held) for timestamp, _ in origin]

    def pair(samples: list) -> tuple[dict, dict]:
        shared = {
            "ground_truth": "correct",
            "completion_sec": samples[-1][0],
        }
        return (
            BLIND.run_arm(fingerprint, samples, offline_candidate=None, **shared),
            BLIND.run_arm(fingerprint, samples, offline_candidate=BLIND.AB.CANDIDATE, **shared),
        )

    baseline_zero, candidate_zero = pair(origin)
    baseline_one, candidate_one = pair(later)
    for arm in (baseline_zero, candidate_zero, baseline_one, candidate_one):
        assert arm["verdict"] == "review"
        assert arm["engine_reason"] == "alignment_timeout"
        assert arm["rejection_latency_sec"] is None
        assert arm["confirm_latency_sec"] is None
    assert baseline_zero["engine_status"] == baseline_one["engine_status"]
    assert candidate_zero["engine_reason"] == candidate_one["engine_reason"]


def test_rejects_sop_step_mismatch_before_replay(tmp_path: Path) -> None:
    _still(tmp_path / "ref.avi")
    _still(tmp_path / "blind.avi")
    reference = _reference(tmp_path / "ref.avi", "REC-REF", fingerprint=BLIND.AB.build_fingerprint())
    reference["window"] = {"start_sec": 0.0, "end_sec": 0.8}
    case = _case(
        tmp_path / "blind.avi",
        "REC-BLIND",
        case_id="SOP-MISMATCH",
        scene="normal_speed",
        truth="操作正确",
        end_sec=0.8,
        completion=0.4,
    )
    case["sop_version"] = "sop-new"
    case["sop_step_index"] = 9
    report = _evaluate(tmp_path, _manifest(tmp_path, [reference], [case]))
    assert report["status"] != "replayed"
    assert report["replay_executed"] is False
    text = "\n".join(report["errors"])
    assert "SOP 步骤不一致" in text
    assert "sop_version" in text
    assert "sop-new" in text
    assert "sop_step_index" in text
    assert "案例为 9" in text
    assert "工位" not in text
