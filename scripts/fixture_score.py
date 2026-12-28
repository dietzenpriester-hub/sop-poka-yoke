"""判定输出与人工标注只在评分时会合。未判定不是拒绝，提前通过不是正确通过。"""

import math
import statistics
from collections import Counter

from fixture_capture import QUOTAS


def score(case: dict, trace: dict) -> dict:
    positive = case["scene"] == "normal"
    truth = case["completion_sec"]
    steps = case["step_completion_sec"]
    if any(t is not None and t > trace["duration"] for t in [truth, *steps]):
        raise ValueError("人工时间超出录像")
    messages = trace["messages"]
    advances = [m for m in messages if m["kind"] == "step" and m["payload"]["result"] == "OK"]
    mismatches = []
    for m in advances:
        index = m["payload"]["step_index"]
        if steps[index] is None or m["time"] < steps[index]:
            mismatches.append(index)
    finish = next((m["time"] for m in messages if m["kind"] == "completion"), None)
    delay = None
    if trace["status"] == "done":
        if finish is None:
            raise ValueError("缺少完工时刻")
        if not positive:
            verdict = "false_accept"
        elif finish < truth or mismatches:
            verdict = "early_pass"
        else:
            verdict = "correct_pass"
            delay = round(finish - truth, 6)
    elif any(m["payload"]["result"] in ("NG", "FAIL") for m in messages):
        verdict = "false_reject" if positive else "correct_reject"
    elif trace["status"] == "awaiting_review" or any(m["payload"]["result"] == "REVIEW" for m in messages):
        verdict = "review"
    else:
        verdict = "undecided"
    return {"id": case["id"], "scene": case["scene"], "verdict": verdict, "delay_sec": delay,
            "early_or_unobserved_steps": mismatches, **trace}


def summarize(rows: list[dict], doc: dict, *, local_vlm: bool) -> dict:
    valid = [row for row in rows if row["verdict"] != "invalid"]
    counts = Counter(row["scene"] for row in valid)
    verdicts = Counter(row["verdict"] for row in valid)
    positives = counts["normal"]
    negatives = len(valid) - positives
    delays = sorted(row["delay_sec"] for row in valid if row["delay_sec"] is not None)
    p95 = delays[math.ceil(.95 * len(delays)) - 1] if delays else None
    ids = {row["id"] for row in valid}
    sources = [row for row in doc["cases"] if row["id"] in ids]
    reasons = []
    if any(counts[key] < n for key, n in QUOTAS.items()) or len(valid) != len(rows):
        reasons.append("配额不足或存在无效样本")
    if (len({row["operator_code"] for row in sources}) < 2
            or not {"fast", "slow", "normal"} <= {row["speed"] for row in sources}
            or not any(row["short_occlusion"] for row in sources)):
        reasons.append("人员、速度或短遮挡覆盖不足")
    if not local_vlm:
        reasons.append("未启用本地完工语义模型")
    if verdicts["false_accept"] or verdicts["early_pass"]:
        reasons.append("存在误放或提前通过")
    if negatives and not verdicts["correct_reject"]:
        reasons.append("负样本无明确拒绝，不能把待复核或未判定算作拦截")
    if not positives or verdicts["correct_pass"] / positives < .95:
        reasons.append("正常整单正确通过率不足 95%")
    if p95 is None or p95 > doc["max_confirmation_sec"]:
        reasons.append("确认时延超出预算或无可计算案例")
    denominators = {"false_accept": negatives, "correct_reject": negatives, "early_pass": positives,
                    "correct_pass": positives, "false_reject": positives, "review": len(valid), "undecided": len(valid)}
    return {
        "decision": "keep_shadow" if reasons else "eligible_for_manual_shadow_review",
        "reasons": reasons, "valid_by_scene": dict(counts), "invalid": len(rows) - len(valid),
        "outcomes_by_scene": {
            scene: dict(Counter(row["verdict"] for row in valid if row["scene"] == scene))
            for scene in counts
        },
        "metrics": {k: {"n": verdicts[k], "total": v, "rate": verdicts[k] / v if v else None}
                    for k, v in denominators.items()},
        "median_sec": statistics.median(delays) if delays else None, "p95_sec": p95,
        "latency_n": len(delays), "short_windows": sum(row["material_samples"] < 15 for row in valid),
        "field_acceptance": False, "production_release": False,
    }
