import json
import math
import subprocess
import sys
from pathlib import Path

from src.engine.eval_baseline import alignment_mode_for_baseline, evaluate_baseline, load_baseline
from src.engine.model_identity import is_placeholder_hash, resolve_model_identity
from src.engine.run_admission import admit_run, require_calibration
from src.engine.station_evidence import completion_payload, evaluate_bom
import pytest


def test_placeholder_hash_is_not_a_release_identity():
    assert is_placeholder_hash("a3b4c5d6e7f8a9b0c1d2")
    assert not is_placeholder_hash("427cc366d34e27ff7a03e2899b5e3671425c262ea2291f88bb942bc1cc70b0f7")


def test_missing_registry_does_not_report_ready(tmp_path):
    identity = resolve_model_identity(
        model_key="yolox_detector", model_path=None, vlm_model="vlm", repo_root=tmp_path,
    )
    assert identity.ready is False


def test_baseline_failure_keeps_alignment_in_shadow():
    report = evaluate_baseline({"should_reject": 100, "false_accept": 2, "should_accept": 100, "false_reject": 0, "reviewed": 0, "latency_ms": 10})
    assert report["passed"] is False
    assert alignment_mode_for_baseline("active", report) == "shadow"
    passed = evaluate_baseline({"should_reject": 100, "false_accept": 0, "should_accept": 100, "false_reject": 1, "reviewed": 1, "latency_ms": 80})
    assert alignment_mode_for_baseline("active", passed) == "active"


def test_run_requires_identity_and_optional_scan():
    with pytest.raises(ValueError, match="运行身份"):
        admit_run({}, require_scan=False, scanned_code="")
    admit_run({"run_id": "abc", "workorder_id": 1}, require_scan=False, scanned_code="")
    with pytest.raises(ValueError, match="扫码"):
        admit_run({"run_id": "abc", "workorder_id": 1, "work_order_sn": "SN1"}, require_scan=True, scanned_code="SN2")


def test_calibration_revision_required_when_enabled():
    with pytest.raises(ValueError, match="标定"):
        require_calibration({}, required=True)
    require_calibration({"camera_calibration_revision": "a" * 64}, required=True)


def test_bom_and_completion_cannot_invent_a_pass():
    judged = evaluate_bom(["screw"], ["screw", "clip"])
    assert judged["result"] == "NG"
    assert completion_payload({"completion_check_required": True}, {"result": "PASS", "check_items": []})["result"] == "REVIEW"
    assert completion_payload({"completion_check_required": False}, None) is None


def test_baseline_file_roundtrip(tmp_path):
    path = tmp_path / "baseline.json"
    path.write_text(json.dumps({"passed": False}), encoding="utf-8")
    assert alignment_mode_for_baseline("active", json.loads(path.read_text())) == "shadow"


def test_missing_negative_or_positive_samples_cannot_pass():
    no_neg = evaluate_baseline(
        {
            "should_reject": 0,
            "should_accept": 100,
            "false_accept": 0,
            "false_reject": 0,
            "reviewed": 0,
            "latency_ms": 20,
        }
    )
    assert no_neg["passed"] is False
    assert "missing_negative_samples" in no_neg["reasons"]
    assert no_neg["alignment_mode"] == "shadow"
    assert alignment_mode_for_baseline("active", no_neg) == "shadow"

    no_pos = evaluate_baseline(
        {
            "should_reject": 100,
            "should_accept": 0,
            "false_accept": 0,
            "false_reject": 0,
            "reviewed": 0,
            "latency_ms": 20,
        }
    )
    assert no_pos["passed"] is False
    assert "missing_positive_samples" in no_pos["reasons"]
    assert alignment_mode_for_baseline("active", no_pos) == "shadow"


def test_boolean_only_or_tampered_summary_stays_in_shadow():
    assert alignment_mode_for_baseline("active", {"passed": True}) == "shadow"
    assert alignment_mode_for_baseline("active", {"passed": True, "alignment_mode": "active"}) == "shadow"

    valid = evaluate_baseline(
        {
            "should_reject": 100,
            "should_accept": 100,
            "false_accept": 0,
            "false_reject": 1,
            "reviewed": 5,
            "latency_ms": 80,
        }
    )
    assert alignment_mode_for_baseline("active", valid) == "active"

    # 篡改原始错误计数但保留 passed=True
    tampered_counts = dict(valid, false_accept=5)
    assert alignment_mode_for_baseline("active", tampered_counts) == "shadow"

    # 篡改汇总指标
    tampered_rate = dict(valid, false_reject_rate=0.0)
    assert alignment_mode_for_baseline("active", tampered_rate) == "shadow"

    # 篡改阈值试图放宽门禁
    failed = evaluate_baseline(
        {
            "should_reject": 100,
            "should_accept": 100,
            "false_accept": 5,
            "false_reject": 0,
            "reviewed": 0,
            "latency_ms": 80,
        }
    )
    tampered_threshold = dict(
        failed,
        passed=True,
        alignment_mode="active",
        thresholds={
            "max_false_accept": 0.10,
            "max_false_reject": 0.05,
            "max_review": 0.20,
            "max_latency_ms": 500.0,
        },
    )
    assert alignment_mode_for_baseline("active", tampered_threshold) == "shadow"


