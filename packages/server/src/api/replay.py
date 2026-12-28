"""视频回放：查询步骤/报警关联的视频片段，生成 MinIO 预签名 URL。"""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, literal, or_, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import settings
from src.core.database import get_db
from src.core.protocol import CommandAuthError, issue_ticket
from src.core.security import get_current_user, scoped_station_codes
from src.models.alert import AlertEvent
from src.models.station import Station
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
    event_type: str = Query(default="all", pattern="^(all|step|alert)$"),
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=30, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(get_current_user),
):
    """先合并两种视频，再用同一份条件统计和分页。历史工单优先用运行时的工位快照。"""
    code = func.coalesce(func.nullif(WorkOrder.station_code, ""), Station.edge_device_id)
    steps = (
        select(
            StepRecord.id, literal("step").label("type"), WorkOrder.sn, code.label("station_code"),
            StepRecord.created_at, StepRecord.video_url, StepRecord.snapshot_url, StepRecord.step_index,
            StepRecord.step_name, StepRecord.result, literal(None).label("alert_type"),
            literal(None).label("severity"), literal(None).label("message"),
        )
        .select_from(StepRecord).join(WorkOrder, StepRecord.workorder_id == WorkOrder.id)
        .outerjoin(Station, WorkOrder.station_id == Station.id).where(StepRecord.video_url != "")
    )
    alerts = (
        select(
            AlertEvent.id, literal("alert"), WorkOrder.sn,
            func.coalesce(func.nullif(AlertEvent.station_code, ""), code),
            AlertEvent.created_at, AlertEvent.video_url, literal(None), AlertEvent.step_index,
            literal(None), literal(None), AlertEvent.alert_type, AlertEvent.severity, AlertEvent.message,
        )
        .select_from(AlertEvent).outerjoin(WorkOrder, AlertEvent.workorder_id == WorkOrder.id)
        .outerjoin(Station, func.coalesce(AlertEvent.station_id, WorkOrder.station_id) == Station.id)
        .where(AlertEvent.video_url != "")
    )
    source = union_all(steps, alerts).subquery()
    c = source.c
    query = select(source)
    allowed = scoped_station_codes(user)
    if allowed is not None:
        query = query.where(c.station_code.in_(allowed))
    if event_type != "all":
        query = query.where(c.type == event_type)
    if station_code:
        query = query.where(c.station_code == station_code.strip())
    if sn:
        query = query.where(c.sn.ilike(f"%{sn.strip()}%"))
    if date_from:
        query = query.where(c.created_at >= date_from)
    if date_to:
        query = query.where(c.created_at <= date_to)
    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    page = query.order_by(c.created_at.desc(), c.type, c.id.desc()).offset(skip).limit(limit)
    rows = (await db.execute(page)).mappings().all()
    clips = []
    if rows:
        storage = get_storage_service()
        for row in rows:
            clips.append({
                **row, "id": f"{row['type']}-{row['id']}", "sn": row["sn"] or "",
                "video_url": storage.get_video_url(row["video_url"]),
                "snapshot_url": storage.get_video_url(row["snapshot_url"]) if row["snapshot_url"] else None,
            })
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
