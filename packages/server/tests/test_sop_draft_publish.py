"""学习草稿列表、修订与确认启用闭环。"""

import pytest
from pydantic import ValidationError

from src.models.learning_task import LearningTask
from src.models.sop import SOPTemplate
from src.schemas.sop import SOPCreate, SOPPublishRequest
from src.services.sop_service import SOPService, is_unpublished_draft_version


_svc = SOPService()

_READY_POLICY = {
    "material_check_required": True,
    "required_bom_items": ["BOM-001"],
    "completion_check_required": True,
}

_DRAFT_STEPS = [
    {
        "name": "插接",
        "ok_criteria": "连接器完全到位",
        "ng_criteria": "锁扣未扣合",
        "visual_fingerprint": {"version": "1.1", "sequence_descriptors": [[0.1], [0.2]]},
        "reference_clip": {"start_sec": 1.0, "end_sec": 2.0},
        "future_evidence": {"extractor": "future-v2"},
    }
]


async def _add_draft(db_session, **kwargs) -> SOPTemplate:
    payload = {
        "name": "学习草稿",
        "version": "draft",
        "steps": _DRAFT_STEPS,
        "product_model": "P1",
        "description": "AI 辅助学习 + 人工复核生成",
        "is_active": False,
        "release_policy": None,
    }
    payload.update(kwargs)
    draft = SOPTemplate(**payload)
    db_session.add(draft)
    await db_session.flush()
    db_session.add(
        LearningTask(
            task_id=f"test-{draft.id}",
            status="confirmed",
            product_model="P",
            process_name="装配",
            template_id=draft.id,
            analysis_detail={"quality": {"passed": True, "manual_reviewed": True}},
        )
    )
    await db_session.commit()
    await db_session.refresh(draft)
    return draft


def _publish_request(**kwargs) -> SOPPublishRequest:
    payload = {
        "confirm": True,
        "version": "1.0",
        "release_policy": _READY_POLICY,
    }
    payload.update(kwargs)
    return SOPPublishRequest(**payload)


def test_publish_requires_explicit_confirm_and_policy_flags():
    with pytest.raises(ValidationError):
        SOPPublishRequest(confirm=False, release_policy=_READY_POLICY)
    with pytest.raises(ValidationError):
        SOPPublishRequest(
            confirm=True,
            release_policy={"required_bom_items": ["BOM-001"]},
        )


@pytest.mark.asyncio
async def test_regular_list_hides_drafts_and_admin_draft_list_excludes_history(db_session):
    active = await _svc.create(db_session, SOPCreate(name="启用模板", steps=[{"name": "检查"}]))
    draft = await _add_draft(db_session)
    disabled = SOPTemplate(name="停用模板", version="1.0", steps=[{"name": "检查"}], is_active=False)
    history = SOPTemplate(name="历史修订", version="1.0-r2", steps=[{"name": "检查"}], is_active=False)
    db_session.add_all([disabled, history])
    await db_session.commit()

    listed = await _svc.list_templates(db_session, active_only=True)
    listed_ids = {item.id for item in listed}
    assert active.id in listed_ids
    assert draft.id not in listed_ids
    assert disabled.id not in listed_ids

    drafts = await _svc.list_drafts(db_session)
    draft_ids = {item.id for item in drafts}
    assert draft.id in draft_ids
    assert active.id not in draft_ids
    assert disabled.id not in draft_ids
    assert history.id not in draft_ids
    assert all(is_unpublished_draft_version(item.version) and item.is_active is False for item in drafts)


