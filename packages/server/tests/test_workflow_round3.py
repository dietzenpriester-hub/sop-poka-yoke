"""第三轮服务端：复核、外部导入、并发修订、复制与标定。"""

from copy import deepcopy

from shared.workflow.demo import DEMO_DOCUMENT, play_pack
from shared.workflow.engine import replay_events
from shared.workflow.schema import compile_station, validate_workflow
from shared.workflow.teach import copy_process_for_station
from src.services import workflow_service
from src.services.workflow_review import review_shadow_report


def test_r30_server_review_uses_replayed_snapshot_and_flags_identity_gaps():
    snapshot = compile_station(DEMO_DOCUMENT, "DEMO-A")
    identity, events = play_pack(DEMO_DOCUMENT, "DEMO-A")
    claimed = replay_events(snapshot, identity, events)
    matched = review_shadow_report(snapshot, identity, events, claimed)
    assert matched["matched"] is True
    assert matched["release_allowed"] is False

    missing = deepcopy(claimed)
    missing.pop("identity")
    reviewed = review_shadow_report(snapshot, identity, events, missing)
    assert reviewed["matched"] is False
    assert any(item["path"] == "identity" for item in reviewed["diffs"])

    attempt = deepcopy(claimed)
    attempt["identity"]["attempt_id"] = "other-attempt"
    reviewed = review_shadow_report(snapshot, identity, events, attempt)
    assert reviewed["matched"] is False
    assert any(item["path"] == "identity.attempt_id" for item in reviewed["diffs"])


async def test_r31_incomplete_external_import_is_rejected(async_client_admin):
    identity, events = play_pack(DEMO_DOCUMENT, "DEMO-A")
    demo = await async_client_admin.post(
        "/api/workflow/replay",
        json={
            "document": DEMO_DOCUMENT,
            "station_code": "DEMO-A",
            "evidence_mode": "synthetic_demo",
        },
    )
    assert demo.status_code == 200
    assert demo.json()["evidence_source"] == "synthetic_demo"
    assert demo.json()["result"] == "MATCH"
    assert demo.json()["release_allowed"] is False

    events_only = await async_client_admin.post(
        "/api/workflow/replay",
        json={
            "document": DEMO_DOCUMENT,
            "station_code": "DEMO-A",
            "evidence_mode": "imported_events",
            "events": events,
        },
    )
    assert events_only.status_code == 422

    identity_only = await async_client_admin.post(
        "/api/workflow/replay",
        json={
            "document": DEMO_DOCUMENT,
            "station_code": "DEMO-A",
            "evidence_mode": "imported_events",
            "identity": identity,
        },
    )
    assert identity_only.status_code == 422

    empty = await async_client_admin.post(
        "/api/workflow/replay",
        json={
            "document": DEMO_DOCUMENT,
            "station_code": "DEMO-A",
            "evidence_mode": "imported_events",
            "identity": {},
            "events": [],
        },
    )
    assert empty.status_code == 422

    imported = await async_client_admin.post(
        "/api/workflow/replay",
        json={
            "document": DEMO_DOCUMENT,
            "station_code": "DEMO-A",
            "evidence_mode": "imported_events",
            "identity": identity,
            "events": events,
        },
    )
    assert imported.status_code == 200
    body = imported.json()
    assert body["result"] == "MATCH"
    assert body["evidence_source"] != "synthetic_demo"
    assert body["release_allowed"] is False


async def test_r31_legacy_partial_payload_without_mode_is_not_treated_as_demo(
    async_client_admin,
):
    identity, events = play_pack(DEMO_DOCUMENT, "DEMO-A")
    events_only = await async_client_admin.post(
        "/api/workflow/replay",
        json={"document": DEMO_DOCUMENT, "station_code": "DEMO-A", "events": events},
    )
    assert events_only.status_code == 422
    identity_only = await async_client_admin.post(
        "/api/workflow/replay",
        json={"document": DEMO_DOCUMENT, "station_code": "DEMO-A", "identity": identity},
    )
    assert identity_only.status_code == 422


