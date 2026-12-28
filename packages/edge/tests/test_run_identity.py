"""工单身份、冻结模板与演示隔离的离线回归。"""

import copy
from types import SimpleNamespace

import pytest

from src.engine.state_machine import SOPStateMachine, SOPStatus
from src.main import (
    _bind_event_identity,
    _control_matches_run,
    _load_sop_template,
    _start_bound_run,
    _validate_run_command,
    _validate_runtime_mode,
)
from shared.run_identity import template_revision


@pytest.fixture
def start_command():
    snapshot = {
        "id": 7, "name": "装配 SOP", "version": "1.2",
        "steps": [{"name": "安装螺丝", "action_type": "screw"}],
        "release_policy": {"require_material_check": True},
    }
    return {
        "command": "start_workorder", "workorder_id": 12, "work_order_sn": "SN-1",
        "run_id": "de62b356-6eb6-4854-b397-745ddcde03cf", "station_code": "ST-01",
        "sop_template_id": 7, "template_snapshot": snapshot,
        "template_revision": template_revision(snapshot),
    }


def test_accepts_frozen_snapshot_and_defensively_copies_it(start_command):
    identity, snapshot = _validate_run_command(start_command, "ST-01")
    start_command["template_snapshot"]["steps"][0]["name"] = "更改后的在线模板"
    assert snapshot["steps"][0]["name"] == "安装螺丝"
    assert identity["workorder_id"] == 12
    assert identity["sop_template_id"] == 7


@pytest.mark.parametrize("missing", [
    "workorder_id", "work_order_sn", "run_id", "station_code", "sop_template_id",
    "template_snapshot", "template_revision",
])
def test_missing_binding_rejects_start_without_changing_fsm(start_command, missing):
    start_command.pop(missing)
    machine = SOPStateMachine({"name": "待命", "steps": []})
    with pytest.raises(ValueError):
        _start_bound_run(machine, start_command, "ST-01")
    assert machine.status is SOPStatus.IDLE
    assert machine.steps == []
    assert machine.work_order_sn is None


@pytest.mark.parametrize("key,value", [
    ("workorder_id", True), ("workorder_id", 0), ("sop_template_id", "7"),
    ("run_id", "not-a-uuid"), ("station_code", "ST-02"),
    ("template_revision", "0" * 64),
])
def test_invalid_identity_rejected(start_command, key, value):
    start_command[key] = value
    with pytest.raises(ValueError):
        _validate_run_command(start_command, "ST-01")


@pytest.mark.parametrize("mutation", [
    {"id": 8}, {"steps": []}, {"steps": [{}]}, {"release_policy": None},
    {"version": ""}, {"name": ""},
])
def test_invalid_snapshot_rejected_even_with_matching_hash(start_command, mutation):
    start_command["template_snapshot"].update(mutation)
    start_command["template_revision"] = template_revision(start_command["template_snapshot"])
    with pytest.raises(ValueError):
        _validate_run_command(start_command, "ST-01")


def test_changed_steps_with_old_revision_rejected(start_command):
    start_command["template_snapshot"]["steps"][0]["name"] = "放宽后的判据"
    with pytest.raises(ValueError, match="摘要"):
        _validate_run_command(start_command, "ST-01")


def test_bound_start_uses_only_snapshot_and_refuses_midrun_replacement(start_command):
    machine = SOPStateMachine({"name": "待命", "steps": []})
    identity = _start_bound_run(machine, start_command, "ST-01")
    assert machine.status is SOPStatus.RUNNING
    assert machine.template_name == "装配 SOP"
    assert machine.steps[0].name == "安装螺丝"
    assert machine.run_identity == identity
    with pytest.raises(ValueError, match="非 IDLE"):
        _start_bound_run(machine, start_command, "ST-01")
    assert machine.run_identity["run_id"] == start_command["run_id"]


def test_explicit_template_failure_never_requests_other_templates(monkeypatch):
    calls = []

    def failed_get(url, **kwargs):
        calls.append(url)
        return SimpleNamespace(status_code=404)

    monkeypatch.setattr("requests.get", failed_get)
    monkeypatch.setenv("SOP_ENV", "development")
    with pytest.raises(ValueError, match="加载失败"):
        _load_sop_template(7)
    assert len(calls) == 1
    assert calls[0].endswith("/api/edge/sop-templates/7")


def test_no_template_id_does_not_query_first_active_template(monkeypatch):
    monkeypatch.delenv("SOP_TEMPLATE_ID", raising=False)
    monkeypatch.setenv("SOP_ENV", "development")
    monkeypatch.setattr("requests.get", lambda *args, **kwargs: pytest.fail("不应读取任意模板"))
    with pytest.raises(ValueError, match="必须指定"):
        _load_sop_template()


def test_retry_event_keeps_original_run_and_quality_pending(start_command):
    identity, _ = _validate_run_command(start_command, "ST-01")
    event = _bind_event_identity({"event": "complete", "result": "OK", "run_id": "wrong"}, identity)
    identity["run_id"] = "new-run"
    assert event["run_id"] == start_command["run_id"]
    assert event["operation_complete"] is True
    assert event["quality_release_status"] == "pending"
    assert event["demo"] is False


def test_demo_event_is_explicitly_marked():
    event = _bind_event_identity({"event": "complete"}, {"demo": True, "run_id": "demo-run"})
    assert event["demo"] is True


@pytest.mark.parametrize("flag", ["SOP_AUTO_START", "SOP_AUTO_RECOVER"])
def test_production_refuses_demo_and_automatic_recovery(monkeypatch, flag):
    monkeypatch.setenv("SOP_ENV", "production")
    monkeypatch.setenv(flag, "1")
    with pytest.raises(RuntimeError, match="生产环境禁止"):
        _validate_runtime_mode()


@pytest.mark.parametrize("command_name", ["override", "reset"])
def test_old_control_command_cannot_target_new_run(start_command, command_name):
    identity, _ = _validate_run_command(start_command, "ST-01")
    control = {**identity, "command": command_name}
    assert _control_matches_run(control, identity, "ST-01")
    retry_identity = copy.deepcopy(identity)
    retry_identity["run_id"] = "ce62b356-6eb6-4854-b397-745ddcde03cf"
    assert not _control_matches_run(control, retry_identity, "ST-01")
    assert not _control_matches_run({"command": command_name}, identity, "ST-01")
