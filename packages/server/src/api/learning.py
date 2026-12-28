"""SOP 学习模块 API — 增强版"""

import asyncio
import base64
import uuid

import cv2
import numpy as np
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from loguru import logger
from minio import Minio
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import settings
from src.core.database import get_db
from src.core.security import get_current_user, require_admin
from src.schemas.learning import (
    LearningGuide,
    LearningTaskListResponse,
    LearningTaskResponse,
    StepsUpdateRequest,
    TaskCreateResponse,
)
from src.services.learning_service import LearningService
from src.services.learning_video import BUCKET, MAX_UPLOAD_BYTES, TRANSCODE_BYTES, store_video

LEARNING_NAME_PATTERN = r"^[\w\-\u4e00-\u9fff]+(?: [\w\-\u4e00-\u9fff]+)*$"

router = APIRouter()
_service = LearningService()
_encoder = asyncio.Semaphore(1)


def _standard_image(data: bytes) -> str:
    """仅保留重编码缩略图，不保存成品图原文件、元数据或本机路径。"""
    if len(data) > 1000 * 1024 or not data.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n")):
        raise HTTPException(422, "标准图须为 1000 KB 以内的 JPEG 或 PNG")
    if data.startswith(b"\x89PNG") and max(int.from_bytes(data[i:i+4], "big") for i in (16, 20)) > 8192:
        raise HTTPException(422, "标准图尺寸超过 8192 像素")
    try:
        image = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
        if image is None or max(image.shape[:2]) > 8192:
            raise HTTPException(422, "标准图无效或尺寸超过 8192 像素")
        scale = min(1.0, 640 / max(image.shape[:2]))
        thumb = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".jpg", thumb, [cv2.IMWRITE_JPEG_QUALITY, 85])
        if ok:
            return base64.b64encode(buf).decode("ascii")
    except cv2.error as exc:
        raise HTTPException(422, "标准图解码失败") from exc
    raise HTTPException(422, "标准图编码失败")


def _review_response(task) -> LearningTaskResponse:
    """历史任务按当前安全规则展示，不在查询时改写原始学习记录。"""
    view = LearningTaskResponse.model_validate(task)
    if view.status in {"needs_review", "completed"} and view.steps:
        view.steps = _service._prepare_steps_for_review(view.steps, manual_reviewed=False)
        quality = _service._evaluate_quality(
            view.steps, view.analysis_detail, product_model=view.product_model, process_name=view.process_name,
            manual_reviewed=bool((view.analysis_detail.get("quality") or {}).get("manual_reviewed")),
        )
        view.analysis_detail = {**view.analysis_detail, "quality": quality}
        if not quality["passed"]:
            view.status = "needs_review"
    return view


@router.post("/upload-video", response_model=TaskCreateResponse)
async def upload_standard_video(
    product_model: str = Query(..., max_length=100, pattern=LEARNING_NAME_PATTERN),
    process_name: str = Query(..., max_length=100, pattern=LEARNING_NAME_PATTERN),
    video: UploadFile = File(...),
    guide: str = Form("{}", max_length=8192),
    standard: UploadFile | None = File(None),
    source_only: bool = Form(False),
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(get_current_user),
) -> TaskCreateResponse:
    if source_only:
        await require_admin(user)
    if not video.content_type or not video.content_type.startswith("video/"):
        raise HTTPException(400, "仅支持视频文件")
    if video.size is not None and video.size > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "视频不能超过 5 GB，请缩短视频后重试")
    try:
        options = LearningGuide.model_validate_json(guide).model_dump(exclude_defaults=True)
    except ValidationError as exc:
        raise HTTPException(422, f"工艺参数有误：{exc.errors()[0]['msg']}") from exc
    if standard is not None:
        data = await standard.read(1000 * 1024 + 1)
        options["standard_image"] = await asyncio.to_thread(_standard_image, data)
    transcode = video.content_type != "video/mp4" or video.size is None or video.size > TRANSCODE_BYTES
    client = Minio(
        settings.MINIO_ENDPOINT,
        settings.MINIO_ACCESS_KEY,
        settings.MINIO_SECRET_KEY,
        secure=settings.MINIO_SECURE,
    )
    object_name = f"{product_model}/{process_name}/{uuid.uuid4()}.mp4"
    try:
        if transcode:
            async with _encoder:
                await asyncio.to_thread(store_video, client, object_name, video.file, True)
        else:
            await asyncio.to_thread(store_video, client, object_name, video.file, False)
    finally:
        await video.close()

    video_path = f"{BUCKET}/{object_name}"
    try:
        task_id = await _service.create_task(product_model, process_name, video_path, db, options, source_only=source_only)
    except Exception as exc:
        logger.exception("学习任务入库失败：{}", object_name)
        await db.rollback()
        try:
            # 只补偿这次请求生成的唯一对象，禁止按产品或目录批量清理。
            await asyncio.to_thread(client.remove_object, BUCKET, object_name)
        except Exception:
            logger.exception("回收本次学习视频失败：{}", object_name)
            raise HTTPException(500, "学习任务入库失败，视频清理异常，请联系管理员") from exc
        raise HTTPException(500, "学习任务入库失败，本次视频已回收，请检查数据库迁移后重试") from exc
    if source_only:
        return TaskCreateResponse(task_id=task_id, status="source")
    _service.start_analysis(task_id)
    return TaskCreateResponse(task_id=task_id, status="queued")


@router.get("/tasks", response_model=LearningTaskListResponse)
async def list_tasks(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(get_current_user),
):
    tasks, total = await _service.list_tasks(db, skip, limit)
    items = [_review_response(t) for t in tasks]
    for item in items:
        if options := item.analysis_detail.get("guide"):
            item.analysis_detail["guide"] = {k: v for k, v in options.items() if k != "standard_image"}
    return LearningTaskListResponse(items=items, total=total)


@router.get("/task/{task_id}", response_model=LearningTaskResponse)
async def get_task(
    task_id: str,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(get_current_user),
):
    task = await _service.get_task(task_id, db)
    if not task or task.status == "source":
        raise HTTPException(404, "任务不存在")
    return _review_response(task)


@router.put("/task/{task_id}/steps")
async def update_steps(
    task_id: str,
    body: StepsUpdateRequest,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(require_admin),
):
    try:
        task = await _service.update_steps(
            task_id, [s.model_dump() for s in body.steps], db, boundaries_confirmed=body.boundaries_confirmed,
        )
        return {"task_id": task.task_id, "step_count": len(task.steps or [])}
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.post("/task/{task_id}/confirm")
async def confirm_task(
    task_id: str,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(require_admin),
):
    try:
        result = await _service.confirm_and_generate(task_id, db)
        return result
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.post("/task/{task_id}/retry", response_model=LearningTaskResponse)
async def retry_task_analysis(
    task_id: str,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(require_admin),
):
    try:
        task = await _service.retry_analysis(task_id, db)
        return LearningTaskResponse.model_validate(task)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.delete("/task/{task_id}")
async def delete_task(
    task_id: str,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(require_admin),
):
    try:
        await _service.delete_task(task_id, db)
        return {"message": "已删除"}
    except ValueError as e:
        raise HTTPException(404, str(e)) from e
