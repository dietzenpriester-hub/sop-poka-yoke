"""SOP 状态机单元测试"""

from unittest.mock import patch

import pytest

from src.engine.state_machine import SOPStateMachine, SOPStatus


@pytest.fixture
def sop_machine():
    template = {
        "name": "测试 SOP",
        "steps": [
            {"name": "拿起螺丝刀", "description": "从工具架上拿起螺丝刀"},
            {"name": "拧螺丝", "description": "将螺丝拧入 PCB 板"},
            {"name": "放下螺丝刀", "description": "将螺丝刀放回工具架"},
        ],
    }
    machine = SOPStateMachine(template, debounce_seconds=0)
    machine.start("TEST_SN_001")
    return machine


def _advance_step_ok(machine: SOPStateMachine) -> None:
    """连续达到 min_consecutive_pass 次匹配后确认一步。"""
    for _ in range(machine.min_consecutive_pass):
        machine.process_action({"matches_expected": True, "confidence": 0.9})


def _advance_step_ng(machine: SOPStateMachine) -> dict:
    """连续达到 ng_tolerance 次明确错误后进入 STEP_NG。"""
    result = {}
    for _ in range(machine.ng_tolerance):
        result = machine.process_action(
            {"matches_expected": False, "idle": False, "ng_violation": True, "confidence": 0.3}
        )
    return result


def test_normal_flow(sop_machine):
    # 默认策略：每步需要连续多次匹配，降低 VLM 单帧误判风险。
    for _ in range(3):
        _advance_step_ok(sop_machine)
    assert sop_machine.status == SOPStatus.COMPLETE


def test_wrong_action(sop_machine):
    result = _advance_step_ng(sop_machine)
    assert result["event"] == "step_ng"
    assert sop_machine.status == SOPStatus.STEP_NG


def test_step_ng_blocks_until_reset_or_override(sop_machine):
    _advance_step_ng(sop_machine)
    blocked = sop_machine.process_action({"matches_expected": True, "confidence": 0.9})
    assert blocked["type"] == "blocked"
    assert "STEP_NG" in blocked["reason"]


def test_override(sop_machine):
    result = sop_machine.override("BADGE_001", "AI 误判")
    assert result["event"] == "override_ok"
    assert sop_machine.current_step_index == 1


def test_override_requires_active_workorder(sample_sop_template):
    machine = SOPStateMachine(sample_sop_template)

    result = machine.override("BADGE_001", "误操作")

    assert result["event"] == "error"
    assert machine.status == SOPStatus.IDLE
    assert machine.current_step_index == 0


def test_timeout_is_advisory_by_default(sample_sop_template):
    """超时默认只预警、不停线：做得慢不是 SOP 违规。"""
    template = {
        **sample_sop_template,
        "steps": [
            {**sample_sop_template["steps"][0], "timeout_seconds": 10.0},
            *sample_sop_template["steps"][1:],
        ],
    }
    machine = SOPStateMachine(template, debounce_seconds=0)
    t0 = 1_000_000.0
    with patch("src.engine.state_machine.time") as mock_time:
        mock_time.time.return_value = t0
        mock_time.monotonic.return_value = t0
        machine.start("SN_TIMEOUT")
        mock_time.time.return_value = t0 + 100.0
        mock_time.monotonic.return_value = t0 + 100.0
        out = machine.check_timeout()
        assert out is not None
        assert out["event"] == "timeout_warn"
        assert out["stop"] is False
        assert machine.status == SOPStatus.RUNNING
        assert machine.check_timeout() is None


def test_timeout_can_stop_line_when_enabled(sample_sop_template):
    """仅当 timeout_stops_line=True 时，超时才进入 TIMEOUT 停线。"""
    template = {
        **sample_sop_template,
        "steps": [
            {**sample_sop_template["steps"][0], "timeout_seconds": 10.0},
            *sample_sop_template["steps"][1:],
        ],
    }
    machine = SOPStateMachine(template, debounce_seconds=0, timeout_stops_line=True)
    t0 = 1_000_000.0
    with patch("src.engine.state_machine.time") as mock_time:
        mock_time.time.return_value = t0
        mock_time.monotonic.return_value = t0
        machine.start("SN_TIMEOUT")
        mock_time.time.return_value = t0 + 100.0
        mock_time.monotonic.return_value = t0 + 100.0
        out = machine.check_timeout()
        assert out is not None
        assert out["event"] == "timeout"
        assert out["stop"] is True
        assert machine.status == SOPStatus.TIMEOUT


