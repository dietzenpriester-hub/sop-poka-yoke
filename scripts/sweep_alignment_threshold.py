"""扫描参考对齐的方向阈值，量化召回与误通过的权衡。

诊断显示连续帧流回放的失败全部卡在 ``transition_direction_similarity``。
该阈值决定「本段里程碑推进时，实时累积的有符号运动方向必须多像标准片段」，
调低提升召回、同时放大跨片段冒充风险，因此需要一条权衡曲线而不是拍一个值。

复用 ``validate_sop_pipeline.py`` 导出的指纹，避免重跑耗时的分段阶段。
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import time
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


frame_extractor = _load_module("sw_frame_extractor", "packages/server/src/services/ai/frame_extractor.py")
reference_alignment = _load_module("sw_reference_alignment", "packages/edge/src/engine/reference_alignment.py")


def build_frame_cache(video_path: Path, cache_dir: Path, replay_fps: float) -> list[tuple[float, Path]]:
    manifest = cache_dir / "manifest.json"
    if manifest.exists():
        data = json.loads(manifest.read_text(encoding="utf-8"))
        if abs(data.get("replay_fps", 0) - replay_fps) < 1e-6:
            return [(item[0], cache_dir / item[1]) for item in data["frames"]]

    cache_dir.mkdir(parents=True, exist_ok=True)
    capture = cv2.VideoCapture(str(video_path))
    if not capture.isOpened():
        raise ValueError(f"无法打开视频: {video_path}")
    source_fps = capture.get(cv2.CAP_PROP_FPS) or 30.0
    stride = max(1, round(source_fps / replay_fps))
    frames: list[tuple[float, str]] = []
    index = 0
    try:
        while True:
            ok, frame = capture.read()
            if not ok:
                break
            if index % stride == 0:
                name = f"{len(frames):05d}.jpg"
                cv2.imwrite(
                    str(cache_dir / name),
                    frame_extractor._resize_max_dim(frame, 960),
                    [cv2.IMWRITE_JPEG_QUALITY, 92],
                )
                frames.append((index / source_fps, name))
            index += 1
    finally:
        capture.release()

    manifest.write_text(
        json.dumps({"replay_fps": replay_fps, "frames": frames}), encoding="utf-8"
    )
    return [(ts, cache_dir / name) for ts, name in frames]


def replay(fingerprint: dict, samples: list[tuple[float, np.ndarray]]) -> bool:
    engine = reference_alignment.ReferenceAlignmentEngine(mode="active")
    step = SimpleNamespace(visual_fingerprint=fingerprint)
    for timestamp, frame in samples:
        evidence = engine.update(step_index=0, step=step, frame_bgr=frame, timestamp=timestamp)
        if evidence.verified:
            return True
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description="方向阈值权衡扫描")
    parser.add_argument("--video", required=True)
    parser.add_argument("--steps", default="eval/results/img_9821_e2e_steps.json")
    parser.add_argument("--replay-fps", type=float, default=10.0)
    parser.add_argument("--cache-dir", default=".cache/replay-frames")
    parser.add_argument("--output", default="eval/results/img_9821_threshold_sweep.json")
    parser.add_argument(
        "--thresholds", default="0.30,0.40,0.45,0.50,0.55,0.60,0.65",
        help="逗号分隔的 transition_direction_similarity 取值",
    )
    args = parser.parse_args()

    video_path = Path(args.video).expanduser().resolve()
    steps = json.loads((REPO_ROOT / args.steps).read_text(encoding="utf-8"))
    thresholds = [float(v) for v in args.thresholds.split(",")]

    print(f"缓存回放帧 @{args.replay_fps}Hz（已缓存则复用）...", flush=True)
    started = time.perf_counter()
    cached = build_frame_cache(video_path, REPO_ROOT / args.cache_dir, args.replay_fps)
    print(f"  {len(cached)} 帧 / {time.perf_counter() - started:.1f}s", flush=True)

    print("载入各段帧流 ...", flush=True)
    segment_samples: dict[int, list[tuple[float, np.ndarray]]] = {}
    for step in steps:
        window = [item for item in cached if step["start_sec"] <= item[0] <= step["end_sec"]]
        loaded = []
        for timestamp, path in window:
            frame = cv2.imread(str(path))
            if frame is not None:
                loaded.append((timestamp, frame))
        segment_samples[step["segment_id"]] = loaded

    print()
    print(f"{'方向阈值':>8} {'正样本通过':>12} {'跨片段误通过':>14} {'倒序误通过':>12}")
    rows = []
    for threshold in thresholds:
        patched = []
        for step in steps:
            fingerprint = json.loads(json.dumps(step["fingerprint"]))
            fingerprint["thresholds"]["transition_direction_similarity"] = threshold
            patched.append({"segment_id": step["segment_id"], "fingerprint": fingerprint})

        positive = 0
        for item in patched:
            if replay(item["fingerprint"], segment_samples.get(item["segment_id"], [])):
                positive += 1

        cross_hits = cross_total = 0
        for item in patched:
            for other in patched:
                if other["segment_id"] == item["segment_id"]:
                    continue
                cross_total += 1
                if replay(item["fingerprint"], segment_samples.get(other["segment_id"], [])):
                    cross_hits += 1

        reverse_hits = 0
        for item in patched:
            samples = segment_samples.get(item["segment_id"], [])
            if replay(item["fingerprint"], list(reversed(samples))):
                reverse_hits += 1

        total = len(patched)
        row = {
            "direction_threshold": threshold,
            "positive_pass": {"count": positive, "total": total,
                              "rate": round(positive / total, 4) if total else 0.0},
            "cross_segment_false_pass": {"count": cross_hits, "total": cross_total,
                                         "rate": round(cross_hits / cross_total, 4) if cross_total else 0.0},
            "reverse_false_pass": {"count": reverse_hits, "total": total,
                                   "rate": round(reverse_hits / total, 4) if total else 0.0},
        }
        rows.append(row)
        print(f"{threshold:>8.2f} {positive:>5}/{total:<6}"
              f" {cross_hits:>6}/{cross_total:<7}"
              f" {reverse_hits:>5}/{total:<6}")

    output = REPO_ROOT / args.output
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps({
        "video": str(video_path),
        "replay_fps": args.replay_fps,
        "current_default": 0.65,
        "sweep": rows,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n扫描结果已写入: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
