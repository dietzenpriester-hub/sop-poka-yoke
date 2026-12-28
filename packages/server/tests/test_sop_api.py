"""SOP API 测试（使用 conftest 中的 test_app，避免连接生产库与 MQTT）。"""

import pytest


@pytest.mark.asyncio
async def test_health(async_client):
    r = await async_client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


@pytest.mark.asyncio
async def test_edit_returns_new_template_id_and_retains_original(async_client_admin):
    payload = {
        "name": "视觉模板", "version": "1.0",
        "steps": [{
            "name": "检查", "ok_criteria": "到位", "ng_criteria": "不到位",
            "visual_fingerprint": {"version": "1.1"},
            "reference_clip": {"start_sec": 1},
            "extra_evidence": {"proof": "keep"},
        }],
    }
    created = await async_client_admin.post("/api/sop/", json=payload)
    assert created.status_code == 201
    old = created.json()
    payload["name"] = "更名后"
    edited = await async_client_admin.put(f"/api/sop/{old['id']}", json=payload)
    assert edited.status_code == 200
    new = edited.json()
    assert new["id"] != old["id"]
    assert new["version"] == "1.0-r2"
    assert new["steps"] == old["steps"]
    assert new["release_policy"]["material_check_required"] is True
    original = (await async_client_admin.get(f"/api/sop/{old['id']}")).json()
    assert original["name"] == "视觉模板"
    assert original["steps"] == old["steps"]
    assert original["is_active"] is False


@pytest.mark.asyncio
async def test_operator_cannot_change_release_policy(async_client_operator):
    result = await async_client_operator.post("/api/sop/", json={
        "name": "模板", "steps": [{"name": "检查"}],
        "release_policy": {"material_check_required": False, "completion_check_required": False},
    })
    assert result.status_code == 403
