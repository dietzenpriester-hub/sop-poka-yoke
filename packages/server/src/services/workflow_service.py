"""通用工艺草稿、校验和旁路回放。保存与启用分离，试验包只能旁路运行。"""

from __future__ import annotations

from copy import deepcopy

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.protocol import _ensure_shared_importable
from src.models.workflow import WorkflowDraft

_ensure_shared_importable()
from shared.workflow.demo import DEMO_DOCUMENT, play_pack  # noqa: E402
from shared.workflow.engine import compile_and_replay  # noqa: E402
from shared.workflow.errors import WorkflowValidationError  # noqa: E402
from shared.workflow.hints import operator_hints  # noqa: E402
from shared.workflow.schema import compile_station, validate_workflow  # noqa: E402
from shared.workflow.teach import candidates_from_legacy_steps, copy_process_for_station  # noqa: E402


def demo_document() -> dict:
    return deepcopy(DEMO_DOCUMENT)


def validate_document(document: dict, *, draft: bool = True) -> dict:
    try:
        checked = validate_workflow(document, draft=draft)
    except WorkflowValidationError as exc:
        return {"ready": False, "gaps": exc.issues, "issues": exc.issues}
    return {"ready": checked["ready"], "gaps": checked["gaps"], "issues": []}


async def save_draft(db: AsyncSession, name: str, document: dict, notes: str = "") -> WorkflowDraft:
    checked = validate_document(document, draft=True)
    row = WorkflowDraft(
        name=name.strip() or "未命名工艺",
        revision="draft-r1",
        document=deepcopy(document),
        gaps=checked["gaps"] or checked["issues"],
        ready=bool(checked["ready"] and not checked["issues"]),
        enabled=False,
        notes=notes,
        history=[],
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


async def update_draft(db: AsyncSession, draft_id: int, document: dict, notes: str | None = None) -> WorkflowDraft:
    row = await db.get(WorkflowDraft, draft_id)
    if row is None:
        raise ValueError("草稿不存在")
    checked = validate_document(document, draft=True)
    current = row.revision or "draft-r1"
    number = 1
    if current.startswith("draft-r"):
        try:
            number = int(current.split("draft-r", 1)[1]) + 1
        except ValueError:
            number = 2
    history = list(row.history or [])
    history.append(
        {
            "revision": row.revision,
            "document": deepcopy(row.document),
            "ready": row.ready,
            "gaps": deepcopy(row.gaps),
        }
    )
    row.history = history
    row.document = deepcopy(document)
    row.gaps = checked["gaps"] or checked["issues"]
    row.ready = bool(checked["ready"] and not checked["issues"])
    row.enabled = False
    row.revision = f"draft-r{number}"
    if notes is not None:
        row.notes = notes
    await db.commit()
    await db.refresh(row)
    return row


async def list_drafts(db: AsyncSession) -> list[WorkflowDraft]:
    result = await db.execute(select(WorkflowDraft).order_by(WorkflowDraft.id.desc()))
    return list(result.scalars().all())


def replay_demo(document: dict, station_code: str) -> dict:
    identity, events = play_pack(document, station_code)
    report = compile_and_replay(document, station_code, identity, events)
    report["operator_hints"] = operator_hints(report)
    report["release_allowed"] = False
    return report


def export_package(document: dict, station_code: str) -> dict:
    snapshot = compile_station(document, station_code, draft=True)
    return {
        "workflow.json": {"process": document.get("process"), "schema_version": document.get("schema_version")},
        "station.json": snapshot.get("station"),
        "regions.json": (snapshot.get("station") or {}).get("slots"),
        "rules.json": {"rule_version": snapshot.get("rule_version"), "mode": "offline_shadow"},
        "materials.json": (document.get("process") or {}).get("materials") or [],
        "models.json": {"model_ref": (snapshot.get("station") or {}).get("model_ref")},
        "validation.json": {"ready": snapshot.get("ready"), "gaps": snapshot.get("gaps")},
        "manifest.json": {
            "config_revision": snapshot.get("config_revision"),
            "release_allowed": False,
            "mode": "offline_shadow",
        },
    }


def teach_from_steps(steps: list[dict]) -> list[dict]:
    return candidates_from_legacy_steps(steps)


def copy_station(document: dict, station_code: str) -> dict:
    return copy_process_for_station(document, station_code)
