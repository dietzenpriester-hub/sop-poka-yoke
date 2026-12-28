"""通用工艺旁路草稿。与生产 SOP 启用、工单和放行隔离。"""

from sqlalchemy import JSON, Boolean, Column, DateTime, Integer, String, Text
from sqlalchemy.sql import func

from src.core.database import Base


class WorkflowDraft(Base):
    __tablename__ = "workflow_draft"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(100), nullable=False)
    revision = Column(String(40), nullable=False, default="draft-r1")
    document = Column(JSON, nullable=False)
    gaps = Column(JSON, nullable=False, default=list)
    ready = Column(Boolean, nullable=False, default=False)
    enabled = Column(Boolean, nullable=False, default=False)
    notes = Column(Text, default="")
    history = Column(JSON, nullable=False, default=list)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
