"""离线动作评测指标测试。"""

import importlib.util
import sys
from pathlib import Path


SCRIPT_PATH = Path(__file__).resolve().parents[3] / "scripts" / "eval_action_recognition.py"
SPEC = importlib.util.spec_from_file_location("eval_action_recognition", SCRIPT_PATH)
assert SPEC and SPEC.loader
evaluation = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = evaluation
SPEC.loader.exec_module(evaluation)


def _call(outcome: str, *, infer_ms: float = 10.0, error: str = ""):
    truth = outcome in {"TP", "FN"}
    predicted = outcome in {"TP", "FP"}
    return evaluation.CallRecord(
        timestamp=1.0,
        expected_step=0,
        truth_step=0 if truth else -1,
        predicted_match=predicted,
        confidence=0.9,
        action="test",
        infer_ms=infer_ms,
        frame_count=2,
        fsm_event="observing",
        error=error,
        due=truth,
    )


def test_summary_reports_false_positive_miss_and_latency_metrics():
    calls = [
        _call("TP", infer_ms=10),
        _call("FP", infer_ms=20),
        _call("FN", infer_ms=30),
        _call("TN", infer_ms=40),
    ]
    outcomes = [
        evaluation.StepOutcome(0, "取件", 2.0, 4.0, triggered_at=1.5),
        evaluation.StepOutcome(1, "放置", 5.0, 7.0),
    ]
    stats = {
        "false_advances": 1,
        "keyframes": 8,
        "frames_read": 100,
        "gate_reasons": {},
        "completed": False,
    }

    summary = evaluation.summarize(calls, outcomes, stats)

    decision = summary["decision_level"]
    assert decision["false_positive_rate"] == 0.5
    assert decision["false_negative_rate"] == 0.5
    assert decision["specificity"] == 0.5
    assert decision["balanced_accuracy"] == 0.5
    steps = summary["step_level"]
    assert steps["completion_rate"] == 0.5
    assert steps["miss_rate"] == 0.5
    assert steps["false_advance_rate"] == 1.0
    assert steps["premature_advances"] == 1
    assert summary["performance"]["p95_infer_ms"] == 38.5


def test_failed_calls_are_excluded_and_failure_rate_is_visible():
    calls = [_call("TN"), _call("FN", error="timeout")]
    stats = {
        "false_advances": 0,
        "keyframes": 1,
        "frames_read": 2,
        "gate_reasons": {},
        "completed": False,
    }

    summary = evaluation.summarize(calls, [], stats)

    assert summary["decision_level"]["confusion"]["TN"] == 1
    assert summary["decision_level"]["confusion"]["FN"] == 0
    assert summary["failed_calls"]["count"] == 1
    assert summary["failed_calls"]["rate"] == 0.5
