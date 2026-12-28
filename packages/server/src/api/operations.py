"""特批、模型灰度、标定、难例回流和 MES 出站。"""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.database import get_db
from src.core.security import get_current_user, require_admin, require_roles
from src.models.operations import HardExample, StationModelPin
from src.models.station import Station
from src.models.workorder import WorkOrder
from src.services.calibration_service import save_calibration
from src.services.deviation_service import DeviationError, approve_deviation, execute_deviation, request_deviation
from src.services.outbox_service import dispatch_pending

router = APIRouter()


class DeviationRequest(BaseModel):
    workorder_id: int
    reason_code: str = Field(..., min_length=1, max_length=64)
    reason_text: str = Field(default="", max_length=500)


class CalibrationBody(BaseModel):
    intrinsics: dict
    pose: dict
    roi_version: str = Field(..., min_length=1, max_length=64)


class CalibrationRequiredBody(BaseModel):
    required: bool


class ModelPinBody(BaseModel):
    model_key: str = Field(..., min_length=1, max_length=64)
    version: str = Field(..., min_length=1, max_length=64)
    mode: str = Field(default="shadow", pattern="^(shadow|active)$")
    eval_passed: bool = False


def _public_deviation(row) -> dict:
    return {
        "id": row.id,
        "workorder_id": row.workorder_id,
        "run_id": row.run_id,
        "reason_code": row.reason_code,
        "reason_text": row.reason_text,
        "requested_by": row.requested_by,
        "approved_by": row.approved_by,
        "status": row.status,
        "manual_release": True,
    }


@router.post("/deviations", status_code=201)
async def create_deviation(
    body: DeviationRequest,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(get_current_user),
):
    wo = (await db.execute(select(WorkOrder).where(WorkOrder.id == body.workorder_id))).scalar_one_or_none()
    if wo is None:
        raise HTTPException(status_code=404, detail="工单不存在")
    try:
        row = await request_deviation(
            db,
            wo,
            user_id=int(user["user_id"]),
            reason_code=body.reason_code,
            reason_text=body.reason_text,
        )
    except DeviationError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _public_deviation(row)


@router.post("/deviations/{approval_id}/approve")
async def approve(
    approval_id: int,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_roles("quality", "supervisor")),
):
    try:
        row = await approve_deviation(db, approval_id, user_id=int(user["user_id"]), role=str(user.get("role")))
    except DeviationError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _public_deviation(row)


@router.post("/deviations/{approval_id}/execute")
async def execute(
    approval_id: int,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_roles("quality", "supervisor")),
):
    try:
        row = await execute_deviation(db, approval_id, user_id=int(user["user_id"]), role=str(user.get("role")))
    except DeviationError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _public_deviation(row)


@router.get("/deviations")
async def list_deviations(
    run_id: str | None = None,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(get_current_user),
):
    from src.models.operations import DeviationApproval

    query = select(DeviationApproval).order_by(DeviationApproval.id.desc()).limit(100)
    if run_id:
        query = query.where(DeviationApproval.run_id == run_id)
    rows = (await db.execute(query)).scalars().all()
    return [_public_deviation(row) for row in rows]


@router.put("/stations/{station_id}/model-pin")
async def set_model_pin(
    station_id: int,
    body: ModelPinBody,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(require_admin),
):
    if body.mode == "active" and not body.eval_passed:
        raise HTTPException(status_code=409, detail="评测未通过，不能把模型切到 active")
    station = (await db.execute(select(Station).where(Station.id == station_id))).scalar_one_or_none()
    if station is None:
        raise HTTPException(status_code=404, detail="工位不存在")
    pin = (
        await db.execute(select(StationModelPin).where(StationModelPin.station_id == station_id))
    ).scalar_one_or_none()
    if pin is None:
        pin = StationModelPin(
            station_id=station_id,
            model_key=body.model_key,
            version=body.version,
            mode=body.mode,
            eval_passed=body.eval_passed,
        )
        db.add(pin)
    else:
        pin.model_key = body.model_key
        pin.version = body.version
        pin.mode = body.mode
        pin.eval_passed = body.eval_passed
    await db.commit()
    return {
        "station_id": station_id,
        "model_key": pin.model_key,
        "version": pin.version,
        "mode": pin.mode,
        "eval_passed": pin.eval_passed,
    }


@router.post("/stations/{station_id}/calibration", status_code=201)
async def create_calibration(
    station_id: int,
    body: CalibrationBody,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(require_roles("process")),
):
    station = (await db.execute(select(Station).where(Station.id == station_id))).scalar_one_or_none()
    if station is None:
        raise HTTPException(status_code=404, detail="工位不存在")
    row = await save_calibration(db, station, intrinsics=body.intrinsics, pose=body.pose, roi_version=body.roi_version)
    return {"id": row.id, "revision": row.revision, "roi_version": row.roi_version, "active": row.active}


@router.put("/stations/{station_id}/calibration-required")
async def set_calibration_required(
    station_id: int,
    body: CalibrationRequiredBody,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(require_admin),
):
    station = (await db.execute(select(Station).where(Station.id == station_id))).scalar_one_or_none()
    if station is None:
        raise HTTPException(status_code=404, detail="工位不存在")
    station.calibration_required = body.required
    await db.commit()
    return {"station_id": station_id, "calibration_required": station.calibration_required}


@router.post("/outbox/dispatch")
async def dispatch_outbox(
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(require_admin),
):
    return await dispatch_pending(db)


@router.post("/hard-examples/{example_id}/link-learning", status_code=201)
async def link_hard_example(
    example_id: int,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(require_roles("process", "quality")),
):
    from src.services.learning_service import LearningService

    example = (await db.execute(select(HardExample).where(HardExample.id == example_id))).scalar_one_or_none()
    if example is None:
        raise HTTPException(status_code=404, detail="难例不存在")
    if example.status == "linked" and example.learning_task_id:
        return {"learning_task_id": example.learning_task_id, "status": example.status}
    task_id = await LearningService().create_review_task(db, example)
    return {"learning_task_id": task_id, "status": "needs_review"}
