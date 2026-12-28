"""设备回执的隔离判定。重复、迟到和错程序不得记为合格。"""

from __future__ import annotations


def judge_fasten(receipts: list[dict], *, run_id: str, holes: list[str], program: str) -> dict:
    seen: set[str] = set()
    done: dict[str, dict] = {}
    failures: list[str] = []
    reviews: list[str] = []
    for item in receipts:
        receipt_id = str(item.get("receipt_id") or "")
        if not receipt_id:
            reviews.append("回执缺少编号")
            continue
        if receipt_id in seen:
            continue
        seen.add(receipt_id)
        if item.get("run_id") != run_id:
            reviews.append("上一件迟到结果已隔离")
            continue
        hole = str(item.get("hole_id") or "")
        if item.get("program") != program:
            failures.append(f"孔位 {hole} 程序不符")
            continue
        if item.get("result") != "OK":
            failures.append(f"孔位 {hole} 工具 NG")
            continue
        if hole in done:
            failures.append(f"重复锁付孔位 {hole}")
            continue
        done[hole] = item
    missing = [hole for hole in holes if hole not in done]
    if missing:
        failures.append("漏孔: " + ",".join(missing))
    if failures:
        result = "NG"
    elif reviews:
        result = "REVIEW"
    else:
        result = "MATCH"
    return {"result": result, "failures": failures, "reviews": reviews, "release_allowed": False}


def classify_device_outcome(*, requested_block: bool, device_ack: bool | None, held: bool | None, exited: bool | None) -> dict:
    return {
        "requested_block": requested_block,
        "device_ack": device_ack,
        "held": held,
        "exited": exited,
        "physical_verified": held is True and exited is False,
        "release_allowed": False,
    }
