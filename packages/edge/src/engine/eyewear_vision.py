"""固定工位旁路：保留原分辨率局部特征和时间，不依赖通用物体检测或语言模型。"""

from collections.abc import Iterator
from pathlib import Path

import cv2
import numpy as np

from .eyewear_review import group_hits, segment


def crop(image: np.ndarray, box: list[int]) -> np.ndarray:
    x1, y1, x2, y2 = box
    return image[y1:y2, x1:x2]


def frames(path: Path, config: dict, step: int) -> Iterator[tuple[int, np.ndarray, int]]:
    cap = cv2.VideoCapture(str(path))
    try:
        if not cap.isOpened() or abs(cap.get(cv2.CAP_PROP_FPS) - config["fps"]) > 0.001:
            raise ValueError("仅支持与参考片一致的恒定帧率")
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        if total < 1:
            raise ValueError("无有效帧")
        for i in range(total):
            if not cap.grab():
                raise ValueError(f"视频解码中断：第 {i} 帧")
            if i % step:
                continue
            ok, image = cap.retrieve()
            if not ok or list(image.shape[1::-1]) != config["frame_size"]:
                raise ValueError("画面尺寸或方向与标定不一致")
            yield i, image, total
    finally:
        cap.release()


def get_templates(reference: Path, config: dict) -> dict:
    targets = [(key, ref) for key, opts in config["channels"].items() for ref in opts.get("references", [])]
    templates = {key: [] for key in config["channels"]}
    last = max(ref["frame"] for _, ref in targets)
    for i, image, _ in frames(reference, config, 1):
        for key, ref in targets:
            if i == ref["frame"]:
                templates[key].append(cv2.cvtColor(crop(image, ref["box"]), cv2.COLOR_BGR2GRAY))
        if i == last:
            break
    if sum(map(len, templates.values())) != len(targets):
        raise ValueError("标定帧不完整")
    return templates


def match(gray: np.ndarray, opts: dict, templates: list) -> tuple[float, list[int]]:
    area = crop(gray, opts["search"])
    if "dark_below" in opts:
        return float((area < opts["dark_below"]).mean()), opts["search"]
    best, box = -2.0, []
    for template in templates:
        _, score, _, (dx, dy) = cv2.minMaxLoc(cv2.matchTemplate(area, template, cv2.TM_CCOEFF_NORMED))
        if score > best:
            x, y = opts["search"][0] + dx, opts["search"][1] + dy
            h, w = template.shape
            box = [x, y, x + w, y + h]
            best = score
    return best, box


def patch_with_tool(region: np.ndarray, opts: dict) -> bool:
    # 小片居中、镊子在右，排除相似的深色镜架。不是左右安装到位判据。
    y, x = region.shape[0] // 2, region.shape[1] // 2
    center = region[y - 6:y + 6, x - 3:x + 3].mean()
    tool = region[y - 8:y + 1, -8:].mean()
    low, high = opts["center_gray_range"]
    return low <= center <= high and tool >= opts["tool_gray_min"]


def observe(video: Path, config: dict, templates: dict, *, on_frame=None) -> tuple[list[dict], float]:
    channels = config["channels"]
    hits: dict[str, list] = {k: [] for k in channels}
    for i, image, total in frames(video, config, config["sample_every"]):
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        if on_frame:
            on_frame(i, gray, total)
        for key, opts in channels.items():
            score, box = match(gray, opts, templates[key])
            if score < opts["min_score"]:
                continue
            if key == "patch" and not patch_with_tool(crop(gray, box), opts):
                continue
            hits[key].append({"sec": i / config["fps"], "score": score, "box": box})
    events = {
        key: group_hits(hits[key], max_gap_sec=opts["max_gap_sec"], min_hits=opts["min_hits"])
        for key, opts in channels.items()
    }
    duration = total / config["fps"]
    return segment(events, duration), duration
