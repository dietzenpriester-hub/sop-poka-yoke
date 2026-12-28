"""通用 SOP 旁路判定内核。纯规则逻辑，不依赖 OpenCV 或现场设备。"""

from shared.workflow.compat import (
    EDGE_PROTOCOLS,
    WORKFLOW_SCHEMA,
    declared_protocols,
    edge_supports_workflow,
    is_workflow_document,
    is_workflow_snapshot,
)
from shared.workflow.engine import WorkflowRun, replay_events, review_claimed_report
from shared.workflow.schema import (
    WorkflowValidationError,
    compile_station,
    validate_workflow,
)

__all__ = [
    "EDGE_PROTOCOLS",
    "WORKFLOW_SCHEMA",
    "WorkflowRun",
    "WorkflowValidationError",
    "compile_station",
    "declared_protocols",
    "edge_supports_workflow",
    "is_workflow_document",
    "is_workflow_snapshot",
    "replay_events",
    "review_claimed_report",
    "validate_workflow",
]
