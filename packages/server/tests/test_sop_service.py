"""SOP 模板服务单元测试。"""

import pytest

from src.models.sop import SOPTemplate
from src.schemas.sop import SOPCreate, SOPStepSchema
from src.services.sop_service import SOPService


_svc = SOPService()


@pytest.mark.asyncio
async def test_create_sop_template(db_session):
    data = SOPCreate(
        name="模板A",
        steps=[SOPStepSchema(name="检查", description="目视")],
    )
    t = await _svc.create(db_session, data)
    assert t.id is not None
    assert t.name == "模板A"
    assert t.is_active is True


@pytest.mark.asyncio
async def test_list_templates_active_only(db_session):
    db_session.add(
        SOPTemplate(
            name="活跃",
            steps=[{"name": "x"}],
            is_active=True,
        )
    )
    db_session.add(
        SOPTemplate(
            name="停用",
            steps=[{"name": "y"}],
            is_active=False,
        )
    )
    await db_session.commit()

    active_only = await _svc.list_templates(db_session, active_only=True)
    assert len(active_only) == 1
    assert active_only[0].name == "活跃"


@pytest.mark.asyncio
async def test_deactivate_template(db_session):
    data = SOPCreate(
        name="待停用",
        steps=[SOPStepSchema(name="s")],
    )
    t = await _svc.create(db_session, data)
    await _svc.soft_delete(db_session, t)
    await db_session.refresh(t)
    assert t.is_active is False


@pytest.mark.asyncio
async def test_edit_creates_revision_and_preserves_old_evidence(db_session):
    evidence = {
        "name": "插接",
        "ok_criteria": "连接器完全到位",
        "ng_criteria": "锁扣未扣合",
        "visual_fingerprint": {"version": "1.1", "sequence_descriptors": [[0.1], [0.2]]},
        "reference_clip": {"start_sec": 1.0, "end_sec": 2.0},
        "reference_frame_url": "clips/reference.jpg",
        "reference_image_path": "references/connector.jpg",
        "future_evidence": {"extractor": "future-v2", "vectors": [1, 2]},
    }
    old = await _svc.create(db_session, SOPCreate(name="原名称", version="1.0", steps=[evidence]))
    original_steps = old.steps.copy()
    original_policy = old.release_policy.copy()
    new = await _svc.update(db_session, old, SOPCreate(
        name="只改模板名称", version="1.0", steps=old.steps,
        release_policy={
            "material_check_required": True,
            "required_bom_items": ["BOM-001"],
            "completion_check_required": True,
        },
    ))

    assert new.id != old.id
    assert new.version == "1.0-r2"
    assert new.is_active is True
    assert new.steps == original_steps
    for key, value in evidence.items():
        assert new.steps[0][key] == value
    await db_session.refresh(old)
    assert old.name == "原名称"
    assert old.version == "1.0"
    assert old.steps == original_steps
    assert old.release_policy == original_policy
    assert old.is_active is False


@pytest.mark.asyncio
async def test_revision_suffix_advances_and_draft_stays_inactive(db_session):
    old = await _svc.create(db_session, SOPCreate(name="模板", version="2.0-r2", steps=[{"name": "检查"}]))
    old.is_active = False
    await db_session.commit()
    new = await _svc.update(db_session, old, SOPCreate(name="模板", version="2.0-r2", steps=old.steps))
    assert new.version == "2.0-r3"
    assert new.is_active is False


@pytest.mark.asyncio
async def test_explicit_new_version_is_retained(db_session):
    old = await _svc.create(db_session, SOPCreate(name="模板", version="1.0", steps=[{"name": "检查"}]))
    new = await _svc.update(db_session, old, SOPCreate(name="模板", version="2.0", steps=old.steps))
    assert new.version == "2.0"
    assert old.version == "1.0"
