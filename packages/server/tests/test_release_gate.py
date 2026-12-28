"""放行门禁回归：身份串用、漏检、历史异常及人工放行均不能制造合格。"""

from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from shared.run_identity import template_revision
from src.models.alert import AlertEvent
from src.models.completion_check import CompletionCheck
from src.models.material_check import MaterialCheck
from src.models.sop import SOPTemplate
from src.models.station import Station
from src.models.workorder import StepRecord, WorkOrder
from src.services.release_gate import ReleaseBlocked, evaluate_release, require_release


def _snapshot():
    return {
        "name": "门禁验证 SOP",
        "version": "1.0",
        "steps": [
            {"name": "装配", "is_optional": False},
            {"name": "复核", "is_optional": False},
            {"name": "辅助拍照", "is_optional": True},
        ],
        "release_policy": {
            "material_check_required": True,
            "required_bom_items": ["BOM-A"],
            "completion_check_required": True,
        },
    }


async def _order(db, snapshot=None):
    snapshot = deepcopy(_snapshot() if snapshot is None else snapshot)
    station = Station(name="测试工位", edge_device_id=f"EDGE-{uuid4().hex}")
    template = SOPTemplate(name="门禁验证 SOP", steps=snapshot.get("steps", []))
    db.add_all([station, template])
    await db.flush()
    snapshot["id"] = template.id
    wo = WorkOrder(
        sn=f"SN-{uuid4().hex}",
        station_id=station.id,
        sop_template_id=template.id,
        status="running",
        run_id=str(uuid4()),
        station_code=station.edge_device_id,
        template_snapshot=snapshot,
        template_revision=template_revision(snapshot),
    )
    db.add(wo)
    await db.flush()
    return wo


def _step(wo, index=0, result="OK", **detail_changes):
    return StepRecord(
        workorder_id=wo.id,
        event_id=f"EV-{uuid4().hex}",
        step_index=index,
        step_name=wo.template_snapshot["steps"][index]["name"],
        result=result,
        detail={
            "event": "complete" if index == 1 and result == "OK" else "step_ok",
            "run_id": wo.run_id,
            "template_revision": wo.template_revision,
            "station_id": wo.station_code,
            **detail_changes,
        },
    )


def _material(wo, result="OK", item="BOM-A"):
    return MaterialCheck(workorder_id=wo.id, bom_item=item, result=result)


def _completion(wo, result="PASS", items=None):
    return CompletionCheck(
        workorder_id=wo.id,
        result=result,
        check_items=[{"name": "装配完整", "passed": True}] if items is None else items,
    )


async def _valid_evidence(db, wo):
    db.add_all([_step(wo, 0), _step(wo, 1), _material(wo), _completion(wo)])
    await db.flush()


@pytest.mark.asyncio
async def test_complete_evidence_passes_without_committing_or_changing_status(db_session, monkeypatch):
    wo = await _order(db_session)
    await _valid_evidence(db_session, wo)
    commit = AsyncMock(side_effect=AssertionError("门禁不应提交事务"))
    monkeypatch.setattr(db_session, "commit", commit)

    assert await evaluate_release(db_session, wo) == []
    await require_release(db_session, wo)

    assert wo.status == "running"
    assert wo.end_time is None
    commit.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["run_id", "template_revision", "station_code", "station_id", "sop_template_id"])
async def test_legacy_or_incomplete_identity_cannot_release(db_session, field):
    wo = await _order(db_session)
    await _valid_evidence(db_session, wo)
    setattr(wo, field, None)
    with db_session.no_autoflush:
        reasons = await evaluate_release(db_session, wo)
    assert any(field in reason for reason in reasons)


@pytest.mark.asyncio
async def test_mutating_snapshot_after_start_is_detected(db_session):
    wo = await _order(db_session)
    await _valid_evidence(db_session, wo)
    changed = deepcopy(wo.template_snapshot)
    changed["release_policy"]["completion_check_required"] = False
    wo.template_snapshot = changed
    reasons = await evaluate_release(db_session, wo)
    assert any("哈希不一致" in reason for reason in reasons)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["no_steps", "no_policy", "empty_bom", "string_boolean"])
async def test_incomplete_release_configuration_fails_closed(db_session, change):
    snapshot = _snapshot()
    if change == "no_steps":
        snapshot["steps"] = []
    elif change == "no_policy":
        snapshot.pop("release_policy")
    elif change == "empty_bom":
        snapshot["release_policy"]["required_bom_items"] = []
    else:
        snapshot["release_policy"]["material_check_required"] = "false"
    wo = await _order(db_session, snapshot)
    with pytest.raises(ReleaseBlocked) as exc:
        await require_release(db_session, wo)
    assert exc.value.reasons
    assert "工单不可放行" in str(exc.value)


@pytest.mark.asyncio
async def test_other_run_same_sn_cannot_supply_missing_step_or_checks(db_session):
    current = await _order(db_session)
    other = await _order(db_session)
    other.sn = current.sn
    await _valid_evidence(db_session, other)
    reasons = await evaluate_release(db_session, current)
    assert any("必做步骤未通过" in reason for reason in reasons)
    assert any("必检物料未通过" in reason for reason in reasons)
    assert any("缺少本次运行的完工检验" in reason for reason in reasons)


