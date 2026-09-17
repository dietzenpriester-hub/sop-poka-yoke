"""视频回放：查询步骤/报警关联的视频片段，生成 MinIO 预签名 URL。"""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import settings
from src.core.database import get_db
from src.core.protocol import CommandAuthError, issue_ticket
from src.core.security import get_current_user
from src.models.alert import AlertEvent
from src.models.workorder import StepRecord, WorkOrder
from src.services.storage_service import get_storage_service

router = APIRouter()

_STREAM_TICKET_SCOPE = "mjpeg-stream"
_STREAM_TICKET_TTL_SECONDS = 300.0


async def _assert_clip_is_referenced(object_name: str, db: AsyncSession) -> None:
    """只为数据库中真实存在的视频/快照记录签名。

    仅靠「路径看起来安全」不足以授权：应用持有的 MinIO 凭据可以访问同实例的
    全部 bucket，攻击者猜到对象键即可读取备份、模型等无关对象。因此这里改为
    要求 object_name 必须被某条步骤记录或报警记录引用。
    """
    name = (object_name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="object_name 不能为空")

    step_q = select(StepRecord.id).where(
        or_(StepRecord.video_url == name, StepRecord.snapshot_url == name)
    ).limit(1)
    if (await db.execute(step_q)).first():
        return

    alert_q = select(AlertEvent.id).where(AlertEvent.video_url == name).limit(1)
    if (await db.execute(alert_q)).first():
        return

    raise HTTPException(status_code=404, detail="视频文件不存在")


@router.get("/clips")
async def list_clips(
    sn: str | None = None,
    station_code: str | None = None,
    event_type: str = Query(default="step", description="step 或 alert", pattern="^(step|alert)$"),
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=30, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(get_current_user),
):
    """查询视频片段列表。合并步骤视频和报警视频。"""
    clips: list[dict] = []
    storage = get_storage_service()
    total = 0

    if event_type != "alert":
        count_q = (
            select(func.count(StepRecord.id))
            .select_from(StepRecord)
            .join(WorkOrder, StepRecord.workorder_id == WorkOrder.id)
            .where(StepRecord.video_url != "", StepRecord.video_url.isnot(None))
        )
        q = (
            select(StepRecord, WorkOrder.sn)
            .join(WorkOrder, StepRecord.workorder_id == WorkOrder.id)
            .where(StepRecord.video_url != "", StepRecord.video_url.isnot(None))
        )
        if sn:
            q = q.where(WorkOrder.sn.ilike(f"%{sn}%"))
            count_q = count_q.where(WorkOrder.sn.ilike(f"%{sn}%"))
        if date_from:
            q = q.where(StepRecord.created_at >= date_from)
            count_q = count_q.where(StepRecord.created_at >= date_from)
        if date_to:
            q = q.where(StepRecord.created_at <= date_to)
            count_q = count_q.where(StepRecord.created_at <= date_to)
        total = int((await db.execute(count_q)).scalar_one())
        q = q.order_by(StepRecord.created_at.desc())
        result = await db.execute(q.offset(skip).limit(limit))
        for record, wo_sn in result:
            url = storage.get_video_url(record.video_url)
            snapshot = storage.get_video_url(record.snapshot_url) if record.snapshot_url else None
            clips.append({
                "id": f"step-{record.id}",
                "type": "step",
                "sn": wo_sn,
                "step_index": record.step_index,
                "step_name": record.step_name,
                "result": record.result,
                "video_url": url,
                "snapshot_url": snapshot,
                "created_at": record.created_at.isoformat() if record.created_at else None,
            })

    if event_type != "step":
        aq_count = select(func.count(AlertEvent.id)).where(
            AlertEvent.video_url != "", AlertEvent.video_url.isnot(None)
        )
        aq = select(AlertEvent).where(
            AlertEvent.video_url != "", AlertEvent.video_url.isnot(None)
        )
        if station_code:
            aq = aq.where(AlertEvent.station_code == station_code)
            aq_count = aq_count.where(AlertEvent.station_code == station_code)
        if date_from:
            aq = aq.where(AlertEvent.created_at >= date_from)
            aq_count = aq_count.where(AlertEvent.created_at >= date_from)
        if date_to:
            aq = aq.where(AlertEvent.created_at <= date_to)
            aq_count = aq_count.where(AlertEvent.created_at <= date_to)
        total = int((await db.execute(aq_count)).scalar_one())
        aq = aq.order_by(AlertEvent.created_at.desc())
        alert_result = await db.execute(aq.offset(skip).limit(limit))
        for alert in alert_result.scalars():
            url = storage.get_video_url(alert.video_url)
            clips.append({
                "id": f"alert-{alert.id}",
                "type": "alert",
                "sn": "",
                "station_code": alert.station_code,
                "alert_type": alert.alert_type,
                "severity": alert.severity,
                "message": alert.message,
                "video_url": url,
                "snapshot_url": None,
                "created_at": alert.created_at.isoformat() if alert.created_at else None,
            })

    clips.sort(key=lambda c: c.get("created_at") or "", reverse=True)
    return {"items": clips, "total": total}


@router.get("/clip-url")
async def get_clip_url(
    object_name: str,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(get_current_user),
):
    """获取单个视频的预签名播放 URL。"""
    await _assert_clip_is_referenced(object_name, db)
    storage = get_storage_service()
    url = storage.get_video_url(object_name)
    if not url:
        raise HTTPException(status_code=404, detail="视频文件不存在")
    return {"url": url}


@router.get("/stream-ticket")
async def get_stream_ticket(_: dict = Depends(get_current_user)):
    """签发边缘端 MJPEG 取流的短时票据。

    浏览器 ``<img>`` 无法携带 Authorization 头，因此实时画面改为
    「先登录换票 → 取流时带票」，边缘端用同一份 SOP_EDGE_SECRET 校验。
    """
    try:
        ticket = issue_ticket(
            settings.EDGE_SECRET,
            _STREAM_TICKET_SCOPE,
            ttl_seconds=_STREAM_TICKET_TTL_SECONDS,
        )
    except CommandAuthError as e:
        raise HTTPException(status_code=503, detail=f"取流票据签发失败：{e}") from e
    return {"ticket": ticket, "expires_in": int(_STREAM_TICKET_TTL_SECONDS)}
