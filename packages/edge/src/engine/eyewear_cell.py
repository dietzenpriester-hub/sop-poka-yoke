"""单件旁路状态机。动作、产品状态、读码回执三种证据相互独立，永不写设备。"""

from __future__ import annotations

from collections import deque

import numpy as np

from .eyewear_ai112 import RULE
from .eyewear_final import FinalStandard

SIDES = {"left": "左侧", "right": "右侧"}
FRAMES = 3


class SideDetector:
    """固定工装三类样本：未装、单片到位、可见多片。姿态/曝光不符或多解均为未知。"""

    def __init__(self, config: dict, images: dict[str, np.ndarray]):
        if not {"empty", "single"} <= images.keys():
            raise ValueError("必须成对提供未安装和单片到位标准图")
        self.models = {key: FinalStandard(config, image) for key, image in images.items()}
        for key, image in images.items():
            observed = self.classify(image)
            if not observed["anchor"] or any(observed[side] != key for side in SIDES):
                raise ValueError("标定样本无法区分，检查共同定位特征、左右区域和标准图姿态")

    def classify(self, frame: np.ndarray) -> dict:
        scores = {key: model.compare(frame) for key, model in self.models.items()}
        # 所有样本共享一个固定定位特征，不能移动左右框去追随贴偏的物料。
        anchor = all(s["anchor"]["consistent"] for s in scores.values())
        row = {"anchor": anchor}
        for side in SIDES:
            matches = [key for key, score in scores.items() if score[side]["consistent"]]
            row[side] = matches[0] if anchor and len(matches) == 1 else "unknown"
        return row


