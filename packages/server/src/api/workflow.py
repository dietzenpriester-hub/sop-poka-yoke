"""通用工艺工作台接口。仅旁路，不创建生产工单。"""

import json

from fastapi import APIRouter, Depends, HTTPException, UploadFile, Form, Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.database import get_db
from src.core.security import get_current_user, require_roles, station_allowed
from src.services import workflow_service

router = APIRouter()
_editor = require_roles("process", "quality")


class DocumentBody(BaseModel):
    document: dict
    station_code: str = "DEMO-A"
    draft: bool = True
    identity: dict | None = None
    events: list[dict] | None = None
    new_station_code: str | None = None
    evidence_mode: str | None = None


class DraftBody(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    document: dict
    notes: str = ""
    expected_revision: str | None = None


class RestoreBody(BaseModel):
    revision: str
    expected_revision: str | None = None


class DiffBody(BaseModel):
    left: dict
    right: dict


@router.get("/hud/{station_code}")
def hud(station_code: str, response: Response, user: dict = Depends(get_current_user)) -> dict:
    if not station_allowed(user, station_code):
        raise HTTPException(403, "无本站权限")
    response.headers["Cache-Control"] = "no-store"
    return workflow_service.hud_snapshot(station_code)


@router.post("/calibration-image")
def calibration_image(file: UploadFile, _: dict = Depends(_editor)) -> dict:
    try:
        return workflow_service.calibration_image(file.file.read(32 * 1024 * 1024 + 1))
    except Exception as exc:
        raise HTTPException(422, "底图无效，请上传 32 MiB 内的 PNG、JPEG 或 MP4") from exc


@router.post("/calibrate")
def calibrate(
    file: UploadFile,
    document: str = Form(...),
    station_code: str = Form(...),
    image_sha256: str = Form(...),
    user: dict = Depends(_editor),
) -> dict:
    if not station_allowed(user, station_code):
        raise HTTPException(403, "无本站权限")
    try:
        return workflow_service.calibrate(
            json.loads(document), station_code, file.file.read(32 * 1024 * 1024 + 1), image_sha256, user["user_id"]
        )
    except Exception as exc:
        raise HTTPException(422, "请核对本站底图、采集源、相机与区域配置") from exc


@router.get("/demo")
async def get_demo(_: dict = Depends(get_current_user)):
    return workflow_service.demo_document()


@router.post("/validate")
async def validate(body: DocumentBody, _: dict = Depends(get_current_user)):
    return workflow_service.validate_document(body.document, draft=body.draft)


@router.post("/replay")
async def replay(body: DocumentBody, _: dict = Depends(get_current_user)):
    try:
        return workflow_service.replay_demo(
            body.document,
            body.station_code,
            body.identity,
            body.events,
            body.evidence_mode,
        )
    except Exception as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/export")
async def export_package(body: DocumentBody, _: dict = Depends(_editor)):
    try:
        return workflow_service.export_package(body.document, body.station_code)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/teach")
async def teach(steps: list[dict], _: dict = Depends(_editor)):
    return {"candidates": workflow_service.teach_from_steps(steps)}


@router.post("/copy-station")
async def copy_station(body: DocumentBody, _: dict = Depends(_editor)):
    try:
        return workflow_service.copy_station(body.document, body.station_code, body.new_station_code)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/drafts")
async def list_drafts(db: AsyncSession = Depends(get_db), _: dict = Depends(get_current_user)):
    rows = await workflow_service.list_drafts(db)
    return [
        {
            "id": row.id,
            "name": row.name,
            "revision": row.revision,
            "ready": row.ready,
            "enabled": row.enabled,
            "gaps": row.gaps,
            "document": row.document,
            "history": row.history or [],
        }
        for row in rows
    ]


@router.get("/drafts/{draft_id}")
async def get_draft(draft_id: int, db: AsyncSession = Depends(get_db), _: dict = Depends(get_current_user)):
    try:
        row = await workflow_service.get_draft(db, draft_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "id": row.id,
        "name": row.name,
        "revision": row.revision,
        "ready": row.ready,
        "enabled": row.enabled,
        "gaps": row.gaps,
        "document": row.document,
        "history": row.history or [],
        "notes": row.notes,
    }


@router.post("/drafts")
async def create_draft(body: DraftBody, db: AsyncSession = Depends(get_db), _: dict = Depends(_editor)):
    row = await workflow_service.save_draft(db, body.name, body.document, body.notes)
    return {"id": row.id, "revision": row.revision, "ready": row.ready, "enabled": row.enabled, "gaps": row.gaps}


@router.put("/drafts/{draft_id}")
async def revise_draft(
    draft_id: int,
    body: DraftBody,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(_editor),
):
    try:
        row = await workflow_service.update_draft(db, draft_id, body.document, body.notes, body.expected_revision)
    except workflow_service.DraftConflictError as exc:
        raise HTTPException(
            status_code=409,
            detail={"message": str(exc), "current_revision": exc.current_revision},
        ) from exc
    except ValueError as exc:
        status = 409 if "冲突" in str(exc) else 404
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    return {"id": row.id, "revision": row.revision, "ready": row.ready, "enabled": row.enabled, "gaps": row.gaps}


@router.post("/drafts/{draft_id}/restore")
async def restore_draft(
    draft_id: int,
    body: RestoreBody,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(_editor),
):
    try:
        row = await workflow_service.restore_draft(db, draft_id, body.revision, body.expected_revision)
    except workflow_service.DraftConflictError as exc:
        raise HTTPException(
            status_code=409,
            detail={"message": str(exc), "current_revision": exc.current_revision},
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "id": row.id,
        "revision": row.revision,
        "ready": row.ready,
        "document": row.document,
        "history": row.history or [],
    }


@router.post("/drafts/diff")
async def diff_drafts(body: DiffBody, _: dict = Depends(get_current_user)):
    return workflow_service.diff_drafts(body.left, body.right)
