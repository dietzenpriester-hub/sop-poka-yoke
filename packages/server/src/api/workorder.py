"""工单管理 — 路由层仅做参数校验与响应包装，业务逻辑委托 WorkOrderService。"""

import json
from datetime import date

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import settings
from src.core.database import get_db
from src.core.protocol import sign_command
from src.core.security import get_current_user, require_admin, scoped_station_codes
from src.models.workorder import WorkOrder
from src.schemas.workorder import StepRecordResponse, WorkOrderCreate, WorkOrderResponse
from src.services.workorder_service import WorkOrderService

router = APIRouter()
_svc = WorkOrderService()


async def _publish_start_workorder(db: AsyncSession, wo: WorkOrder) -> str | None:
    """向工单绑定工位的边缘端下发启动指令。"""
    if not wo.station_id:
        return None

    from src.tasks.mqtt_consumer import _mqtt_client

    if not wo.run_id or not wo.template_revision or not wo.template_snapshot or not wo.station_code:
        raise ValueError("旧工单没有完整运行身份，请新建工单")
    from src.core.protocol import _ensure_shared_importable
    from src.services.edge_metrics import station_snapshots

    _ensure_shared_importable()
    from shared.workflow.compat import edge_supports_workflow, is_workflow_snapshot

    if is_workflow_snapshot(wo.template_snapshot):
        raise ValueError("workflow.v1 新模板禁止派发到生产工单")
    snapshot = station_snapshots().get(wo.station_code) or {}
    if is_workflow_snapshot(wo.template_snapshot) and not edge_supports_workflow(snapshot):
        raise ValueError("旧版边缘未声明支持 workflow.v1，禁止派发新模板")
    edge_id = wo.station_code

    if not _mqtt_client:
        logger.warning("MQTT 客户端未就绪，无法下发 start_workorder: sn={}", wo.sn)
        return edge_id

    topic = f"{settings.MQTT_TOPIC_PREFIX}/{edge_id}/command"
    # 边缘端只执行带 SOP_EDGE_SECRET 签名且未过期的命令，未签名报文会被丢弃。
    payload = json.dumps(
        sign_command(
            settings.EDGE_SECRET,
            {
                "command": "start_workorder",
                "work_order_sn": wo.sn,
                "sop_template_id": wo.sop_template_id,
                "workorder_id": wo.id,
                "run_id": wo.run_id,
                "station_code": wo.station_code,
                "template_revision": wo.template_revision,
                "template_snapshot": wo.template_snapshot,
            },
        )
    )
    _mqtt_client.publish(topic, payload)
    logger.info("已向边缘端 {} 发送 start_workorder: sn={}, template_id={}", edge_id, wo.sn, wo.sop_template_id)
    return edge_id


@router.get("/")
async def list_workorders(
    station_id: int | None = None,
    status: str | None = None,
    sn: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(get_current_user),
):
    items, total = await _svc.list_workorders(
        db,
        station_id=station_id,
        status=status,
        sn=sn,
        start_date=start_date,
        end_date=end_date,
        skip=skip,
        limit=limit,
        station_codes=scoped_station_codes(user),
    )
    return {"items": items, "total": total}


@router.get("/quarantine/events")
async def list_quarantined_events(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    _admin: dict = Depends(require_admin),
):
    from sqlalchemy import func
    from src.models.workorder import EdgeEventQuarantine

    rows = (
        (
            await db.execute(
                select(EdgeEventQuarantine).order_by(EdgeEventQuarantine.id.desc()).offset(skip).limit(limit)
            )
        )
        .scalars()
        .all()
    )
    total = (await db.execute(select(func.count(EdgeEventQuarantine.id)))).scalar_one()
    return {
        "total": total,
        "items": [
            {
                "id": row.id,
                "station_code": row.station_code,
                "event_kind": row.event_kind,
                "event_id": row.event_id,
                "reason": row.reason,
                "payload": row.payload,
                "created_at": row.created_at,
            }
            for row in rows
        ],
    }


@router.post("/", response_model=WorkOrderResponse, status_code=201)
async def start_workorder(
    data: WorkOrderCreate,
    db: AsyncSession = Depends(get_db),
    _user: dict = Depends(get_current_user),
):
    try:
        wo = await _svc.create(db, data)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    # 创建工单后向边缘端发送 start_workorder 指令
    if data.station_id:
        try:
            await _publish_start_workorder(db, wo)
        except Exception as e:
            logger.warning("发送 start_workorder 指令失败: {}", e)

    return wo