def inspect_cycle(
    cycle: dict, observations: list[dict], *, order: str, reference: bool, has_duplicate: bool,
) -> dict:
    """MP 在贴胶暴露时复核，不要求入槽后仍可见。旧版才以托盘移入为复检点。"""
    tray = cycle["tray"]
    receipt = cycle["receipt"]
    mp = receipt.get("rule") == RULE
    start, end = cycle["start"], cycle["end"]
    cutoff = receipt.get("sec", end) if mp else (tray["start"] if tray else end)
    if not start <= cutoff <= end:
        raise ValueError("无效的周期或读码时间")
    pending: list[str] = []
    defects: list[str] = []
    history: deque = deque(maxlen=FRAMES)
    transitions = {side: [] for side in SIDES}
    positioned = None
    previous = None
    interrupted = False
    visible_at = None
    for frame in observations:
        sec = frame["sec"]
        if not start <= sec < cutoff:
            continue
        if previous is not None and sec <= previous:
            raise ValueError("帧时间重复或乱序")
        gap = previous is not None and abs(sec - previous - 0.1) > 0.001
        previous = sec
        if gap or not frame["anchor"]:
            # 定位中断可能发生换件，不跨中断沿用此前的空位、安装或缺陷证据。
            interrupted |= positioned is not None
            visible_at = None
            positioned = None
            transitions = {side: [] for side in SIDES}
            history.clear()
            if not frame["anchor"]:
                continue
        history.append(frame)
        if len(history) != FRAMES:
            continue
        if positioned is None and all(row[s] == "empty" for row in history for s in SIDES):
            positioned = sec
        for side in SIDES:
            value = frame[side]
            if value not in {"empty", "single", "double"} or any(row[side] != value for row in history):
                continue
            events = transitions[side]
            if not events or events[-1]["state"] != value:
                events.append({"state": value, "sec": sec})
        if mp and visible_at is None and positioned is not None and all(
            row[s] == "single" for row in history for s in SIDES
        ):
            visible_at = sec
            # 保留首次共同可见时刻，继续监控后续脱落、叠贴、换件和定位丢失。

    if reference:
        pending.append("未证实为独立录像，不计入独立验证")
    if not observations:
        pending.append("未提供定位、左右区域及成对标准图")
    elif not has_duplicate:
        pending.append("缺少可见多片样本，不能排除重复安装")
    if interrupted:
        pending.append("定位或采样中断，无法证明前后为同一件")
    if positioned is None:
        pending.append("未确认本件双侧安装前状态")
    if not tray and not mp:
        pending.append("未见完整装盘边界")
    if len(cycle["patch"]) != 2:
        pending.append("贴胶动作候选不是两次，需检查遮挡、漏贴或返工")
    if any(not start <= e["start"] <= e["end"] < cutoff for e in cycle["patch"]):
        pending.append("贴胶候选越界或与后续工序重叠")
    if mp:
        if len(cycle["patch"]) == 2 and cycle["patch"][0]["end"] >= cycle["patch"][1]["start"]:
            pending.append("两次贴胶候选时段重叠")
        if len(cycle["patch"]) == 2 and visible_at is not None and visible_at < cycle["patch"][1]["start"]:
            pending.append("双侧到位早于第二次夹料，需检查返工或候选分段")
    elif len(cycle["scanner"]) != 1 or any(
        not start <= e["start"] <= e["end"] < cutoff for e in cycle["scanner"]
    ):
        pending.append("缺少本件唯一扫码候选或时间越界")
    elif len(cycle["patch"]) == 2:
        first, second = cycle["patch"]
        if (positioned is not None and first["start"] < positioned
                or first["end"] >= second["start"] or second["end"] >= cycle["scanner"][0]["start"]):
            pending.append("不能确认定位后依次完成两次小片操作再扫码")

    fresh = visible_at is not None if mp else bool(
        tray and len(history) == FRAMES and 0 < cutoff - history[-1]["sec"] <= 0.101
    )
    sides = {}
    for side, label in SIDES.items():
        events = transitions[side]
        sequence = [e["state"] for e in events]
        last = history[-1][side] if fresh else "unknown"
        if mp and fresh:
            # 理线入槽后可能看不见胶纸，只描述贴胶检查时的状态，不代替成品检查。
            last = "single" if sequence[-1:] == ["single"] else "unknown"
        elif not fresh or any(f[side] != last for f in history):
            last = "unknown"
        installed = None
        if sequence == ["empty", "single"] and positioned is not None and events[-1]["sec"] > positioned:
            installed = events[-1]["sec"]
        if "double" in sequence:
            defects.append(f"{label}匹配多片样本")
        if last == "empty" and positioned is not None:
            defects.append(f"{label}装盘前仍为空位")
        if sequence.count("single") > 1 or ("single" in sequence and "empty" in sequence[sequence.index("single"):]):
            pending.append(f"{label}出现返工或脱落，需复核")
        if installed is None or last != "single":
            pending.append(f"{label}缺少从空位到单片的变化或连续三帧证据")
        sides[side] = {"installed_at": installed, "final": last, "transitions": events}

    left, right = (sides[s]["installed_at"] for s in SIDES)
    if left is not None and right is not None:
        if (order == "left_first" and left >= right) or (order == "right_first" and right >= left):
            pending.append("安装顺序不符或无法区分先后")
        if not mp and cycle["scanner"] and max(left, right) >= cycle["scanner"][0]["start"]:
            pending.append("扫码不晚于双侧到位，无法证明顺序")
    if receipt["result"] == "MISMATCH":
        defects.append(receipt.get("reason") or "回执与工单条码不匹配")
    elif receipt["result"] != "MATCH":
        pending.append(receipt.get("reason") or "没有有效扫码回执")
    elif mp:
        if visible_at is None or not visible_at < receipt["sec"] < receipt["bound_sec"] < end:
            pending.append("无法证明贴胶、双码采集和绑定过站的顺序")
    elif left is None or right is None or not max(left, right) < receipt["sec"] < cutoff:
        pending.append("无法证明有效回执晚于双侧到位且早于装盘")
    return {
        "positioned_at": positioned, "sides": sides, "cutoff": tray["start"] if tray else None,
        "visible_at": visible_at,
        "final_match": fresh and all(s["final"] == "single" for s in sides.values()),
        "result": "NG" if defects else ("REVIEW" if pending or mp else "MATCH"),
        "defects": defects, "pending": pending, "release_allowed": False,
    }
