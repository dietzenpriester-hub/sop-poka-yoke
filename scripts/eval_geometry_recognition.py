"""YOLOX + 轨迹几何证据的离线回放与 P95 基准。"""

from __future__ import annotations

import argparse
import csv
import json
import statistics
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path

import cv2

REPO_ROOT = Path(__file__).resolve().parents[1]
EDGE_ROOT = REPO_ROOT / "packages" / "edge"
sys.path.insert(0, str(EDGE_ROOT))

from src.engine.motion_evidence import MotionEvidenceEngine  # noqa: E402
from src.engine.state_machine import SOPStateMachine, SOPStatus  # noqa: E402
from src.capture.motion_detect import KeyframeExtractor  # noqa: E402
from src.inference.yolox_onnx import YOLOXONNXDetector  # noqa: E402
from src.tracking.byte_tracker import ByteTrackLite  # noqa: E402


@dataclass(frozen=True)
class Interval:
    start: float
    end: float
    step_index: int


def _load_timeline(path: Path) -> list[Interval]:
    with path.open(encoding="utf-8") as stream:
        return [
            Interval(float(row["start_sec"]), float(row["end_sec"]), int(float(row["step_index"])))
            for row in csv.DictReader(stream)
            if (row.get("start_sec") or "").strip()
        ]


def _is_due(intervals: list[Interval], step_index: int, timestamp: float, grace: float) -> bool:
    return any(
        interval.step_index == step_index
        and interval.start - grace <= timestamp <= interval.end + grace
        for interval in intervals
    )


def _truth_start(intervals: list[Interval], step_index: int) -> float | None:
    starts = [interval.start for interval in intervals if interval.step_index == step_index]
    return min(starts) if starts else None


def _truth_end(intervals: list[Interval], step_index: int) -> float | None:
    ends = [interval.end for interval in intervals if interval.step_index == step_index]
    return max(ends) if ends else None


