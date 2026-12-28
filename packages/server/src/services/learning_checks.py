"""学习草稿的证据与周期约束。人工确认不能替代原始视觉证据。"""

import re
from typing import Any


def unknown_action(name: str) -> bool:
    return not name.strip() or bool(re.search(r"无法确认|无法识别|未知动作|未知操作|^操作段\s*\d+$", name.strip()))


def invalid_evidence(step: dict) -> bool:
    return (
        unknown_action(str(step.get("name") or ""))
        or step.get("grounding_supported") is False
        or step.get("evidence_status") == "missing"
    )


def action_key(name: str) -> str:
    """只归一明确的装盘表达；不把泛称「安装」拆成左右两次，也不对扫码回执做推断。"""
    name = name.strip()
    if not re.search(r"未|不|无|待|准备|尝试|疑似|可能|没有|失败|取出|是否|或", name) and re.fullmatch(
        r"(?:将|把)?.{0,32}?(?:放入|放进|放置到|放至)(?:黑色)?托盘(?:内|中)?", name,
    ):
        return "装盘"
    return name


def reviewed_edits(original: list[dict], edits: list[dict]) -> list[dict]:
    """原片段、时间和证据均以库内结果为准；忽略候选必须保留其记录。"""
    if len(original) != len(edits):
        raise ValueError("候选步骤数量已变化，请刷新后复核；无关片段请使用忽略")
    editable = {
        "name", "description", "required_objects", "action_type", "timeout_seconds", "is_optional",
        "ok_criteria", "ng_criteria", "review_status", "confirmation_note",
    }
    result = []
    for i, (source, edit) in enumerate(zip(original, edits)):
        if edit.get("index", i) != source.get("index", i):
            raise ValueError("步骤顺序已变化，请刷新后重新复核")
        row = {**source, **{k: edit[k] for k in editable if k in edit}}
        row["observed_name"] = source.get("observed_name", source.get("name", ""))
        if invalid_evidence(source):
            row["evidence_status"] = "missing"
        if invalid_evidence(row) and row.get("review_status") == "confirmed":
            raise ValueError(f"第 {i + 1} 步缺少动作证据，不能确认，请重新分析或忽略无关片段")
        result.append(row)
    return result


def cycle_check(steps: list[dict], detail: dict[str, Any]) -> tuple[list[dict], list[str]]:
    """每个周期单独按顺序核对必做动作，禁止用另一件的动作补齐。"""
    guide = detail.get("guide") or {}
    cuts = detail.get("cycle_cuts") or []
    ends = [*cuts, float(detail.get("duration_sec") or 0)]
    groups: list[list[dict]] = [[] for _ in ends]
    problems: list[str] = []
    if detail.get("cycle_error"):
        problems.append(detail["cycle_error"])
    if cuts and not detail.get("boundaries_confirmed"):
        problems.append("请核对并确认每个周期的分界时间")
    for step in steps:
        cycle = step.get("cycle_no", 1)
        if not isinstance(cycle, int) or not 1 <= cycle <= len(groups):
            problems.append("存在未分配到有效周期的步骤")
            continue
        start, end = step.get("start_sec", 0), step.get("end_sec", 0)
        if cuts and (start < (cuts[cycle - 2] if cycle > 1 else 0) or end > ends[cycle - 1] + 0.05 or end <= start):
            problems.append(f"第 {cycle} 周期存在跨界或无效片段，请重新分段")
        groups[cycle - 1].append(step)

    rows = []
    for i, group in enumerate(groups):
        names, required_names, observed = [], [], []
        for s in group:
            if invalid_evidence(s) or s.get("evidence_status") != "supported":
                continue
            name = action_key(s["name"])
            original = action_key(s.get("observed_name", s["name"]))
            # 托盘模式约定以放盘结束该件。只检查时间矛盾，时间吻合也不能证明产品合格。
            if guide.get("tray_roi") and "装盘" in {name, original} and s.get("end_sec", 0) < ends[i] - 5:
                problems.append(
                    f"第 {i + 1} 周期装盘候选在 {s.get('end_sec', 0):g} 秒结束，"
                    f"与周期末段（{ends[i] - 5:g}～{ends[i]:g} 秒）不符，未计入装盘"
                )
                continue
            names.append(name)
            if not s.get("is_optional"):
                required_names.append(name)
                if original == name:
                    observed.append(name)
        missing = []
        cursor = 0
        for action in guide.get("required_actions", []):
            key = action_key(action)
            if key in observed[cursor:]:
                cursor = observed.index(key, cursor) + 1
            else:
                missing.append(action)
        if guide.get("scan_required") and "扫码" not in observed and "扫码" not in missing:
            missing.append("扫码")
        if missing:
            problems.append(f"第 {i + 1} 周期缺失、顺序不符或证据不足：{'、'.join(missing)}")
        if len(groups) > 1:
            if not names:
                problems.append(f"第 {i + 1} 周期没有可复核的有效动作")
            elif i and (names != rows[0]["actions"] or required_names != rows[0]["mandatory"]):
                problems.append(f"第 {i + 1} 周期动作或顺序与第 1 周期不一致，请逐项核对")
        rows.append({
            "cycle_no": i + 1, "start": cuts[i - 1] if i else 0, "end": ends[i],
            "actions": names, "mandatory": required_names, "missing": missing,
        })
    return rows, problems
