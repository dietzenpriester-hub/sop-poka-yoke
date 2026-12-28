"""眼镜双侧贴附的离线证据规则。输出仅供复核，不产生工单、设备或放行事件。"""

from __future__ import annotations

import math


def group_hits(hits: list[dict], *, max_gap_sec: float, min_hits: int) -> list[dict]:
    """一次持续动作只留一个峰值，采样点不能重复计数。"""
    clusters: list[list[dict]] = []
    for hit in hits:
        gap = hit["sec"] - clusters[-1][-1]["sec"] if clusters else math.inf
        if gap <= 0:
            raise ValueError("帧时间必须严格递增")
        if gap > max_gap_sec + 1e-6:
            clusters.append([])
        clusters[-1].append(hit)
    events = []
    for group in clusters:
        if len(group) < min_hits:
            continue
        peak = max(group, key=lambda row: row["score"])
        events.append({
            "start": group[0]["sec"], "end": group[-1]["sec"], "hits": len(group),
            "peak_sec": peak["sec"], "score": round(peak["score"], 4), "box": peak["box"],
        })
    return events


def segment(events: dict, duration: float) -> list[dict]:
    """只用托盘信号划分候选周期，避免用是否有扫码来决定是否保留该周期。"""
    start = 0.0
    windows = []
    for tray in [*events["tray"], None]:
        end = tray["end"] if tray else duration
        if end <= start:
            continue
        local = {key: [e for e in events[key] if start <= e["peak_sec"] < end]
                 for key in ("patch", "scanner")}
        if tray is None and windows and not any(local.values()):
            break
        windows.append({"id": f"C{len(windows) + 1:02}", "start": start, "end": end, "tray": tray, **local})
        start = end
    return windows


def blank_review(window: dict) -> dict:
    return {
        "id": window["id"], "start": window["start"], "end": window["end"], "reviewer": "",
        "packed_sec": None,
        "sides": [
            {"side": side, "count": None, "in_position": None, "observed_sec": None}
            for side in ("left", "right")
        ],
    }


def _in_window(value: object, window: dict) -> bool:
    return (type(value) in (float, int) and math.isfinite(value)
            and window["start"] <= value < window["end"])


def assess(window: dict, review: dict | None = None) -> dict:
    """侧别按产品定义，绝不按画面左右、夹取次数或时间顺序补齐。"""
    warnings, defects = [], []
    if not window["tray"]:
        warnings.append("未定位到装盘边界，可能是残段")
    if len(window["patch"]) < 2:
        warnings.append("小片动作候选不足两段，复核漏工序或遮挡")
    elif len(window["patch"]) > 2:
        warnings.append("小片动作候选超过两段，复核重复动作、返工或周期边界")
    if window["tray"] and any(e["end"] >= window["tray"]["start"] for e in window["patch"]):
        warnings.append("小片动作与托盘时段重叠，核对装盘顺序")
    scan = "candidate_only" if window["scanner"] else "not_observed"
    if not window["scanner"]:
        warnings.append("未定位到扫码动作，扫码规则尚未确认")
    sides = {"left": "unknown", "right": "unknown"}
    if review is not None:
        if any(review.get(k) != window[k] for k in ("id", "start", "end")):
            raise ValueError("复核记录不属于本周期")
        rows = review.get("sides")
        if not isinstance(rows, list) or len(rows) != 2 or any(not isinstance(r, dict) for r in rows):
            raise ValueError("每周期需提供两个侧别栏位，未知时留空")
        if {row.get("side") for row in rows} != set(sides):
            raise ValueError("左右侧各记录一次，重复同一侧不能补齐另一侧")
        reviewer = review.get("reviewer")
        packed = review.get("packed_sec")
        if packed is not None and not _in_window(packed, window):
            raise ValueError("人工装盘时间不在本周期")
        if not isinstance(reviewer, str) or not reviewer.strip():
            if review != blank_review(window):
                raise ValueError("填写证据后须注明复核人员代号")
        else:
            if packed is None:
                warnings.append("装盘时刻待核对，不能确认工序先后")
            for row in rows:
                side, count = row["side"], row.get("count")
                label = "左侧" if side == "left" else "右侧"
                at, placed = row.get("observed_sec"), row.get("in_position")
                if count is None and placed is None and at is None:
                    continue
                if type(count) is not int or count < 0 or not _in_window(at, window):
                    raise ValueError(f"{label}需要非负整数数量和本周期证据时间")
                if placed is not None and type(placed) is not bool:
                    raise ValueError("到位状态只能填写布尔值或 null")
                if count == 0 and placed is True:
                    raise ValueError("零片与已到位矛盾")
                if count != 1:
                    defects.append(f"{label}漏贴" if not count else f"{label}多贴：{count} 片")
                    sides[side] = "wrong_count"
                elif placed is False:
                    defects.append(f"{label}贴附未到位")
                    sides[side] = "misplaced"
                elif placed is True:
                    if packed is not None and at < packed:
                        sides[side] = "verified"
                    else:
                        warnings.append(f"{label}缺少装盘前的到位证据")
    for side, label in (("left", "左侧"), ("right", "右侧")):
        if sides[side] == "unknown":
            warnings.append(f"{label}一片且到位待确认")
    return {
        "placement": "NG" if defects else ("REVIEW" if "unknown" in sides.values() else "verified_by_reviewer"),
        "sides": sides, "scan_action": scan, "scan_success": None,
        "warnings": warnings, "defects": defects, "disposition": "NG" if defects else "REVIEW",
    }


def build_report(windows: list[dict], identity: dict, review: dict | None = None) -> tuple[dict, dict]:
    """人工结果须绑定同一视频、标定和全部周期；不接受只挑部分周期的复核表。"""
    template = {**identity, "cycles": [blank_review(w) for w in windows]}
    if review is None:
        review = template
    if (not isinstance(review, dict) or any(review.get(k) != v for k, v in identity.items())
            or not isinstance(review.get("cycles"), list) or len(review["cycles"]) != len(windows)):
        raise ValueError("复核视频、标定或周期数量不匹配")
    cycles = [{**window, "assessment": assess(window, row), "manual": row}
              for window, row in zip(windows, review["cycles"], strict=True)]
    return template, {**identity, "mode": "offline_shadow", "release_allowed": False, "cycles": cycles}
