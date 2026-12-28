"""相机标定版本。换相机或挪支架后必须生成新的修订才能开测。"""

from __future__ import annotations

import hashlib
import json

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.operations import CameraCalibration
from src.models.station import Station


def calibration_revision(intrinsics: dict, pose: dict, roi_version: str) -> str:
    payload = {"intrinsics": intrinsics, "pose": pose, "roi_version": roi_version}
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


async def save_calibration(
    db: AsyncSession,
    station: Station,
    *,
    intrinsics: dict,
    pose: dict,
    roi_version: str,
) -> CameraCalibration:
    revision = calibration_revision(intrinsics, pose, roi_version)
    await db.execute(update(CameraCalibration).where(CameraCalibration.station_id == station.id).values(active=False))
    row = CameraCalibration(
        station_id=station.id,
        revision=revision,
        intrinsics=intrinsics,
        pose=pose,
        roi_version=roi_version,
        active=True,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


async def active_calibration(db: AsyncSession, station_id: int) -> CameraCalibration | None:
    return (
        await db.execute(
            select(CameraCalibration).where(
                CameraCalibration.station_id == station_id,
                CameraCalibration.active.is_(True),
            )
        )
    ).scalar_one_or_none()
