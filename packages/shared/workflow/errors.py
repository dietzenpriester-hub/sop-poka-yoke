"""配置校验错误：始终带字段路径，便于工作台定位。"""

from __future__ import annotations


class WorkflowValidationError(ValueError):
    def __init__(self, issues: list[dict[str, str]]) -> None:
        self.issues = list(issues)
        detail = "；".join(f"{item['path']}: {item['reason']}" for item in self.issues)
        super().__init__(detail or "workflow.v1 配置无效")
