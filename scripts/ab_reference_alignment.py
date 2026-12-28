"""固定夹具上的参考对齐基线 / 起点锚点候选 A/B。

两个版本吃同一份帧、同一份指纹、同一套阈值和同一个 10 Hz 时间轴。
候选只在本脚本显式传入 ``offline_candidate`` 时启用，不改在线默认判定。

原始录像缺失时只跑确定性合成夹具。``eval/results`` 里已有的 JSON
只作为历史证据列出，不拿来当本轮真值或输入。

用法::

    packages/edge/.venv/bin/python scripts/ab_reference_alignment.py
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import statistics
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
CANDIDATE = "segment_start_anchor"
FIXTURE_GROUP = "synthetic:fixed-fixture-v1"
FRAME_HEIGHT = 96
FRAME_WIDTH = 128
BLOB_COLOR = (40, 220, 255)
REFERENCE_POSITIONS = ((8, 40), (40, 40), (72, 40), (100, 40))
CATEGORY_LABELS = {
    "normal": "正常",
    "start_offset": "起点偏移",
    "speed_change": "速度变化",
    "short_occlusion": "短遮挡",
    "skip": "跳步",
    "reverse": "倒序",
    "still": "静止",
    "impersonation": "跨动作冒充",
}


def _load_script(name: str) -> ModuleType:
    path = REPO_ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载脚本: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


VALIDATE = _load_script("validate_sop_pipeline")
DIAGNOSE = _load_script("diagnose_reference_alignment")


def blob(x: int, y: int = 40) -> np.ndarray:
    """确定性的小色块。位置变化就是这条夹具里的动作。"""
    frame = np.zeros((FRAME_HEIGHT, FRAME_WIDTH, 3), dtype=np.uint8)
    xi = min(max(int(x), 0), FRAME_WIDTH - 14)
    yi = min(max(int(y), 0), FRAME_HEIGHT - 14)
    frame[yi : yi + 14, xi : xi + 14] = BLOB_COLOR
    return frame


def require_replay_fps(value: float) -> float:
    """采样率必须是有限且大于 0 的数。NaN、Inf 不能进入时间轴。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("采样率必须是有限正数")
    fps = float(value)
    if not math.isfinite(fps) or fps <= 0:
        raise ValueError("采样率必须是有限正数")
    return fps


def timed(frames: list[np.ndarray], replay_fps: float) -> list[tuple[float, np.ndarray]]:
    fps = require_replay_fps(replay_fps)
    return [(index / fps, frame) for index, frame in enumerate(frames)]


def horizontal_motion(step: int) -> list[np.ndarray]:
    positions = list(range(8, 101, step))
    if positions[-1] != 100:
        positions.append(100)
    frames = [blob(x, 40) for x in positions]
    # 多留两帧，满足指纹里的 stable_frames，而不是放宽门槛。
    frames.extend((blob(100, 40), blob(100, 40)))
    return frames


def window_of(samples: list[tuple[float, np.ndarray]]) -> dict[str, float] | None:
    if not samples:
        return None
    return {"start_sec": samples[0][0], "end_sec": samples[-1][0]}


def build_fingerprint() -> dict:
    frames = [blob(x, y) for x, y in REFERENCE_POSITIONS]
    fingerprint = VALIDATE.visual_fingerprint.build_visual_fingerprint(frames, duration_sec=2.0)
    if not fingerprint:
        raise RuntimeError("固定夹具没有生成视觉指纹")
    return fingerprint


