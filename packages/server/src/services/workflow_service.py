"""通用工艺草稿、校验和旁路回放。保存与启用分离，试验包只能旁路运行。"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import tempfile
import time
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.protocol import _ensure_shared_importable
from src.models.workflow import WorkflowDraft

_ensure_shared_importable()
from shared.workflow.demo import DEMO_DOCUMENT, play_pack  # noqa: E402
from shared.workflow.engine import compile_and_replay  # noqa: E402
from shared.workflow.errors import WorkflowValidationError  # noqa: E402
from shared.workflow.hints import operator_hints  # noqa: E402
from shared.workflow.identity import missing_identity_fields, present  # noqa: E402
from shared.workflow.schema import compile_station, geometry_hash, validate_workflow  # noqa: E402
from shared.workflow.teach import candidates_from_legacy_steps, copy_process_for_station  # noqa: E402


def calibration_image(raw: bytes) -> dict:
    import cv2
    import numpy as np

    if not raw or len(raw) > 32 * 1024 * 1024:
        raise ValueError("底图或视频须在 32 MiB 内")
    if raw.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")):
        image = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
    elif raw[4:8] == b"ftyp":
        with tempfile.NamedTemporaryFile(suffix=".mp4") as fp:
            fp.write(raw)
            fp.flush()
            cap = cv2.VideoCapture(fp.name)
            try:
                _, image = cap.read()
            finally:
                cap.release()
    else:
        raise ValueError("仅支持 PNG、JPEG 或 MP4 首帧")
    if image is None or image.shape[0] * image.shape[1] > 12000000:
        raise ValueError("无法解码或超过 1200 万像素")
    ok, png = cv2.imencode(".png", image)
    if not ok:
        raise ValueError("底图转码失败")
    return dict(
        frame_width=image.shape[1],
        frame_height=image.shape[0],
        image_sha256=hashlib.sha256(png).hexdigest(),
        image=base64.b64encode(png).decode(),
    )


def calibrate(document: dict, code: str, raw: bytes, expected_hash: str, user_id: int) -> dict:
    from shared.run_identity import template_revision

    meta = calibration_image(raw)
    meta.pop("image")
    if meta["image_sha256"] != expected_hash:
        raise ValueError("底图已变化，请重新框选")
    doc = deepcopy(document)
    station = next((s for s in doc["station_profiles"] if s["station_code"] == code), None)
    if (
        not station
        or not station.get("slots")
        or not all(str(station.get(k) or "").strip() for k in ("source", "camera_id"))
    ):
        raise ValueError("需要本站采集源、相机与槽位")
    record = dict(
        meta,
        station_code=code,
        source_id=station["source"],
        source=station["source"],
        camera_id=station["camera_id"],
        slots=deepcopy(station["slots"]),
        calibrated_at=datetime.now(timezone.utc).isoformat(),
        calibrated_by=str(user_id),
        slot_geometry_hash=geometry_hash(station),
    )
    record["revision"] = template_revision(record)
    station.update(
        calibration=record,
        calibration_revision=record["revision"],
        requires_calibration=True,
        needs_recalibration=False,
    )
    snapshot = compile_station(doc, code)
    return dict(
        document=doc,
        calibration_record=record,
        config_revision=snapshot["config_revision"],
        ready=True,
        release_allowed=False,
    )


def hud_snapshot(code: str) -> dict:
    directory = os.getenv("SOP_WORKFLOW_HUD_DIR")
    unavailable = {
        "release_allowed": False,
        "result": "REVIEW",
        "operator_hints": ["暂无有效旁路画面，请核对采集状态"],
        "steps": [],
    }
    if not directory:
        return unavailable
    try:
        data = json.loads((Path(directory) / (hashlib.sha256(code.encode()).hexdigest() + ".json")).read_text())
        if (
            data["identity"]["station_code"] == code
            and data["release_allowed"] is False
            and 0 <= time.time() - data["updated_at"] <= 5
            and data["result"] in ("MATCH", "NG", "REVIEW", "UNDECIDED")
        ):
            return data
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return unavailable


class DraftConflictError(ValueError):
    def __init__(self, message: str, current_revision: str | None = None) -> None:
        super().__init__(message)
        self.current_revision = current_revision


def demo_document() -> dict:
    return deepcopy(DEMO_DOCUMENT)


def validate_document(document: dict, *, draft: bool = True) -> dict:
    try:
        checked = validate_workflow(document, draft=draft)
    except WorkflowValidationError as exc:
        return {"ready": False, "gaps": exc.issues, "issues": exc.issues}
    return {"ready": checked["ready"], "gaps": checked["gaps"], "issues": []}


def _next_revision(current: str | None) -> str:
    value = current or "draft-r1"
    number = 1
    if value.startswith("draft-r"):
        try:
            number = int(value.split("draft-r", 1)[1]) + 1
        except ValueError:
            number = 2
    return f"draft-r{number}"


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


async def get_draft(db: AsyncSession, draft_id: int) -> WorkflowDraft:
    row = await db.get(WorkflowDraft, draft_id)
    if row is None:
        raise ValueError("草稿不存在")
    return row


async def update_draft(
    db: AsyncSession,
    draft_id: int,
    document: dict,
    notes: str | None = None,
    expected_revision: str | None = None,
) -> WorkflowDraft:
    if not expected_revision:
        raise DraftConflictError("保存必须携带当前修订号", None)
    row = await get_draft(db, draft_id)
    current = row.revision or "draft-r1"
    checked = validate_document(document, draft=True)
    history = list(row.history or [])
    history.append(
        {
            "revision": row.revision,
            "document": deepcopy(row.document),
            "ready": row.ready,
            "gaps": deepcopy(row.gaps),
        }
    )
    values = {
        "history": history,
        "document": deepcopy(document),
        "gaps": checked["gaps"] or checked["issues"],
        "ready": bool(checked["ready"] and not checked["issues"]),
        "enabled": False,
        "revision": _next_revision(current),
    }
    if notes is not None:
        values["notes"] = notes
    result = await db.execute(
        update(WorkflowDraft)
        .where(WorkflowDraft.id == draft_id, WorkflowDraft.revision == expected_revision)
        .values(**values)
    )
    if result.rowcount != 1:
        await db.rollback()
        latest = await get_draft(db, draft_id)
        raise DraftConflictError(
            f"草稿修订冲突，当前修订为 {latest.revision}，请比较差异后重试",
            latest.revision,
        )
    await db.commit()
    db.expire_all()
    return await get_draft(db, draft_id)


async def list_drafts(db: AsyncSession) -> list[WorkflowDraft]:
    result = await db.execute(select(WorkflowDraft).order_by(WorkflowDraft.id.desc()))
    return list(result.scalars().all())


def _imported_payload_issues(identity: dict | None, events: list | None) -> list[str]:
    issues: list[str] = []
    if not isinstance(identity, dict) or not identity:
        issues.append("identity 必须是非空对象")
    else:
        missing = missing_identity_fields(identity)
        if missing:
            issues.append("运行身份缺少 " + ",".join(missing))
    if not isinstance(events, list):
        issues.append("events 必须是数组")
    elif not events:
        issues.append("events 不能为空")
    elif any(not isinstance(item, dict) for item in events):
        issues.append("events 中存在非对象记录")
    if isinstance(identity, dict) and not present(identity.get("evidence_source")):
        issues.append("外部输入缺少来源标识 evidence_source")
    return issues


def replay_demo(
    document: dict,
    station_code: str,
    identity: dict | None = None,
    events: list[dict] | None = None,
    evidence_mode: str | None = None,
) -> dict:
    mode = evidence_mode
    if mode is None:
        if identity is None and events is None:
            mode = "synthetic_demo"
        else:
            mode = "imported_events"
    if mode == "synthetic_demo":
        if identity is not None or events is not None:
            raise ValueError("合成演示入口不得混入外部身份或事件")
        identity, events = play_pack(document, station_code)
        source_label = "synthetic_demo"
    elif mode == "imported_events":
        issues = _imported_payload_issues(identity, events)
        if issues:
            raise ValueError("外部输入不完整: " + "；".join(issues))
        source_label = str(identity.get("evidence_source") or "imported_events")
        if source_label == "synthetic_demo":
            source_label = "imported_events"
    else:
        raise ValueError("evidence_mode 只能是 synthetic_demo 或 imported_events")
    uncovered = list(identity.get("simulation_uncovered") or [])
    report = compile_and_replay(document, station_code, identity, events)
    report["operator_hints"] = operator_hints(report)
    report["release_allowed"] = False
    report["evidence_source"] = source_label
    report["simulation_uncovered"] = uncovered
    if uncovered:
        report["result"] = "REVIEW"
        report.setdefault("reviews", []).append(
            {
                "code": "simulation_uncovered",
                "message": "模拟能力未覆盖: " + ",".join(uncovered),
            }
        )
    return report


async def restore_draft(
    db: AsyncSession,
    draft_id: int,
    revision: str,
    expected_revision: str | None = None,
) -> WorkflowDraft:
    row = await get_draft(db, draft_id)
    history = list(row.history or [])
    target = next((item for item in history if item.get("revision") == revision), None)
    if target is None:
        raise ValueError("未找到要恢复的历史修订")
    current = expected_revision or row.revision
    return await update_draft(db, draft_id, target["document"], row.notes, current)


def diff_drafts(left: dict, right: dict) -> dict:
    changed = []
    for key in sorted(set(left) | set(right)):
        if left.get(key) != right.get(key):
            changed.append({"path": key, "left": left.get(key), "right": right.get(key)})
    return {"changed": changed, "identical": not changed}


def export_package(document: dict, station_code: str) -> dict:
    snapshot = compile_station(document, station_code, draft=True)
    package_ready = bool(snapshot.get("ready"))
    return {
        "workflow.json": {"process": document.get("process"), "schema_version": document.get("schema_version")},
        "station.json": snapshot.get("station"),
        "regions.json": (snapshot.get("station") or {}).get("slots"),
        "rules.json": {"rule_version": snapshot.get("rule_version"), "mode": "offline_shadow"},
        "materials.json": (document.get("process") or {}).get("materials") or [],
        "models.json": {"model_ref": (snapshot.get("station") or {}).get("model_ref")},
        "validation.json": {"ready": package_ready, "gaps": snapshot.get("gaps")},
        "manifest.json": {
            "config_revision": snapshot.get("config_revision"),
            "release_allowed": False,
            "mode": "offline_shadow",
        },
    }


def teach_from_steps(steps: list[dict]) -> list[dict]:
    return candidates_from_legacy_steps(steps)


def copy_station(document: dict, station_code: str, new_station_code: str | None = None) -> dict:
    return copy_process_for_station(document, station_code, new_station_code=new_station_code)
