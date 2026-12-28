"""固定姿态成品复检：同帧核对定位特征及两侧贴片，结果仅用于旁路。"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import cv2
import numpy as np

REGIONS = ("anchor", "left", "right")
OFFSETS = (0.6, 0.4, 0.2)


def prepack_times(cycle: dict) -> list[float]:
    if not cycle["tray"]:
        return []
    end = cycle["tray"]["start"]
    packed = cycle["manual"]["packed_sec"]
    if packed is not None:
        end = min(end, packed)
    start = max([cycle["start"], *(event["end"] for event in cycle["patch"])])
    # 向下取到 10 Hz 的采样点，绝不使用装盘后的帧。
    times = [math.floor((end - offset) * 10 + 1e-7) / 10 for offset in OFFSETS]
    return [sec for sec in times if sec > start]


def _region(image: np.ndarray, box: list[int]) -> np.ndarray:
    x, y, x2, y2 = box
    return image[y:y2, x:x2]


class FinalStandard:
    def __init__(self, config: dict, image: np.ndarray) -> None:
        self.revision = config["revision"]
        if not isinstance(self.revision, str) or not self.revision.strip():
            raise ValueError("需要成品标准版本")
        self.min_corr = config["min_correlation"]
        self.max_diff = config["max_mean_difference"]
        for value, lower, upper in ((self.min_corr, 0.8, 1), (self.max_diff, 0, 30)):
            if type(value) not in (int, float) or not lower <= value <= upper:
                raise ValueError("成品标准阈值越界")
        self.boxes = config["regions"]
        self.reference = {}
        for key in REGIONS:
            box = self.boxes[key]
            if not isinstance(box, list) or len(box) != 4 or any(type(v) is not int for v in box):
                raise ValueError("复检区域必须为四个整数像素坐标")
            x, y, x2, y2 = box
            if not (0 <= x < x2 <= image.shape[1] and 0 <= y < y2 <= image.shape[0] and x2 - x >= 12 and y2 - y >= 12):
                raise ValueError("复检区域越界或过小")
            for other in self.reference:
                a, b, c, d = self.boxes[other]
                if max(a, x) < min(c, x2) and max(b, y) < min(d, y2):
                    raise ValueError("定位、左侧、右侧区域不能重叠")
            ref = _region(image, box)
            if ref.std() < 10:
                raise ValueError("成品标准区域缺乏对比度")
            self.reference[key] = ref

    @classmethod
    def load(cls, path: Path, size: list[int]) -> FinalStandard:
        config = json.loads(path.read_text(encoding="utf-8"))
        # 只允许同目录下固定名称的冻结标准图，不从视频自动学习合格样本。
        data = path.with_name("finished.png").read_bytes()
        if hashlib.sha256(data).hexdigest() != config["image_sha256"]:
            raise ValueError("成品标准图指纹不匹配")
        image = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
        if image is None or list(image.shape[::-1]) != size:
            raise ValueError("成品图方向或尺寸与录像不一致")
        return cls(config, image)

    def compare(self, frame: np.ndarray) -> dict:
        # 固定工装坐标：不能分别移动左右窗口去追随贴偏的物料。
        scores = {}
        for key, ref in self.reference.items():
            current = _region(frame, self.boxes[key])
            corr = float(cv2.matchTemplate(current, ref, cv2.TM_CCOEFF_NORMED)[0, 0])
            diff = cv2.mean(cv2.absdiff(current, ref))[0]
            scores[key] = {
                "correlation": round(corr, 4),
                "mean_difference": round(diff, 3),
                "consistent": corr >= self.min_corr and diff <= self.max_diff,
            }
        return scores


def final_check(cycle: dict, samples: list[dict], standard: FinalStandard | None) -> dict:
    reasons = []
    if standard is None:
        reasons.append("缺少已确认的成品标准图和左右判定区域")
    times = prepack_times(cycle)
    if len(times) != len(OFFSETS) or [s["sec"] for s in samples] != times:
        reasons.append("装盘前连续复检证据不足")
    if standard:
        for key in REGIONS:
            if not all(s["scores"][key]["consistent"] for s in samples):
                reasons.append(f"{key} 区域与标准不一致，需排除遮挡、姿态变化或贴附异常")
    return {"result": "REVIEW" if reasons else "MATCH", "reasons": reasons, "samples": samples}
