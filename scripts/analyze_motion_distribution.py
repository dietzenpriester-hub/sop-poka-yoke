"""量化视频的运动能量空间分布，用于判定「取景/机位」对视觉对齐的影响。

指标定义（与 ``_infer_motion_roi`` 同口径：16×16 网格、逐帧灰度绝对差、平方作能量权重）：

- ``top25`` / ``top10``：能量最高的前 25% / 10% 格子占总能量的比例，越高说明运动越集中；
- ``centroid``：能量质心的归一化坐标；
- ``spread``：以质心为中心的能量加权 RMS 半径（单位：网格格数），越小越集中。

``--crop`` 用归一化 ``x1,y1,x2,y2`` 先裁剪再统计，可与 ``validate_sop_pipeline.py``
的同名参数配对，保证「取景实验」两侧用的是同一个裁剪框。

注意：带 rotation 元数据的手机素材，OpenCV 读出的是旋转后的帧
（ffprobe 报 3840×2160，实际读到 2160×3840）。这里的坐标系一律以 OpenCV 读到的方向为准，
与下游 FrameExtractor / 指纹 / 对齐引擎完全一致。

用法::

    packages/edge/.venv/bin/python scripts/analyze_motion_distribution.py \\
        --video /path/to/IMG_9821.MOV --label img9821 --crop 0.30,0.33,1.0,0.70
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import cv2
import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
GRID = 16
DEFAULT_SAMPLES = 60


def parse_crop(value: str | None) -> tuple[float, float, float, float] | None:
    if not value:
        return None
    parts = [float(item) for item in value.split(",")]
    if len(parts) != 4:
        raise ValueError("--crop 需要四个归一化坐标 x1,y1,x2,y2")
    x1, y1, x2, y2 = parts
    if not (0.0 <= x1 < x2 <= 1.0 and 0.0 <= y1 < y2 <= 1.0):
        raise ValueError("--crop 坐标必须满足 0<=x1<x2<=1 且 0<=y1<y2<=1")
    return x1, y1, x2, y2


def apply_crop(frame: np.ndarray, crop: tuple[float, float, float, float] | None) -> np.ndarray:
    if crop is None:
        return frame
    height, width = frame.shape[:2]
    x1, y1, x2, y2 = crop
    left = min(width - 1, max(0, round(x1 * width)))
    top = min(height - 1, max(0, round(y1 * height)))
    right = min(width, max(left + 1, round(x2 * width)))
    bottom = min(height, max(top + 1, round(y2 * height)))
    return np.ascontiguousarray(frame[top:bottom, left:right])


def motion_heat(
    video_path: Path,
    crop: tuple[float, float, float, float] | None,
    samples: int,
    start_sec: float,
    end_sec: float | None,
) -> tuple[np.ndarray, dict]:
    capture = cv2.VideoCapture(str(video_path))
    if not capture.isOpened():
        raise ValueError(f"无法打开视频: {video_path}")
    fps = capture.get(cv2.CAP_PROP_FPS) or 30.0
    total = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
    first_index = max(0, int(start_sec * fps))
    last_index = min(total - 1, int(end_sec * fps)) if end_sec else total - 1
    span = max(1, last_index - first_index)
    stride = max(1, span // max(2, samples))

    grids: list[np.ndarray] = []
    index = 0
    try:
        while True:
            ok, frame = capture.read()
            if not ok:
                break
            if first_index <= index <= last_index and (index - first_index) % stride == 0:
                gray = cv2.cvtColor(apply_crop(frame, crop), cv2.COLOR_BGR2GRAY)
                grids.append(
                    cv2.resize(gray, (GRID, GRID), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0
                )
                if len(grids) >= samples:
                    break
            index += 1
    finally:
        capture.release()

    if len(grids) < 2:
        raise ValueError("可用采样帧不足 2 帧")

    heat = np.mean([np.abs(cur - prev) for prev, cur in zip(grids, grids[1:])], axis=0)
    meta = {"fps": round(fps, 2), "total_frames": total, "sampled": len(grids), "stride": stride}
    return heat, meta


def concentration(heat: np.ndarray) -> dict:
    weighted = np.square(heat)
    total = max(float(weighted.sum()), 1e-12)
    flat = np.sort(weighted.reshape(-1))[::-1]
    cell_count = flat.size
    top25 = float(flat[: max(1, cell_count // 4)].sum()) / total
    top10 = float(flat[: max(1, cell_count // 10)].sum()) / total

    ys, xs = np.mgrid[0:GRID, 0:GRID]
    cx = float((weighted * (xs + 0.5)).sum()) / total
    cy = float((weighted * (ys + 0.5)).sum()) / total
    spread = float(
        np.sqrt(((weighted * ((xs + 0.5 - cx) ** 2 + (ys + 0.5 - cy) ** 2)).sum()) / total)
    )
    return {
        "top25": round(top25, 4),
        "top10": round(top10, 4),
        "centroid": [round(cx / GRID, 3), round(cy / GRID, 3)],
        "spread_cells": round(spread, 3),
    }


def best_window(heat: np.ndarray, window: tuple[int, int]) -> dict:
    """在 16×16 能量图上滑窗，找能量捕获率最高的裁剪框。"""
    weighted = np.square(heat)
    total = max(float(weighted.sum()), 1e-12)
    win_w, win_h = window
    best: tuple[float, int, int] | None = None
    for y1 in range(0, GRID - win_h + 1):
        for x1 in range(0, GRID - win_w + 1):
            captured = float(weighted[y1:y1 + win_h, x1:x1 + win_w].sum()) / total
            if best is None or captured > best[0]:
                best = (captured, x1, y1)
    assert best is not None
    captured, x1, y1 = best
    return {
        "window_cells": [win_w, win_h],
        "area_ratio": round((win_w * win_h) / (GRID * GRID), 4),
        "captured_energy": round(captured, 4),
        "crop": [
            round(x1 / GRID, 4), round(y1 / GRID, 4),
            round((x1 + win_w) / GRID, 4), round((y1 + win_h) / GRID, 4),
        ],
    }


def render_heat(heat: np.ndarray) -> list[str]:
    peak = max(float(heat.max()), 1e-9)
    rows = []
    for row in heat:
        rows.append("".join("." if value <= 1e-5 else str(min(9, int(value / peak * 9.99))) for value in row))
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description="运动能量空间分布统计")
    parser.add_argument("--video", required=True)
    parser.add_argument("--label", default="")
    parser.add_argument("--crop", default=None, help="归一化裁剪框 x1,y1,x2,y2")
    parser.add_argument("--samples", type=int, default=DEFAULT_SAMPLES)
    parser.add_argument("--start-sec", type=float, default=0.0)
    parser.add_argument("--end-sec", type=float, default=None)
    parser.add_argument("--suggest-windows", default="12x10,10x10,8x8,6x6,4x4",
                        help="要报告最优裁剪框的滑窗尺寸（16×16 网格上的格数）")
    parser.add_argument("--output", default=None, help="可选：JSON 输出路径")
    args = parser.parse_args()

    video_path = Path(args.video).expanduser().resolve()
    if not video_path.exists():
        print(f"视频不存在: {video_path}", file=sys.stderr)
        return 1
    try:
        crop = parse_crop(args.crop)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1

    heat, meta = motion_heat(video_path, crop, args.samples, args.start_sec, args.end_sec)
    stats = concentration(heat)

    # top25/spread 都是「相对视场」的量，裁剪后分母一起缩小，无法体现「剔掉了多少干扰运动」。
    # 因此裁剪时额外给出相对全画面的绝对能量口径：留下多少、单位面积浓度放大多少倍。
    captured: dict | None = None
    if crop is not None:
        full_heat, _ = motion_heat(video_path, None, args.samples, args.start_sec, args.end_sec)
        full_weighted = np.square(full_heat)
        full_total = max(float(full_weighted.sum()), 1e-12)
        x1, y1, x2, y2 = crop
        gx1, gy1 = int(np.floor(x1 * GRID)), int(np.floor(y1 * GRID))
        gx2, gy2 = int(np.ceil(x2 * GRID)), int(np.ceil(y2 * GRID))
        inside = float(full_weighted[gy1:gy2, gx1:gx2].sum()) / full_total
        area_ratio = (x2 - x1) * (y2 - y1)
        captured = {
            "area_ratio": round(area_ratio, 4),
            "captured_energy": round(inside, 4),
            "discarded_energy": round(1.0 - inside, 4),
            "density_gain": round(inside / max(area_ratio, 1e-9), 3),
        }

    windows = []
    for token in args.suggest_windows.split(","):
        if not token.strip():
            continue
        width, height = (int(value) for value in token.strip().lower().split("x"))
        windows.append(best_window(heat, (width, height)))

    label = args.label or video_path.stem
    print(f"══ {label} ══")
    print(f"  源: {video_path}  ({meta['fps']}fps / {meta['total_frames']} 帧 / 采样 {meta['sampled']} 帧)")
    print(f"  裁剪框: {crop if crop else '无（全画面）'}")
    print(f"  top25%={stats['top25']:.1%}  top10%={stats['top10']:.1%}"
          f"  质心={tuple(stats['centroid'])}  扩散半径={stats['spread_cells']} 格")
    if captured:
        print(f"  相对全画面: 保留面积 {captured['area_ratio']:.1%}"
              f" / 保留运动能量 {captured['captured_energy']:.1%}"
              f" / 剔除 {captured['discarded_energy']:.1%}"
              f" / 单位面积能量浓度 ×{captured['density_gain']}")
    print("  运动热图（16×16，行=y 上→下，列=x 左→右，0-9 为相对强度）:")
    for row in render_heat(heat):
        print(f"    {row}")
    print("  各尺寸滑窗的最优裁剪框（按能量捕获率）:")
    for item in windows:
        print(f"    {item['window_cells'][0]}x{item['window_cells'][1]} 格"
              f"（面积 {item['area_ratio']:.1%}）→ 捕获 {item['captured_energy']:.1%}"
              f"  crop={','.join(str(v) for v in item['crop'])}")

    payload = {
        "label": label,
        "video": str(video_path),
        "crop": list(crop) if crop else None,
        "meta": meta,
        "concentration": stats,
        "relative_to_full_frame": captured,
        "heat": [[round(float(value), 6) for value in row] for row in heat],
        "heat_ascii": render_heat(heat),
        "best_windows": windows,
    }
    if args.output:
        output = (REPO_ROOT / args.output) if not Path(args.output).is_absolute() else Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"  已写入: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
