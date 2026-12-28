"""离线扫码核对。读码回执不是 MES 过站回执，也不产生放行信号。"""

from __future__ import annotations

from collections import Counter

from .run_admission import admit_run


def order_template(report: dict) -> dict:
    return {
        "video_sha256": report["video_sha256"],
        "profile_sha256": report["profile_sha256"],
        "standard_sha256": report["standard_sha256"],
        "station_id": "",
        "scanner_id": "",
        "session_id": "",
        "video_start_ms": None,
        "clock_sync_confirmed": False,
        "scan_rule": None,
        "tolerance_ms": None,
        "cycles": [
            {**{k: c[k] for k in ("id", "start", "end")}, "run_id": "", "workorder_id": None, "work_order_sn": ""}
            for c in report["cycles"]
        ],
    }


def valid_code(value: object) -> bool:
    return isinstance(value, str) and bool(value) and value.isprintable() and value == value.strip()


def validate_capture(report: dict, orders: dict, capture: dict, *, rule: str) -> str | None:
    if any(orders.get(k) != report[k] for k in ("video_sha256", "profile_sha256", "standard_sha256")):
        return "视频、标定或成品标准版本不匹配"
    if any(not valid_code(orders.get(k)) or orders[k] != capture.get(k) for k in ("station_id", "scanner_id", "session_id")):
        return "工位、扫码设备或采集会话不匹配"
    if orders.get("scan_rule") != rule or orders.get("clock_sync_confirmed") is not True:
        return "未确认扫码业务规则或录像与设备时钟同步"
    tolerance = orders.get("tolerance_ms")
    if type(tolerance) is not int or not 0 <= tolerance <= 2000:
        return "扫码时间容差无效"
    start, first, last = orders.get("video_start_ms"), capture.get("start_ms"), capture.get("end_ms")
    if (
        any(type(t) is not int or t <= 0 for t in (start, first, last))
        or first > start
        or last < start + report["duration_sec"] * 1000
    ):
        return "回执采集没有覆盖完整录像"
    rows = orders.get("cycles")
    if not isinstance(rows, list) or len(rows) != len(report["cycles"]):
        return "工单与周期数量不符"
    for c, row in zip(report["cycles"], rows, strict=True):
        if not isinstance(row, dict) or any(c[k] != row.get(k) for k in ("id", "start", "end")):
            return "工单与周期边界不符"
        if not valid_code(row.get("work_order_sn")) or not valid_code(row.get("run_id")):
            return "缺少独立的工单 SN 或运行编号"
        try:
            admit_run(row, require_scan=False, scanned_code="")
        except ValueError:
            return "工单身份无效"
    if any(len({row[key] for row in rows}) != len(rows) for key in ("run_id", "work_order_sn")):
        return "多个周期复用运行编号或工单 SN"
    events = capture.get("events")
    if not isinstance(events, list):
        return "缺少设备读码记录"
    previous = first - 1
    for seq, event in enumerate(events, 1):
        if (
            not isinstance(event, dict)
            or type(event.get("seq")) is not int
            or event["seq"] != seq
            or type(event.get("at_ms")) is not int
            or not previous < event["at_ms"] <= last
            or not valid_code(event.get("sn"))
        ):
            return "设备回执缺号、重复、乱序或格式异常"
        previous = event["at_ms"]
        if not start <= previous < start + report["cycles"][-1]["end"] * 1000:
            return "存在无法绑定到录像周期的扫码回执"
    return None


def _receipt(cycle: dict, order: dict, events: list[dict], orders: dict, counts: Counter) -> dict:
    origin = orders["video_start_ms"]
    selected = [e for e in events if cycle["start"] <= (e["at_ms"] - origin) / 1000 < cycle["end"]]
    result = {"result": "REVIEW", "sequences": [e["seq"] for e in selected], "workorder_id": order["workorder_id"]}
    if len(selected) != 1:
        return {**result, "reason": "周期内无读码回执" if not selected else "周期内存在多次读码"}
    event = selected[0]
    if counts[event["sn"]] > 1:
        return {**result, "reason": "同一读码在多个事件中出现"}
    if len(cycle["scanner"]) != 1 or not cycle["tray"]:
        return {**result, "reason": "缺少唯一扫码动作或装盘边界"}
    action = cycle["scanner"][0]
    at = event["at_ms"] - origin
    result["sec"] = at / 1000
    tolerance = orders["tolerance_ms"]
    cutoff = cycle["tray"]["start"]
    packed = cycle["manual"]["packed_sec"]
    if packed is not None:
        cutoff = min(packed, cutoff)
    if (
        action["start"] < cycle["start"]
        or action["end"] >= cutoff
        or at >= cutoff * 1000
        or not action["start"] * 1000 - tolerance <= at <= action["end"] * 1000 + tolerance
    ):
        return {**result, "reason": "读码时刻与扫码动作或装盘边界不符"}
    try:
        admit_run(order, require_scan=True, scanned_code=event["sn"])
    except ValueError:
        return {**result, "result": "MISMATCH", "reason": "读码与工单 SN 不一致"}
    return {**result, "result": "MATCH"}


def reconcile(report: dict, orders: dict | None, capture: dict | None) -> None:
    """即使证据齐全也只是旁路 PASS，永远不改变生产联锁。"""
    report["release_allowed"] = False
    problem = "缺少工单绑定或同步设备回执"
    if isinstance(orders, dict) and isinstance(capture, dict):
        problem = validate_capture(report, orders, capture, rule="one_sn_before_pack")
    counts = Counter(e["sn"] for e in capture["events"]) if not problem else Counter()
    for index, cycle in enumerate(report["cycles"]):
        receipt = (
            {"result": "REVIEW", "reason": problem}
            if problem
            else _receipt(cycle, orders["cycles"][index], capture["events"], orders, counts)
        )
        cycle["receipt"] = receipt
        assessment = cycle["assessment"]
        assessment["scan_success"] = True if receipt["result"] == "MATCH" else None
        assessment["warnings"].extend(cycle["final_check"]["reasons"])
        if report.get("same_as_reference", True):
            assessment["warnings"].append("标定片不能作为独立通过样本")
        if cycle["tray"] and any(
            side["observed_sec"] is not None and side["observed_sec"] >= cycle["tray"]["start"]
            for side in cycle["manual"]["sides"]
        ):
            assessment["warnings"].append("人工到位证据不早于托盘移入，需复核")
        if receipt["result"] == "MISMATCH":
            assessment["defects"].append(receipt["reason"])
        elif receipt["result"] == "REVIEW":
            assessment["warnings"].append(receipt["reason"])
        if assessment["defects"]:
            assessment["disposition"] = "NG"
        elif (
            not assessment["warnings"]
            and assessment["placement"] == "verified_by_reviewer"
            and cycle["final_check"]["result"] == "MATCH"
            and receipt["result"] == "MATCH"
        ):
            assessment["disposition"] = "PASS"
        else:
            assessment["disposition"] = "REVIEW"