def test_invalid_counts_and_latency_rejected_without_raising():
    base = {
        "should_reject": 100,
        "should_accept": 100,
        "false_accept": 0,
        "false_reject": 0,
        "reviewed": 0,
        "latency_ms": 50.0,
    }
    # 缺失 latency_ms 不能默认合格
    missing_lat = {k: v for k, v in base.items() if k != "latency_ms"}
    res_missing_lat = evaluate_baseline(missing_lat)
    assert res_missing_lat["passed"] is False
    assert "missing_latency_ms" in res_missing_lat["reasons"]

    # 错误数超过分母、复核数超过总数
    exceed = evaluate_baseline(
        {
            **base,
            "false_accept": 101,
            "false_reject": 102,
            "reviewed": 205,
        }
    )
    assert exceed["passed"] is False
    assert "false_accept_exceeds_should_reject" in exceed["reasons"]
    assert "false_reject_exceeds_should_accept" in exceed["reasons"]
    assert "reviewed_exceeds_judged" in exceed["reasons"]

    # 非整数、布尔、负数、NaN/Inf
    for bad in (
        {**base, "should_reject": True},
        {**base, "false_accept": -1},
        {**base, "reviewed": 1.5},
        {**base, "latency_ms": -0.1},
        {**base, "latency_ms": math.nan},
        {**base, "latency_ms": math.inf},
        {**base, "latency_ms": True},
        None,
        "invalid",
    ):
        res = evaluate_baseline(bad)  # type: ignore[arg-type]
        assert res["passed"] is False
        assert res["alignment_mode"] == "shadow"


def test_unconvertible_magnitudes_fail_closed_and_remain_json_safe():
    huge = 10**400
    samples = (
        {
            "should_reject": huge,
            "should_accept": 10,
            "false_accept": 0,
            "false_reject": 0,
            "reviewed": 0,
            "latency_ms": 10,
        },
        {
            "should_reject": 10,
            "should_accept": 10,
            "false_accept": 0,
            "false_reject": 0,
            "reviewed": 0,
            "latency_ms": huge,
        },
    )
    for report in samples:
        result = evaluate_baseline(report)
        assert result["passed"] is False
        assert result["alignment_mode"] == "shadow"
        json.dumps(result, allow_nan=False)
        assert alignment_mode_for_baseline("active", {**report, "passed": True, "alignment_mode": "active"}) == "shadow"
    with pytest.raises(ValueError):
        evaluate_baseline({}, max_false_accept=huge)
    with pytest.raises(ValueError):
        evaluate_baseline({}, max_latency_ms=huge)


def test_invalid_thresholds_raise_value_error():
    with pytest.raises(ValueError):
        evaluate_baseline({}, max_false_accept=-0.01)
    with pytest.raises(ValueError):
        evaluate_baseline({}, max_false_reject=1.5)
    with pytest.raises(ValueError):
        evaluate_baseline({}, max_review=math.nan)
    with pytest.raises(ValueError):
        evaluate_baseline({}, max_latency_ms=0.0)
    with pytest.raises(ValueError):
        evaluate_baseline({}, max_latency_ms=True)  # type: ignore[arg-type]


def test_eval_release_baseline_script_roundtrip(tmp_path):
    repo_root = Path(__file__).resolve().parents[3]
    script = repo_root / "scripts" / "eval_release_baseline.py"
    raw_path = tmp_path / "raw_report.json"
    out_path = tmp_path / "evaluated_baseline.json"
    raw_path.write_text(
        json.dumps(
            {
                "should_reject": 100,
                "should_accept": 100,
                "false_accept": 0,
                "false_reject": 2,
                "reviewed": 10,
                "latency_ms": 120.5,
            }
        ),
        encoding="utf-8",
    )
    proc = subprocess.run(
        [sys.executable, str(script), str(raw_path), "--output", str(out_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    loaded = load_baseline(out_path)
    assert loaded is not None
    assert loaded["gate_scope"] == "software_only"
    assert alignment_mode_for_baseline("active", loaded) == "active"