def _percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def replay(args: argparse.Namespace) -> dict:
    template = json.loads(args.template.read_text(encoding="utf-8"))
    intervals = _load_timeline(args.timeline)
    detector = YOLOXONNXDetector(
        args.model,
        conf_threshold=args.detector_confidence,
    )
    tracker = ByteTrackLite(
        high_threshold=args.track_high_confidence,
        low_threshold=args.track_low_confidence,
        match_iou=args.track_match_iou,
        lost_buffer=args.track_lost_buffer,
        class_agnostic=True,
    )
    evidence_engine = MotionEvidenceEngine(max_stable_speed=args.max_stable_speed)
    motion = KeyframeExtractor()
    fsm = SOPStateMachine(
        template,
        min_consecutive_pass=args.min_pass,
        transition_guard_enabled=True,
        transition_window_seconds=args.transition_window,
    )
    fsm.start("GEOMETRY-EVAL")

    capture = cv2.VideoCapture(str(args.video))
    if not capture.isOpened():
        raise SystemExit(f"无法打开视频: {args.video}")
    fps = capture.get(cv2.CAP_PROP_FPS) or 25.0
    sample_every = max(1, round(fps * args.interval))
    inference_ms: list[float] = []
    events: list[dict] = []
    labels: dict[str, int] = {}
    frame_index = 0
    false_advances = 0
    step_started_at = 0.0

    try:
        while True:
            ok, frame = capture.read()
            if not ok:
                break
            timestamp = frame_index / fps
            frame_index += 1
            motion_active = motion.is_keyframe(frame)
            if frame_index % sample_every:
                continue

            started = time.perf_counter()
            detections = detector.detect(frame)
            inference_ms.append((time.perf_counter() - started) * 1000)
            detections = tracker.update(detections, timestamp=timestamp)
            for detection in detections:
                labels[detection.class_name] = labels.get(detection.class_name, 0) + 1

            step = fsm.get_current_step()
            if step is None:
                break
            step_index = fsm.current_step_index
            evidence = evidence_engine.update(
                step_index=step_index,
                step=step,
                detections=detections,
                frame_shape=frame.shape,
                timestamp=timestamp,
                motion_active=motion_active,
            )
            result = fsm.process_action(
                evidence.as_action_result(step_elapsed_seconds=timestamp - step_started_at)
            )
            event = str(result.get("event", ""))
            if event in {"step_ok", "complete"}:
                due = _is_due(intervals, step_index, timestamp, args.truth_grace)
                false_advances += int(not due)
                truth_start = _truth_start(intervals, step_index)
                truth_end = _truth_end(intervals, step_index)
                events.append(
                    {
                        "step_index": step_index,
                        "step_name": step.name,
                        "timestamp": round(timestamp, 3),
                        "latency_seconds": round(timestamp - truth_start, 3)
                        if truth_start is not None
                        else None,
                        "completion_lag_seconds": round(max(0.0, timestamp - truth_end), 3)
                        if truth_end is not None
                        else None,
                        "due": due,
                        "evidence": asdict(evidence),
                    }
                )
                evidence_engine.reset(keep_history=True)
                step_started_at = timestamp
            if fsm.status == SOPStatus.COMPLETE:
                break
    finally:
        capture.release()

    truth_indices = sorted({interval.step_index for interval in intervals if interval.step_index >= 0})
    triggered_indices = {event["step_index"] for event in events}
    latencies = [event["latency_seconds"] for event in events if event["latency_seconds"] is not None]
    completion_lags = [
        event["completion_lag_seconds"]
        for event in events
        if event["completion_lag_seconds"] is not None
    ]
    summary = {
        "video": str(args.video),
        "template": str(args.template),
        "model": str(args.model),
        "providers": detector.session.get_providers(),
        "config": {
            "interval_seconds": args.interval,
            "detector_confidence": args.detector_confidence,
            "min_pass": args.min_pass,
            "truth_grace_seconds": args.truth_grace,
        },
        "performance": {
            "samples": len(inference_ms),
            "mean_infer_ms": round(statistics.mean(inference_ms), 2) if inference_ms else None,
            "p95_infer_ms": round(_percentile(inference_ms, 0.95) or 0.0, 2),
            "max_infer_ms": round(max(inference_ms), 2) if inference_ms else None,
            "nominal_decision_interval_ms": round(args.interval * 1000, 1),
        },
        "quality": {
            "truth_steps": truth_indices,
            "triggered_steps": sorted(triggered_indices),
            "missed_steps": sorted(set(truth_indices) - triggered_indices),
            "false_advances": false_advances,
            "completion_rate": round(len(triggered_indices & set(truth_indices)) / len(truth_indices), 4)
            if truth_indices
            else None,
            "latency_seconds": latencies,
            "completion_lag_seconds": completion_lags,
            "p95_completion_lag_ms": round((_percentile(completion_lags, 0.95) or 0.0) * 1000, 1)
            if completion_lags
            else None,
        },
        "events": events,
        "detected_labels": dict(sorted(labels.items(), key=lambda item: -item[1])),
        "reached_complete": fsm.status == SOPStatus.COMPLETE,
    }
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="轨迹几何判定离线回放")
    parser.add_argument("--video", type=Path, required=True)
    parser.add_argument("--timeline", type=Path, required=True)
    parser.add_argument("--template", type=Path, required=True)
    parser.add_argument("--model", type=Path, default=REPO_ROOT / "models/yolo/yolox_tiny.onnx")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--interval", type=float, default=0.1)
    parser.add_argument("--detector-confidence", type=float, default=0.10)
    parser.add_argument("--track-high-confidence", type=float, default=0.25)
    parser.add_argument("--track-low-confidence", type=float, default=0.1)
    parser.add_argument("--track-match-iou", type=float, default=0.2)
    parser.add_argument("--track-lost-buffer", type=int, default=30)
    parser.add_argument("--max-stable-speed", type=float, default=0.04)
    parser.add_argument("--min-pass", type=int, default=3)
    parser.add_argument("--transition-window", type=float, default=8.0)
    parser.add_argument("--truth-grace", type=float, default=0.5)
    args = parser.parse_args()

    summary = replay(args)
    output = args.output or REPO_ROOT / "eval/results/geometry_summary.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"\n汇总: {output}")


if __name__ == "__main__":
    main()
