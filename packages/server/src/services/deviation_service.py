"""人工特批只记录双人原因，不把工单改成自动合格。"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.operations import DeviationApproval
from src.models.override_log import OverrideLog
from src.models.workorder import WorkOrder

APPROVER_ROLES = {"admin", "quality", "supervisor"}


class DeviationError(ValueError):
    pass


async def request_deviation(
    db: AsyncSession,
    wo: WorkOrder,
    *,
    user_id: int,
    reason_code: str,
    reason_text: str,
) -> DeviationApproval:
    if wo.status not in {"running", "awaiting_review"} or not wo.run_id:
        raise DeviationError("只有未结束且有运行身份的工单可以申请特批")
    code = reason_code.strip()
    if not code:
        raise DeviationError("必须填写原因码")
    row = DeviationApproval(
        workorder_id=wo.id,
        run_id=wo.run_id,
        reason_code=code[:64],
        reason_text=reason_text.strip()[:500],
        requested_by=user_id,
        status="pending",
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


async def approve_deviation(
    db: AsyncSession,
    approval_id: int,
    *,
    user_id: int,
    role: str,
) -> DeviationApproval:
    if role not in APPROVER_ROLES:
        raise DeviationError("只有质量、班长或管理员可以批准特批")
    row = (
        await db.execute(select(DeviationApproval).where(DeviationApproval.id == approval_id).with_for_update())
    ).scalar_one_or_none()
    if row is None:
        raise DeviationError("特批单不存在")
    if row.status != "pending":
        raise DeviationError("特批单不在待批准状态")
    if row.requested_by == user_id:
        raise DeviationError("批准人不能是申请人")
    wo = (await db.execute(select(WorkOrder).where(WorkOrder.id == row.workorder_id))).scalar_one_or_none()
    if wo is None or wo.run_id != row.run_id or wo.status not in {"running", "awaiting_review"}:
        raise DeviationError("特批范围已不匹配当前运行")
    row.status = "approved"
    row.approved_by = user_id
    row.approved_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(row)
    return row


async def execute_deviation(db: AsyncSession, approval_id: int, *, user_id: int, role: str) -> DeviationApproval:
    """执行回执写入放行日志，工单仍保持待复核，不能变成 done。"""
    if role not in APPROVER_ROLES:
        raise DeviationError("只有质量、班长或管理员可以执行特批")
    row = (
        await db.execute(select(DeviationApproval).where(DeviationApproval.id == approval_id).with_for_update())
    ).scalar_one_or_none()
    if row is None or row.status != "approved":
        raise DeviationError("特批单尚未批准")
    wo = (await db.execute(select(WorkOrder).where(WorkOrder.id == row.workorder_id).with_for_update())).scalar_one()
    if wo.run_id != row.run_id:
        raise DeviationError("特批不能作用到其他运行")
    if wo.status not in {"running", "awaiting_review"}:
        raise DeviationError("已结束工单不能再执行特批")
    row.status = "executed"
    row.executed_at = datetime.now(timezone.utc)
    if wo.status == "running":
        wo.status = "awaiting_review"
    db.add(
        OverrideLog(
            workorder_id=wo.id,
            step_index=0,
            operator_badge=str(user_id),
            reason=f"特批 {row.reason_code}: {row.reason_text}",
        )
    )
    wo.extra = {
        **(wo.extra or {}),
        "deviation": {
            "id": row.id,
            "reason_code": row.reason_code,
            "manual_release": True,
        },
    }
    from src.services.outbox_service import replace_disposition

    await replace_disposition(db, wo, "hold")
    await db.commit()
    await db.refresh(row)
    return row
