"""SOP 轨迹证据配置契约测试。"""

import pytest
from pydantic import ValidationError

from src.schemas.sop import ReleasePolicy, SOPCreate, SOPStepSchema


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


def test_step_schema_retains_unrecognized_evidence_fields():
    original = {
        "name": "检查",
        "ok_criteria": "装配到位",
        "ng_criteria": "装配不到位",
        "visual_fingerprint": {"version": "1.1", "future": [1, 2]},
        "reference_clip": {"object_key": "reference.mp4"},
        "custom_sensor_evidence": {"sensor": "TORQUE-1"},
    }
    result = SOPStepSchema.model_validate(original).model_dump()
    for key, value in original.items():
        assert result[key] == value


def test_release_policy_is_strict_by_default_and_normalizes_bom():
    data = SOPCreate(name="旧模板未配置策略", steps=[{"name": "检查"}])
    assert data.release_policy.model_dump() == {
        "material_check_required": True,
        "required_bom_items": [],
        "completion_check_required": True,
    }
    policy = ReleasePolicy(required_bom_items=[" BOM-1 ", "", "BOM-1", "BOM-2"])
    assert policy.required_bom_items == ["BOM-1", "BOM-2"]
    explicit_skip = ReleasePolicy(material_check_required=False, completion_check_required=False)
    assert explicit_skip.material_check_required is False
    assert explicit_skip.completion_check_required is False
