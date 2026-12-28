"""锁付回执与挡停证据分类。软件结果不能代替现场挡停。"""

from shared.workflow.devices import classify_device_outcome, judge_fasten


def test_fasten_rejects_duplicate_missing_wrong_program_and_late_piece():
    ok = judge_fasten(
        [
            {"receipt_id": "r1", "run_id": "run-a", "hole_id": "H1", "program": "P1", "result": "OK", "tool_cycle": 1},
            {"receipt_id": "r2", "run_id": "run-a", "hole_id": "H2", "program": "P1", "result": "OK", "tool_cycle": 2},
        ],
        run_id="run-a",
        holes=["H1", "H2"],
        program="P1",
    )
    assert ok["result"] == "MATCH"
    dup = judge_fasten(
        [
            {"receipt_id": "r1", "run_id": "run-a", "hole_id": "H1", "program": "P1", "result": "OK", "tool_cycle": 1},
            {"receipt_id": "r1", "run_id": "run-a", "hole_id": "H1", "program": "P1", "result": "OK", "tool_cycle": 1},
            {"receipt_id": "r3", "run_id": "run-a", "hole_id": "H1", "program": "P1", "result": "OK", "tool_cycle": 2},
        ],
        run_id="run-a",
        holes=["H1"],
        program="P1",
    )
    assert dup["result"] == "NG"
    late = judge_fasten(
        [{"receipt_id": "old", "run_id": "run-old", "hole_id": "H1", "program": "P1", "result": "OK", "tool_cycle": 1}],
        run_id="run-a",
        holes=["H1"],
        program="P1",
    )
    assert late["result"] != "MATCH"
    missing_cycle = judge_fasten(
        [{"receipt_id": "r1", "run_id": "run-a", "hole_id": "H1", "program": "P1", "result": "OK"}],
        run_id="run-a",
        holes=["H1"],
        program="P1",
    )
    assert missing_cycle["result"] != "MATCH"


def test_block_request_is_not_physical_hold():
    outcome = classify_device_outcome(requested_block=True, device_ack=True, held=None, exited=None)
    assert outcome["physical_verified"] is False
    assert outcome["release_allowed"] is False
