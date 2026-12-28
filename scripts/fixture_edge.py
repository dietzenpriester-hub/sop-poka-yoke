"""通过标准输入接收一条隔离指令；不接收人工真值，不使用生产网络与设备。"""

import json
import sys
from pathlib import Path

from pilot_baseline import ROOT, sha

sys.path.insert(0, str(ROOT / "packages/edge"))
from src.engine.fixture_replay import FixtureReplay  # noqa: E402
from src.inference.vlm_recognizer import VLMClient  # noqa: E402
from src.inference.yolox_onnx import YOLOXONNXDetector  # noqa: E402


def run(request: dict) -> dict:
    trial = FixtureReplay(request["command"], request["station"])
    trial.start(request["scan"])
    if request["mode"] == "simulation":
        from fixture_sim import Detector, Semantic, frames

        return trial.run(frames(), Detector(), Semantic())
    if request["mode"] != "offline_video":
        raise ValueError("未知的试点运行模式")
    from eval_reference_blind import sample_replay_frames, probe_source

    path = Path(request["path"])
    model = ROOT / "models/yolo/yolox_tiny.onnx"
    if not path.is_file() or sha(path) != request["sha256"] or sha(model) != request["detector_sha256"]:
        raise ValueError("录像或模型指纹不符")
    probed = probe_source(path)
    if isinstance(probed, str):
        raise ValueError(probed)
    samples = sample_replay_frames(path)
    detector = YOLOXONNXDetector(model, conf_threshold=0.10)
    if request.get("local_vlm") is True:
        with VLMClient(base_url="http://127.0.0.1:11434", model=request["vlm_model"]) as vlm:
            result = trial.run(samples, detector, vlm)
    else:
        result = trial.run(samples, detector, None)
    return {**result, "duration": probed[2]}


if __name__ == "__main__":
    print(json.dumps(run(json.load(sys.stdin)), ensure_ascii=False, allow_nan=False))
