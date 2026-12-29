"""观察事件去重、身份隔离与采集顺序整理。"""

from __future__ import annotations

import json
from copy import deepcopy
from typing import Any

from shared.workflow.identity import (
    event_matches_identity,
    event_time_issues,
    finite_number,
    present,
)

EVENT_KINDS = frozenset(
    {
        "observe",
        "checkpoint",
        "scan",
        "bind",
        "device_result",
        "sensor",
        "stream_gap",
        "restart",
        "end",
    }
)

RECEIPT_COMPARE_KEYS = (
    "hole_id",
    "program",
    "result",
    "tool_cycle",
    "work_order_sn",
    "camera_sn",
    "camera",
    "product",
    "binding_id",
    "torque",
    "angle",
    "unit",
    "code",
    "code_role",
)


def canonical_event(event: dict) -> str:
    payload = {key: value for key, value in event.items() if key != "received_at"}
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def event_matches_run(event: dict, identity: dict, station: dict | None = None) -> bool:
    matched, _reason = event_matches_identity(event, identity, station)
    return matched


def _receipt_semantics(event: dict) -> dict[str, Any]:
    return {key: event.get(key) for key in RECEIPT_COMPARE_KEYS}


def ingest_events(
    events: list[dict], identity: dict, station: dict | None = None
) -> dict[str, Any]:
    """先隔离外来运行，再区分传输重发与业务回执。同 ID 冲突保留双方记录。"""
    accepted: list[dict] = []
    duplicates = 0
    conflicts: list[dict[str, str]] = []
    foreign: list[str] = []
    invalid: list[dict[str, str]] = []
    seen: dict[str, str] = {}
    seen_evidence: dict[str, str] = {}
    seen_receipts: dict[str, dict] = {}
    for index, raw in enumerate(events):
        path = f"events[{index}]"
        if not isinstance(raw, dict):
            invalid.append({"path": path, "reason": "事件必须是对象"})
            continue
        event_id = raw.get("event_id")
        if not isinstance(event_id, str) or not event_id:
            invalid.append({"path": f"{path}.event_id", "reason": "缺少事件 ID"})
            continue
        if raw.get("kind") not in EVENT_KINDS:
            invalid.append({"path": f"{path}.kind", "reason": "未知事件类型"})
            continue
        if type(raw.get("sequence")) is not int or raw["sequence"] < 1:
            invalid.append(
                {"path": f"{path}.sequence", "reason": "采集序号必须为正整数"}
            )
            continue
        evidence_id = raw.get("evidence_id")
        if not isinstance(evidence_id, str) or not evidence_id:
            invalid.append({"path": f"{path}.evidence_id", "reason": "缺少证据编号"})
            continue
        invalid.extend(event_time_issues(raw, path))
        states = raw.get("slot_states", {})
        if not isinstance(states, dict) or any(
            not isinstance(v, dict)
            or v.get("state")
            not in ("present", "empty", "wrong_part", "occluded", "unknown", "no_model")
            for v in states.values()
        ):
            invalid.append(
                {"path": f"{path}.slot_states", "reason": "槽位证据格式错误"}
            )
        if any(item["path"].startswith(path) for item in invalid):
            continue
        matched, _mismatch = event_matches_identity(raw, identity, station)
        if not matched:
            foreign.append(event_id)
            continue
        digest = canonical_event(raw)
        if event_id in seen:
            if seen[event_id] != digest:
                conflicts.append(
                    {"event_id": event_id, "reason": "同一事件 ID 内容冲突，已隔离"}
                )
            else:
                duplicates += 1
            continue
        seen[event_id] = digest
        item = deepcopy(raw)
        evidence_digest = json.dumps(
            {
                key: raw.get(key)
                for key in raw
                if key not in {"event_id", "received_at", "sequence"}
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        previous_evidence = seen_evidence.get(evidence_id)
        if previous_evidence is not None:
            if previous_evidence != evidence_digest:
                conflicts.append(
                    {
                        "event_id": event_id,
                        "reason": "同一证据编号内容冲突，已隔离并保留原始记录",
                    }
                )
                item["transport_retry"] = False
                accepted.append(item)
                continue
            duplicates += 1
            item["transport_retry"] = True
            accepted.append(item)
            continue
        seen_evidence[evidence_id] = evidence_digest
        receipt_id = raw.get("receipt_id") or raw.get("binding_id")
        if present(receipt_id):
            previous = seen_receipts.get(str(receipt_id))
            if previous is not None:
                if _receipt_semantics(raw) != _receipt_semantics(previous):
                    conflicts.append(
                        {
                            "event_id": event_id,
                            "reason": "同一回执编号内容冲突，已隔离并保留原始记录",
                        }
                    )
                    item["transport_retry"] = False
                    accepted.append(item)
                    continue
                duplicates += 1
                item["transport_retry"] = True
                accepted.append(item)
                continue
            seen_receipts[str(receipt_id)] = raw
        item["transport_retry"] = False
        accepted.append(item)
    return {
        "accepted": accepted,
        "duplicates": duplicates,
        "conflicts": conflicts,
        "foreign": foreign,
        "invalid": invalid,
    }


def order_events(events: list[dict]) -> tuple[list[dict], list[dict[str, str]]]:
    """按采集时间合并。设备名只用于稳定展示，不能证明跨设备先后。"""
    issues: list[dict[str, str]] = []
    ordered = sorted(
        events,
        key=lambda item: (
            float(item.get("captured_at")),
            str(item.get("source_id") or ""),
            int(item.get("sequence") or 0),
        ),
    )
    by_source: dict[str, list[dict]] = {}
    for event in ordered:
        source = str(event.get("source_id") or "")
        by_source.setdefault(source, []).append(event)
        if event.get("clock_trusted") is False:
            issues.append(
                {"path": event["event_id"], "reason": "时钟不可信，停止正向确认"}
            )
        if not finite_number(event.get("captured_at")):
            issues.append({"path": event["event_id"], "reason": "缺少有效采集时间"})
    for source, source_events in by_source.items():
        expected = 1
        previous_time: float | None = None
        for event in source_events:
            sequence = int(event["sequence"])
            captured = float(event["captured_at"])
            if event.get("transport_retry") is True and sequence == expected - 1:
                previous_time = captured
                continue
            if sequence != expected:
                issues.append(
                    {
                        "path": f"source.{source}",
                        "reason": f"采集序号缺序或乱序未核清: 期望 {expected} 实际 {sequence}",
                    }
                )
                break
            if previous_time is not None and captured < previous_time:
                issues.append(
                    {
                        "path": f"source.{source}",
                        "reason": "同一来源采集时间倒序且无法核清",
                    }
                )
                break
            if previous_time is not None and captured == previous_time:
                issues.append(
                    {
                        "path": f"source.{source}",
                        "reason": "同一来源连续事件采集时间相同，不能证明稳定帧或严格先后",
                    }
                )
            previous_time = captured
            expected += 1
    return ordered, issues


def group_events_by_time(events: list[dict]) -> list[list[dict]]:
    groups: list[list[dict]] = []
    current: list[dict] = []
    current_time: float | None = None
    for event in events:
        captured = float(event.get("captured_at"))
        if current_time is None or captured != current_time:
            if current:
                groups.append(current)
            current = [event]
            current_time = captured
        else:
            current.append(event)
    if current:
        groups.append(current)
    return groups


def source_allowed(kind: str, source_id: object, station: dict | None) -> bool:
    from shared.workflow.identity import allowed_sources

    allowed = allowed_sources(kind, station)
    return present(source_id) and (not allowed or str(source_id) in allowed)
