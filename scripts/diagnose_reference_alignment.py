"""诊断参考对齐为何卡在里程碑推进上。

对照两种回放输入：
- ``keyframe``：直接回放构建指纹所用的那批关键帧（自我验证，用于识别「拿训练数据当测试集」）；
- ``stream``：按边缘端判定频率回放连续帧流（贴近真实运行条件）。

并打印每个里程碑上 similarity / location / direction / motion 四个门槛的实际取值，
定位是哪一项把推进挡住。
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import cv2
import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_module(name: str, relative_path: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / relative_path)
    if spec is None or spec.loader is None:
        raise ImportError(relative_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


frame_extractor = _load_module("dx_frame_extractor", "packages/server/src/services/ai/frame_extractor.py")
visual_fingerprint = _load_module("dx_visual_fingerprint", "packages/server/src/services/ai/visual_fingerprint.py")
reference_alignment = _load_module("dx_reference_alignment", "packages/edge/src/engine/reference_alignment.py")


def replay_verbose(
    fingerprint: dict,
    samples: list[tuple[float, np.ndarray]],
    *,
    offline_candidate: str | None = None,
) -> dict:
    """回放并记录每个里程碑推进时的门槛取值。

    ``offline_candidate`` 只在离线对照时显式传入；默认 None，走运行时判定。
    """
    engine = reference_alignment.ReferenceAlignmentEngine(
        mode="active",
        offline_candidate=offline_candidate,
    )
    step = SimpleNamespace(visual_fingerprint=fingerprint)

    thresholds = fingerprint.get("thresholds", {})
    sequence_threshold = float(thresholds.get("sequence_similarity", 0.86))
    location_threshold = float(thresholds.get("transition_location_similarity", 0.35))
    direction_threshold = float(thresholds.get("transition_direction_similarity", 0.65))
    motion_ratio = float(thresholds.get("transition_motion_ratio", 0.05))
    motion_floor = float(thresholds.get("transition_motion_floor", 0.0005))

    reached = 0
    # 记录每个目标里程碑上四项指标的最佳取值，用于定位卡点
    best_per_milestone: dict[int, dict] = {}
    energies = fingerprint.get("transition_motion_energies") or []

    for timestamp, frame in samples:
        evidence = engine.update(step_index=0, step=step, frame_bgr=frame, timestamp=timestamp)
        target = engine._reference_index + 1
        if target < len(fingerprint["sequence_descriptors"]):
            descriptor = np.asarray(
                reference_alignment.extract_frame_descriptor(frame, fingerprint.get("roi")),
                dtype=np.float32,
            )
            similarity = reference_alignment._cosine_similarity(
                descriptor,
                np.asarray(fingerprint["sequence_descriptors"][target], dtype=np.float32),
            )
            record = best_per_milestone.setdefault(
                target, {"similarity": 0.0, "location": 0.0, "direction": 0.0, "motion": 0.0}
            )
            record["similarity"] = max(record["similarity"], similarity)
            record["location"] = max(record["location"], evidence.transition_location_similarity)
            record["direction"] = max(record["direction"], evidence.transition_direction_similarity)
            record["motion"] = max(record["motion"], evidence.transition_motion_energy)
        reached = max(reached, engine._reference_index)
        if evidence.verified:
            return {
                "verified": True,
                "reached_milestone": reached,
                "total_milestones": len(fingerprint["sequence_descriptors"]) - 1,
                "blocked_at": None,
                "milestones": best_per_milestone,
            }

    blocked = reached + 1
    required_energy = (
        max(motion_floor, float(energies[blocked - 1]) * motion_ratio)
        if 0 < blocked <= len(energies) else motion_floor
    )
    detail = best_per_milestone.get(blocked, {})
    return {
        "verified": False,
        "reached_milestone": reached,
        "total_milestones": len(fingerprint["sequence_descriptors"]) - 1,
        "blocked_at": blocked,
        "blocked_checks": {
            "similarity": {"best": round(detail.get("similarity", 0.0), 4),
                           "need": sequence_threshold,
                           "ok": detail.get("similarity", 0.0) >= sequence_threshold},
            "location": {"best": round(detail.get("location", 0.0), 4),
                         "need": location_threshold,
                         "ok": detail.get("location", 0.0) >= location_threshold},
            "direction": {"best": round(detail.get("direction", 0.0), 4),
                          "need": direction_threshold,
                          "ok": detail.get("direction", 0.0) >= direction_threshold},
            "motion": {"best": round(detail.get("motion", 0.0), 6),
                       "need": round(required_energy, 6),
                       "ok": detail.get("motion", 0.0) >= required_energy},
        },
        "milestones": best_per_milestone,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="参考对齐卡点诊断")
    parser.add_argument("--video", required=True)
    parser.add_argument("--replay-fps", type=float, default=10.0)
    parser.add_argument("--output", default="eval/results/img_9821_diagnosis.json")
    args = parser.parse_args()

    video_path = Path(args.video).expanduser().resolve()

    print("提取动作段与关键帧 ...", flush=True)
    extraction = frame_extractor.FrameExtractor().extract(str(video_path))

    print("构建指纹 ...", flush=True)
    steps = []
    for segment in extraction.segments:
        frames = [kf.frame_bgr for kf in segment.keyframes]
        if len(frames) < 2:
            continue
        fingerprint = visual_fingerprint.build_visual_fingerprint(
            frames, duration_sec=max(0.0, segment.end_sec - segment.start_sec)
        )
        if fingerprint:
            steps.append({
                "segment_id": segment.segment_id,
                "start_sec": segment.start_sec,
                "end_sec": segment.end_sec,
                "fingerprint": fingerprint,
                "keyframes": [(kf.timestamp_sec, kf.frame_bgr) for kf in segment.keyframes],
            })

    print(f"读取 {args.replay_fps}Hz 连续帧流 ...", flush=True)
    capture = cv2.VideoCapture(str(video_path))
    source_fps = capture.get(cv2.CAP_PROP_FPS) or 30.0
    stride = max(1, round(source_fps / args.replay_fps))
    stream: list[tuple[float, np.ndarray]] = []
    index = 0
    while True:
        ok, frame = capture.read()
        if not ok:
            break
        if index % stride == 0:
            stream.append((index / source_fps, frame_extractor._resize_max_dim(frame, 960)))
        index += 1
    capture.release()

    print()
    print(f"{'段':>3} {'关键帧自回放':>12} {'连续帧流回放':>12} {'卡在里程碑':>12}  被挡住的检查项")
    report = []
    for step in steps:
        sid = step["segment_id"]
        kf_outcome = replay_verbose(step["fingerprint"], step["keyframes"])
        stream_samples = [s for s in stream if step["start_sec"] <= s[0] <= step["end_sec"]]
        st_outcome = replay_verbose(step["fingerprint"], stream_samples)

        if st_outcome["verified"]:
            blocked_desc = "—"
            milestone_desc = "全部完成"
        else:
            failed = [k for k, v in st_outcome["blocked_checks"].items() if not v["ok"]]
            checks = st_outcome["blocked_checks"]
            blocked_desc = ", ".join(
                f"{k}={checks[k]['best']}<{checks[k]['need']}" for k in failed
            ) or "（全部达标但未稳定到结束态）"
            milestone_desc = f"{st_outcome['blocked_at']}/{st_outcome['total_milestones']}"

        print(f"{sid:>3} {('通过' if kf_outcome['verified'] else '未通过'):>12}"
              f" {('通过' if st_outcome['verified'] else '未通过'):>12}"
              f" {milestone_desc:>12}  {blocked_desc}")

        report.append({
            "segment_id": sid,
            "start_sec": step["start_sec"],
            "end_sec": step["end_sec"],
            "keyframe_replay_verified": kf_outcome["verified"],
            "stream_replay_verified": st_outcome["verified"],
            "stream_blocked_at": st_outcome.get("blocked_at"),
            "stream_blocked_checks": st_outcome.get("blocked_checks"),
            "stream_frames": len(stream_samples),
        })

    kf_pass = sum(1 for r in report if r["keyframe_replay_verified"])
    st_pass = sum(1 for r in report if r["stream_replay_verified"])
    print()
    print(f"关键帧自回放通过率: {kf_pass}/{len(report)} ({kf_pass / max(len(report),1):.1%})")
    print(f"连续帧流回放通过率: {st_pass}/{len(report)} ({st_pass / max(len(report),1):.1%})")

    output = REPO_ROOT / args.output
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps({
        "keyframe_replay_pass": {"count": kf_pass, "total": len(report)},
        "stream_replay_pass": {"count": st_pass, "total": len(report)},
        "segments": report,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"诊断已写入: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
