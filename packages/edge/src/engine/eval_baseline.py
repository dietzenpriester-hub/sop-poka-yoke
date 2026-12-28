"""误放行基线：不达标时参考对齐必须停留在 shadow。

注意：本模块计算的 passed=True 仅代表软件离线门禁基线达标，
不代表独立现场实测或产线放行验收已通过。
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

DEFAULT_MAX_FALSE_ACCEPT = 0.01
DEFAULT_MAX_FALSE_REJECT = 0.05
DEFAULT_MAX_REVIEW = 0.20
DEFAULT_MAX_LATENCY_MS = 500.0

_REQUIRED_COUNT_KEYS = (
    "should_reject",
    "should_accept",
    "false_accept",
    "false_reject",
    "reviewed",
)


def _safe_finite_float(value: Any) -> float | None:
    """拒绝 bool、非数值，以及无法安全转换成有限浮点的超大整数。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        val = float(value)
    except (OverflowError, ValueError, TypeError, ArithmeticError):
        return None
    if not math.isfinite(val):
        return None
    return val


def _is_finite_number(value: Any) -> bool:
    return _safe_finite_float(value) is not None


def _parse_nonneg_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < 0 or _safe_finite_float(value) is None:
        return None
    return int(value)


def _parse_nonneg_finite_float(value: Any) -> float | None:
    val = _safe_finite_float(value)
    if val is None or val < 0.0:
        return None
    return val


def _validate_thresholds(
    *,
    max_false_accept: float,
    max_false_reject: float,
    max_review: float,
    max_latency_ms: float,
) -> dict[str, float]:
    for name, val in (
        ("max_false_accept", max_false_accept),
        ("max_false_reject", max_false_reject),
        ("max_review", max_review),
    ):
        if not _is_finite_number(val) or float(val) < 0.0 or float(val) > 1.0:
            raise ValueError(f"非法的比率阈值 {name}: {val!r}")
    if not _is_finite_number(max_latency_ms) or float(max_latency_ms) <= 0.0:
        raise ValueError(f"非法的时延阈值 max_latency_ms: {max_latency_ms!r}")
    return {
        "max_false_accept": float(max_false_accept),
        "max_false_reject": float(max_false_reject),
        "max_review": float(max_review),
        "max_latency_ms": float(max_latency_ms),
    }


def _rate(numerator: int, denominator: int) -> float:
    if denominator <= 0:
        return 1.0
    try:
        rate = float(numerator) / float(denominator)
    except (OverflowError, ZeroDivisionError, ValueError, ArithmeticError):
        return 1.0
    if not math.isfinite(rate):
        return 1.0
    return rate


def _extract_raw_counts(report: dict[str, Any]) -> tuple[dict[str, int] | None, list[str]]:
    reasons: list[str] = []
    counts_block = report.get("counts")
    if counts_block is not None and not isinstance(counts_block, dict):
        return None, ["invalid_counts_structure"]

    parsed: dict[str, int] = {}
    for key in _REQUIRED_COUNT_KEYS:
        has_top = key in report and report.get(key) is not None
        has_nested = isinstance(counts_block, dict) and key in counts_block and counts_block.get(key) is not None
        if not has_top and not has_nested:
            reasons.append(f"missing_{key}")
            continue
        top_val = _parse_nonneg_int(report.get(key)) if has_top else None
        nested_val = _parse_nonneg_int(counts_block.get(key)) if has_nested and isinstance(counts_block, dict) else None
        if (has_top and top_val is None) or (has_nested and nested_val is None):
            reasons.append(f"invalid_{key}")
            continue
        if has_top and has_nested and top_val != nested_val:
            reasons.append(f"inconsistent_{key}")
            continue
        val = top_val if top_val is not None else nested_val
        assert val is not None
        parsed[key] = val

    if reasons:
        return None, reasons
    return parsed, []


