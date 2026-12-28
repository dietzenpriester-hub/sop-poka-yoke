"""按不可变运行身份接收边缘证据，拒绝按同 SN 的最新工单猜测归属。"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.alert import AlertEvent
from src.models.completion_check import CompletionCheck
from src.models.material_check import MaterialCheck
from src.models.operations import HardExample
from src.models.workorder import EdgeEventQuarantine, StepRecord, WorkOrder
from src.services.outbox_service import replace_disposition
from src.services.release_gate import bound_items, completion_matches, evaluate_release
from shared.fixture_pilot import is_pilot


async def quarantine_event(session: AsyncSession, station_id: str, kind: str, payload: dict, reason: str) -> None:
    session.add(
        EdgeEventQuarantine(
            station_code=station_id,
            event_kind=kind,
            event_id=str(payload.get("event_id") or "")[:128] or None,
            payload=payload,
            reason=reason[:512],
        )
    )
    session.add(
        HardExample(
            station_code=station_id,
            run_id=str(payload.get("run_id") or "")[:64],
            reason=reason[:512],
            payload=payload,
            status="pending",
        )
    )
    await session.commit()
    logger.warning("边缘消息保留待核对: station={} kind={} reason={}", station_id, kind, reason)


async def _block_integrity(session: AsyncSession, wo: WorkOrder, reason: str) -> None:
    """已精确归属的判定消息自身冲突时，不允许后续 OK 掩盖冲突。"""
    wo.extra = {**(wo.extra or {}), "integrity_issues": [reason]}
    if wo.status in {"running", "awaiting_review", "done"}:
        wo.status = "awaiting_review"
        wo.end_time = None
        wo.extra = {**wo.extra, "release_blockers": [reason]}
        await replace_disposition(session, wo, "hold")


async def reassess_disposition(session: AsyncSession, wo: WorkOrder, *, completed: bool = False) -> None:
    """证据、工单状态和待发送处置在同一事务变更，未结束的运行不提前进入放行。"""
    if not completed and wo.status not in {"awaiting_review", "done"}:
        return
    await session.flush()
    reasons = await evaluate_release(session, wo)
    previous = wo.status
    wo.status = "awaiting_review" if reasons else "done"
    wo.extra = {**(wo.extra or {}), "release_blockers": reasons}
    if previous != wo.status:
        wo.end_time = None if reasons else datetime.now(timezone.utc)
        await replace_disposition(session, wo, "hold" if reasons else "release")


async def resolve_run(
    session: AsyncSession, station_id: str, payload: dict, *, starting: bool = False,
) -> WorkOrder | None:
    """锁定准确运行实例。历史无身份消息一律不自动关联。"""
    workorder_id = payload.get("workorder_id")
    if type(workorder_id) is not int or workorder_id <= 0:
        return None
    wo = (
        await session.execute(
            select(WorkOrder)
            .where(WorkOrder.id == workorder_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if wo is None or not wo.run_id or not wo.template_revision or not wo.station_code:
        return None
    expected = {
        "run_id": wo.run_id,
        "work_order_sn": wo.sn,
        "station_code": wo.station_code,
        "template_revision": wo.template_revision,
        "sop_template_id": wo.sop_template_id,
    }
    if station_id != wo.station_code or any(payload.get(key) != value for key, value in expected.items()):
        return None
    if is_pilot(wo.template_snapshot) and not starting:
        startup = (wo.extra or {}).get("startup") or {}
        if (startup.get("state") != "started" or not startup.get("attempt_id")
                or payload.get("attempt_id") != startup["attempt_id"]):
            await _block_integrity(session, wo, "未经确认或跨执行批次的试点消息")
            return None
    return wo


async def acknowledge_pilot_start(session: AsyncSession, station_id: str, payload: dict) -> bool:
    """运行锁内确认一次启动；重启后新的执行批次不得续接旧步骤。"""
    wo = await resolve_run(session, station_id, payload, starting=True)
    attempt = payload.get("attempt_id")
    if (wo is None or not is_pilot(wo.template_snapshot) or wo.status != "running"
            or not isinstance(attempt, str) or not attempt.strip()):
        return False
    startup = (wo.extra or {}).get("startup") or {}
    if startup.get("state") == "started":
        if startup.get("attempt_id") == attempt:
            return True
        await _block_integrity(session, wo, "试点重启必须重新开单")
        await session.commit()
        return False
    if startup.get("state") != "dispatched":
        return False
    wo.extra = {**wo.extra, "startup": {"state": "started", "attempt_id": attempt}}
    await session.commit()
    return True


async def ingest_step_record(session: AsyncSession, station_id: str, payload: dict) -> StepRecord | None:
    wo = await resolve_run(session, station_id, payload)
    if wo is None:
        await quarantine_event(session, station_id, "step", payload, "缺少运行身份或工单/工位/版本不匹配")
        return None
    event_id = payload.get("event_id")
    if not isinstance(event_id, str) or not event_id.strip() or len(event_id) > 128:
        await _block_integrity(session, wo, "步骤消息缺少有效事件 ID")
        await quarantine_event(session, station_id, "step", payload, "缺少有效事件 ID")
        return None
    event = payload.get("event")
    result = str(payload.get("result") or "").upper()
    index = payload.get("step_index")
    steps = (wo.template_snapshot or {}).get("steps", [])
    allowed = {
        "step_ok": {"OK"},
        "step_ng": {"NG"},
        "step_review": {"REVIEW"},
        "timeout": {"TIMEOUT"},
        "override_ok": {"OVERRIDE"},
        "complete": {"OK", "OVERRIDE"},
    }
    if (
        not isinstance(event, str)
        or event not in allowed
        or result not in allowed[event]
        or type(index) is not int
        or not 0 <= index < len(steps)
        or not isinstance(steps[index], dict)
    ):
        await _block_integrity(session, wo, "步骤消息内容与冻结 SOP 不一致")
        await quarantine_event(session, station_id, "step", payload, "事件、结果或步骤索引不符合冻结 SOP")
        return None
    step_name = steps[index].get("name", "")
    if payload.get("step_name", step_name) != step_name:
        await _block_integrity(session, wo, "步骤名称冲突")
        await quarantine_event(session, station_id, "step", payload, "步骤名称与冻结 SOP 不一致")
        return None
    strict = is_pilot(wo.template_snapshot)
    sequence = payload.get("sequence")
    if strict and (type(sequence) is not int or sequence < 1 or (
        result == "OK" and (sequence != index + 1 or (event == "complete") != (index == len(steps) - 1))
    )):
        await _block_integrity(session, wo, "采集序号与冻结步骤顺序不符")
        await quarantine_event(session, station_id, "step", payload, "试点采集顺序异常")
        return None
    existing = (await session.execute(select(StepRecord).where(StepRecord.event_id == event_id))).scalar_one_or_none()
    if existing is not None:
        if (
            existing.workorder_id == wo.id
            and existing.step_index == index
            and existing.result == result
            and (existing.detail or {}).get("event") == event
            and (not strict or (existing.detail or {}).get("sequence") == sequence)
        ):
            return existing
        await _block_integrity(session, wo, "同一事件 ID 内容冲突")
        await quarantine_event(session, station_id, "step", payload, "同一事件 ID 内容冲突")
        return None
    if wo.status not in {"running", "awaiting_review", "done"}:
        await quarantine_event(session, station_id, "step", payload, "已终止工单禁止继续写入判定")
        return None

    detail = {
        "event": event,
        "event_id": event_id,
        "run_id": wo.run_id,
        "template_revision": wo.template_revision,
        "station_id": station_id,
    }
    # 原始人工操作信息保留；OVERRIDE 不能充当自动合格证据。
    for key in ("operator_id", "reason"):
        if key in payload:
            detail[key] = payload[key]
    if isinstance(payload.get("model_identity"), dict):
        detail["model_identity"] = payload["model_identity"]
    if strict:
        detail.update(sequence=sequence, attempt_id=payload["attempt_id"])
    record = StepRecord(
        event_id=event_id,
        workorder_id=wo.id,
        step_index=index,
        step_name=step_name,
        result=result,
        confidence=str(payload.get("confidence", 0))[:32],
        snapshot_url=str(payload.get("snapshot_url") or ""),
        video_url=str(payload.get("video_url") or ""),
        detail=detail,
    )
    session.add(record)
    await session.flush()
    await reassess_disposition(session, wo, completed=event in {"complete", "step_review"})
    await session.commit()
    await session.refresh(record)
    return record


async def attach_step_video(session: AsyncSession, station_id: str, payload: dict) -> bool:
    """仅回填确定归属的证据；旧身份或多次重试存在歧义时保留待核对。"""
    if not payload.get("video_url"):
        return False
    wo = await resolve_run(session, station_id, payload)
    if wo is None:
        await quarantine_event(session, station_id, "video", payload, "录像缺少或不匹配原运行身份")
        return False
    index = payload.get("step_index")
    if type(index) is not int:
        await quarantine_event(session, station_id, "video", payload, "录像缺少有效步骤索引")
        return False
    query = select(StepRecord).where(StepRecord.workorder_id == wo.id, StepRecord.step_index == index)
    if payload.get("step_event_id"):
        query = query.where(StepRecord.event_id == payload["step_event_id"])
    records = (await session.execute(query)).scalars().all()
    if len(records) != 1:
        await quarantine_event(session, station_id, "video", payload, "录像未找到唯一原步骤事件，禁止按最新记录猜测")
        return False
    record = records[0]
    video_url = str(payload["video_url"])
    if record.video_url and record.video_url != video_url:
        await quarantine_event(session, station_id, "video", payload, "原步骤已有不同录像，保留新证据待核对")
        return False
    record.video_url = video_url
    alerts = (
        (
            await session.execute(
                select(AlertEvent).where(
                    AlertEvent.workorder_id == wo.id,
                    AlertEvent.station_code == station_id,
                    AlertEvent.step_index == index,
                )
            )
        )
        .scalars()
        .all()
    )
    if len(alerts) == 1 and not alerts[0].video_url:
        alerts[0].video_url = video_url
    await session.commit()
    return True


def _score(value: object) -> float:
    if value is None:
        return 0.0
    if isinstance(value, bool) or not isinstance(value, (float, int)):
        raise ValueError("检测分值格式无效")
    score = float(value)
    if not math.isfinite(score):
        raise ValueError("检测分值无效")
    return score


async def _inspection(session: AsyncSession, station_id: str, payload: dict, kind: str) -> bool:
    wo = await resolve_run(session, station_id, payload)
    if wo is None or wo.status not in {"running", "awaiting_review", "done"}:
        await quarantine_event(session, station_id, kind, payload, "无可接收检查的匹配运行")
        return False
    try:
        event_id = payload.get("event_id")
        if not isinstance(event_id, str) or not event_id.strip() or len(event_id) > 128:
            raise ValueError("检查缺少有效事件 ID")
        # 在工单锁内记录精确事件身份。旧版缺陷只读保留，不从描述文字推断幂等性。
        receipts = dict((wo.extra or {}).get("inspection_receipts") or {})
        key = f"{kind}:{event_id}"
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, allow_nan=False).encode()).hexdigest()
        if key in receipts:
            if receipts[key] != digest:
                raise ValueError("同一检查事件 ID 内容冲突")
            return True
        rows = _material_rows(wo, payload) if kind == "material" else [_completion_row(wo, payload)]
    except (ValueError, TypeError, OverflowError) as exc:
        reason = f"检查证据无效：{exc}"
        await _block_integrity(session, wo, reason)
        await quarantine_event(session, station_id, kind, payload, reason)
        return False
    receipts[key] = digest
    wo.extra = {**(wo.extra or {}), "inspection_receipts": receipts}
    session.add_all(rows)
    await reassess_disposition(session, wo)
    await session.commit()
    return True


def _material_rows(wo: WorkOrder, payload: dict) -> list[MaterialCheck]:
    items = payload.get("items")
    if not isinstance(items, list) or not items:
        raise ValueError("物料证据缺少检查项")
    if is_pilot(wo.template_snapshot) and payload.get("sample_count") != 15:
        raise ValueError("试点物料窗口未满 15 次")
    overall = str(payload.get("result") or "REVIEW").upper()
    rows = []
    seen = set()
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            raise ValueError("物料检查项格式无效")
        name = item["name"].strip()
        if not name or len(name) > 100 or name in seen:
            raise ValueError("物料检查项为空、重复或过长")
        seen.add(name)
        result = str(item.get("result") or "REVIEW").upper()
        detected = str(item.get("detected") or "").strip()
        if result not in {"OK", "NG", "REVIEW"}:
            result = "REVIEW"
        if result == "OK" and (overall != "OK" or detected.casefold() != name.casefold()):
            result = "REVIEW"
        rows.append(
            MaterialCheck(
                workorder_id=wo.id,
                bom_item=name,
                detected_material=detected[:200],
                result=result,
                confidence=_score(item.get("confidence")),
                detail=payload["event_id"],
            )
        )
    return rows


def _completion_row(wo: WorkOrder, payload: dict) -> CompletionCheck:
    result = str(payload.get("result") or "REVIEW").upper()
    items = bound_items(wo, payload)
    defects = str(payload.get("defects") or "").strip()
    valid = completion_matches(wo, items, automatic=True)
    if result == "PASS" and (not valid or defects):
        result = "REVIEW"
        defects = defects or "自动完工缺少逐项通过清单，不能作为放行证据"
    if result not in {"PASS", "FAIL", "REVIEW"}:
        result = "REVIEW"
    return CompletionCheck(
        workorder_id=wo.id,
        result=result,
        check_items=items,
        similarity_score=None if payload.get("similarity_score") is None else _score(payload["similarity_score"]),
        defects=defects[:2000],
    )


async def ingest_material_report(session: AsyncSession, station_id: str, payload: dict) -> bool:
    return await _inspection(session, station_id, payload, "material")


async def ingest_completion_report(session: AsyncSession, station_id: str, payload: dict) -> bool:
    return await _inspection(session, station_id, payload, "completion")
