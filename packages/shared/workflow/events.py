"""观察事件去重、身份隔离与采集顺序整理。"""

from __future__ import annotations

import json
from copy import deepcopy
from typing import Any

EVENT_KINDS = frozenset(
    {
        "observe",
        "checkpoint",
        "scan",
        "bind",
        "device_result",
        "stream_gap",
        "restart",
        "end",
    }
)
IDENTITY_KEYS = ("run_id", "attempt_id", "station_code")
OPTIONAL_IDENTITY_KEYS = ("workorder_id", "work_order_sn", "source_id")


def canonical_event(event: dict) -> str:
    payload = {key: value for key, value in event.items() if key != "received_at"}
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def event_matches_run(event: dict, identity: dict) -> bool:
    if not all(event.get(key) == identity.get(key) for key in IDENTITY_KEYS):
        return False
    for key in OPTIONAL_IDENTITY_KEYS:
        expected = identity.get(key)
        if expected in (None, ""):
            continue
        if event.get(key) != expected:
            return False
    return True


def ingest_events(events: list[dict], identity: dict) -> dict[str, Any]:
    """按到达顺序去重。同 ID 不同内容隔离；跨件事件不得进入当前运行。"""
    accepted: list[dict] = []
    duplicates = 0
    conflicts: list[dict[str, str]] = []
    foreign: list[str] = []
    invalid: list[dict[str, str]] = []
    seen: dict[str, str] = {}
    for index, raw in enumerate(events):
        if not isinstance(raw, dict):
            invalid.append({"path": f"events[{index}]", "reason": "事件必须是对象"})
            continue
        event_id = raw.get("event_id")
        if not isinstance(event_id, str) or not event_id:
            invalid.append(
                {"path": f"events[{index}].event_id", "reason": "缺少事件 ID"}
            )
            continue
        if raw.get("kind") not in EVENT_KINDS:
            invalid.append({"path": f"events[{index}].kind", "reason": "未知事件类型"})
            continue
        if type(raw.get("sequence")) is not int or raw["sequence"] < 1:
            invalid.append(
                {"path": f"events[{index}].sequence", "reason": "采集序号必须为正整数"}
            )
            continue
        evidence_id = raw.get("evidence_id")
        if not isinstance(evidence_id, str) or not evidence_id:
            invalid.append(
                {"path": f"events[{index}].evidence_id", "reason": "缺少证据编号"}
            )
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
        if not event_matches_run(raw, identity):
            foreign.append(event_id)
            continue
        accepted.append(deepcopy(raw))
    return {
        "accepted": accepted,
        "duplicates": duplicates,
        "conflicts": conflicts,
        "foreign": foreign,
        "invalid": invalid,
    }


def order_events(events: list[dict]) -> tuple[list[dict], list[dict[str, str]]]:
    """按采集时间和来源序号合并，不按网络到达顺序判错序。"""
    issues: list[dict[str, str]] = []
    ordered = sorted(
        events,
        key=lambda item: (
            float(item.get("captured_at") or 0.0),
            str(item.get("source_id") or ""),
            int(item.get("sequence") or 0),
        ),
    )
    by_source: dict[str, list[int]] = {}
    for event in ordered:
        source = str(event.get("source_id") or "")
        by_source.setdefault(source, []).append(int(event["sequence"]))
        if event.get("clock_trusted") is False:
            issues.append(
                {"path": event["event_id"], "reason": "时钟不可信，停止正向确认"}
            )
    for source, sequences in by_source.items():
        expected = 1
        for sequence in sequences:
            if sequence != expected:
                issues.append(
                    {
                        "path": f"source.{source}",
                        "reason": f"采集序号缺序或乱序未核清: 期望 {expected} 实际 {sequence}",
                    }
                )
                break
            expected += 1
    return ordered, issues
