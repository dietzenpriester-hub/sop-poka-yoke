from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, model_validator


class CompletionCheckCreate(BaseModel):
    workorder_id: int
    run_id: str | None = None
    template_revision: str | None = None
    result: str = Field(..., pattern="^(PASS|FAIL|REWORK|REVIEW)$")
    check_items: list[dict[str, Any]] = []
    completion_photo_url: str = ""
    reference_photo_url: str = ""
    similarity_score: float | None = Field(default=None, ge=0, le=1)
    defects: str = ""

    @model_validator(mode="after")
    def pass_needs_clean_items(self) -> "CompletionCheckCreate":
        if self.result != "PASS":
            return self
        from src.services.release_gate import completion_items_valid

        if not completion_items_valid(self.check_items) or self.defects.strip():
            raise ValueError("合格完工检验必须逐项通过且不能同时记录缺陷")
        return self


class CompletionCheckResponse(BaseModel):
    id: int
    workorder_id: int
    result: str
    check_items: list[dict[str, Any]] | None = None
    completion_photo_url: str
    reference_photo_url: str
    similarity_score: float | None
    defects: str
    checked_at: datetime

    model_config = {"from_attributes": True}


class CompletionCheckStats(BaseModel):
    total: int = 0
    pass_count: int = 0
    fail_count: int = 0
    rework_count: int = 0
    review_count: int = 0
    pass_rate: float = 0.0


class CompletionCheckListResponse(BaseModel):
    items: list[CompletionCheckResponse]
    total: int
