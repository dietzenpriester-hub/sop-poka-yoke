"""workflow.v1 配置校验与快照编译。"""

from copy import deepcopy

import pytest

from shared.run_identity import template_revision
from shared.workflow.demo import DEMO_DOCUMENT
from shared.workflow.errors import WorkflowValidationError
from shared.workflow.schema import compile_station, validate_workflow


def test_demo_document_compiles_two_station_snapshots():
    checked = validate_workflow(DEMO_DOCUMENT)
    assert checked["ready"] is True
    snap_a = compile_station(DEMO_DOCUMENT, "DEMO-A")
    snap_b = compile_station(DEMO_DOCUMENT, "DEMO-B")
    assert snap_a["release_allowed"] is False
    assert snap_a["station"]["slots"]["S1"] != snap_b["station"]["slots"]["S1"]
    assert snap_a["config_revision"] != snap_b["config_revision"]
    assert snap_a["config_revision"] == template_revision(
        {key: value for key, value in snap_a.items() if key != "config_revision"}
    )


def test_cycle_and_unknown_slot_are_rejected_before_run():
    cyclic = deepcopy(DEMO_DOCUMENT)
    cyclic["process"]["steps"][0]["depends_on"] = ["before_close"]
    with pytest.raises(WorkflowValidationError) as cyclic_err:
        validate_workflow(cyclic)
    assert any("成环" in item["reason"] for item in cyclic_err.value.issues)

    unknown = deepcopy(DEMO_DOCUMENT)
    unknown["process"]["steps"][0]["slot_id"] = "S9"
    with pytest.raises(WorkflowValidationError) as slot_err:
        compile_station(unknown, "DEMO-A")
    assert any("S9" in item["reason"] or "未绑定" in item["reason"] for item in slot_err.value.issues)


def test_unknown_field_and_script_are_rejected():
    extra = deepcopy(DEMO_DOCUMENT)
    extra["process"]["steps"][0]["mystery"] = 1
    with pytest.raises(WorkflowValidationError) as extra_err:
        validate_workflow(extra)
    assert any(item["path"].endswith("mystery") for item in extra_err.value.issues)

    scripted = deepcopy(DEMO_DOCUMENT)
    scripted["process"]["script"] = "pass"
    with pytest.raises(WorkflowValidationError) as script_err:
        validate_workflow(scripted)
    assert any("脚本" in item["reason"] for item in script_err.value.issues)


def test_draft_can_save_unbound_station_gaps():
    draft = deepcopy(DEMO_DOCUMENT)
    draft["station_profiles"][0]["slots"] = {"S1": [0.1, 0.3, 0.4, 0.8]}
    checked = validate_workflow(draft, draft=True)
    assert checked["ready"] is False
    assert checked["gaps"]
    with pytest.raises(WorkflowValidationError):
        validate_workflow(draft, draft=False)


def test_quantity_must_be_positive_integer():
    bad = deepcopy(DEMO_DOCUMENT)
    bad["process"]["steps"][0]["required_qty"] = 0
    with pytest.raises(WorkflowValidationError) as err:
        validate_workflow(bad)
    assert any("正整数" in item["reason"] for item in err.value.issues)
