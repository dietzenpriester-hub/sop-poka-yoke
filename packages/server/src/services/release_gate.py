"""统一完工门禁：只读取本次运行证据，不提交事务或代替异常处置。"""

from __future__ import annotations

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.protocol import _ensure_shared_importable
from src.models.alert import AlertEvent
from src.models.completion_check import CompletionCheck
from src.models.material_check import MaterialCheck
from src.models.workorder import StepRecord, WorkOrder

_ensure_shared_importable()
from shared.fixture_pilot import is_pilot, validate_pilot  # noqa: E402
from shared.run_identity import template_revision  # noqa: E402


class ReleaseBlocked(ValueError):
    """调用方应保留原状态，并将阻断原因呈现给操作人员。"""

    def __init__(self, reasons: list[str]) -> None:
        self.reasons = list(reasons)
        super().__init__("工单不可放行：" + "；".join(self.reasons))


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _result(value: object) -> str:
    return _text(value).upper()


def completion_items_valid(items: object) -> bool:
    """严格识别逐项通过；不把非空字符串或仅有检查项名称当成合格。"""
    if not isinstance(items, list) or not items:
        return False
    names: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            return False
        name = _text(item.get("name"))
        if not name or name in names:
            return False
        names.add(name)
        if "passed" not in item and "result" not in item:
            return False
        if "passed" in item and item["passed"] is not True:
            return False
        if "result" in item and _result(item["result"]) not in {"PASS", "OK"}:
            return False
    return True


def bound_items(wo: WorkOrder, payload: dict) -> list:
    """只保留来源声明的运行与版本，不能从数据库为缺失的证据补身份。"""
    items = payload.get("check_items")
    if not isinstance(items, list):
        return []
    if not is_pilot(wo.template_snapshot):
        return items
    identity = {key: payload.get(key) for key in ("run_id", "template_revision")}
    if identity != {"run_id": wo.run_id, "template_revision": wo.template_revision}:
        raise ValueError("完工证据的运行或模板版本不匹配")
    return [{**identity, **item} if isinstance(item, dict) else item for item in items]


def completion_matches(wo: WorkOrder, items: object, *, automatic: bool = False) -> bool:
    """试点三条路径共用已冻结的成品清单；旧版自动检查仍按步骤核对。"""
    if not completion_items_valid(items):
        return False
    snapshot = wo.template_snapshot or {}
    if is_pilot(snapshot):
        pilot = snapshot["release_policy"]["pilot"]
        if not isinstance(pilot, dict) or not isinstance(pilot.get("items"), list):
            return False
        expected = pilot["items"]
        if not wo.run_id or not wo.template_revision or any(
            item.get("template_revision") != wo.template_revision or item.get("run_id") != wo.run_id
            for item in items
        ):
            return False
    elif automatic:
        expected = [_text(step.get("name")) for step in snapshot.get("steps", [])]
    else:
        return True
    return all(isinstance(n, str) for n in expected) and sorted(
        _text(item["name"]) for item in items
    ) == sorted(expected)


