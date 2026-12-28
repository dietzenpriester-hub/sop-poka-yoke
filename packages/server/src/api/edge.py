"""边缘端内部接口 — 使用共享密钥认证，供边缘设备拉取配置。"""

import hashlib
import hmac

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import settings
from src.core.database import get_db
from src.services.sop_service import SOPService

router = APIRouter()


def _secrets_equal(left: str, right: str) -> bool:
    return hmac.compare_digest(
        hashlib.sha256(left.encode("utf-8")).digest(),
        hashlib.sha256(right.encode("utf-8")).digest(),
    )


def _verify_edge_secret(x_edge_secret: str = Header(..., alias="X-Edge-Secret")) -> None:
    if not _secrets_equal(x_edge_secret, settings.EDGE_SECRET):
        raise HTTPException(status_code=403, detail="边缘端密钥无效")


@router.get("/sop-templates")
async def get_sop_templates(
    db: AsyncSession = Depends(get_db),
    _: None = Depends(_verify_edge_secret),
):
    """返回所有激活的 SOP 模板列表，供边缘端启动时选取。"""
    templates = await SOPService.list_templates(db, active_only=True)
    return [
        {
            "id": t.id,
            "name": t.name,
            "version": t.version,
            "steps": t.steps,
            "is_active": t.is_active,
        }
        for t in templates
    ]


@router.get("/workorders/active")
async def get_active_workorder(
    station_id: str,
    db: AsyncSession = Depends(get_db),
    _: None = Depends(_verify_edge_secret),
):
    """返回当前工位进行中的工单，供边缘端轮询启动检测。"""
    from src.models.workorder import WorkOrder

    wo_r = await db.execute(
        select(WorkOrder)
        .where(
            WorkOrder.station_code == station_id,
            WorkOrder.status == "running",
            WorkOrder.run_id.is_not(None),
        )
        .order_by(WorkOrder.start_time.desc())
        .limit(1),
    )
    wo = wo_r.scalar_one_or_none()
    if not wo:
        return {"workorder": None}

    return {
        "workorder": {
            "id": wo.id,
            "sn": wo.sn,
            "status": wo.status,
            "sop_template_id": wo.sop_template_id,
            "workorder_id": wo.id,
            "work_order_sn": wo.sn,
            "run_id": wo.run_id,
            "station_code": wo.station_code,
            "template_revision": wo.template_revision,
            "template_snapshot": wo.template_snapshot,
        }
    }


@router.get("/sop-templates/{template_id}")
async def get_sop_template(
    template_id: int,
    db: AsyncSession = Depends(get_db),
    _: None = Depends(_verify_edge_secret),
):
    """按 ID 获取单个 SOP 模板。"""
    tpl = await SOPService.get_by_id(db, template_id)
    if not tpl:
        raise HTTPException(status_code=404, detail="模板不存在")
    if not tpl.is_active:
        raise HTTPException(status_code=409, detail="模板未启用，禁止新开测")
    return {
        "id": tpl.id,
        "name": tpl.name,
        "version": tpl.version,
        "steps": tpl.steps,
        "is_active": tpl.is_active,
    }