def build_fixed_cases(replay_fps: float = 10.0) -> list[dict]:
    """返回固定用例。合成用例带帧；缺原始素材的用例显式为空。"""
    replay_fps = require_replay_fps(replay_fps)
    normal = horizontal_motion(4)
    slow = horizontal_motion(2)
    fast = horizontal_motion(8)
    occluded = normal[:8] + [np.zeros_like(normal[0])] * 3 + normal[8:]
    offset = (
        [blob(14, 40)]
        + [blob(90, y) for y in range(18, 62, 6)]
        + [blob(8, 40)]
        + [blob(x, 40) for x in range(8, 101, 4)]
        + [blob(100, 40), blob(100, 40)]
    )
    impersonation = [blob(8, 40)] + [blob(8, y) for y in range(44, 78, 4)] + [blob(8, 74), blob(8, 74)]
    synthetic_specs = (
        ("synth_normal", "normal", "positive", "pass", normal, "参考色块从左到右，10 Hz，末帧停留两帧"),
        ("synth_start_offset", "start_offset", "positive", "pass", offset, "先出现偏离的起点和无关往返，再对齐参考起点并完成动作"),
        ("synth_speed_slow", "speed_change", "positive", "pass", slow, "同路径，空间步长减半，采样率仍为 10 Hz"),
        ("synth_speed_fast", "speed_change", "positive", "pass", fast, "同路径，空间步长加倍，采样率仍为 10 Hz"),
        ("synth_short_occlusion", "short_occlusion", "positive", "pass", occluded, "动作中段插入 3 帧黑场，约 0.3 秒"),
        ("synth_skip", "skip", "negative", "reject", [blob(8, 40)] * 3 + [blob(100, 40)] * 6, "开始态直接跳到结束态"),
        ("synth_reverse", "reverse", "negative", "reject", list(reversed(normal)), "同一路径倒序"),
        ("synth_still", "still", "negative", "reject", [blob(8, 40)] * 20, "停在参考起点"),
        ("synth_impersonation", "impersonation", "negative", "reject", impersonation, "起点相同，随后改走垂直方向"),
    )
    cases = []
    for case_id, category, polarity, expected, frames, note in synthetic_specs:
        samples = timed(frames, replay_fps)
        cases.append(
            {
                "case_id": case_id,
                "origin": "synthetic",
                "recording_group": FIXTURE_GROUP,
                "category": category,
                "polarity": polarity,
                "expected": expected,
                "sample_rate_hz": replay_fps,
                "window": window_of(samples),
                "samples": samples,
                "note": note,
            }
        )
    missing = (
        (
            "same_source_img9821_normal",
            "same_source_replay",
            "same_source_replay:IMG_9821",
            "normal",
            "positive",
            "pass",
            "IMG_9821.MOV 不在工作区，同源回放未执行",
        ),
        (
            "field_blind_normal",
            "independent_field",
            "independent_field:uncollected",
            "normal",
            "positive",
            "pass",
            "独立现场正常作业未采集",
        ),
        (
            "field_blind_missed_step",
            "independent_field",
            "independent_field:uncollected",
            "skip",
            "negative",
            "reject",
            "独立现场实拍漏做未采集",
        ),
        (
            "field_blind_wrong_order",
            "independent_field",
            "independent_field:uncollected",
            "reverse",
            "negative",
            "reject",
            "独立现场实拍错序未采集",
        ),
        (
            "field_blind_similar_wrong",
            "independent_field",
            "independent_field:uncollected",
            "impersonation",
            "negative",
            "reject",
            "独立现场相似错动作未采集",
        ),
        (
            "field_blind_speed",
            "independent_field",
            "independent_field:uncollected",
            "speed_change",
            "positive",
            "pass",
            "独立现场速度变化未采集",
        ),
        (
            "field_blind_occlusion",
            "independent_field",
            "independent_field:uncollected",
            "short_occlusion",
            "positive",
            "pass",
            "独立现场短遮挡未采集",
        ),
    )
    for case_id, origin, group, category, polarity, expected, note in missing:
        cases.append(
            {
                "case_id": case_id,
                "origin": origin,
                "recording_group": group,
                "category": category,
                "polarity": polarity,
                "expected": expected,
                "sample_rate_hz": replay_fps,
                "window": None,
                "samples": [],
                "note": note,
            }
        )
    return cases