def test_reset_after_ng(sample_sop_template):
    """NG 后 reset 恢复为 IDLE，可重新 start。"""
    machine = SOPStateMachine(sample_sop_template, debounce_seconds=0)
    machine.start("SN_NG")
    _advance_step_ng(machine)
    assert machine.status == SOPStatus.STEP_NG
    machine.reset()
    assert machine.status == SOPStatus.IDLE
    assert machine.work_order_sn is None
    machine.start("SN_NEW")
    assert machine.status == SOPStatus.RUNNING
    _advance_step_ok(machine)
    assert machine.current_step_index == 1


def test_reset_after_timeout(sample_sop_template):
    """超时后 reset 清除 TIMEOUT，回到 IDLE。"""
    template = {
        **sample_sop_template,
        "steps": [
            {**sample_sop_template["steps"][0], "timeout_seconds": 5.0},
            *sample_sop_template["steps"][1:],
        ],
    }
    machine = SOPStateMachine(template, debounce_seconds=0, timeout_stops_line=True)
    t0 = 500.0
    with patch("src.engine.state_machine.time") as mock_time:
        mock_time.time.return_value = t0
        mock_time.monotonic.return_value = t0
        machine.start("SN_TO")
        mock_time.time.return_value = t0 + 10.0
        mock_time.monotonic.return_value = t0 + 10.0
        machine.check_timeout()
    assert machine.status == SOPStatus.TIMEOUT
    machine.reset()
    assert machine.status == SOPStatus.IDLE


def test_complete_flow_with_override(sample_sop_template):
    """含 override 的完整流程：首步 OK → 第二步 NG → override → 末步 OK 完成。"""
    machine = SOPStateMachine(sample_sop_template, debounce_seconds=0)
    machine.start("SN_FULL")
    _advance_step_ok(machine)
    assert machine.current_step_index == 1
    assert machine.status == SOPStatus.STEP_OK
    _advance_step_ng(machine)
    assert machine.status == SOPStatus.STEP_NG
    r = machine.override("B001", "跳过误判步骤")
    assert r["event"] == "override_ok"
    assert machine.status == SOPStatus.RUNNING
    _advance_step_ok(machine)
    assert machine.status == SOPStatus.COMPLETE


def test_consecutive_pass_requires_stable_matches(sample_sop_template):
    """连续通过计数：中途不匹配会清零，需重新累计稳定匹配。"""
    machine = SOPStateMachine(sample_sop_template, debounce_seconds=1.0)
    machine.start("SN_STABLE")
    r1 = machine.process_action({"matches_expected": True, "confidence": 0.9})
    assert r1["event"] == "matching"

    r2 = machine.process_action({"matches_expected": False, "idle": False, "confidence": 0.3})
    assert r2["event"] == "observing"

    for _ in range(machine.min_consecutive_pass - 1):
        r = machine.process_action({"matches_expected": True, "confidence": 0.9})
        assert r["event"] == "matching"
    r3 = machine.process_action({"matches_expected": True, "confidence": 0.9})
    assert r3["event"] == "step_ok"


def test_geometry_evidence_is_not_debounced_twice(sample_sop_template):
    machine = SOPStateMachine(sample_sop_template, min_consecutive_pass=3)
    machine.start("SN-GEOMETRY")

    result = machine.process_action(
        {
            "matches_expected": True,
            "confidence": 0.9,
            "evidence_source": "geometry",
        }
    )

    assert result["event"] == "step_ok"
    assert machine.current_step_index == 1


