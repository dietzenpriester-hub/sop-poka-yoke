"""SOP 端到端能力验证：标准视频 → 动作分段 → 视觉指纹 → 实时对齐回放。

复现之前只存在于报告里的 IMG_9821 验证，并补齐可复现脚本。流程与生产一致：

1. 学习端用 ``FrameExtractor`` 做运动分析与动作分段（与 AnalysisPipeline Phase 1 相同）；
2. 每段用 ``build_visual_fingerprint`` 编译为可执行视觉指纹；
3. 实时端用 ``ReferenceAlignmentEngine`` 按边缘端的判定周期回放，统计
   正样本通过率、四类负样本误通过率与单帧对齐延迟。

服务端与边缘端各有一个顶层 ``src`` 包，直接 import 会撞名，因此这里按文件路径加载
三个纯 OpenCV/NumPy 模块，避免把两套包同时塞进 sys.path。

用法::

    packages/edge/.venv/bin/python scripts/validate_sop_pipeline.py \\
        --video /path/to/IMG_9821.MOV --run-id img_9821_e2e
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import shutil
import statistics
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType, SimpleNamespace

import cv2
import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
REPLAY_MAX_DIM = 960  # 与 FrameExtractor.keyframe_max_dim 一致，保证描述子可比


def _load_module(name: str, relative_path: str) -> ModuleType:
    path = REPO_ROOT / relative_path
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载模块: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


frame_extractor = _load_module(
    "sop_frame_extractor", "packages/server/src/services/ai/frame_extractor.py"
)
visual_fingerprint = _load_module(
    "sop_visual_fingerprint", "packages/server/src/services/ai/visual_fingerprint.py"
)
reference_alignment = _load_module(
    "sop_reference_alignment", "packages/edge/src/engine/reference_alignment.py"
)


@dataclass
class ReplayOutcome:
    verified: bool
    frames_consumed: int
    verified_at_sec: float | None
    final_status: str
    final_reason: str
    confidence: float
    frame_latencies_ms: list[float]


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def cache_replay_frames(video_path: Path, cache_dir: Path, replay_fps: float) -> list[tuple[float, Path]]:
    """按回放帧率抽稀并落盘，避免 4K 序列常驻内存。"""
    cache_dir.mkdir(parents=True, exist_ok=True)
    capture = cv2.VideoCapture(str(video_path))
    if not capture.isOpened():
        raise ValueError(f"无法打开视频: {video_path}")

    source_fps = capture.get(cv2.CAP_PROP_FPS) or 30.0
    stride = max(1, round(source_fps / replay_fps))
    frames: list[tuple[float, Path]] = []
    index = 0
    try:
        while True:
            ok, frame = capture.read()
            if not ok:
                break
            if index % stride == 0:
                timestamp = index / source_fps
                resized = frame_extractor._resize_max_dim(frame, REPLAY_MAX_DIM)
                target = cache_dir / f"{len(frames):05d}.jpg"
                cv2.imwrite(str(target), resized, [cv2.IMWRITE_JPEG_QUALITY, 92])
                frames.append((timestamp, target))
            index += 1
    finally:
        capture.release()
    return frames


def frames_between(
    cached: list[tuple[float, Path]], start_sec: float, end_sec: float
) -> list[tuple[float, Path]]:
    return [item for item in cached if start_sec <= item[0] <= end_sec]


def replay(
    fingerprint: dict,
    samples: list[tuple[float, np.ndarray]],
    *,
    stop_on_verified: bool = True,
) -> ReplayOutcome:
    """把一串帧喂给对齐引擎，返回是否判定通过及单帧耗时。"""
    engine = reference_alignment.ReferenceAlignmentEngine(mode="active")
    step = SimpleNamespace(visual_fingerprint=fingerprint)
    latencies: list[float] = []
    evidence = None

    for consumed, (timestamp, frame) in enumerate(samples, start=1):
        started = time.perf_counter()
        evidence = engine.update(
            step_index=0, step=step, frame_bgr=frame, timestamp=timestamp
        )
        latencies.append((time.perf_counter() - started) * 1000.0)
        if evidence.verified and stop_on_verified:
            return ReplayOutcome(
                verified=True,
                frames_consumed=consumed,
                verified_at_sec=timestamp,
                final_status=evidence.status,
                final_reason=evidence.reason,
                confidence=evidence.confidence,
                frame_latencies_ms=latencies,
            )

    return ReplayOutcome(
        verified=bool(evidence and evidence.verified),
        frames_consumed=len(samples),
        verified_at_sec=None,
        final_status=evidence.status if evidence else "no_frames",
        final_reason=evidence.reason if evidence else "no_frames",
        confidence=evidence.confidence if evidence else 0.0,
        frame_latencies_ms=latencies,
    )


def load_samples(items: list[tuple[float, Path]]) -> list[tuple[float, np.ndarray]]:
    loaded: list[tuple[float, np.ndarray]] = []
    for timestamp, path in items:
        frame = cv2.imread(str(path))
        if frame is not None:
            loaded.append((timestamp, frame))
    return loaded


def percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    position = min(len(ordered) - 1, max(0, round(fraction * (len(ordered) - 1))))
    return round(ordered[position], 3)


def main() -> int:
    parser = argparse.ArgumentParser(description="SOP 端到端能力验证")
    parser.add_argument("--video", required=True, help="标准作业视频路径")
    parser.add_argument("--run-id", default="sop_e2e", help="输出文件名前缀")
    parser.add_argument("--output-dir", default="eval/results", help="结果输出目录")
    parser.add_argument("--replay-fps", type=float, default=10.0,
                        help="回放判定频率，默认 10Hz，对应 SOP_REFERENCE_ALIGNMENT_INTERVAL=0.10")
    parser.add_argument("--max-cross-pairs", type=int, default=400,
                        help="跨片段冒充测试的最大组合数")
    args = parser.parse_args()

    video_path = Path(args.video).expanduser().resolve()
    if not video_path.exists():
        print(f"视频不存在: {video_path}", file=sys.stderr)
        return 1

    output_dir = (REPO_ROOT / args.output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    print(f"[1/4] 校验视频 {video_path.name} ...", flush=True)
    digest = sha256_of(video_path)
    print(f"      sha256={digest}", flush=True)

    print("[2/4] 学习端：运动分析与动作分段 ...", flush=True)
    started = time.perf_counter()
    extractor = frame_extractor.FrameExtractor()
    extraction = extractor.extract(str(video_path))
    segmentation_sec = time.perf_counter() - started
    print(
        f"      {len(extraction.segments)} 段 / {len(extraction.keyframes)} 关键帧 "
        f"/ 模式={extraction.segmentation_mode} / 耗时 {segmentation_sec:.1f}s",
        flush=True,
    )

    print("      编译视觉指纹 ...", flush=True)
    steps: list[dict] = []
    for segment in extraction.segments:
        frames = [keyframe.frame_bgr for keyframe in segment.keyframes]
        if not frames:
            continue
        fingerprint = visual_fingerprint.build_visual_fingerprint(
            frames, duration_sec=max(0.0, segment.end_sec - segment.start_sec)
        )
        if not fingerprint:
            continue
        steps.append({
            "segment_id": segment.segment_id,
            "start_sec": segment.start_sec,
            "end_sec": segment.end_sec,
            "avg_motion": segment.avg_motion,
            "fingerprint": fingerprint,
        })
    print(f"      生成 {len(steps)} 个可执行步骤指纹", flush=True)

    cache_dir = Path(tempfile.mkdtemp(prefix="sop-replay-"))
    try:
        print(f"[3/4] 缓存回放帧 @{args.replay_fps}Hz ...", flush=True)
        started = time.perf_counter()
        cached = cache_replay_frames(video_path, cache_dir, args.replay_fps)
        print(f"      {len(cached)} 帧 / 耗时 {time.perf_counter() - started:.1f}s", flush=True)

        print("[4/4] 实时端：正样本与负样本回放判定 ...", flush=True)
        all_latencies: list[float] = []
        positive_results: list[dict] = []
        skip_middle_results: list[dict] = []
        reverse_results: list[dict] = []
        mirror_results: list[dict] = []

        segment_samples: dict[int, list[tuple[float, np.ndarray]]] = {}
        for step in steps:
            window = frames_between(cached, step["start_sec"], step["end_sec"])
            segment_samples[step["segment_id"]] = load_samples(window)

        for step in steps:
            sid = step["segment_id"]
            fingerprint = step["fingerprint"]
            samples = segment_samples.get(sid, [])
            if len(samples) < 2:
                continue

            # 正样本：标准片段原样回放
            outcome = replay(fingerprint, samples)
            all_latencies.extend(outcome.frame_latencies_ms)
            positive_results.append({
                "segment_id": sid,
                "start_sec": step["start_sec"],
                "end_sec": step["end_sec"],
                "verified": outcome.verified,
                "verified_at_sec": outcome.verified_at_sec,
                "confirm_lag_sec": (
                    round(outcome.verified_at_sec - step["start_sec"], 3)
                    if outcome.verified_at_sec is not None else None
                ),
                "final_status": outcome.final_status,
                "final_reason": outcome.final_reason,
                "confidence": round(outcome.confidence, 4),
            })

            # 负样本 1：开始态直接跳到结束态，中间过程缺失
            head, tail = samples[0], samples[-1]
            skip_middle = [head] * 3 + [tail] * 6
            outcome = replay(fingerprint, skip_middle)
            all_latencies.extend(outcome.frame_latencies_ms)
            skip_middle_results.append({"segment_id": sid, "false_pass": outcome.verified,
                                        "final_reason": outcome.final_reason})

            # 负样本 2：动作倒序执行
            outcome = replay(fingerprint, list(reversed(samples)))
            all_latencies.extend(outcome.frame_latencies_ms)
            reverse_results.append({"segment_id": sid, "false_pass": outcome.verified,
                                    "final_reason": outcome.final_reason})

            # 负样本 3：画面水平镜像（模拟机位翻转或左右手互换）
            mirrored = [(ts, cv2.flip(frame, 1)) for ts, frame in samples]
            outcome = replay(fingerprint, mirrored)
            all_latencies.extend(outcome.frame_latencies_ms)
            mirror_results.append({"segment_id": sid, "false_pass": outcome.verified,
                                   "final_reason": outcome.final_reason})

        # 负样本 4：跨片段冒充 —— 用他段画面去满足本段指纹
        cross_pairs: list[dict] = []
        budget = args.max_cross_pairs
        for step in steps:
            sid = step["segment_id"]
            for other in steps:
                if other["segment_id"] == sid or budget <= 0:
                    continue
                samples = segment_samples.get(other["segment_id"], [])
                if len(samples) < 2:
                    continue
                outcome = replay(step["fingerprint"], samples)
                all_latencies.extend(outcome.frame_latencies_ms)
                budget -= 1
                cross_pairs.append({
                    "fingerprint_segment": sid,
                    "replayed_segment": other["segment_id"],
                    "false_pass": outcome.verified,
                })

        def rate(results: list[dict], key: str) -> dict:
            total = len(results)
            hits = sum(1 for item in results if item[key])
            return {
                "count": hits,
                "total": total,
                "rate": round(hits / total, 4) if total else 0.0,
            }

        positive_pass = rate(positive_results, "verified")
        lags = [r["confirm_lag_sec"] for r in positive_results if r["confirm_lag_sec"] is not None]

        summary = {
            "run_id": args.run_id,
            "video": str(video_path),
            "source_sha256": digest,
            "replay_fps": args.replay_fps,
            "fingerprint": {
                "version": visual_fingerprint.FINGERPRINT_VERSION,
                "extractor": visual_fingerprint.EXTRACTOR_NAME,
            },
            "segmentation": {
                "mode": extraction.segmentation_mode,
                "requires_manual_review": extraction.requires_manual_review,
                "segment_count": len(extraction.segments),
                "keyframe_count": len(extraction.keyframes),
                "fps": round(extraction.fps, 2),
                "duration_sec": round(extraction.duration_sec, 2),
                "elapsed_sec": round(segmentation_sec, 2),
                "boundaries_sec": [round(s.start_sec, 2) for s in extraction.segments]
                + [round(extraction.segments[-1].end_sec, 2)] if extraction.segments else [],
            },
            "positive": {
                **positive_pass,
                "confirm_lag_sec": {
                    "mean": round(statistics.fmean(lags), 3) if lags else None,
                    "p95": percentile(lags, 0.95) if lags else None,
                    "max": round(max(lags), 3) if lags else None,
                },
                "details": positive_results,
            },
            "negative": {
                "skip_middle": rate(skip_middle_results, "false_pass"),
                "reverse_order": rate(reverse_results, "false_pass"),
                "mirrored": rate(mirror_results, "false_pass"),
                "cross_segment": rate(cross_pairs, "false_pass"),
            },
            "alignment_latency_ms": {
                "samples": len(all_latencies),
                "mean": round(statistics.fmean(all_latencies), 3) if all_latencies else 0.0,
                "p95": percentile(all_latencies, 0.95),
                "p99": percentile(all_latencies, 0.99),
                "max": round(max(all_latencies), 3) if all_latencies else 0.0,
            },
        }

        summary_path = output_dir / f"{args.run_id}_summary.json"
        summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

        steps_path = output_dir / f"{args.run_id}_steps.json"
        steps_path.write_text(json.dumps(steps, ensure_ascii=False), encoding="utf-8")

        print()
        print("══ 验证结果 ══")
        print(f"  分段: {summary['segmentation']['segment_count']} 段"
              f"（模式 {summary['segmentation']['mode']}，"
              f"需人工复核={summary['segmentation']['requires_manual_review']}）")
        print(f"  正样本通过: {positive_pass['count']}/{positive_pass['total']}"
              f" ({positive_pass['rate']:.1%})")
        for label, key in (("开始态直达结束态", "skip_middle"), ("倒序", "reverse_order"),
                           ("镜像", "mirrored"), ("跨片段冒充", "cross_segment")):
            item = summary["negative"][key]
            print(f"  负样本误通过 · {label}: {item['count']}/{item['total']} ({item['rate']:.2%})")
        latency = summary["alignment_latency_ms"]
        print(f"  单帧对齐延迟: 均值 {latency['mean']}ms / P95 {latency['p95']}ms / P99 {latency['p99']}ms")
        print(f"  结果已写入: {summary_path}")
        return 0
    finally:
        shutil.rmtree(cache_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
