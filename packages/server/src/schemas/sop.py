from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, StrictBool, ConfigDict, Field, field_validator


class SOPStepSchema(BaseModel):
    model_config = ConfigDict(extra="allow")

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


class FixturePilot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["strict_shadow"]
    reference_b64: str = Field(min_length=1, max_length=2_800_000)
    items: list[str] = Field(min_length=1)


class ReleasePolicy(BaseModel):
    material_check_required: bool = True
    required_bom_items: list[str] = Field(default_factory=list)
    completion_check_required: bool = True
    pilot: FixturePilot | None = Field(default=None, exclude_if=lambda value: value is None)

    @field_validator("required_bom_items")
    @classmethod
    def normalize_bom(cls, value: list[str]) -> list[str]:
        items: list[str] = []
        for raw in value:
            text = raw.strip()
            if text and text not in items:
                items.append(text)
        return items


class SOPCreate(BaseModel):
    name: str = Field(..., max_length=100)
    version: str = "1.0"
    steps: list[SOPStepSchema]
    product_model: str | None = None
    description: str = ""
    release_policy: ReleasePolicy = Field(default_factory=ReleasePolicy)


class ExplicitReleasePolicy(ReleasePolicy):
    """草稿启用要求明确选择物料与完工检查适用性。"""

    material_check_required: StrictBool = Field(...)
    completion_check_required: StrictBool = Field(...)


class SOPPublishRequest(BaseModel):
    """仅启用已保存的步骤，发布请求不得临时替换学习证据。"""

    model_config = ConfigDict(extra="forbid")

    confirm: StrictBool
    version: str = Field(default="1.0", max_length=20)
    release_policy: ExplicitReleasePolicy

    @field_validator("confirm")
    @classmethod
    def require_explicit_confirm(cls, value: bool) -> bool:
        if value is not True:
            raise ValueError("启用前必须由管理员显式确认")
        return value


class SOPResponse(BaseModel):
    id: int
    name: str
    version: str
    steps: list[dict[str, Any]]
    product_model: str | None
    description: str
    release_policy: dict[str, Any] | None = None
    is_active: bool
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}