@router.post("/{workorder_id}/start")
async def start_existing_workorder(
    workorder_id: int,
    db: AsyncSession = Depends(get_db),
    _user: dict = Depends(get_current_user),
):
    """将已有运行中工单下发到绑定工位的边缘端。"""
    wo = await _svc.get_by_id(db, workorder_id)
    if not wo:
        raise HTTPException(status_code=404, detail="工单不存在")
    if wo.status != "running":
        raise HTTPException(status_code=400, detail="只能启动运行中的工单")
    if not wo.station_id:
        raise HTTPException(status_code=400, detail="工单未绑定工位")

    try:
        edge_id = await _publish_start_workorder(db, wo)
    except Exception as e:
        logger.warning("下发已有工单失败: {}", e)
        raise HTTPException(status_code=500, detail="下发工单到边缘端失败") from e

    return {"message": "工单已下发", "edge_device_id": edge_id}


@router.get("/{workorder_id}", response_model=WorkOrderResponse)
async def get_workorder(
    workorder_id: int,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(get_current_user),
):
    wo = await _svc.get_by_id(db, workorder_id)
    if not wo:
        raise HTTPException(status_code=404, detail="工单不存在")
    return wo


@router.put("/{workorder_id}/complete")
async def complete_workorder(
    workorder_id: int,
    db: AsyncSession = Depends(get_db),
    _user: dict = Depends(get_current_user),
):
    wo = await _svc.get_by_id(db, workorder_id)
    if not wo:
        raise HTTPException(status_code=404, detail="工单不存在")
    if wo.status == "done":
        raise HTTPException(status_code=400, detail="工单已完成")
    try:
        await _svc.complete(db, wo)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"message": "检查条件全部通过，工单检验合格"}


@router.get("/{workorder_id}/release-check")
async def check_release(
    workorder_id: int,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(get_current_user),
):
    from src.services.release_gate import evaluate_release

    wo = await _svc.get_by_id(db, workorder_id)
    if wo is None:
        raise HTTPException(status_code=404, detail="工单不存在")
    reasons = await evaluate_release(db, wo)
    return {"workorder_id": wo.id, "run_id": wo.run_id, "eligible": not reasons, "reasons": reasons}


@router.post("/{workorder_id}/abort")
async def abort_workorder(
    workorder_id: int,
    reason: str = Body(..., embed=True, min_length=2, max_length=500),
    db: AsyncSession = Depends(get_db),
    admin: dict = Depends(require_admin),
):
    """异常终止保留全部证据，不把失败工单改成合格；重测需新建运行。"""
    from datetime import datetime, timezone
    from src.tasks.mqtt_consumer import _mqtt_client

    wo = (
        await db.execute(
            select(WorkOrder)
            .where(WorkOrder.id == workorder_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if wo is None:
        raise HTTPException(status_code=404, detail="工单不存在")
    if wo.status not in {"running", "awaiting_review"}:
        raise HTTPException(status_code=409, detail="工单已结束")
    if not reason.strip():
        raise HTTPException(status_code=422, detail="异常终止必须填写原因")
    wo.status = "aborted"
    wo.end_time = datetime.now(timezone.utc)
    wo.extra = {**(wo.extra or {}), "abort": {"reason": reason.strip(), "operator_id": admin.get("user_id")}}
    from src.services.outbox_service import replace_disposition

    await replace_disposition(db, wo, "abort")
    await db.commit()
    reset_requested = False
    if _mqtt_client and wo.run_id:
        command = sign_command(
            settings.EDGE_SECRET,
            {
                "command": "reset",
                "work_order_sn": wo.sn,
                "workorder_id": wo.id,
                "run_id": wo.run_id,
                "station_code": wo.station_code,
                "sop_template_id": wo.sop_template_id,
                "template_revision": wo.template_revision,
            },
        )
        try:
            published = _mqtt_client.publish(
                f"{settings.MQTT_TOPIC_PREFIX}/{wo.station_code}/command", json.dumps(command)
            )
            reset_requested = published.rc == 0
        except Exception as exc:
            logger.warning("异常终止已保存，边缘复位尚未下发成功: run={} error={}", wo.run_id, exc)
    return {
        "message": "工单已异常终止，原检测记录保留；确认工位停止后再创建重测工单",
        "reset_requested": reset_requested,
    }


@router.get("/{workorder_id}/steps", response_model=list[StepRecordResponse])
async def get_workorder_steps(
    workorder_id: int,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(get_current_user),
):
    wo = await _svc.get_by_id(db, workorder_id)
    if not wo:
        raise HTTPException(status_code=404, detail="工单不存在")
    return await _svc.get_step_records(db, workorder_id)


@router.delete("/{workorder_id}")
async def delete_workorder(
    workorder_id: int,
    db: AsyncSession = Depends(get_db),
    _admin: dict = Depends(require_admin),
):
    wo = await _svc.get_by_id(db, workorder_id)
    if not wo:
        raise HTTPException(status_code=404, detail="工单不存在")
    try:
        await _svc.delete(db, wo)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    return {"message": "工单已删除"}
