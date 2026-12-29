"""单件旁路视频回放。配置旁的 .shadow.json 提供独立运行身份和模型。"""

import argparse
import json
import sys
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "packages/edge"), str(ROOT / "packages")]

import cv2  # noqa: E402
from loguru import logger  # noqa: E402
from src.engine.workflow_runner import load_runner  # noqa: E402


def write_frames(video: Path, indices: list[int], directory: Path) -> dict:
    pending = set(indices)
    cap = cv2.VideoCapture(str(video.resolve()))
    paths = {}
    try:
        index = 0
        while pending:
            ok, frame = cap.read()
            if not ok:
                raise ValueError("无法回查原帧")
            if index in pending:
                name = f"frame-{index:08d}.png"
                if not cv2.imwrite(str(directory / name), frame):
                    raise OSError("证据图保存失败")
                paths[index] = name
                pending.remove(index)
            index += 1
    finally:
        cap.release()
    return paths


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--station", required=True)
    parser.add_argument("--video", required=True, type=Path)
    parser.add_argument("--device-events", type=Path)
    parser.add_argument("--output", type=Path, default=Path("shadow-" + uuid4().hex))
    args = parser.parse_args()
    try:
        if args.output.exists():
            raise FileExistsError("输出目录已存在")
        runner = load_runner(args.config, args.station)
        if args.device_events:
            events = json.loads(args.device_events.read_text())
            for event in events:
                runner.device(event)
        report = runner.video(args.video)
        args.output.mkdir(parents=True, exist_ok=False)
        report["screenshots"] = write_frames(
            args.video, report["key_frames"], args.output
        )
        (args.output / "report.json").write_text(
            json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2)
        )
        logger.info(
            "{} 帧 {} 结果 {} release_allowed=false SHA256 {}",
            args.output,
            len(runner.frames),
            report["result"],
            report["video_sha256"],
        )
        return 0
    except Exception as exc:
        logger.error("旁路输入或回放失败: {}", exc)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
