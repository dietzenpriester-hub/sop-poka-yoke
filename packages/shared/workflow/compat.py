"""新旧模板分流：新协议不得降级到旧状态机静默执行。"""

from __future__ import annotations

WORKFLOW_SCHEMA = "workflow.v1"
EDGE_PROTOCOLS = ("sop.legacy", "fixture.strict_shadow", "workflow.v1")


def is_workflow_document(payload: object) -> bool:
    return (
        isinstance(payload, dict) and payload.get("schema_version") == WORKFLOW_SCHEMA
    )


def is_workflow_snapshot(payload: object) -> bool:
    if not isinstance(payload, dict):
        return False
    if payload.get("schema_version") == WORKFLOW_SCHEMA:
        return True
    process = payload.get("process")
    return (
        isinstance(process, dict)
        and isinstance(process.get("steps"), list)
        and any(
            isinstance(step, dict) and step.get("capability")
            for step in process["steps"]
        )
    )


def declared_protocols(payload: object) -> list[str]:
    if not isinstance(payload, dict):
        return []
    raw = payload.get("protocols")
    if not isinstance(raw, list):
        return []
    return [str(item) for item in raw if isinstance(item, str) and item.strip()]


def edge_supports_workflow(payload: object) -> bool:
    return WORKFLOW_SCHEMA in declared_protocols(payload)
