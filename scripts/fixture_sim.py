"""只用于联通性测试的合成轨迹与语义应答，不接收现场文件。"""

import base64
import json
from pathlib import Path

import cv2
import numpy as np


def frame(x: int) -> np.ndarray:
    image = np.full((180, 240, 3), 100, np.uint8)
    cv2.rectangle(image, (x - 15, 70), (x + 15, 110), (130, 200, 50), -1)
    return image


def template() -> dict:
    path = Path(__file__).resolve().parents[1] / "eval/fixture_pilot.example.json"
    snapshot = json.loads(path.read_text(encoding="utf-8"))["template"]
    snapshot["release_policy"]["pilot"]["reference_b64"] = base64.b64encode(
        cv2.imencode(".png", frame(200))[1]
    ).decode()
    return snapshot


class Detector:
    def detect(self, image: np.ndarray) -> list:
        from src.inference.yolo_detector import Detection

        x = int(np.where(image[90, :, 1] == 200)[0].mean())
        return [Detection(0, "cup", .99, (x - 20, 70, x + 20, 110), (x, 90))]


class Semantic:
    def classify_action(self, frames: list, context: dict) -> dict:
        return {"matches_expected": True, "confidence": 0.99}


def frames() -> list:
    xs = [40] * 5 + list(range(40, 120, 10)) + [120] * 10 + list(range(120, 200, 10)) + [200] * 10
    return [(i / 10, frame(x)) for i, x in enumerate(xs)]
