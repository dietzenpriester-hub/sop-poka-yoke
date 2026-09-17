from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


class SOPStepSchema(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    description: str = ""
    required_objects: list[str] = Field(default_factory=list)
    action_type: str = ""
    timeout_seconds: float = Field(default=60.0, ge=0)
    is_optional: bool = False
    evidence_mode: Literal["vlm", "hybrid", "geometry"] = "vlm"
    object_class: str = ""
    detection_classes: list[str] = Field(default_factory=list)
    source_roi: list[float] = Field(default_factory=list)
    target_roi: list[float] = Field(default_factory=list)
    min_displacement: float = Field(default=0.06, ge=0.01, le=1.0)
    stable_frames: int = Field(default=3, ge=1, le=30)
    allow_disappearance: bool = False
    visual_fingerprint: dict[str, Any] = Field(default_factory=dict)
    reference_clip: dict[str, Any] = Field(default_factory=dict)

    @field_validator("source_roi", "target_roi")
    @classmethod
    def validate_normalized_roi(cls, value: list[float]) -> list[float]:
        if not value:
            return value
        if len(value) != 4:
            raise ValueError("ROI 必须为 x1,y1,x2,y2 四个数")
        x1, y1, x2, y2 = value
        if not (0 <= x1 < x2 <= 1 and 0 <= y1 < y2 <= 1):
            raise ValueError("ROI 必须为 0~1 归一化坐标，且 x2/y2 大于 x1/y1")
        return value


class SOPCreate(BaseModel):
    name: str = Field(..., max_length=100)
    version: str = "1.0"
    steps: list[SOPStepSchema]
    product_model: str | None = None
    description: str = ""


class SOPResponse(BaseModel):
    id: int
    name: str
    version: str
    steps: list[dict[str, Any]]
    product_model: str | None
    description: str
    is_active: bool
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}
