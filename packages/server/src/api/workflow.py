"""通用工艺工作台接口。仅旁路，不创建生产工单。"""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.database import get_db
from src.core.security import get_current_user, require_roles
from src.services import workflow_service

router = APIRouter()
_editor = require_roles("process", "quality")


class DocumentBody(BaseModel):
    document: dict
    station_code: str = "DEMO-A"
    draft: bool = True


class DraftBody(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    document: dict
    notes: str = ""


@router.get("/demo")
async def get_demo(_: dict = Depends(get_current_user)):
    return workflow_service.demo_document()


@router.post("/validate")
async def validate(body: DocumentBody, _: dict = Depends(get_current_user)):
    return workflow_service.validate_document(body.document, draft=body.draft)


@router.post("/replay")
async def replay(body: DocumentBody, _: dict = Depends(get_current_user)):
    try:
        return workflow_service.replay_demo(body.document, body.station_code)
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
    return workflow_service.copy_station(body.document, body.station_code)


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
        }
        for row in rows
    ]


@router.post("/drafts")
async def create_draft(body: DraftBody, db: AsyncSession = Depends(get_db), _: dict = Depends(_editor)):
    row = await workflow_service.save_draft(db, body.name, body.document, body.notes)
    return {"id": row.id, "revision": row.revision, "ready": row.ready, "enabled": row.enabled, "gaps": row.gaps}


@router.put("/drafts/{draft_id}")
async def revise_draft(
    draft_id: int, body: DraftBody, db: AsyncSession = Depends(get_db), _: dict = Depends(_editor),
):
    try:
        row = await workflow_service.update_draft(db, draft_id, body.document, body.notes)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"id": row.id, "revision": row.revision, "ready": row.ready, "enabled": row.enabled, "gaps": row.gaps}
