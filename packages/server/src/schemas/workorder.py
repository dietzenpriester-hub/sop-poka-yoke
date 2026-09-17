from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


# 工单号会流向边缘端并参与录像/快照文件名拼接，必须按白名单收紧，
# 否则 `../` 之类的值可以让 Edge 在录像目录之外创建文件。
WORKORDER_SN_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$"


class WorkOrderCreate(BaseModel):
    sn: str = Field(..., max_length=64, pattern=WORKORDER_SN_PATTERN)
    station_id: int | None = None
    sop_template_id: int | None = None
    status: Literal["running", "done"] = "running"
    operator_id: int | None = None


class WorkOrderResponse(BaseModel):
    id: int
    sn: str
    station_id: int | None
    sop_template_id: int | None
    status: str
    operator_id: int | None
    extra: dict | None = None
    start_time: datetime
    end_time: datetime | None

    model_config = {"from_attributes": True}


class StepRecordResponse(BaseModel):
    id: int
    workorder_id: int
    step_index: int
    step_name: str
    result: str
    confidence: str
    snapshot_url: str
    video_url: str
    detail: dict[str, Any] | None = None
    created_at: datetime

    model_config = {"from_attributes": True}
