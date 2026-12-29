"""把旁路结论转成操作员可读的纠正要求。"""

from __future__ import annotations


def operator_hints(report: dict) -> list[str]:
    hints: list[str] = []
    for item in report.get("failures") or []:
        code = item.get("code")
        slot_id = item.get("slot_id") or ""
        part_no = item.get("part_no") or ""
        if code == "missing":
            hints.append(f"{slot_id or '目标位置'} 尚未确认到位，请保持产品可见并补齐")
        elif code == "slot_mismatch":
            hints.append(
                f"{slot_id} 物料与工艺不符" + (f"，检测到 {part_no}" if part_no else "")
            )
        elif code == "mix":
            hints.append(f"受控区出现错料或混料{('：' + part_no) if part_no else ''}")
        elif code == "forbidden_zone":
            zone_id = item.get("zone_id") or ""
            hints.append(f"目标进入禁止区 {zone_id}，请立即移出并复核")
        elif code == "over_qty":
            hints.append(f"{slot_id or part_no or '受控区'} 数量超出工艺要求")
        elif code == "sequence_violation":
            hints.append("前置步骤未完成，当前动作不能记为成功")
        else:
            hints.append(str(item.get("message") or code))
    for item in report.get("reviews") or []:
        hints.append(str(item.get("message") or "证据不足，待复核"))
    for item in report.get("undecided") or []:
        hints.append(str(item.get("message") or "尚未到达检查点"))
    if report.get("result") == "MATCH":
        hints.append("本件旁路核对通过，仍不得作为生产放行")
    return hints