def fingerprint_sha256(fingerprint: dict) -> str:
    payload = json.dumps(fingerprint, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def verdict_of(polarity: str, *, verified: bool, final_status: str, sample_count: int) -> str:
    if sample_count == 0:
        return "missing"
    if sample_count < 2:
        return "undetermined"
    if final_status == "review":
        return "review"
    if verified:
        return "pass" if polarity == "positive" else "false_pass"
    if polarity == "positive":
        return "false_reject"
    return "reject"


def decision_latency(samples: list[tuple[float, np.ndarray]], verified_at: float | None, verified: bool) -> float | None:
    if len(samples) < 2:
        return None
    start = samples[0][0]
    if verified and verified_at is not None:
        return round(verified_at - start, 3)
    return round(samples[-1][0] - start, 3)


def count_reanchors(fingerprint: dict, samples: list[tuple[float, np.ndarray]]) -> int:
    engine = VALIDATE.reference_alignment.ReferenceAlignmentEngine(
        mode="active",
        offline_candidate=CANDIDATE,
    )
    step = SimpleNamespace(visual_fingerprint=fingerprint)
    count = 0
    for timestamp, frame in samples:
        evidence = engine.update(step_index=0, step=step, frame_bgr=frame, timestamp=timestamp)
        if evidence.reason == "segment_start_reanchored":
            count += 1
    return count


def evaluate_version(
    fingerprint: dict,
    samples: list[tuple[float, np.ndarray]],
    polarity: str,
    offline_candidate: str | None,
) -> dict:
    sample_count = len(samples)
    if sample_count < 2:
        reason = "missing_samples" if sample_count == 0 else "insufficient_samples"
        status = "no_frames" if sample_count == 0 else "insufficient_frames"
        return {
            "verdict": verdict_of(polarity, verified=False, final_status=status, sample_count=sample_count),
            "verified": False,
            "final_status": status,
            "final_reason": reason,
            "decision_latency_sec": None,
            "frame_latency_p95_ms": None,
            "frame_samples": 0,
            "frame_latencies_ms": [],
            "blocked_checks": None,
            "reached_milestone": None,
            "milestone_count": None,
        }
    outcome = VALIDATE.replay(
        fingerprint,
        samples,
        trace_blockers=True,
        offline_candidate=offline_candidate,
    )
    diagnosis = None
    if not outcome.verified:
        diagnosis = DIAGNOSE.replay_verbose(
            fingerprint,
            samples,
            offline_candidate=offline_candidate,
        )
    latencies = list(outcome.frame_latencies_ms)
    return {
        "verdict": verdict_of(
            polarity,
            verified=outcome.verified,
            final_status=outcome.final_status,
            sample_count=sample_count,
        ),
        "verified": outcome.verified,
        "final_status": outcome.final_status,
        "final_reason": outcome.final_reason,
        "decision_latency_sec": decision_latency(samples, outcome.verified_at_sec, outcome.verified),
        "frame_latency_p95_ms": VALIDATE.percentile(latencies, 0.95),
        "frame_samples": len(latencies),
        "frame_latencies_ms": latencies,
        "blocked_checks": None if diagnosis is None else diagnosis.get("blocked_checks"),
        "reached_milestone": outcome.reached_milestone,
        "milestone_count": outcome.milestone_count,
    }


def _count(rows: list[dict], key: str, value: str) -> int:
    return sum(1 for row in rows if row[key] == value)


def fraction(count: int, total: int) -> dict:
    return {
        "count": count,
        "total": total,
        "rate": round(count / total, 4) if total else None,
    }


def latency_block(values: list[float]) -> dict:
    if not values:
        return {"samples": 0, "mean": None, "p95": None}
    return {
        "samples": len(values),
        "mean": round(statistics.fmean(values), 3),
        "p95": VALIDATE.percentile(values, 0.95),
    }


def summarize_version(version_rows: list[dict]) -> dict:
    present = [row for row in version_rows if row["verdict"] not in {"missing", "undetermined"}]
    positives = [row for row in present if row["polarity"] == "positive"]
    negatives = [row for row in present if row["polarity"] == "negative"]
    normal_rows = [row for row in positives if row["category"] in {"normal", "start_offset"}]
    categories = {}
    for category, label in CATEGORY_LABELS.items():
        rows = [row for row in present if row["category"] == category]
        categories[category] = {
            "label": label,
            "polarity": rows[0]["polarity"] if rows else None,
            "present": len(rows),
            "pass": fraction(_count(rows, "verdict", "pass"), len(rows)),
            "false_pass": fraction(_count(rows, "verdict", "false_pass"), len(rows)),
            "false_reject": fraction(_count(rows, "verdict", "false_reject"), len(rows)),
            "reject": fraction(_count(rows, "verdict", "reject"), len(rows)),
            "review": fraction(_count(rows, "verdict", "review"), len(rows)),
        }
    decision_values = [row["decision_latency_sec"] for row in present if row["decision_latency_sec"] is not None]
    confirm_values = [
        row["decision_latency_sec"]
        for row in positives
        if row["verdict"] == "pass" and row["decision_latency_sec"] is not None
    ]
    frame_values: list[float] = []
    for row in present:
        frame_values.extend(row["frame_latencies_ms"])
    return {
        "normal_pass": fraction(_count(normal_rows, "verdict", "pass"), len(normal_rows)),
        "wrong_action_false_pass": fraction(_count(negatives, "verdict", "false_pass"), len(negatives)),
        "review_positive": fraction(_count(positives, "verdict", "review"), len(positives)),
        "review_negative": fraction(_count(negatives, "verdict", "review"), len(negatives)),
        "decision_latency_sec": latency_block(decision_values),
        "confirm_latency_sec": latency_block(confirm_values),
        "frame_latency_ms": latency_block(frame_values),
        "categories": categories,
    }


def historical_evidence() -> list[dict]:
    rows = []
    results = REPO_ROOT / "eval" / "results"
    if not results.exists():
        return rows
    for path in sorted(results.glob("*.json")):
        if path.name.startswith("alignment_anchor_ab_"):
            continue
        rows.append(
            {
                "path": str(path.relative_to(REPO_ROOT)),
                "role": "historical_evidence_not_ground_truth",
            }
        )
    return rows


def run_ab(replay_fps: float) -> dict:
    fingerprint = build_fingerprint()
    thresholds_before = json.dumps(fingerprint["thresholds"], sort_keys=True)
    cases = build_fixed_cases(replay_fps)
    compared = []
    per_version_rows: dict[str, list[dict]] = {"baseline": [], "candidate": []}
    for case in cases:
        samples = case["samples"]
        baseline = evaluate_version(fingerprint, samples, case["polarity"], None)
        candidate = evaluate_version(fingerprint, samples, case["polarity"], CANDIDATE)
        reanchors = count_reanchors(fingerprint, samples) if samples else 0
        new_false_pass = (
            case["polarity"] == "negative"
            and candidate["verdict"] == "false_pass"
            and baseline["verdict"] != "false_pass"
        )
        false_reject_removed = (
            case["polarity"] == "positive"
            and baseline["verdict"] == "false_reject"
            and candidate["verdict"] == "pass"
        )
        false_reject_added = (
            case["polarity"] == "positive"
            and baseline["verdict"] == "pass"
            and candidate["verdict"] in {"false_reject", "review"}
        )
        public_case = {
            "case_id": case["case_id"],
            "origin": case["origin"],
            "recording_group": case["recording_group"],
            "category": case["category"],
            "polarity": case["polarity"],
            "expected": case["expected"],
            "sample_rate_hz": case["sample_rate_hz"],
            "window": case["window"],
            "sample_count": len(samples),
            "note": case["note"],
            "reanchor_frames": reanchors,
            "new_false_pass": new_false_pass,
            "false_reject_removed": false_reject_removed,
            "false_reject_added": false_reject_added,
            "baseline": {key: value for key, value in baseline.items() if key != "frame_latencies_ms"},
            "candidate": {key: value for key, value in candidate.items() if key != "frame_latencies_ms"},
        }
        compared.append(public_case)
        for version, result in (("baseline", baseline), ("candidate", candidate)):
            per_version_rows[version].append(
                {
                    "case_id": case["case_id"],
                    "origin": case["origin"],
                    "category": case["category"],
                    "polarity": case["polarity"],
                    "verdict": result["verdict"],
                    "decision_latency_sec": result["decision_latency_sec"],
                    "frame_latencies_ms": result["frame_latencies_ms"],
                }
            )
    if json.dumps(fingerprint["thresholds"], sort_keys=True) != thresholds_before:
        raise RuntimeError("回放改写了指纹阈值")
    synthetic_rows = {
        version: [row for row in rows if row["origin"] == "synthetic"]
        for version, rows in per_version_rows.items()
    }
    removed = [case["case_id"] for case in compared if case["false_reject_removed"]]
    added = [case["case_id"] for case in compared if case["false_reject_added"]]
    new_false = [case["case_id"] for case in compared if case["new_false_pass"]]
    adopt_candidate = bool(removed) and not added and not new_false
    if new_false:
        conclusion = "候选在固定夹具上出现新增误放，保留基线，参考对齐继续 shadow"
    elif added and not removed:
        conclusion = "候选在固定夹具上没有减少误拦，并且新增误拦，保留基线，参考对齐继续 shadow"
    elif adopt_candidate:
        conclusion = "固定夹具上误拦减少，但没有独立现场盲测，参考对齐继续 shadow"
    elif added or removed:
        conclusion = "固定夹具上误拦有增有减，保留基线，参考对齐继续 shadow"
    else:
        conclusion = "固定夹具未复现误拦改善，也没有新增误放，保留基线，参考对齐继续 shadow"
    reanchor_total = sum(case["reanchor_frames"] for case in compared if case["origin"] == "synthetic")
    if reanchor_total and not removed and not added and not new_false:
        mechanism_note = "候选在部分用例上发生了参考起点重锚定，但通过、误放和误拦计数与基线相同。"
    elif reanchor_total:
        mechanism_note = "候选发生了参考起点重锚定，判定差异见逐例比较。"
    else:
        mechanism_note = "候选没有发生参考起点重锚定。"
    uncollected = [
        {
            "case_id": case["case_id"],
            "origin": case["origin"],
            "recording_group": case["recording_group"],
            "category": case["category"],
            "polarity": case["polarity"],
            "reason": case["baseline"]["final_reason"],
        }
        for case in compared
        if case["baseline"]["verdict"] in {"missing", "undetermined"}
    ]
    return {
        "command": "packages/edge/.venv/bin/python scripts/ab_reference_alignment.py",
        "replay_fps": replay_fps,
        "same_input": True,
        "production_alignment_mode": "shadow",
        "config": {
            "replay_fps": replay_fps,
            "frame_size": [FRAME_HEIGHT, FRAME_WIDTH],
            "reference_positions": [list(item) for item in REFERENCE_POSITIONS],
            "recording_group": FIXTURE_GROUP,
            "offline_candidate": CANDIDATE,
            "runtime_default_candidate": None,
            "thresholds": fingerprint["thresholds"],
            "thresholds_unchanged": True,
            "fingerprint_version": fingerprint.get("version"),
            "fingerprint_extractor": fingerprint.get("extractor"),
            "fingerprint_sha256": fingerprint_sha256(fingerprint),
        },
        "summary": {
            "baseline": summarize_version(synthetic_rows["baseline"]),
            "candidate": summarize_version(synthetic_rows["candidate"]),
            "false_reject_removed_cases": removed,
            "false_reject_added_cases": added,
            "new_false_pass_cases": new_false,
            "reanchor_frames": reanchor_total,
            "mechanism_note": mechanism_note,
            "keep_baseline": not adopt_candidate,
            "adopt_candidate": adopt_candidate,
            "conclusion": conclusion,
        },
        "cases": compared,
        "uncollected": uncollected,
        "historical_evidence": historical_evidence(),
        "limitations": [
            "合成夹具是确定性色块，不是产线录像。",
            "同源回放和独立现场盲测都缺原始素材，没有计入通过率分母。",
            "历史 JSON 只列出路径，没有作为真值或回放输入。",
            "在线默认判定、阈值、放行门禁未改，参考对齐维持 shadow。",
            "未通过样本的统计时长取回放窗口末尾，不能解释为系统实际作出拒绝或复核的时延。",
        ],
    }


def _fmt_fraction(item: dict) -> str:
    rate = "无分母" if item["rate"] is None else f"{item['rate']:.1%}"
    return f"{item['count']}/{item['total']} ({rate})"


def _fmt_latency(item: dict, unit: str) -> str:
    if not item["samples"]:
        return "无样本"
    return f"均值 {item['mean']}{unit} / P95 {item['p95']}{unit} / n={item['samples']}"


def print_report(report: dict) -> None:
    print("══ 固定夹具 A/B ══")
    print(f"采样率: {report['replay_fps']} Hz")
    print(f"指纹: {report['config']['fingerprint_sha256'][:16]}")
    print(f"结论: {report['summary']['conclusion']}")
    print(f"机制: {report['summary']['mechanism_note']}")
    print()
    for version in ("baseline", "candidate"):
        summary = report["summary"][version]
        print(f"[{version}]")
        print(f"  正常通过（含起点偏移）: {_fmt_fraction(summary['normal_pass'])}")
        print(f"  错误动作误通过: {_fmt_fraction(summary['wrong_action_false_pass'])}")
        print(f"  待复核 · 正样本: {_fmt_fraction(summary['review_positive'])}")
        print(f"  待复核 · 负样本: {_fmt_fraction(summary['review_negative'])}")
        print(f"  统计时长: {_fmt_latency(summary['decision_latency_sec'], 's')}")
        print("    未通过样本取回放窗口末尾，不能解释为拒绝或复核时延。")
        print(f"  通过样本确认时延: {_fmt_latency(summary['confirm_latency_sec'], 's')}")
        print(f"  单帧处理: {_fmt_latency(summary['frame_latency_ms'], 'ms')}")
        for category in CATEGORY_LABELS:
            row = summary["categories"][category]
            if row["polarity"] == "positive":
                detail = f"通过 {_fmt_fraction(row['pass'])} / 误拦 {_fmt_fraction(row['false_reject'])}"
            else:
                detail = f"正确拒绝 {_fmt_fraction(row['reject'])} / 误通过 {_fmt_fraction(row['false_pass'])}"
            print(f"  {row['label']}: {detail} / 复核 {_fmt_fraction(row['review'])}")
        print()
    print("逐例:")
    for case in report["cases"]:
        if case["origin"] != "synthetic":
            print(f"  {case['case_id']}: 缺样本 ({case['note']})")
            continue
        print(
            f"  {case['case_id']}: 基线 {case['baseline']['verdict']}/{case['baseline']['final_reason']}"
            f" | 候选 {case['candidate']['verdict']}/{case['candidate']['final_reason']}"
            f" | 重锚定 {case['reanchor_frames']}"
        )
    print()
    print(f"未采集: {len(report['uncollected'])}")
    print(f"减少的误拦: {report['summary']['false_reject_removed_cases'] or '无'}")
    print(f"新增的误拦: {report['summary']['false_reject_added_cases'] or '无'}")
    print(f"新增的误放: {report['summary']['new_false_pass_cases'] or '无'}")


def main() -> int:
    parser = argparse.ArgumentParser(description="固定夹具上的参考对齐基线/候选 A/B")
    parser.add_argument("--replay-fps", type=float, default=10.0, help="采样率，默认 10 Hz")
    parser.add_argument(
        "--output",
        default="eval/results/alignment_anchor_ab_2026-11-20.json",
        help="结果 JSON。不会覆盖已有的历史评测文件名",
    )
    args = parser.parse_args()
    try:
        replay_fps = require_replay_fps(args.replay_fps)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    output = Path(args.output)
    if not output.is_absolute():
        output = REPO_ROOT / output
    if output.name.startswith("img_9821_"):
        print("拒绝覆盖 IMG_9821 历史评测产物", file=sys.stderr)
        return 1
    report = run_ab(replay_fps)
    payload = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(payload, encoding="utf-8")
    print_report(report)
    print(f"结果已写入: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
