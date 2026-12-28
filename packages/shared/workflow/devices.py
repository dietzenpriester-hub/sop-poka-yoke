"""设备回执的隔离判定。重复、迟到和错程序不得记为合格。"""

from __future__ import annotations

from typing import Any


def _receipt_fingerprint(item: dict) -> tuple[Any, ...]:
    return (
        item.get("hole_id"),
        item.get("program"),
        item.get("result"),
        item.get("tool_cycle"),
        item.get("run_id"),
        item.get("torque"),
        item.get("angle"),
        item.get("unit"),
    )


def judge_fasten(
    receipts: list[dict],
    *,
    run_id: str,
    holes: list[str],
    program: str = "",
    programs: dict[str, str] | None = None,
) -> dict:
    expected = dict(programs or {})
    if not expected:
        expected = {hole: program for hole in holes}
    seen_ids: dict[str, tuple[Any, ...]] = {}
    done: dict[str, dict] = {}
    cycles: dict[object, str] = {}
    failures: list[dict[str, str]] = []
    reviews: list[dict[str, str]] = []
    extras: list[str] = []
    for item in receipts:
        receipt_id = str(item.get("receipt_id") or "")
        hole = str(item.get("hole_id") or "")
        if not receipt_id:
            reviews.append({"code": "receipt_missing", "message": "回执缺少编号"})
            continue
        if item.get("tool_cycle") in (None, ""):
            reviews.append(
                {
                    "code": "receipt_missing",
                    "message": f"孔位 {hole or '?'} 缺少工具周期，不能确认完成",
                    "hole_id": hole,
                }
            )
            continue
        fingerprint = _receipt_fingerprint(item)
        if receipt_id in seen_ids:
            if seen_ids[receipt_id] != fingerprint:
                failures.append(
                    {
                        "code": "receipt_conflict",
                        "message": f"回执 {receipt_id} 内容冲突",
                        "hole_id": hole,
                    }
                )
            continue
        seen_ids[receipt_id] = fingerprint
        if item.get("run_id") != run_id:
            reviews.append(
                {
                    "code": "late_receipt",
                    "message": "上一件迟到结果已隔离",
                    "hole_id": hole,
                }
            )
            continue
        if hole and hole not in expected:
            extras.append(hole)
            failures.append(
                {
                    "code": "extra_hole",
                    "message": f"出现未配置孔位 {hole}",
                    "hole_id": hole,
                }
            )
            continue
        required_program = expected.get(hole, program)
        if required_program and item.get("program") != required_program:
            failures.append(
                {
                    "code": "program_mismatch",
                    "message": f"孔位 {hole} 程序不符",
                    "hole_id": hole,
                    "program": item.get("program"),
                }
            )
            continue
        if item.get("result") != "OK":
            failures.append(
                {
                    "code": "tool_ng",
                    "message": f"孔位 {hole} 工具 NG",
                    "hole_id": hole,
                }
            )
            continue
        cycle = item.get("tool_cycle")
        owner = cycles.get(cycle)
        if owner and owner != hole:
            failures.append(
                {
                    "code": "cycle_reused",
                    "message": f"工具周期 {cycle} 不能同时记入孔位 {owner} 与 {hole}",
                    "hole_id": hole,
                }
            )
            continue
        cycles[cycle] = hole
        if hole in done:
            failures.append(
                {
                    "code": "hole_duplicate",
                    "message": f"重复锁付孔位 {hole}",
                    "hole_id": hole,
                }
            )
            continue
        done[hole] = item
    missing = [hole for hole in holes if hole not in done]
    if missing and not failures:
        reviews.append(
            {
                "code": "receipt_missing",
                "message": "锁付证据不足，缺少孔位 " + ",".join(missing),
            }
        )
    elif missing:
        failures.append(
            {
                "code": "hole_missing",
                "message": "漏孔: " + ",".join(missing),
            }
        )
    if failures:
        result = "NG"
    elif reviews:
        result = "REVIEW"
    else:
        result = "MATCH"
    return {
        "result": result,
        "failures": failures,
        "reviews": reviews,
        "done": done,
        "extras": extras,
        "release_allowed": False,
    }


def classify_device_outcome(
    *,
    requested_block: bool,
    device_ack: bool | None,
    held: bool | None,
    exited: bool | None,
) -> dict:
    return {
        "requested_block": requested_block,
        "device_ack": device_ack,
        "held": held,
        "exited": exited,
        "physical_verified": held is True and exited is False,
        "release_allowed": False,
    }
