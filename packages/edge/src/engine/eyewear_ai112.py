"""RS64211201PZ01 工序 9 MP：只核对本地证据，不发起绑定、过站或放行。"""

from collections import Counter

from .eyewear_receipts import order_template, valid_code, validate_capture

RULE = "ai112_pair_and_bind_mp"
SOP = {"document": "RS64211201PZ01", "operation": 9, "version": "MP", "material": "E16090964"}

# 第 6 项仅示意二维码位置。数字是工艺顺序，同组不额外规定左右或撕膜先后。
CHECKS = (
    ("protection", 0, "作业防护", "双手大、食、中指套及静电手环；塑料镊子完好"),
    ("upstream", 1, "上工序检查", "确认前道装配到位"),
    ("tape", 2, "左右 FPC 贴胶", "E16090964 各一片，沿白线向上贴正贴平，无起翘、褶皱、折叠、破损或偏位"),
    ("first_check", 3, "贴后自检", "镜框主 FPC、摄像头 FPC 无破损、撕裂"),
    ("connector", 4, "摄像头排扣", "对准后扣合，不强扣，无变形、压塌或未扣好"),
    ("route", 5, "整理排线", "图示 FPC 理顺放入镜框"),
    ("frame_liner", 6, "镜框主 FPC", "背胶废料已撕除"),
    ("camera_liner", 6, "摄像头主 FPC", "背胶废料已撕除"),
    ("align", 7, "对位贴合", "摄像头主 FPC 对准贴至镜框主 FPC"),
    ("groove", 8, "贴入定位槽", "组合后的 FPC 贴入镜框对应定位槽"),
    ("final_check", 9, "贴合后自检", "复查两处 FPC，无破损、撕裂"),
)


def binding_template(report: dict) -> dict:
    template = order_template(report)
    template.update(station_id=report["config"]["station"], scan_rule=RULE, tolerance_ms=0, sop=SOP)
    for row in template["cycles"]:
        row["camera_sn"] = ""
    return template


def _problem(report: dict, orders: dict, capture: dict) -> str | None:
    if orders.get("sop") != SOP or orders.get("scan_rule") != RULE:
        return "工序 9 MP 要求流水码、摄像头码和过站回执，不能使用旧版单码表"
    if orders.get("station_id") != report["config"]["station"]:
        return "工位与报告不符"
    issue = validate_capture(report, orders, capture, rule=RULE)
    if issue:
        return issue
    rows = orders["cycles"]
    codes = [row.get(key) for row in rows for key in ("work_order_sn", "camera_sn")]
    if not all(valid_code(v) for v in codes) or len(set(codes)) != len(codes):
        return "预期流水码和摄像头码须独立提供，不能空缺或复用"
    if orders["tolerance_ms"] != 0:
        return "双码按同步周期归属，不能扩大时间窗口"
    bindings = capture.get("bindings", [])
    if not isinstance(bindings, list):
        return "绑定回执格式错误"
    seen = set()
    previous = orders["video_start_ms"] - 1
    for ack in bindings:
        if not isinstance(ack, dict) or not all(
            valid_code(ack.get(k)) for k in ("binding_id", "work_order_sn", "camera_sn", "run_id")
        ):
            return "缺少绑定流水号、运行编号或双码"
        if (
            ack["binding_id"] in seen
            or type(ack.get("at_ms")) is not int
            or not previous < ack["at_ms"] <= capture["end_ms"]
            or type(ack.get("workorder_id")) is not int
            or ack.get("result") not in ("SUCCESS", "FAILED")
        ):
            return "绑定回执重复、乱序或状态无效"
        previous = ack["at_ms"]
        seen.add(ack["binding_id"])
        sec = (previous - orders["video_start_ms"]) / 1000
        if not any(
            r["start"] <= sec < r["end"] and r["run_id"] == ack["run_id"] and r["workorder_id"] == ack["workorder_id"]
            for r in rows
        ):
            return "绑定回执跨件或工单身份冲突"
    return None


