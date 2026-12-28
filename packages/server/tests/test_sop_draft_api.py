"""学习草稿 API：普通列表隔离、管理员草稿列表与确认启用。"""

import pytest
from src.core.security import create_access_token
from src.models.learning_task import LearningTask
from src.models.sop import SOPTemplate


def _operator_headers():
    return {"Authorization": "Bearer " + create_access_token(2, "operator")}


_READY_POLICY = {
    "material_check_required": True,
    "required_bom_items": ["BOM-001"],
    "completion_check_required": True,
}

_DRAFT_STEPS = [
    {
        "name": "检查",
        "ok_criteria": "到位",
        "ng_criteria": "不到位",
        "visual_fingerprint": {"version": "1.1"},
        "reference_clip": {"start_sec": 1},
        "extra_evidence": {"proof": "keep"},
    }
]


async def _seed_draft(db_session, **kwargs) -> SOPTemplate:
    payload = {
        "name": "学习草稿",
        "version": "draft",
        "steps": _DRAFT_STEPS,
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


@pytest.mark.asyncio
async def test_public_list_excludes_learning_draft(async_client_admin, db_session):
    draft = await _seed_draft(db_session)
    listed = await async_client_admin.get("/api/sop/")
    assert listed.status_code == 200
    assert all(item["id"] != draft.id for item in listed.json())


@pytest.mark.asyncio
async def test_admin_can_list_drafts_operator_cannot(async_client_admin, db_session):
    draft = await _seed_draft(db_session)
    history = SOPTemplate(name="历史", version="1.0", steps=[{"name": "检查"}], is_active=False)
    db_session.add(history)
    await db_session.commit()

    admin_list = await async_client_admin.get("/api/sop/drafts")
    assert admin_list.status_code == 200
    ids = {item["id"] for item in admin_list.json()}
    assert draft.id in ids
    assert history.id not in ids
    assert all(item["is_active"] is False and item["version"].startswith("draft") for item in admin_list.json())

    denied = await async_client_admin.get("/api/sop/drafts", headers=_operator_headers())
    assert denied.status_code == 403


@pytest.mark.asyncio
async def test_publish_requires_admin_confirm_and_complete_policy(async_client_admin, db_session):
    draft = await _seed_draft(db_session)
    payload = {"confirm": True, "version": "1.0", "release_policy": _READY_POLICY}

    forbidden = await async_client_admin.post(f"/api/sop/{draft.id}/publish", json=payload, headers=_operator_headers())
    assert forbidden.status_code == 403

    unconfirmed = await async_client_admin.post(
        f"/api/sop/{draft.id}/publish",
        json={"confirm": False, "release_policy": _READY_POLICY},
    )
    assert unconfirmed.status_code == 422

    incomplete = await async_client_admin.post(
        f"/api/sop/{draft.id}/publish",
        json={
            "confirm": True,
            "release_policy": {
                "material_check_required": True,
                "required_bom_items": [],
                "completion_check_required": True,
            },
        },
    )
    assert incomplete.status_code == 400

    published = await async_client_admin.post(f"/api/sop/{draft.id}/publish", json=payload)
    assert published.status_code == 201
    body = published.json()
    assert body["id"] != draft.id
    assert body["is_active"] is True
    assert body["version"] == "1.0"
    assert body["steps"][0]["visual_fingerprint"] == {"version": "1.1"}
    assert body["steps"][0]["extra_evidence"] == {"proof": "keep"}

    listed = await async_client_admin.get("/api/sop/")
    assert any(item["id"] == body["id"] for item in listed.json())

    original = await async_client_admin.get(f"/api/sop/{draft.id}")
    assert original.status_code == 200
    assert original.json()["is_active"] is False
    assert original.json()["version"] == "draft-pub"

    again = await async_client_admin.post(f"/api/sop/{draft.id}/publish", json=payload)
    assert again.status_code == 400

    drafts = await async_client_admin.get("/api/sop/drafts")
    assert all(item["id"] != draft.id for item in drafts.json())


@pytest.mark.asyncio
async def test_revise_draft_does_not_activate_or_revive_history(async_client_admin, db_session):
    draft = await _seed_draft(db_session)
    revised = await async_client_admin.put(
        f"/api/sop/{draft.id}",
        json={
            "name": "学习草稿",
            "version": "draft",
            "steps": _DRAFT_STEPS,
            "release_policy": _READY_POLICY,
        },
    )
    assert revised.status_code == 200
    body = revised.json()
    assert body["id"] != draft.id
    assert body["is_active"] is False
    assert body["version"] == "draft-r2"
    assert body["steps"][0]["visual_fingerprint"] == {"version": "1.1"}

    listed = await async_client_admin.get("/api/sop/")
    assert all(item["id"] != body["id"] for item in listed.json())
    drafts = await async_client_admin.get("/api/sop/drafts")
    assert any(item["id"] == body["id"] for item in drafts.json())
    assert all(item["id"] != draft.id for item in drafts.json())

    history = SOPTemplate(
        name="旧启用版",
        version="2.0",
        steps=_DRAFT_STEPS,
        is_active=False,
        release_policy=_READY_POLICY,
    )
    db_session.add(history)
    await db_session.commit()
    await db_session.refresh(history)
    revived = await async_client_admin.post(
        f"/api/sop/{history.id}/publish",
        json={"confirm": True, "release_policy": _READY_POLICY},
    )
    assert revived.status_code == 400


async def test_confirmed_learning_to_active_run_with_frozen_evidence(async_client_admin, db_session):
    from src.models.station import Station
    from src.schemas.workorder import WorkOrderCreate
    from src.services.learning_service import LearningService
    from src.services.workorder_service import WorkOrderService

    task = LearningTask(
        task_id="isolated-review",
        product_model="机型A",
        process_name="插接检查",
        status="needs_review",
        steps=[],
        analysis_detail={"duration_sec": 12, "segments_count": 1},
    )
    station = Station(name="模拟工位", edge_device_id="ST-OFFLINE")
    db_session.add_all([task, station])
    await db_session.commit()
    service = LearningService()
    candidate = {
        **_DRAFT_STEPS[0],
        "description": "核对插接位置",
        "review_status": "confirmed",
        "evidence_status": "supported",
        "required_objects": ["connector"],
    }
    await service.update_steps(task.task_id, [candidate], db_session)
    draft_id = (await service.confirm_and_generate(task.task_id, db_session))["template_id"]
    assert [row["id"] for row in (await async_client_admin.get("/api/sop/drafts")).json()] == [draft_id]

    def order(template_id):
        return WorkOrderCreate(sn="OFFLINE", station_id=station.id, sop_template_id=template_id)

    with pytest.raises(ValueError, match="未启用"):
        await WorkOrderService.create(db_session, order(draft_id))
    revised = await async_client_admin.put(
        f"/api/sop/{draft_id}",
        json={
            "name": "插接检查",
            "version": "draft",
            "product_model": "机型A",
            "steps": [candidate],
            "release_policy": _READY_POLICY,
        },
    )
    assert revised.status_code == 200
    revision_id = revised.json()["id"]
    url = f"/api/sop/{revision_id}/publish"
    request = {"confirm": True, "release_policy": _READY_POLICY, "version": "A1"}
    assert (await async_client_admin.post(url, json={**request, "confirm": "true"})).status_code == 422
    assert (await async_client_admin.post(url, json={**request, "steps": [{"name": "替换"}]})).status_code == 422
    response = await async_client_admin.post(url, json=request)
    assert response.status_code == 201
    wo = await WorkOrderService.create(db_session, order(response.json()["id"]))
    assert wo.template_snapshot["steps"][0]["extra_evidence"] == {"proof": "keep"}
    assert wo.template_snapshot["release_policy"] == _READY_POLICY
    assert wo.template_snapshot["version"] == "A1"
    assert wo.station_code == "ST-OFFLINE" and wo.run_id and wo.template_revision
    assert (await async_client_admin.post(url, json=request)).status_code == 400
    assert (await async_client_admin.get("/api/sop/drafts")).json() == []


async def test_draft_detail_follows_admin_visibility_before_and_after_publish(async_client_admin, db_session):
    draft = await _seed_draft(db_session)
    url = f"/api/sop/{draft.id}"
    operator = _operator_headers()
    assert (await async_client_admin.get(url, headers=operator)).status_code == 404
    assert (await async_client_admin.get(url)).status_code == 200
    published = await async_client_admin.post(
        f"{url}/publish", json={"confirm": True, "release_policy": _READY_POLICY}
    )
    assert published.status_code == 201
    assert (await async_client_admin.get(url, headers=operator)).status_code == 404
    active = await async_client_admin.get(f"/api/sop/{published.json()['id']}", headers=operator)
    assert active.status_code == 200 and active.json()["is_active"] is True


async def test_draft_version_without_reviewed_learning_task_cannot_publish(async_client_admin, db_session):
    orphan = SOPTemplate(name="历史记录", version="draft", is_active=False, steps=_DRAFT_STEPS)
    db_session.add(orphan)
    await db_session.commit()
    url = f"/api/sop/{orphan.id}/publish"
    result = await async_client_admin.post(url, json={"confirm": True, "release_policy": _READY_POLICY})
    assert result.status_code == 400 and "人工复核" in result.json()["detail"]