def test_idle_does_not_count_as_ng(sop_machine):
    """等待不是错误：idle 不得累加 NG，也不能把之前的 NG 计数攒成停线。"""
    for _ in range(sop_machine.ng_tolerance):
        result = sop_machine.process_action({"matches_expected": False, "idle": True, "confidence": 0.2})
        assert result["event"] == "observing"
        assert sop_machine.status == SOPStatus.RUNNING

    sop_machine.process_action({"matches_expected": False, "idle": False, "ng_violation": True, "confidence": 0.2})
    idle = sop_machine.process_action({"matches_expected": False, "idle": True, "confidence": 0.2})
    assert idle["event"] == "observing"
    assert sop_machine.status == SOPStatus.RUNNING
    assert sop_machine._consecutive_ng == 0


def test_idle_false_without_defect_does_not_ng(sop_machine):
    """模型把「还没做」标成 idle=false 时，没有 ng_violation 仍不得停线。"""
    for _ in range(sop_machine.ng_tolerance + 2):
        result = sop_machine.process_action({"matches_expected": False, "idle": False, "confidence": 0.9})
        assert result["event"] == "observing"
    assert sop_machine.status == SOPStatus.RUNNING


def test_missing_idle_defaults_to_waiting_not_ng(sop_machine):
    """模型漏写 idle 时，未匹配按等待处理，不能攒成 STEP_NG。"""
    for _ in range(sop_machine.ng_tolerance + 2):
        result = sop_machine.process_action({"matches_expected": False, "confidence": 0.2})
        assert result["event"] == "observing"
    assert sop_machine.status == SOPStatus.RUNNING


def test_zero_timeout_disables_cycle_watch(sample_sop_template):
    template = {
        **sample_sop_template,
        "steps": [
            {**sample_sop_template["steps"][0], "timeout_seconds": 0},
            *sample_sop_template["steps"][1:],
        ],
    }
    machine = SOPStateMachine(template, debounce_seconds=0, timeout_stops_line=True)
    t0 = 10.0
    with patch("src.engine.state_machine.time") as mock_time:
        mock_time.time.return_value = t0
        machine.start("SN_NO_TO")
        mock_time.time.return_value = t0 + 10_000.0
        assert machine.check_timeout() is None
        assert machine.status == SOPStatus.RUNNING


def test_idle_status_initial(sample_sop_template):
    """初始状态为 IDLE。"""
    machine = SOPStateMachine(sample_sop_template, debounce_seconds=0)
    assert machine.status == SOPStatus.IDLE


def test_start_sets_running(sample_sop_template):
    """start 后进入 RUNNING。"""
    machine = SOPStateMachine(sample_sop_template, debounce_seconds=0)
    machine.start("SN_RUN")
    assert machine.status == SOPStatus.RUNNING
    assert machine.work_order_sn == "SN_RUN"


def test_transition_guard_blocks_preexisting_pick_state():
    template = {
        "name": "取放测试",
        "steps": [
            {"name": "取起手机", "action_type": "pick"},
            {"name": "放下手机", "action_type": "place"},
        ],
    }
    machine = SOPStateMachine(template, min_consecutive_pass=2, transition_guard_enabled=True)
    machine.start("SN-TRANSITION")

    preexisting = machine.process_action(
        {
            "matches_expected": True,
            "confidence": 0.99,
            "object_state": {"visible": True, "held": True, "touching_surface": False, "at_target": False},
        }
    )
    assert preexisting["event"] == "transition_pending"
    assert machine.current_step_index == 0

    machine.process_action(
        {
            "matches_expected": False,
            "idle": True,
            "confidence": 0.9,
            "object_state": {"visible": True, "held": False, "touching_surface": True, "at_target": False},
        }
    )
    for _ in range(2):
        result = machine.process_action(
            {
                "matches_expected": True,
                "confidence": 0.95,
                "object_state": {"visible": True, "held": True, "touching_surface": False, "at_target": False},
            }
        )
    assert result["event"] == "step_ok"
    assert machine.current_step_index == 1

    for _ in range(2):
        result = machine.process_action(
            {
                "matches_expected": True,
                "confidence": 0.95,
                "object_state": {"visible": True, "held": False, "touching_surface": True, "at_target": True},
            }
        )
    assert result["event"] == "complete"