def reconcile_pair(report: dict, orders: dict | None, capture: dict | None) -> None:
    """扫码枪一次进入画面可以连续读两个码。以实际读码和独立过站记录为准。"""
    report["release_allowed"] = False
    problem = "缺少双码工单、同步读码记录或绑定回执"
    if orders is not None and capture is not None:
        problem = _problem(report, orders, capture)
    if problem:
        for cycle in report["cycles"]:
            cycle["receipt"] = {"rule": RULE, "result": "REVIEW", "reason": problem}
        return
    assert orders is not None and capture is not None
    origin = orders["video_start_ms"]
    counts = Counter(event["sn"] for event in capture["events"])
    for cycle, order in zip(report["cycles"], orders["cycles"], strict=True):
        reads = [e for e in capture["events"] if cycle["start"] <= (e["at_ms"] - origin) / 1000 < cycle["end"]]
        acks = [a for a in capture.get("bindings", []) if a["run_id"] == order["run_id"]]
        actual = {e["sn"] for e in reads}
        expected = {order["work_order_sn"], order["camera_sn"]}
        receipt = {
            "rule": RULE,
            "result": "REVIEW",
            "sequences": [e["seq"] for e in reads],
            "product_seen": order["work_order_sn"] in actual,
            "camera_seen": order["camera_sn"] in actual,
        }
        cycle["receipt"] = receipt
        if reads:
            receipt["sec"] = (reads[0]["at_ms"] - origin) / 1000
        if len(acks) > 1:
            receipt["reason"] = "同一件存在多份过站回执"
        elif acks and acks[0]["result"] == "FAILED":
            receipt.update(result="MISMATCH", reason="绑定系统明确返回过站失败")
        elif acks and any(acks[0][k] != order[k] for k in ("work_order_sn", "camera_sn")):
            receipt.update(result="MISMATCH", reason="过站回执中的双码配对与工单不符")
        elif len(reads) != 2 or any(counts[e["sn"]] != 1 for e in reads):
            receipt["reason"] = "缺码、重扫或跨件复用，需复核两次独立读码"
        elif actual != expected:
            receipt.update(result="MISMATCH", reason="实读流水码或摄像头码与工单不符")
        elif not acks:
            receipt["reason"] = "两码已读，缺少绑定过站成功回执"
        elif acks[0]["at_ms"] <= reads[-1]["at_ms"]:
            receipt["reason"] = "不能证明过站回执晚于两次读码"
        else:
            receipt.update(result="MATCH", bound_sec=(acks[0]["at_ms"] - origin) / 1000)


def assess_steps(cycle: dict, evidence: dict) -> None:
    """原始视觉与回执结论不可用人工勾选覆盖。复核只追加到派生报告。"""
    if evidence.keys() - {row[0] for row in CHECKS}:
        raise ValueError("存在未知复核项")
    pending = list(cycle["automatic"]["pending"])
    defects = list(cycle["automatic"]["defects"])
    steps = []
    last_rank, last_sec = 0, -1.0
    group_max = -1.0
    missing = False
    installed = [s["installed_at"] for s in cycle["sides"].values() if s["installed_at"] is not None]
    for key, rank, title, detail in CHECKS:
        entry = evidence.get(key)
        step = {"key": key, "title": title, "detail": detail, "status": "REVIEW", "sec": None}
        steps.append(step)
        if not entry:
            missing = True
            continue
        sec = entry["sec"]
        if entry["status"] not in ("OK", "NG"):
            raise ValueError("复核结论无效")
        if type(sec) not in (int, float) or not cycle["start"] <= sec < cycle["end"]:
            raise ValueError(f"{title}的证据时间不在本件内")
        step.update(sec=sec, status=entry["status"])
        if entry["status"] == "NG":
            defects.append(f"人工复核不符：{title}")
        if not rank:
            continue
        if rank != last_rank:
            last_sec, last_rank = group_max, rank
        if sec <= last_sec:
            pending.append(f"{title}：工序顺序冲突或证据时间无法区分")
        group_max = max(group_max, sec)
        if key == "upstream" and installed and sec >= min(installed):
            pending.append("前道检查不早于贴胶到位")
        if key == "tape" and installed and sec < max(installed):
            pending.append("贴胶完成时间早于视觉到位证据")
    if missing:
        pending.append("尚有人工复核项缺少结论或本件证据时间")
    scan = cycle["receipt"].get("sec")
    if scan is not None and group_max >= scan:
        pending.append("无法证明完成贴合自检后再读双码")
    if cycle["receipt"].get("rule") != RULE or cycle["receipt"]["result"] != "MATCH":
        if not pending and not defects:
            pending.append("缺少双码绑定过站证据")
    cycle.update(
        steps=steps,
        pending=pending,
        defects=defects,
        release_allowed=False,
        result="NG" if defects else "REVIEW" if pending else "MATCH",
    )