def evaluate_baseline(
    report: dict[str, Any],
    *,
    max_false_accept: float = DEFAULT_MAX_FALSE_ACCEPT,
    max_false_reject: float = DEFAULT_MAX_FALSE_REJECT,
    max_review: float = DEFAULT_MAX_REVIEW,
    max_latency_ms: float = DEFAULT_MAX_LATENCY_MS,
) -> dict[str, Any]:
    """只看误放行、误拦截、复核率和时延，不使用平均准确率放行。"""
    thresholds = _validate_thresholds(
        max_false_accept=max_false_accept,
        max_false_reject=max_false_reject,
        max_review=max_review,
        max_latency_ms=max_latency_ms,
    )

    if not isinstance(report, dict):
        return {
            "passed": False,
            "reasons": ["invalid_report_structure"],
            "false_accept_rate": 1.0,
            "false_reject_rate": 1.0,
            "review_rate": 1.0,
            "latency_ms": None,
            "counts": None,
            "thresholds": thresholds,
            "gate_scope": "software_only",
            "alignment_mode": "shadow",
        }

    counts, reasons = _extract_raw_counts(report)
    raw_latency = report.get("latency_ms") if "latency_ms" in report else None
    latency_ms = _parse_nonneg_finite_float(raw_latency)
    if "latency_ms" not in report or raw_latency is None:
        reasons.append("missing_latency_ms")
    elif latency_ms is None:
        reasons.append("invalid_latency_ms")

    if counts is None or latency_ms is None:
        return {
            "passed": False,
            "reasons": reasons,
            "false_accept_rate": 1.0,
            "false_reject_rate": 1.0,
            "review_rate": 1.0,
            "latency_ms": latency_ms,
            "counts": counts,
            "thresholds": thresholds,
            "gate_scope": "software_only",
            "alignment_mode": "shadow",
        }

    should_reject = counts["should_reject"]
    should_accept = counts["should_accept"]
    false_accept = counts["false_accept"]
    false_reject = counts["false_reject"]
    reviewed = counts["reviewed"]
    judged = should_reject + should_accept

    if "judged" in report and report.get("judged") is not None:
        top_judged = _parse_nonneg_int(report.get("judged"))
        if top_judged != judged:
            reasons.append("inconsistent_judged")
    counts_block = report.get("counts")
    if isinstance(counts_block, dict) and "judged" in counts_block and counts_block.get("judged") is not None:
        nested_judged = _parse_nonneg_int(counts_block.get("judged"))
        if nested_judged != judged:
            reasons.append("inconsistent_judged")

    if should_reject <= 0:
        reasons.append("missing_negative_samples")
    if should_accept <= 0:
        reasons.append("missing_positive_samples")
    if false_accept > should_reject:
        reasons.append("false_accept_exceeds_should_reject")
    if false_reject > should_accept:
        reasons.append("false_reject_exceeds_should_accept")
    if reviewed > judged:
        reasons.append("reviewed_exceeds_judged")

    false_accept_rate = _rate(false_accept, should_reject)
    false_reject_rate = _rate(false_reject, should_accept)
    review_rate = _rate(reviewed, judged)

    if should_reject > 0 and false_accept_rate > thresholds["max_false_accept"]:
        reasons.append("false_accept_rate_exceeded")
    if should_accept > 0 and false_reject_rate > thresholds["max_false_reject"]:
        reasons.append("false_reject_rate_exceeded")
    if judged > 0 and review_rate > thresholds["max_review"]:
        reasons.append("review_rate_exceeded")
    if latency_ms > thresholds["max_latency_ms"]:
        reasons.append("latency_exceeded")

    passed = len(reasons) == 0
    counts_snapshot = {
        "should_reject": should_reject,
        "should_accept": should_accept,
        "false_accept": false_accept,
        "false_reject": false_reject,
        "reviewed": reviewed,
        "judged": judged,
    }
    return {
        "passed": passed,
        "reasons": reasons,
        **counts_snapshot,
        "false_accept_rate": round(false_accept_rate, 6),
        "false_reject_rate": round(false_reject_rate, 6),
        "review_rate": round(review_rate, 6),
        "latency_ms": latency_ms,
        "counts": counts_snapshot,
        "thresholds": thresholds,
        "gate_scope": "software_only",
        "alignment_mode": "active" if passed else "shadow",
    }


def alignment_mode_for_baseline(requested: str, baseline: dict[str, Any] | None) -> str:
    mode = str(requested or "shadow").strip().lower()
    if mode not in {"off", "shadow", "active"}:
        mode = "shadow"
    if mode != "active":
        return mode
    if not isinstance(baseline, dict) or baseline.get("passed") is not True:
        return "shadow"
    if baseline.get("alignment_mode") not in (None, "active"):
        return "shadow"

    thresholds_in_doc = baseline.get("thresholds")
    eff_fa = DEFAULT_MAX_FALSE_ACCEPT
    eff_fr = DEFAULT_MAX_FALSE_REJECT
    eff_rev = DEFAULT_MAX_REVIEW
    eff_lat = DEFAULT_MAX_LATENCY_MS
    if thresholds_in_doc is not None:
        if not isinstance(thresholds_in_doc, dict):
            return "shadow"
        try:
            doc_t = _validate_thresholds(
                max_false_accept=thresholds_in_doc.get("max_false_accept", DEFAULT_MAX_FALSE_ACCEPT),
                max_false_reject=thresholds_in_doc.get("max_false_reject", DEFAULT_MAX_FALSE_REJECT),
                max_review=thresholds_in_doc.get("max_review", DEFAULT_MAX_REVIEW),
                max_latency_ms=thresholds_in_doc.get("max_latency_ms", DEFAULT_MAX_LATENCY_MS),
            )
        except ValueError:
            return "shadow"
        if (
            doc_t["max_false_accept"] > DEFAULT_MAX_FALSE_ACCEPT
            or doc_t["max_false_reject"] > DEFAULT_MAX_FALSE_REJECT
            or doc_t["max_review"] > DEFAULT_MAX_REVIEW
            or doc_t["max_latency_ms"] > DEFAULT_MAX_LATENCY_MS
        ):
            return "shadow"
        eff_fa = doc_t["max_false_accept"]
        eff_fr = doc_t["max_false_reject"]
        eff_rev = doc_t["max_review"]
        eff_lat = doc_t["max_latency_ms"]

    recomputed = evaluate_baseline(
        baseline,
        max_false_accept=eff_fa,
        max_false_reject=eff_fr,
        max_review=eff_rev,
        max_latency_ms=eff_lat,
    )
    if recomputed.get("passed") is not True:
        return "shadow"

    for rate_key in ("false_accept_rate", "false_reject_rate", "review_rate"):
        if rate_key in baseline:
            recorded = _parse_nonneg_finite_float(baseline.get(rate_key))
            if recorded is None or abs(recorded - float(recomputed[rate_key])) > 1e-6:
                return "shadow"

    return "active"


def load_baseline(path: str | Path | None) -> dict[str, Any] | None:
    if not path:
        return None
    file = Path(path)
    if not file.is_file():
        return None
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None