async def test_r34_concurrent_draft_update_keeps_one_winner(db_engine):
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as setup:
        row = await workflow_service.save_draft(setup, "concurrent", DEMO_DOCUMENT)
        draft_id = row.id
    async with factory() as session_a, factory() as session_b:
        old_a = await workflow_service.get_draft(session_a, draft_id)
        old_b = await workflow_service.get_draft(session_b, draft_id)
        assert old_a.revision == old_b.revision == "draft-r1"
        alpha = deepcopy(DEMO_DOCUMENT)
        alpha["process"]["revision"] = "alpha"
        beta = deepcopy(DEMO_DOCUMENT)
        beta["process"]["revision"] = "beta"
        first = await workflow_service.update_draft(session_a, draft_id, alpha, expected_revision="draft-r1")
        assert first.revision == "draft-r2"
        try:
            await workflow_service.update_draft(session_b, draft_id, beta, expected_revision="draft-r1")
            raise AssertionError("第二个会话不应覆盖已保存修订")
        except workflow_service.DraftConflictError as exc:
            assert exc.current_revision == "draft-r2"
    async with factory() as reader:
        saved = await workflow_service.get_draft(reader, draft_id)
        assert saved.revision == "draft-r2"
        assert saved.document["process"]["revision"] == "alpha"
        history = [item["document"]["process"]["revision"] for item in saved.history]
        assert "demo-1" in history
        assert "beta" not in history


async def test_r34_conflict_http_returns_409_and_restore_needs_current_revision(async_client_admin, db_session):
    created = await workflow_service.save_draft(db_session, "http-conflict", DEMO_DOCUMENT)
    changed = deepcopy(DEMO_DOCUMENT)
    changed["process"]["revision"] = "alpha"
    updated = await workflow_service.update_draft(db_session, created.id, changed, expected_revision="draft-r1")
    assert updated.revision == "draft-r2"
    conflict = await async_client_admin.put(
        f"/api/workflow/drafts/{created.id}",
        json={
            "name": "http-conflict",
            "document": DEMO_DOCUMENT,
            "expected_revision": "draft-r1",
        },
    )
    assert conflict.status_code == 409
    detail = conflict.json()["detail"]
    assert "draft-r2" in str(detail)
    missing = await async_client_admin.put(
        f"/api/workflow/drafts/{created.id}",
        json={"name": "http-conflict", "document": DEMO_DOCUMENT},
    )
    assert missing.status_code in {409, 422}
    restored = await async_client_admin.post(
        f"/api/workflow/drafts/{created.id}/restore",
        json={"revision": "draft-r1", "expected_revision": "draft-r2"},
    )
    assert restored.status_code == 200
    stale_restore = await async_client_admin.post(
        f"/api/workflow/drafts/{created.id}/restore",
        json={"revision": "draft-r1", "expected_revision": "draft-r2"},
    )
    assert stale_restore.status_code == 409


async def test_r35_r36_validate_export_and_copy_keep_original_ready(async_client_admin):
    copied = copy_process_for_station(DEMO_DOCUMENT, "DEMO-A")
    original = await async_client_admin.post("/api/workflow/validate", json={"document": copied, "draft": True})
    assert original.status_code == 200
    assert original.json()["ready"] is False
    compile_station(copied, "DEMO-A")
    compile_station(copied, "DEMO-B")
    exported = workflow_service.export_package(copied, "DEMO-A")
    assert exported["validation.json"]["ready"] is True
    clone_export = workflow_service.export_package(copied, "DEMO-A-COPY")
    assert clone_export["validation.json"]["ready"] is False

    copied["station_profiles"][-1].update(source="cam-new", needs_recalibration=False)
    checked = validate_workflow(copied, draft=True)
    assert checked["ready"] is False
    flagged = await async_client_admin.post("/api/workflow/validate", json={"document": copied, "draft": True})
    assert flagged.json()["ready"] is False
