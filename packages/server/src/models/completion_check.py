from sqlalchemy import Column, DateTime, Float, ForeignKey, Integer, JSON, String, Text
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from src.core.database import Base


class CompletionCheck(Base):
    __tablename__ = "completion_check"

    id = Column(Integer, primary_key=True, autoincrement=True)
    workorder_id = Column(Integer, ForeignKey("work_order.id"), nullable=False, index=True)
    result = Column(String(32), nullable=False)
    check_items = Column(JSON, default=list)
    completion_photo_url = Column(String(512), default="")
    reference_photo_url = Column(String(512), default="")
    similarity_score = Column(Float, nullable=True)
    defects = Column(Text, default="")
    checked_at = Column(DateTime(timezone=True), server_default=func.now())

    workorder = relationship("WorkOrder", backref="completion_checks")


class EyewearReview(Base):
    """旁路记录不关联生产工单，不能被放行或生产统计查询选中。"""

    __tablename__ = "eyewear_review"

    id = Column(Integer, primary_key=True, autoincrement=True)
    fingerprint = Column(String(64), nullable=False, unique=True)
    station_code = Column(String(128), nullable=False, index=True)
    result = Column(String(12), nullable=False)
    summary = Column(JSON, nullable=False)
    frames = Column(JSON, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class EyewearTrial(Base):
    """独立保存工艺参数、样本指纹与复核证据，绝不作为生产完工记录。"""

    __tablename__ = "eyewear_trial"

    id = Column(Integer, primary_key=True, autoincrement=True)
    fingerprint = Column(String(64), unique=True, nullable=False)
    source_id = Column(String(64), nullable=False)
    summary = Column(JSON, nullable=False)
    report = Column(JSON, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