@pytest.mark.asyncio
@pytest.mark.parametrize("result", ["NG", "TIMEOUT", "REVIEW", "ERROR", "OVERRIDE", "UNKNOWN"])
async def test_historical_step_failure_is_not_erased_by_later_ok(db_session, result):
    wo = await _order(db_session)
    db_session.add(_step(wo, result=result))
    await _valid_evidence(db_session, wo)
    reasons = await evaluate_release(db_session, wo)
    assert any("步骤记录" in reason and result in reason for reason in reasons)


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["run_id", "template_revision", "station_id"])
async def test_wrong_identity_step_is_blocked_even_with_later_valid_record(db_session, field):
    wo = await _order(db_session)
    db_session.add(_step(wo, **{field: "OTHER-RUN"}))
    await _valid_evidence(db_session, wo)
    reasons = await evaluate_release(db_session, wo)
    assert any("不匹配本次运行身份" in reason for reason in reasons)


@pytest.mark.asyncio
async def test_optional_skip_is_allowed_but_required_skip_is_blocked(db_session):
    wo = await _order(db_session)
    await _valid_evidence(db_session, wo)
    db_session.add(_step(wo, index=2, result="SKIP"))
    assert await evaluate_release(db_session, wo) == []
    db_session.add(_step(wo, index=0, result="SKIP"))
    assert any("SKIP" in reason for reason in await evaluate_release(db_session, wo))


@pytest.mark.asyncio
async def test_open_alert_blocks_until_acknowledged(db_session):
    wo = await _order(db_session)
    await _valid_evidence(db_session, wo)
    alert = AlertEvent(workorder_id=wo.id, alert_type="STEP_NG", acknowledged="0")
    db_session.add(alert)
    assert any("未关闭报警" in reason for reason in await evaluate_release(db_session, wo))
    alert.acknowledged = "1"
    assert await evaluate_release(db_session, wo) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("result", ["NG", "WARN", "UNKNOWN"])
async def test_historical_material_exception_is_not_erased_by_later_ok(db_session, result):
    wo = await _order(db_session)
    db_session.add(_material(wo, result=result))
    await _valid_evidence(db_session, wo)
    assert any("物料检验" in reason and result in reason for reason in await evaluate_release(db_session, wo))


@pytest.mark.asyncio
async def test_every_configured_bom_item_is_required(db_session):
    snapshot = _snapshot()
    snapshot["release_policy"]["required_bom_items"].append("BOM-B")
    wo = await _order(db_session, snapshot)
    await _valid_evidence(db_session, wo)
    assert "必检物料未通过：BOM-B" in await evaluate_release(db_session, wo)


@pytest.mark.asyncio
@pytest.mark.parametrize("result", ["FAIL", "REVIEW", "REWORK", "ERROR", "UNKNOWN"])
async def test_historical_completion_exception_is_not_erased_by_later_pass(db_session, result):
    wo = await _order(db_session)
    db_session.add(_completion(wo, result=result))
    await _valid_evidence(db_session, wo)
    assert any("完工检验" in reason and result in reason for reason in await evaluate_release(db_session, wo))


@pytest.mark.asyncio
@pytest.mark.parametrize("items", [
    [],
    [{"name": "仅有名称"}],
    [{"name": "未通过", "passed": False}],
    [{"name": "字符串不能当布尔值", "passed": "true"}],
    [{"name": "矛盾结果", "passed": True, "result": "FAIL"}],
    [{"passed": True}],
    [{"name": "重复", "passed": True}, {"name": "重复", "result": "PASS"}],
])
async def test_pass_label_without_valid_item_evidence_cannot_release(db_session, items):
    wo = await _order(db_session)
    db_session.add(_completion(wo, items=items))
    await _valid_evidence(db_session, wo)
    assert any("有效检查清单" in reason for reason in await evaluate_release(db_session, wo))


@pytest.mark.asyncio
async def test_explicitly_disabled_checks_need_no_fabricated_records(db_session):
    snapshot = _snapshot()
    snapshot["release_policy"] = {
        "material_check_required": False,
        "required_bom_items": [],
        "completion_check_required": False,
    }
    wo = await _order(db_session, snapshot)
    db_session.add_all([_step(wo, 0), _step(wo, 1)])
    assert await evaluate_release(db_session, wo) == []
    db_session.add(_completion(wo, result="FAIL"))
    assert any("FAIL" in reason for reason in await evaluate_release(db_session, wo))


@pytest.mark.asyncio
async def test_completion_item_explicit_result_is_supported(db_session):
    wo = await _order(db_session)
    db_session.add_all([
        _step(wo, 0), _step(wo, 1), _material(wo),
        _completion(wo, items=[{"name": "外观", "result": "PASS"}, {"name": "安装", "result": "OK"}]),
    ])
    assert await evaluate_release(db_session, wo) == []


@pytest.mark.asyncio
async def test_aborted_run_cannot_be_eligible(db_session):
    wo = await _order(db_session)
    await _valid_evidence(db_session, wo)
    wo.status = "aborted"
    assert any("终止" in r for r in await evaluate_release(db_session, wo))


@pytest.mark.asyncio
async def test_snapshot_id_mismatch_cannot_pass(db_session):
    wo = await _order(db_session)
    await _valid_evidence(db_session, wo)
    snapshot = deepcopy(wo.template_snapshot)
    snapshot["id"] = wo.sop_template_id + 1
    wo.template_snapshot = snapshot
    wo.template_revision = template_revision(snapshot)
    assert any("快照 ID" in r for r in await evaluate_release(db_session, wo))


@pytest.mark.asyncio
async def test_conflicting_pass_and_defect_blocks(db_session):
    wo = await _order(db_session)
    await _valid_evidence(db_session, wo)
    completion = _completion(wo)
    completion.defects = "破损"
    db_session.add(completion)
    await db_session.flush()
    assert any("缺陷" in r for r in await evaluate_release(db_session, wo))
