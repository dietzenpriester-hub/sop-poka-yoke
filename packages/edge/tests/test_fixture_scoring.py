"""采集分组与整单指标口径。只用临时文件、合成时间轴。"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from fixture_capture import build_manifest, check_inputs  # noqa: E402
from fixture_score import score, summarize  # noqa: E402
from pilot_baseline import sha  # noqa: E402


def test_no_truth_and_no_implicit_approval(tmp_path):
    doc = build_manifest()
    assert len(doc["tuning_recordings"]) == 10 and len(doc["cases"]) == 120
    assert all(case["scene"] is None and case["completion_sec"] is None for case in doc["cases"])
    assert check_inputs(doc, tmp_path)


def test_reject_same_source_without_using_blind_for_tuning(tmp_path):
    doc = build_manifest()
    doc.update(station="A", camera="B", product="C", quality_approval="QE", process_approval="PE",
               cycle_sec=9, max_confirmation_sec=.5, vlm_model="offline", detector_sha256="1"*64)
    for i, row in enumerate(doc["reference_recordings"] + doc["tuning_recordings"]):
        path = tmp_path / f"{i}.mp4"
        path.write_bytes(str(i).encode())
        row.update(path=path.name, sha256=sha(path), group=f"g-{i}", cfr=True)
    assert not check_inputs(doc, tmp_path, tuning=True)
    doc["cases"] = [{**doc["reference_recordings"][0], "id": "BLIND-A"}]
    errors = check_inputs(doc, tmp_path)
    assert any("分组" in e for e in errors)
    assert any("原片重复" in e for e in errors)


def trace(finish, status="done", outcome="PASS"):
    return {
        "duration": 10, "material_samples": 15, "status": status,
        "messages": [{"kind": "completion", "time": finish, "payload": {"result": outcome}}],
    }


def test_early_review_and_missing_do_not_improve_latency_or_yield():
    case = dict(scene="normal", completion_sec=4, step_completion_sec=[1, 2, 4],
                operator_code="A", speed="normal", short_occlusion=False)
    cases = [dict(case, id=str(i)) for i in range(6)]
    cases[-1].update(scene="missed", completion_sec=None, step_completion_sec=[1, None, None])
    traces = [trace(4.2), trace(4.4), trace(3.9), trace(5, "awaiting_review", "REVIEW"),
              {**trace(5, "running"), "messages": []}, trace(5)]
    rows = [score(c, t) for c, t in zip(cases, traces, strict=True)]
    doc = {"cases": cases, "max_confirmation_sec": .5}
    report = summarize(rows, doc, local_vlm=True)
    assert report["decision"] == "keep_shadow" and not report["production_release"]
    assert report["metrics"]["false_accept"] == {"n": 1, "total": 1, "rate": 1}
    assert report["metrics"]["correct_pass"] == {"n": 2, "total": 5, "rate": .4}
    assert report["metrics"]["early_pass"]["n"] == report["metrics"]["undecided"]["n"] == 1
    assert report["metrics"]["review"]["n"] == 1
    assert report["p95_sec"] == .4 and report["median_sec"] == pytest.approx(.3)
    with pytest.raises(ValueError, match="超出"):
        score(dict(cases[0], completion_sec=12), trace(5))


def test_early_step_prevents_counting_whole_order_as_correct():
    row = dict(id="unit", scene="normal", completion_sec=4, step_completion_sec=[1, 2, 4])
    result = trace(4.5)
    result["messages"].insert(0, {"kind": "step", "time": 0.8, "payload": {"step_index": 0, "result": "OK"}})
    assert score(row, result)["verdict"] == "early_pass"
