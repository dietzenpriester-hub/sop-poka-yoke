"""管理员工艺验证入口：仅写旁路试验表，不调用模板、工单或放行服务。"""

import asyncio
import json
from copy import deepcopy
from typing import Literal

import cv2
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from loguru import logger
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.database import get_db
from src.core.security import require_admin
from src.models.completion_check import EyewearTrial
from src.models.learning_task import LearningTask
from src.models.station import Station
from src.services.eyewear_trial import ENGINE, TrialConfig, fingerprint, run_trial
from edge.src.engine.eyewear_ai112 import assess_steps

router = APIRouter(dependencies=[Depends(require_admin)])
_worker = asyncio.Semaphore(1)


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    status: Literal["OK", "NG"]
    sec: float = Field(ge=0, le=300)


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid")
    evidence: dict[str, Observation] = Field(min_length=1, max_length=16)


async def _read(upload: UploadFile, limit: int) -> bytes:
    data = await upload.read(limit + 1)
    if not data or len(data) > limit:
        raise HTTPException(422, "附件为空或超限：单张图片最多 5 MB，单份 JSON 最多 512 KB")
    return data


async def _json(upload: UploadFile | None) -> dict | None:
    if upload is None:
        return None
    data = json.loads(await _read(upload, 512 * 1024))
    if not isinstance(data, dict) or not data:
        raise ValueError("绑定或回执须为非空 JSON 对象")
    return data


@router.get("")
async def available(db: AsyncSession = Depends(get_db)) -> dict:
    videos = await db.execute(
        select(LearningTask.task_id, LearningTask.product_model, LearningTask.process_name, LearningTask.id)
        .where(LearningTask.video_path.startswith("sop-learning/")).order_by(LearningTask.id.desc()).limit(200)
    )
    trials = await db.execute(
        select(EyewearTrial.id, EyewearTrial.summary, EyewearTrial.created_at).order_by(EyewearTrial.id.desc()).limit(50)
    )
    stations = await db.scalars(select(Station.edge_device_id).order_by(Station.id))
    return {
        "sources": [dict(row) for row in videos.mappings()],
        "stations": [s for s in stations if s],
        "trials": [{"id": i, "created_at": at, **summary} for i, summary, at in trials],
    }


@router.get("/{trial_id}")
async def detail(trial_id: int, db: AsyncSession = Depends(get_db)) -> dict:
    row = await db.get(EyewearTrial, trial_id)
    if not row:
        raise HTTPException(404, "未找到该旁路试验")
    return {"id": row.id, "created_at": row.created_at, **row.report}


@router.post("")
async def replay(
    config: str = Form(..., max_length=4096),
    empty: UploadFile | None = File(None),
    single: UploadFile | None = File(None),
    double: UploadFile | None = File(None),
    orders: UploadFile | None = File(None),
    capture: UploadFile | None = File(None),
    db: AsyncSession = Depends(get_db),
) -> dict:
    try:
        options = TrialConfig.model_validate_json(config)
    except ValidationError as exc:
        raise HTTPException(422, "请检查工位、录像、版本、坐标与阈值") from exc
    if not await db.scalar(select(Station.id).where(Station.edge_device_id == options.station)):
        raise HTTPException(422, "工位不存在，不能绑定试验")
    ids = {options.reference_id, options.source_id}
    rows = await db.execute(select(LearningTask.task_id, LearningTask.video_path).where(LearningTask.task_id.in_(ids)))
    paths = dict(rows.all())
    if paths.keys() != ids or not all(paths.values()):
        raise HTTPException(422, "标定片或待测录像不存在")
    await db.rollback()  # 长时间视频分析期间不持有数据库事务。
    try:
        samples = {key: await _read(file, 5 * 1024**2)
                   for key, file in (("empty", empty), ("single", single), ("double", double)) if file}
        bindings, receipts = await _json(orders), await _json(capture)
        if _worker.locked():
            raise HTTPException(409, "已有回放进行中，请稍后再试")
        async with _worker:
            report = await asyncio.to_thread(run_trial, options, paths, samples, bindings, receipts)
    except HTTPException:
        raise
    except (ValueError, RecursionError) as exc:
        raise HTTPException(422, f"无法验证：{exc}") from exc
    except cv2.error as exc:
        raise HTTPException(422, "画面或标定区域异常，无法完成视觉比对") from exc
    except Exception as exc:
        logger.exception("眼镜工位旁路回放失败")
        raise HTTPException(503, "回放失败，请检查视频存储和标定配置") from exc

    key = fingerprint({k: v for k, v in report.items() if k not in {"cycles", "order_template"}})
    return await _save(db, options, report, key)


@router.post("/{trial_id}/cycles/{cycle_id}/review")
async def review_cycle(
    trial_id: int, cycle_id: str, body: Review, user: dict = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict:
    row = await db.get(EyewearTrial, trial_id)
    if not row:
        raise HTTPException(404, "未找到该旁路试验")
    if row.report.get("engine") != ENGINE:
        raise HTTPException(409, "旧版单码报告只供回看，请按工序 9 重新验证")
    report = deepcopy(row.report)
    cycle = next((c for c in report["cycles"] if c["id"] == cycle_id), None)
    if cycle is None:
        raise HTTPException(404, "该报告中没有此周期")
    evidence = body.model_dump()["evidence"]
    # 只接受新证据，不允许清除既有不良或用页面状态覆盖自动判据。
    existing = {s["key"]: {"status": s["status"], "sec": s["sec"]}
                for s in cycle["steps"] if s["status"] != "REVIEW"}
    if existing.keys() & evidence.keys():
        raise HTTPException(409, "已复核的证据不可覆盖，请从原始报告重新复核")
    try:
        assess_steps(cycle, {**existing, **evidence})
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    report["review"] = {"parent_id": row.id, "cycle": cycle_id, "user_id": user["user_id"], "evidence": evidence}
    key = fingerprint(report["review"])
    return await _save(db, TrialConfig.model_validate(report["config"]), report, key)


async def _save(db: AsyncSession, options: TrialConfig, report: dict, key: str) -> dict:
    previous = select(EyewearTrial.id).where(EyewearTrial.fingerprint == key)
    if (existing := await db.scalar(previous)) is not None:
        return {"id": existing, "created": False}
    summary = {
        "source_id": options.source_id, "station": options.station, "revision": options.revision,
        "count": len(report["cycles"]), "release_allowed": False,
        "engine": report.get("engine"), "reviewed": "review" in report,
    }
    row = EyewearTrial(source_id=options.source_id, fingerprint=key, summary=summary, report=report)
    db.add(row)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        if (existing := await db.scalar(previous)) is not None:
            return {"id": existing, "created": False}
        raise
    return {"id": row.id, "created": True}
