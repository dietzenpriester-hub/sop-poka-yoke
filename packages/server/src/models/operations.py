"""试点以后的质量运营记录：特批、出站、模型针、难例和相机标定。"""

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, JSON, String, Text
from sqlalchemy.sql import func

from src.core.database import Base


class DeviationApproval(Base):
    __tablename__ = "deviation_approval"

    id = Column(Integer, primary_key=True, autoincrement=True)
    workorder_id = Column(Integer, ForeignKey("work_order.id"), nullable=False, index=True)
    run_id = Column(String(36), nullable=False, index=True)
    reason_code = Column(String(64), nullable=False)
    reason_text = Column(Text, default="")
    requested_by = Column(Integer, nullable=False)
    approved_by = Column(Integer, nullable=True)
    status = Column(String(32), nullable=False, default="pending")
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    approved_at = Column(DateTime(timezone=True), nullable=True)
    executed_at = Column(DateTime(timezone=True), nullable=True)


class IntegrationOutbox(Base):
    __tablename__ = "integration_outbox"

    id = Column(Integer, primary_key=True, autoincrement=True)
    aggregate_type = Column(String(32), nullable=False)
    aggregate_id = Column(Integer, nullable=False, index=True)
    event_type = Column(String(32), nullable=False)
    payload = Column(JSON, nullable=False)
    status = Column(String(16), nullable=False, default="pending")
    attempts = Column(Integer, nullable=False, default=0)
    last_error = Column(Text, default="")
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    sent_at = Column(DateTime(timezone=True), nullable=True)


class StationModelPin(Base):
    __tablename__ = "station_model_pin"

    id = Column(Integer, primary_key=True, autoincrement=True)
    station_id = Column(Integer, ForeignKey("station.id"), nullable=False, unique=True)
    model_key = Column(String(64), nullable=False)
    version = Column(String(64), nullable=False)
    mode = Column(String(16), nullable=False, default="shadow")
    eval_passed = Column(Boolean, nullable=False, default=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class HardExample(Base):
    __tablename__ = "hard_example"

    id = Column(Integer, primary_key=True, autoincrement=True)
    station_code = Column(String(128), nullable=False, index=True)
    run_id = Column(String(64), default="")
    reason = Column(String(512), nullable=False)
    payload = Column(JSON, nullable=False)
    status = Column(String(32), nullable=False, default="pending")
    learning_task_id = Column(String(64), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class CameraCalibration(Base):
    __tablename__ = "camera_calibration"

    id = Column(Integer, primary_key=True, autoincrement=True)
    station_id = Column(Integer, ForeignKey("station.id"), nullable=False, index=True)
    revision = Column(String(64), nullable=False)
    intrinsics = Column(JSON, nullable=False)
    pose = Column(JSON, nullable=False)
    roi_version = Column(String(64), nullable=False)
    active = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
