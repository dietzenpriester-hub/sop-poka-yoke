"""SOP 轨迹证据配置契约测试。"""

import pytest
from pydantic import ValidationError

from src.schemas.sop import SOPStepSchema


def test_geometry_step_accepts_normalized_roi():
    step = SOPStepSchema(
        name="取起手机",
        action_type="pick",
        evidence_mode="hybrid",
        object_class="cell phone",
        detection_classes=["cell phone", "remote"],
        source_roi=[0.1, 0.5, 0.4, 0.95],
        min_displacement=0.08,
        stable_frames=3,
    )

    assert step.evidence_mode == "hybrid"
    assert step.source_roi == [0.1, 0.5, 0.4, 0.95]
    assert step.detection_classes == ["cell phone", "remote"]


@pytest.mark.parametrize(
    "roi",
    ([0.1, 0.2, 0.3], [-0.1, 0.2, 0.3, 0.4], [0.5, 0.2, 0.3, 0.4]),
)
def test_invalid_roi_is_rejected(roi):
    with pytest.raises(ValidationError):
        SOPStepSchema(name="测试", source_roi=roi)
