"""通用工艺工作台接口：草稿可保存，操作员不能改配置，回放不放行。"""

from src.core.security import create_access_token
from shared.workflow.demo import DEMO_DOCUMENT


async def test_demo_validate_replay_and_draft_flow(async_client_admin):
    demo = await async_client_admin.get("/api/workflow/demo")
    assert demo.status_code == 200
    document = demo.json()
    validated = await async_client_admin.post("/api/workflow/validate", json={"document": document, "draft": True})
    assert validated.status_code == 200
    assert validated.json()["ready"] is True
    replayed = await async_client_admin.post(
        "/api/workflow/replay", json={"document": document, "station_code": "DEMO-A"},
    )
    assert replayed.status_code == 200
    body = replayed.json()
    assert body["result"] == "MATCH"
    assert body["release_allowed"] is False
    saved = await async_client_admin.post("/api/workflow/drafts", json={"name": "demo_pack", "document": document})
    assert saved.status_code == 200
    assert saved.json()["enabled"] is False
    listed = await async_client_admin.get("/api/workflow/drafts")
    assert listed.status_code == 200
    assert listed.json()[0]["name"] == "demo_pack"


async def test_operator_cannot_save_workflow_draft(async_client, token_operator):
    async_client.headers.update({"Authorization": f"Bearer {token_operator}"})
    response = await async_client.post(
        "/api/workflow/drafts", json={"name": "forbidden", "document": DEMO_DOCUMENT},
    )
    assert response.status_code == 403


async def test_process_role_can_save_draft(async_client):
    token = create_access_token(user_id=3, role="process")
    async_client.headers.update({"Authorization": f"Bearer {token}"})
    response = await async_client.post(
        "/api/workflow/drafts", json={"name": "process-draft", "document": DEMO_DOCUMENT},
    )
    assert response.status_code == 200
    assert response.json()["enabled"] is False