def test_transition_guard_rejects_late_repeated_action():
    template = {
        "name": "重复动作测试",
        "steps": [{"name": "第一次取杯", "action_type": "pick"}],
    }
    machine = SOPStateMachine(
        template,
        min_consecutive_pass=1,
        transition_guard_enabled=True,
        transition_window_seconds=8.0,
    )
    machine.start("SN-LATE")
    machine.process_action(
        {
            "matches_expected": False,
            "confidence": 0.99,
            "_step_elapsed_seconds": 1.0,
            "object_state": {
                "visible": True,
                "held": False,
                "touching_surface": True,
                "at_target": False,
            },
        }
    )

    result = machine.process_action(
        {
            "matches_expected": True,
            "confidence": 0.99,
            "_step_elapsed_seconds": 10.5,
            "object_state": {
                "visible": True,
                "held": True,
                "touching_surface": False,
                "at_target": False,
            },
        }
    )

    assert result["event"] == "transition_expired"
    assert result["needs_human_review"] is True
    assert machine.current_step_index == 0


def test_transition_window_starts_when_precondition_is_seen():
    template = {
        "name": "慢节拍测试",
        "steps": [{"name": "取杯", "action_type": "pick"}],
    }
    machine = SOPStateMachine(
        template,
        min_consecutive_pass=1,
        transition_guard_enabled=True,
        transition_window_seconds=8.0,
    )
    machine.start("SN-SLOW-START")
    machine.process_action(
        {
            "matches_expected": False,
            "confidence": 0.99,
            "_step_elapsed_seconds": 20.0,
            "object_state": {"visible": True, "held": False, "touching_surface": True},
        }
    )

    result = machine.process_action(
        {
            "matches_expected": True,
            "confidence": 0.99,
            "_step_elapsed_seconds": 21.0,
            "object_state": {"visible": True, "held": True, "touching_surface": False},
        }
    )

    assert result["event"] == "complete"


def test_ng_requires_confidence_and_consistent_violation_type(sample_sop_template):
    machine = SOPStateMachine(sample_sop_template, ng_tolerance=3, ng_min_confidence=0.85)
    machine.start("SN-NG-EVIDENCE")

    for _ in range(4):
        out = machine.process_action(
            {
                "matches_expected": False,
                "ng_violation": True,
                "violation_type": "wrong_object",
                "confidence": 0.8,
            }
        )
        assert out["event"] == "ng_review"
    assert machine.status == SOPStatus.RUNNING

    machine.process_action({"matches_expected": False, "idle": True, "confidence": 0.9})
    types = ["wrong_object", "dropped", "wrong_object", "dropped"]
    for violation_type in types:
        out = machine.process_action(
            {
                "matches_expected": False,
                "ng_violation": True,
                "violation_type": violation_type,
                "confidence": 0.95,
            }
        )
        assert out["event"] == "ng_pending"
    assert machine.status == SOPStatus.RUNNING

    machine.process_action({"matches_expected": False, "idle": True, "confidence": 0.9})
    for _ in range(3):
        out = machine.process_action(
            {
                "matches_expected": False,
                "ng_violation": True,
                "violation_type": "dropped",
                "confidence": 0.95,
            }
        )
    assert out["event"] == "step_ng"
    assert machine.status == SOPStatus.STEP_NG


def test_reference_alignment_is_generic_transition_evidence():
    template = {
        "name": "无动作插件测试",
        "steps": [{"name": "标准视频步骤", "action_type": "screw"}],
    }
    machine = SOPStateMachine(
        template,
        min_consecutive_pass=5,
        transition_guard_enabled=True,
        transition_window_seconds=1.0,
    )
    machine.start("SN-REFERENCE")

    result = machine.process_action(
        {
            "matches_expected": True,
            "confidence": 0.91,
            "evidence_source": "reference_alignment",
            "_step_elapsed_seconds": 12.0,
        }
    )

    assert result["event"] == "complete"
    assert machine.status == SOPStatus.COMPLETE