async def evaluate_release(db: AsyncSession, wo: WorkOrder) -> list[str]:
    """返回全部阻断原因。历史异常本批不自动消除，返工须建立新运行。"""
    reasons: list[str] = []
    if wo.status not in {"running", "awaiting_review", "done"}:
        reasons.append("工单已终止或状态无效")
    if (wo.extra or {}).get("integrity_issues"):
        reasons.append("本次运行存在消息完整性冲突，须核对后重新开测")
    if (wo.extra or {}).get("deviation"):
        reasons.append("已执行人工特批，不能转为自动合格")
    identity_fields = ("run_id", "template_revision", "station_code", "sn")
    for field in identity_fields:
        if not _text(getattr(wo, field, None)):
            reasons.append(f"缺少运行身份字段：{field}")
    for field in ("id", "station_id", "sop_template_id"):
        if not getattr(wo, field, None):
            reasons.append(f"缺少运行身份字段：{field}")

    snapshot = getattr(wo, "template_snapshot", None)
    if not isinstance(snapshot, dict) or not snapshot:
        reasons.append("缺少冻结的 SOP 快照")
        snapshot = {}
    else:
        if snapshot.get("id") != wo.sop_template_id:
            reasons.append("SOP 快照 ID 与工单绑定模板不一致")
        if not _text(snapshot.get("name")) or not _text(snapshot.get("version")):
            reasons.append("SOP 快照缺少名称或版本")
        try:
            actual_revision = template_revision(snapshot)
        except (TypeError, ValueError, OverflowError):
            actual_revision = None
        if actual_revision != getattr(wo, "template_revision", None):
            reasons.append("SOP 快照与冻结版本哈希不一致")

    steps = snapshot.get("steps")
    if not isinstance(steps, list) or not steps:
        reasons.append("SOP 快照缺少有效步骤")
        steps = []
    valid_steps: dict[int, dict] = {}
    for index, step in enumerate(steps):
        if not isinstance(step, dict) or not _text(step.get("name")):
            reasons.append(f"SOP 第 {index + 1} 步定义无效")
        elif type(step.get("is_optional", False)) is not bool:
            reasons.append(f"SOP 第 {index + 1} 步可选标志无效")
        else:
            valid_steps[index] = step
    if not any(not step.get("is_optional", False) for step in valid_steps.values()):
        reasons.append("SOP 至少需要一个必做步骤")

    policy = snapshot.get("release_policy")
    if not isinstance(policy, dict):
        reasons.append("缺少明确的放行策略")
        policy = {}
    for key in ("material_check_required", "completion_check_required"):
        if type(policy.get(key)) is not bool:
            reasons.append(f"放行策略未明确配置：{key}")
    bom_items = policy.get("required_bom_items")
    if (
        not isinstance(bom_items, list)
        or any(not _text(item) for item in bom_items)
        or len({_text(item) for item in bom_items}) != len(bom_items)
    ):
        reasons.append("放行策略的必检 BOM 清单无效")
        bom_items = []
    else:
        bom_items = [_text(item) for item in bom_items]
    if policy.get("material_check_required") is True and not bom_items:
        reasons.append("要求物料检验，但未配置必检 BOM 项")
    if policy.get("material_check_required") is False and bom_items:
        reasons.append("物料检验关闭与非空必检 BOM 清单冲突")

    # 不查询无归属的历史数据；身份不完整的工单始终保持阻断。
    if not getattr(wo, "id", None):
        return reasons

    records = (
        (await db.execute(select(StepRecord).where(StepRecord.workorder_id == wo.id).order_by(StepRecord.id)))
        .scalars()
        .all()
    )
    ok_indices: set[int] = set()
    operation_complete = False
    strict = is_pilot(snapshot)
    if strict:
        try:
            validate_pilot(snapshot)
        except ValueError as exc:
            reasons.append(str(exc))
        startup = (wo.extra or {}).get("startup") or {}
        if startup.get("state") != "started" or not startup.get("attempt_id"):
            reasons.append("缺少本次试点的启动确认")
        if len(records) != len(steps):
            reasons.append("试点步骤事件数量不完整或重复")
    for record in records:
        detail = record.detail if isinstance(record.detail, dict) else {}
        if strict:
            expected_event = "complete" if record.step_index == len(steps) - 1 else "step_ok"
            if (detail.get("attempt_id") != startup.get("attempt_id")
                    or type(detail.get("sequence")) is not int
                    or detail["sequence"] != record.step_index + 1
                    or detail.get("event") != expected_event):
                reasons.append(f"步骤记录 {record.id} 的执行批次、顺序或结束位置不符")
        identity_ok = (
            detail.get("run_id") == getattr(wo, "run_id", None)
            and detail.get("template_revision") == getattr(wo, "template_revision", None)
            and detail.get("station_id") == getattr(wo, "station_code", None)
        )
        if not identity_ok:
            reasons.append(f"步骤记录 {record.id} 缺少或不匹配本次运行身份")
        step = valid_steps.get(record.step_index)
        if step is None or record.step_name != step["name"]:
            reasons.append(f"步骤记录 {record.id} 与冻结 SOP 步骤不一致")
        result = _result(record.result)
        optional_skip = result == "SKIP" and step is not None and step.get("is_optional") is True
        if result != "OK" and not optional_skip:
            reasons.append(f"步骤记录 {record.id} 存在未处置结果：{result or 'UNKNOWN'}")
        if result == "OK" and identity_ok and step is not None and record.step_name == step["name"]:
            ok_indices.add(record.step_index)
            if detail.get("event") == "complete" and _text(record.event_id):
                operation_complete = True
    if not operation_complete:
        reasons.append("缺少本次运行的作业结束事件")
    for index, step in valid_steps.items():
        if not step.get("is_optional", False) and index not in ok_indices:
            reasons.append(f"必做步骤未通过：第 {index + 1} 步 {step['name']}")

    open_alerts = (
        (
            await db.execute(
                select(AlertEvent.id)
                .where(
                    AlertEvent.workorder_id == wo.id,
                    or_(AlertEvent.acknowledged.is_(None), AlertEvent.acknowledged != "1"),
                )
                .order_by(AlertEvent.id)
            )
        )
        .scalars()
        .all()
    )
    if open_alerts:
        reasons.append("存在未关闭报警：" + ", ".join(map(str, open_alerts)))

    materials = (
        (await db.execute(select(MaterialCheck).where(MaterialCheck.workorder_id == wo.id).order_by(MaterialCheck.id)))
        .scalars()
        .all()
    )
    latest_materials: dict[str, MaterialCheck] = {}
    for check in materials:
        latest_materials[_text(check.bom_item)] = check
        if _result(check.result) != "OK":
            reasons.append(f"物料检验 {check.id} 存在未处置结果：{_result(check.result) or 'UNKNOWN'}")
    if policy.get("material_check_required") is True:
        for item in bom_items:
            latest = latest_materials.get(item)
            if latest is None or _result(latest.result) != "OK":
                reasons.append(f"必检物料未通过：{item}")

    completions = (
        (
            await db.execute(
                select(CompletionCheck).where(CompletionCheck.workorder_id == wo.id).order_by(CompletionCheck.id)
            )
        )
        .scalars()
        .all()
    )
    for check in completions:
        result = _result(check.result)
        if result != "PASS":
            reasons.append(f"完工检验 {check.id} 存在未处置结果：{result or 'UNKNOWN'}")
        elif not completion_matches(wo, check.check_items):
            reasons.append(f"完工检验 {check.id} 缺少逐项通过的有效检查清单")
        if _text(check.defects):
            reasons.append(f"完工检验 {check.id} 仍记录有缺陷")
    if policy.get("completion_check_required") is True and not completions:
        reasons.append("缺少本次运行的完工检验")
    return reasons


async def require_release(db: AsyncSession, wo: WorkOrder) -> None:
    """未满足放行条件时抛出可向 API 调用方解释的业务异常。"""
    reasons = await evaluate_release(db, wo)
    if reasons:
        raise ReleaseBlocked(reasons)
