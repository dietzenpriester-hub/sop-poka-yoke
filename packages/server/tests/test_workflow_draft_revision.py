"""草稿修订必须递增并保留上一版，复制工位不得改写原站。"""

from shared.workflow.demo import DEMO_DOCUMENT
from src.services import workflow_service


async def test_draft_revision_increments_and_keeps_previous_document(db_session):
    first = await workflow_service.save_draft(db_session, "pack", DEMO_DOCUMENT)
    assert first.revision == "draft-r1"
    assert first.enabled is False
    changed = dict(DEMO_DOCUMENT)
    changed["process"] = {**DEMO_DOCUMENT["process"], "revision": "demo-2"}
    second = await workflow_service.update_draft(
        db_session, first.id, changed, expected_revision="draft-r1"
    )
    assert second.revision == "draft-r2"
    history = getattr(second, "history", None) or []
    assert history
    assert history[-1]["revision"] == "draft-r1"
    assert history[-1]["document"]["process"]["revision"] == "demo-1"
    assert second.document["process"]["revision"] == "demo-2"
    assert second.enabled is False


async def test_copy_station_preserves_source_profiles(db_session):
    copied = workflow_service.copy_station(DEMO_DOCUMENT, "DEMO-A")
    codes = [item["station_code"] for item in copied["station_profiles"]]
    assert "DEMO-A" in codes and "DEMO-B" in codes and "DEMO-A-COPY" in codes
