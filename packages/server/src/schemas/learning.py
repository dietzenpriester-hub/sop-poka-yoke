from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator


class LearningGuide(BaseModel):
    """只描述预期，不作为动作已发生的证据。坐标为画面百分比。"""

    model_config = {"extra": "forbid", "str_strip_whitespace": True, "allow_inf_nan": False}
    product_type: str = Field("", max_length=60)
    material: str = Field("", max_length=60)
    quantity: int | None = Field(None, ge=1, le=999)
    required_actions: list[str] = Field(default_factory=list, max_length=30)
    scan_required: bool = False
    focus: str = Field("", max_length=120)
    tray_roi: tuple[float, float, float, float] | None = None
    cycle_cuts: list[float] = Field(default_factory=list, max_length=19)

    @model_validator(mode="after")
    def validate_guide(self) -> "LearningGuide":
        if any(not action or len(action) > 40 for action in self.required_actions):
            raise ValueError("必做动作不得为空且每项最多 40 字")
        if self.quantity and not self.material:
            raise ValueError("请填写数量对应的关键物料")
        if self.tray_roi:
            x1, y1, x2, y2 = self.tray_roi
            if not (0 <= x1 < x2 <= 100 and 0 <= y1 < y2 <= 100):
                raise ValueError("托盘区域请按左、上、右、下填写 0～100 的百分比")
        if self.cycle_cuts and self.tray_roi:
            raise ValueError("自动识别和手动分界只能选择一种")
        if any(end - start < 1 for start, end in zip([0.0, *self.cycle_cuts], self.cycle_cuts)):
            raise ValueError("周期分界须按时间递增且间隔至少 1 秒")
        return self


class LearningStepItem(BaseModel):
    index: int
    name: str
    description: str = ""
    required_objects: list[str] = []
    action_type: str = ""
    timeout_seconds: int = 30
    is_optional: bool = False
    reference_frame_url: str = ""
    reference_frame_b64: str = ""
    reference_frame_timestamp: float = 0.0
    ok_criteria: str = ""
    ng_criteria: str = ""
    start_sec: float = 0.0
    end_sec: float = 0.0
    segment_ids: list[int] = []
    review_status: str = "pending"
    evidence_status: str = ""
    confirmation_note: str = ""
    human_reviewed: bool = False
    reviewed_at: str = ""
    grounding_supported: bool | None = None
    grounding_confidence: float | None = None
    grounding_issue: str = ""
    source_confidence: float | None = None

    model_config = {"extra": "allow"}


class LearningTaskResponse(BaseModel):
    id: int
    task_id: str
    product_model: str
    process_name: str
    video_path: str
    status: str
    progress: float
    steps: list[dict[str, Any]]
    analysis_detail: dict[str, Any]
    error_message: str
    template_id: int | None
    created_at: datetime
    completed_at: datetime | None

    model_config = {"from_attributes": True}

    @field_validator("steps", mode="before")
    @classmethod
    def _steps_none(cls, v: Any) -> Any:
        return v if v is not None else []

    @field_validator("analysis_detail", mode="before")
    @classmethod
    def _detail_none(cls, v: Any) -> Any:
        return v if v is not None else {}

    @field_validator("error_message", mode="before")
    @classmethod
    def _err_none(cls, v: Any) -> Any:
        return v if v is not None else ""

    @field_validator("video_path", mode="before")
    @classmethod
    def _path_none(cls, v: Any) -> Any:
        return v if v is not None else ""

    @field_validator("progress", mode="before")
    @classmethod
    def _progress_none(cls, v: Any) -> Any:
        return 0.0 if v is None else v


class LearningTaskListResponse(BaseModel):
    items: list[LearningTaskResponse]
    total: int


class StepsUpdateRequest(BaseModel):
    steps: list[LearningStepItem]
    boundaries_confirmed: bool = False


class TaskCreateResponse(BaseModel):
    task_id: str
    status: str
