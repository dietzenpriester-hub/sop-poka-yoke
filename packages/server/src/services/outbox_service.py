"""事务内写入出站记录，提交后再投递。投递失败保持可重试。"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import settings
from src.models.operations import IntegrationOutbox
from src.models.workorder import WorkOrder
from src.services.mes_adapter import MESAdapter, MesNotConfigured
from src.services.release_gate import evaluate_release
from shared.fixture_pilot import is_pilot


def enqueue_disposition(db: AsyncSession, wo: WorkOrder, event_type: str) -> IntegrationOutbox:
    row = IntegrationOutbox(
        aggregate_type="workorder",
        aggregate_id=wo.id,
        event_type=event_type,
        payload={
            "workorder_id": wo.id,
            "sn": wo.sn,
            "run_id": wo.run_id,
            "station_code": wo.station_code,
            "status": wo.status,
            "event_type": event_type,
        },
        status="simulated" if is_pilot(wo.template_snapshot) else "pending",
        attempts=0,
    )
    db.add(row)
    return row


async def replace_disposition(db: AsyncSession, wo: WorkOrder, event_type: str) -> None:
    """调用方持工单行锁。在同一事务中废止未送达的旧处置，保留历史供追溯。"""
    await db.execute(
        update(IntegrationOutbox)
        .where(
            IntegrationOutbox.aggregate_type == "workorder",
            IntegrationOutbox.aggregate_id == wo.id,
            IntegrationOutbox.status == "pending",
        )
        .values(status="superseded", last_error="有更新的工单处置")
    )
    enqueue_disposition(db, wo, event_type)


async def _current(db: AsyncSession, row: IntegrationOutbox, wo: WorkOrder | None) -> bool:
    payload = row.payload
    if (wo is None or not wo.run_id or is_pilot(wo.template_snapshot)
            or not isinstance(payload, dict) or row.aggregate_type != "workorder"):
        return False
    expected = {
        "workorder_id": wo.id,
        "sn": wo.sn,
        "run_id": wo.run_id,
        "station_code": wo.station_code,
        "status": wo.status,
        "event_type": row.event_type,
    }
    if any(payload.get(k) != v for k, v in expected.items()):
        return False
    newer = await db.scalar(
        select(IntegrationOutbox.id)
        .where(
            IntegrationOutbox.aggregate_type == "workorder",
            IntegrationOutbox.aggregate_id == wo.id,
            IntegrationOutbox.id > row.id,
        )
        .limit(1)
    )
    if newer is not None:
        return False
    if row.event_type == "release":
        return wo.status == "done" and not await evaluate_release(db, wo)
    if row.event_type == "hold":
        return wo.status in {"running", "awaiting_review"}
    return row.event_type == "abort" and wo.status == "aborted"


async def dispatch_pending(db: AsyncSession, adapter: MESAdapter | None = None, *, limit: int = 20) -> dict:
    adapter = adapter or MESAdapter(settings.MES_API_URL)
    candidates = (
        await db.execute(
            select(IntegrationOutbox.id, IntegrationOutbox.aggregate_id)
            .where(IntegrationOutbox.status == "pending")
            .order_by(IntegrationOutbox.id)
            .limit(limit)
        )
    ).all()
    sent = 0
    pending = 0
    for row_id, wo_id in candidates:
        # 与证据写入保持相同加锁顺序。每轮仅锁一张工单，重读排队期间的最新状态。
        wo = await db.scalar(
            select(WorkOrder).where(WorkOrder.id == wo_id).with_for_update().execution_options(populate_existing=True)
        )
        row = await db.scalar(
            select(IntegrationOutbox)
            .where(
                IntegrationOutbox.id == row_id,
                IntegrationOutbox.status == "pending",
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if row is None:
            await db.commit()
            continue
        if not await _current(db, row, wo):
            row.status = "superseded"
            row.last_error = "工单身份、最新处置或放行条件已改变"
            await db.commit()
            continue
        payload = {**row.payload, "disposition_version": row.id, "idempotency_key": f"{wo.run_id}:{row.id}"}
        row.attempts = int(row.attempts or 0) + 1
        try:
            accepted = await adapter.push_workorder_result(
                str(payload.get("sn") or ""),
                str(payload.get("status") or row.event_type),
                payload,
            )
            if accepted is not True:
                raise RuntimeError("MES 未确认接收")
        except MesNotConfigured as exc:
            row.last_error = str(exc)
            row.attempts -= 1
            pending += 1
        except Exception as exc:
            row.last_error = str(exc)[:500]
            row.status = "failed" if row.attempts >= 5 else "pending"
            if row.status == "pending":
                pending += 1
        else:
            row.status = "sent"
            row.sent_at = datetime.now(timezone.utc)
            row.last_error = ""
            sent += 1
        await db.commit()
    return {"sent": sent, "pending": pending, "seen": len(candidates)}