@pytest.mark.asyncio
async def test_revise_draft_stays_inactive_and_keeps_evidence(db_session):
    draft = await _add_draft(db_session)
    revised = await _svc.update(
        db_session,
        draft,
        SOPCreate(
            name="学习草稿",
            version="draft",
            steps=draft.steps,
            release_policy=_READY_POLICY,
        ),
    )
    await db_session.refresh(draft)
    assert revised.id != draft.id
    assert revised.version == "draft-r2"
    assert revised.is_active is False
    assert revised.steps[0]["visual_fingerprint"] == _DRAFT_STEPS[0]["visual_fingerprint"]
    assert revised.steps[0]["future_evidence"] == _DRAFT_STEPS[0]["future_evidence"]
    assert draft.is_active is False
    assert draft.version == "draft-old"

    listed = await _svc.list_templates(db_session, active_only=True)
    assert all(item.id != revised.id for item in listed)
    drafts = await _svc.list_drafts(db_session)
    draft_ids = {item.id for item in drafts}
    assert revised.id in draft_ids
    assert draft.id not in draft_ids


@pytest.mark.asyncio
async def test_publish_creates_new_active_version_and_blocks_reuse(db_session):
    draft = await _add_draft(db_session, release_policy=_READY_POLICY)
    published = await _svc.publish(db_session, draft, _publish_request())
    await db_session.refresh(draft)

    assert published.id != draft.id
    assert published.is_active is True
    assert published.version == "1.0"
    assert published.release_policy == _READY_POLICY
    assert published.steps[0]["visual_fingerprint"] == _DRAFT_STEPS[0]["visual_fingerprint"]
    assert published.steps[0]["future_evidence"] == _DRAFT_STEPS[0]["future_evidence"]
    assert published.steps[0]["is_optional"] is False
    assert draft.is_active is False
    assert draft.version == "draft-pub"

    listed = await _svc.list_templates(db_session, active_only=True)
    assert any(item.id == published.id for item in listed)
    drafts = await _svc.list_drafts(db_session)
    assert all(item.id != draft.id for item in drafts)

    with pytest.raises(ValueError, match="仅未发布的学习草稿"):
        await _svc.publish(db_session, draft, _publish_request())


@pytest.mark.asyncio
async def test_publish_rejects_incomplete_policy_bom_optional_steps_and_history(db_session):
    draft = await _add_draft(db_session)
    with pytest.raises(ValueError, match="必查 BOM"):
        await _svc.publish(
            db_session,
            draft,
            _publish_request(
                release_policy={
                    "material_check_required": True,
                    "required_bom_items": [],
                    "completion_check_required": True,
                }
            ),
        )

    optional_draft = await _add_draft(
        db_session,
        steps=[{"name": "可跳过", "is_optional": True}],
        release_policy=_READY_POLICY,
    )
    with pytest.raises(ValueError, match="必做步骤"):
        await _svc.publish(db_session, optional_draft, _publish_request())

    pending = await _add_draft(
        db_session,
        steps=[{"name": "待复核", "review_status": "pending"}],
        release_policy=_READY_POLICY,
    )
    with pytest.raises(ValueError, match="人工复核"):
        await _svc.publish(db_session, pending, _publish_request())

    history = SOPTemplate(name="旧版", version="1.0", steps=_DRAFT_STEPS, is_active=False, release_policy=_READY_POLICY)
    db_session.add(history)
    await db_session.commit()
    await db_session.refresh(history)
    with pytest.raises(ValueError, match="不能复活"):
        await _svc.publish(db_session, history, _publish_request())


@pytest.mark.asyncio
async def test_enabled_revision_rules_are_unchanged(db_session):
    old = await _svc.create(db_session, SOPCreate(name="原名称", version="1.0", steps=_DRAFT_STEPS))
    new = await _svc.update(db_session, old, SOPCreate(name="只改模板名称", version="1.0", steps=old.steps))
    await db_session.refresh(old)
    assert new.id != old.id
    assert new.version == "1.0-r2"
    assert new.is_active is True
    assert old.is_active is False
    assert old.version == "1.0"

    revived = await _svc.update(db_session, old, SOPCreate(name="试图复活", version="1.0", steps=old.steps))
    assert revived.is_active is False
