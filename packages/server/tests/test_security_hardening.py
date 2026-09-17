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


def test_learning_template_is_created_inactive():
    """学习产物必须由管理员显式激活，不能直接成为生产判定依据。"""
    import inspect

    from src.services import learning_service

    source = inspect.getsource(learning_service.LearningService.confirm_and_generate)
    assert "is_active=False" in source
