"""R20/R21 服务端复核与草稿修订。"""

from copy import deepcopy

from shared.workflow.demo import DEMO_DOCUMENT, play_pack
from shared.workflow.schema import compile_station
from src.services.workflow_review import review_shadow_report
from src.services import workflow_service


def test_review_rejects_tampered_shadow_report():
    snapshot = compile_station(DEMO_DOCUMENT, "DEMO-A")
    identity, events = play_pack(DEMO_DOCUMENT, "DEMO-A")
    claimed = {
        "result": "MATCH",
        "release_allowed": False,
        "config_revision": "stale",
        "steps": [],
    }
    reviewed = review_shadow_report(snapshot, identity, events, claimed)
    assert reviewed["matched"] is False
    assert reviewed["diffs"]
    assert reviewed["release_allowed"] is False


async def test_draft_save_update_restore_and_copy_reset(async_client_admin, db_session):
    created = await workflow_service.save_draft(db_session, "pack", DEMO_DOCUMENT)
    changed = deepcopy(DEMO_DOCUMENT)
    changed["process"]["revision"] = "demo-2"
    updated = await workflow_service.update_draft(db_session, created.id, changed, expected_revision="draft-r1")
    assert updated.revision == "draft-r2"
    restored = await workflow_service.restore_draft(db_session, created.id, "draft-r1", "draft-r2")
    assert restored.revision == "draft-r3"
    assert restored.document["process"]["revision"] == "demo-1"

    copied = workflow_service.copy_station(DEMO_DOCUMENT, "DEMO-A")
    clone = next(item for item in copied["station_profiles"] if item["station_code"].endswith("COPY"))
    assert clone["needs_recalibration"] is True
    listed = await async_client_admin.get("/api/workflow/drafts")
    assert listed.status_code == 200
    opened = await async_client_admin.get(f"/api/workflow/drafts/{created.id}")
    assert opened.status_code == 200
    conflict = await async_client_admin.put(
        f"/api/workflow/drafts/{created.id}",
        json={"name": "pack", "document": DEMO_DOCUMENT, "expected_revision": "draft-r1"},
    )
    assert conflict.status_code == 409
