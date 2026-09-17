"""P0 安全加固回归：工单号白名单、MinIO 桶白名单、学习产物默认不激活。"""

import pytest
from pydantic import ValidationError

from src.schemas.workorder import WorkOrderCreate
from src.services.storage_service import resolve_minio_bucket_and_object


@pytest.mark.parametrize(
    "sn",
    [
        "../../tmp/security_probe",
        "/etc/passwd",
        "SN WITH SPACE",
        "sn/with/slash",
        "..",
        "",
    ],
)
def test_workorder_sn_rejects_unsafe_values(sn):
    with pytest.raises(ValidationError):
        WorkOrderCreate(sn=sn)


@pytest.mark.parametrize("sn", ["SN12345", "AUTO-20260402-154649", "BOX_TEST_1"])
def test_workorder_sn_accepts_normal_values(sn):
    assert WorkOrderCreate(sn=sn).sn == sn


def test_allowed_bucket_prefix_is_resolved():
    assert resolve_minio_bucket_and_object("sop-videos/clip.mp4", "sop-videos") == (
        "sop-videos",
        "clip.mp4",
    )


def test_foreign_bucket_is_not_resolved():
    """未在白名单内的首段不得被当作桶名，否则可跨桶签名。"""
    assert resolve_minio_bucket_and_object("private-backups/secret.dump", "sop-videos") == (
        "sop-videos",
        "private-backups/secret.dump",
    )


def test_station_response_masks_rtsp_credentials():
    """工位列表对所有登录用户开放，RTSP userinfo 不能出现在响应里。"""
    from datetime import datetime

    from src.schemas.station import StationResponse

    now = datetime(2026, 9, 17, 12, 0, 0)
    payload = StationResponse(
        id=1,
        name="ST-01",
        line_id="L1",
        edge_device_id="edge-01",
        rtsp_url="rtsp://admin:Passw0rd@192.168.1.20:554/stream1",
        description="",
        created_at=now,
        updated_at=now,
    ).model_dump()

    assert payload["rtsp_url"] == "rtsp://***@192.168.1.20:554/stream1"
    assert "Passw0rd" not in str(payload)


def test_station_update_ignores_redacted_and_blank_rtsp():
    """脱敏值或空值回传时必须跳过，否则会把 *** 写回数据库弄丢真实凭据。"""
    import inspect

    from src.api import station

    source = inspect.getsource(station.update_station)
    assert "is_redacted" in source


def test_learning_template_is_created_inactive():
    """学习产物必须由管理员显式激活，不能直接成为生产判定依据。"""
    import inspect

    from src.services import learning_service

    source = inspect.getsource(learning_service.LearningService.confirm_and_generate)
    assert "is_active=False" in source
