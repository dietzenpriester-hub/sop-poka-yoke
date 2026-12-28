"""生成取景对照视频，用于判定「机位/取景是否为判定质量的根因」。

产出两个变体，供 ``validate_sop_pipeline.py`` 各跑一次做控制变量对比：

- ``*_full30.mp4``  —— 全画面，仅降帧率与分辨率。用于剥离「帧率/分辨率」这一混淆变量。
- ``*_crop30.mp4``  —— 裁剪到作业区，帧率与 full30 相同。两者只差取景。

降帧率用整数抽帧（如 120fps 每 4 帧取 1 得 30fps），保证两个变体与原视频的
采样时刻基本重合，不会因重采样引入额外偏差。

注意：手机竖屏素材带 rotation 元数据，OpenCV 读出的是旋转后的帧
（如 ffprobe 报 3840×2160，实际读到 2160×3840）。裁剪框按 OpenCV 读到的方向定义，
与后续算法链路保持同一坐标系。

用法::

    packages/edge/.venv/bin/python scripts/make_framing_variants.py \\
        --video /path/to/IMG_9821.MOV --outdir /tmp
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import cv2

# 作业区裁剪框（归一化 x1,y1,x2,y2），按 OpenCV 读到的帧方向定义。
# 默认值对应 IMG_9821：覆盖托盘、眼镜与手部操作区，
# 排除 MES 显示器、邻近工位与下方大面积无尘服。
DEFAULT_CROP = (0.30, 0.33, 1.00, 0.70)
TARGET_FPS = 30.0


def main() -> int:
    parser = argparse.ArgumentParser(description="生成取景对照视频")
    parser.add_argument("--video", required=True)
    parser.add_argument("--outdir", default="/tmp")
    parser.add_argument("--prefix", default="img9821")
    parser.add_argument(
        "--crop", default=",".join(str(v) for v in DEFAULT_CROP),
        help="作业区裁剪框，归一化 x1,y1,x2,y2",
    )
    parser.add_argument("--target-fps", type=float, default=TARGET_FPS)
    args = parser.parse_args()

    video_path = Path(args.video).expanduser().resolve()
    if not video_path.exists():
        print(f"视频不存在: {video_path}", file=sys.stderr)
        return 1

    try:
        crop = tuple(float(v) for v in args.crop.split(","))
        if len(crop) != 4 or not (0 <= crop[0] < crop[2] <= 1 and 0 <= crop[1] < crop[3] <= 1):
            raise ValueError
    except ValueError:
        print("--crop 需要形如 0.30,0.33,1.00,0.70 的归一化坐标", file=sys.stderr)
        return 1

    capture = cv2.VideoCapture(str(video_path))
    if not capture.isOpened():
        print(f"无法打开视频: {video_path}", file=sys.stderr)
        return 1

    source_fps = capture.get(cv2.CAP_PROP_FPS) or 30.0
    total = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
    ok, first = capture.read()
    if not ok:
        print("无法读取首帧", file=sys.stderr)
        capture.release()
        return 1
    height, width = first.shape[:2]
    capture.set(cv2.CAP_PROP_POS_FRAMES, 0)

    stride = max(1, round(source_fps / args.target_fps))
    out_fps = source_fps / stride
    x1, y1, x2, y2 = (
        int(crop[0] * width), int(crop[1] * height),
        int(crop[2] * width), int(crop[3] * height),
    )

    print(f"源视频: {width}x{height} @ {source_fps:.1f}fps, {total} 帧")
    print(f"抽帧步长 {stride} → 输出 {out_fps:.1f}fps")
    print(f"裁剪框: x[{x1}:{x2}] y[{y1}:{y2}] = {x2 - x1}x{y2 - y1}"
          f"（占原画面 {((x2 - x1) * (y2 - y1)) / (width * height):.1%}）")

    outdir = Path(args.outdir).expanduser().resolve()
    outdir.mkdir(parents=True, exist_ok=True)
    full_path = outdir / f"{args.prefix}_full30.mp4"
    crop_path = outdir / f"{args.prefix}_crop30.mp4"

    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    full_writer = cv2.VideoWriter(str(full_path), fourcc, out_fps, (width // 2, height // 2))
    crop_writer = cv2.VideoWriter(str(crop_path), fourcc, out_fps, (x2 - x1, y2 - y1))

    index = 0
    written = 0
    started = time.perf_counter()
    try:
        while True:
            ok, frame = capture.read()
            if not ok:
                break
            if index % stride == 0:
                full_writer.write(
                    cv2.resize(frame, (width // 2, height // 2), interpolation=cv2.INTER_AREA)
                )
                crop_writer.write(frame[y1:y2, x1:x2])
                written += 1
            index += 1
    finally:
        capture.release()
        full_writer.release()
        crop_writer.release()

    print(f"已写出 {written} 帧，耗时 {time.perf_counter() - started:.0f}s")
    print(f"  全画面对照组: {full_path}")
    print(f"  作业区裁剪组: {crop_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
