"""眼镜工位离线回放的只读复核区，不调用工单服务或放行判定。"""

import asyncio
import base64
import hashlib
import io
import json
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import settings
from src.core.database import get_db
from src.core.security import get_current_user, require_admin, scoped_station_codes
from src.models.completion_check import EyewearReview
from src.models.station import Station
from src.services.storage_service import get_storage_service

router = APIRouter()
Side = Literal["unknown", "verified", "wrong_count", "misplaced"]
Result = Literal["PASS", "NG", "REVIEW"]


class Frame(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    sec: float = Field(ge=0)
    jpeg: str = Field(max_length=600_000)
    left: float | None = Field(default=None, ge=-1.001, le=1.001)
    right: float | None = Field(default=None, ge=-1.001, le=1.001)
    consistent: bool | None = None


class Submission(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    mode: Literal["offline_shadow"]
    release_allowed: bool
    station_code: str = Field(min_length=1, max_length=128)
    video_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    profile_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    standard_sha256: str | None = Field(pattern=r"^[a-f0-9]{64}$")
    receipts_sha256: str | None = Field(pattern=r"^[a-f0-9]{64}$")
    orders_sha256: str | None = Field(pattern=r"^[a-f0-9]{64}$")
    same_as_reference: bool
    cycle: str = Field(pattern=r"^C[0-9]{2,8}$")
    start: float = Field(ge=0)
    end: float = Field(gt=0)
    cutoff: float | None
    result: Result
    left: Side
    right: Side
    patch_times: list[float] = Field(max_length=128)
    scan_times: list[float] = Field(max_length=128)
    receipt: Literal["MATCH", "MISMATCH", "REVIEW"]
    receipt_sec: float | None
    workorder_id: int | None = Field(gt=0)
    final_check: Literal["MATCH", "REVIEW"]
    warnings: list[str] = Field(max_length=32)
    defects: list[str] = Field(max_length=32)
    frames: list[Frame] = Field(max_length=3)
    clip: str | None = Field(default=None, max_length=4_000_000)

    @model_validator(mode="after")
    def check_evidence(self) -> "Submission":
        if self.release_allowed or self.start >= self.end:
            raise ValueError("只接受禁止放行的有效旁路周期")
        times = [f.sec for f in self.frames]
        if self.cutoff is not None and not self.start <= self.cutoff <= self.end:
            raise ValueError("装盘边界不属于本周期")
        if times != sorted(set(times)) or any(self.cutoff is None or t >= self.cutoff for t in times):
            raise ValueError("成品证据必须按时间排列且早于装盘")
        if any(not self.start <= t < self.end for t in times + self.patch_times + self.scan_times):
            raise ValueError("候选帧跨周期")
        if self.receipt != "REVIEW" and not (
            self.receipts_sha256
            and self.orders_sha256
            and self.workorder_id
            and self.cutoff is not None
            and self.receipt_sec is not None
            and self.start <= self.receipt_sec < self.cutoff
        ):
            raise ValueError("缺少本周期的工单回执")
        if self.final_check == "MATCH" and not (
            self.standard_sha256
            and len(times) == 3
            and all(f.consistent and f.left is not None and f.right is not None for f in self.frames)
        ):
            raise ValueError("成品比对缺少标准或三帧证据")
        if self.result == "PASS" and not (
            self.left == self.right == "verified"
            and self.receipt == self.final_check == "MATCH"
            and len(self.patch_times) == 2
            and len(self.scan_times) == 1
            and not self.same_as_reference
            and not self.warnings
            and not self.defects
        ):
            raise ValueError("旁路通过证据不完整")
        if (self.result == "NG") != bool(self.defects):
            raise ValueError("异常判定与缺陷记录不一致")
        return self


def _image(value: str) -> str:
    try:
        data = base64.b64decode(value, validate=True)
        with Image.open(io.BytesIO(data), formats=["JPEG"]) as image:
            if image.width > 1080 or image.height > 1920:
                raise ValueError
            image.load()
    except (ValueError, OSError, Image.DecompressionBombError) as exc:
        raise HTTPException(422, "复检图片无效") from exc
    return value


def _clip_key(fingerprint: str) -> str:
    return f"shadow/eyewear/{fingerprint}.mp4"


def _save_clip(value: str, fingerprint: str) -> None:
    try:
        data = base64.b64decode(value, validate=True)
        if data[4:8] != b"ftyp":
            raise ValueError
    except ValueError as exc:
        raise HTTPException(422, "复核短片必须是 MP4") from exc
    try:
        get_storage_service().client.put_object(
            settings.MINIO_BUCKET_VIDEOS, _clip_key(fingerprint), io.BytesIO(data), len(data), content_type="video/mp4"
        )
    except Exception as exc:
        raise HTTPException(503, "视频存储不可用，请稍后重试") from exc


@router.post("/")
async def submit(data: Submission, db: AsyncSession = Depends(get_db), _: dict = Depends(require_admin)) -> dict:
    station = await db.scalar(select(Station.id).where(Station.edge_device_id == data.station_code))
    if station is None:
        raise HTTPException(422, "未注册的工位编号")
    canonical = json.dumps(data.model_dump(), sort_keys=True, separators=(",", ":"))
    key = hashlib.sha256(canonical.encode()).hexdigest()
    existing = select(EyewearReview.id).where(EyewearReview.fingerprint == key)
    if (row_id := await db.scalar(existing)) is not None:
        return {"id": row_id, "created": False}
    frames = [await asyncio.to_thread(_image, f.jpeg) for f in data.frames]
    if data.clip is not None:
        await asyncio.to_thread(_save_clip, data.clip, key)
    summary = data.model_dump(exclude={"clip", "frames"})
    summary["frames"] = [f.model_dump(exclude={"jpeg"}) for f in data.frames]
    summary["has_clip"] = data.clip is not None
    row = EyewearReview(
        fingerprint=key, station_code=data.station_code, result=data.result, summary=summary, frames=frames
    )
    db.add(row)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        if (row_id := await db.scalar(existing)) is None:
            raise
        return {"id": row_id, "created": False}
    return {"id": row.id, "created": True}


def _scope(user: dict) -> list:
    allowed = scoped_station_codes(user)
    return [] if allowed is None else [EyewearReview.station_code.in_(allowed)]


@router.get("/")
async def reviews(
    station_code: str | None = None,
    result: Result | None = None,
    skip: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(get_current_user),
) -> dict:
    filters = _scope(user)
    if station_code:
        filters.append(EyewearReview.station_code == station_code.strip())
    if result:
        filters.append(EyewearReview.result == result)
    total = await db.scalar(select(func.count(EyewearReview.id)).where(*filters))
    query = select(EyewearReview.id, EyewearReview.created_at, EyewearReview.summary).where(*filters)
    rows = await db.execute(query.order_by(EyewearReview.id.desc()).offset(skip).limit(limit))
    return {"total": total, "items": [{"id": i, "created_at": at, **summary} for i, at, summary in rows]}


@router.get("/{review_id}")
async def detail(review_id: int, db: AsyncSession = Depends(get_db), user: dict = Depends(get_current_user)) -> dict:
    row = await db.scalar(select(EyewearReview).where(EyewearReview.id == review_id, *_scope(user)))
    if row is None:
        raise HTTPException(404, "未找到旁路复核记录")
    clip = None
    if row.summary["has_clip"]:
        try:
            storage = await asyncio.to_thread(get_storage_service)
            clip = storage.get_video_url(_clip_key(row.fingerprint))
        except Exception:
            # 视频存储故障不应阻断已入库的照片和判定依据。
            clip = None
    return {"id": row.id, **row.summary, "images": row.frames, "video_url": clip}
