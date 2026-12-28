"""旁路数据必须与工单、放行证据和检验统计隔离。"""

import base64
import io

from PIL import Image
from sqlalchemy import func, select

from src.api import replay
from src.core.security import create_access_token
from src.models.alert import AlertEvent
from src.models.completion_check import CompletionCheck
from src.models.station import Station
from src.models.workorder import StepRecord, WorkOrder
from src.services.edge_ingest_service import _completion_row


def sample() -> dict:
    buf = io.BytesIO()
    Image.new("RGB", (32, 32)).save(buf, "JPEG")
    return dict(
        mode="offline_shadow",
        release_allowed=False,
        station_code="A",
        video_sha256="a" * 64,
        profile_sha256="b" * 64,
        standard_sha256=None,
        receipts_sha256=None,
        orders_sha256=None,
        same_as_reference=True,
        cycle="C01",
        start=0,
        end=10,
        cutoff=9,
        result="REVIEW",
        left="unknown",
        right="unknown",
        patch_times=[2, 3],
        scan_times=[7],
        receipt="REVIEW",
        receipt_sec=None,
        workorder_id=None,
        final_check="REVIEW",
        warnings=["缺少回执"],
        defects=[],
        frames=[{"sec": 8, "jpeg": base64.b64encode(buf.getvalue()).decode()}],
    )


async def test_shadow_isolation_retry_and_scope(async_client_admin, db_session) -> None:
    api = async_client_admin
    path = "/api/eyewear-reviews/"
    db_session.add(Station(name="测试", edge_device_id="A"))
    await db_session.commit()
    body = sample()
    first = (await api.post(path, json=body)).json()
    assert first["created"]
    assert (await api.post(path, json=body)).json() == {"id": first["id"], "created": False}
    detail = f"{path}{first['id']}"
    assert (await api.get(detail)).json()["images"] == [body["frames"][0]["jpeg"]]
    response = (await api.get(path, params={"station_code": "A", "result": "REVIEW"})).json()
    assert response["total"] == 1 and "jpeg" not in response["items"][0]["frames"][0]
    assert (await api.get(path, params={"station_code": "B"})).json()["total"] == 0
    assert (await api.get("/api/completion-check/stats")).json()["total"] == 0
    assert await db_session.scalar(select(func.count(WorkOrder.id))) == 0
    other = {"Authorization": "Bearer " + create_access_token(2, "operator", station_scope=["B"])}
    assert (await api.get(path, headers=other)).json()["total"] == 0
    assert (await api.get(detail, headers=other)).status_code == 404
    assert (await api.post(path, json=body, headers=other)).status_code == 403


async def test_bad_evidence_rejected(async_client_admin, db_session) -> None:
    db_session.add(Station(name="测试", edge_device_id="A"))
    await db_session.commit()
    for change in (
        {"station_code": "missing"},
        {"result": "PASS"},
        {"release_allowed": True},
        {"scan_times": [10]},
        {"frames": [{"sec": 7, "jpeg": "not-jpeg"}]},
        {"receipt": "MATCH"},
        {"cutoff": 8},
    ):
        response = await async_client_admin.post("/api/eyewear-reviews/", json={**sample(), **change})
        assert response.status_code == 422


async def test_exact_station_and_combined_pagination(async_client_admin, db_session, monkeypatch) -> None:
    class Storage:
        def get_video_url(self, path: str) -> str:
            return path

    monkeypatch.setattr(replay, "get_storage_service", Storage)
    db_session.add_all(
        [
            Station(id=1, name="旧工位", edge_device_id="A"),
            WorkOrder(id=1, sn="SN-1", station_id=1),
            WorkOrder(id=2, sn="SN-2", station_id=1, station_code="B"),
        ]
    )
    await db_session.flush()
    db_session.add_all([StepRecord(workorder_id=i, step_index=1, result="OK", video_url=f"{i}.mp4") for i in (1, 2)])
    db_session.add(AlertEvent(station_code="B", workorder_id=2, alert_type="review", video_url="alert.mp4"))
    await db_session.commit()

    async def query(**params) -> dict:
        response = await async_client_admin.get("/api/replay/clips", params=params)
        assert response.status_code == 200
        return response.json()

    assert await query(station_code="unknown") == {"total": 0, "items": []}
    assert (await query(station_code="A"))["total"] == 1
    assert (await query(station_code="B", event_type="step"))["total"] == 1
    assert (await query(station_code="B", sn="SN-1"))["total"] == 0
    pages = [await query(station_code="B", limit=1, skip=i) for i in (0, 1)]
    assert all(p["total"] == 2 and p["items"][0]["station_code"] == "B" for p in pages)
    assert {p["items"][0]["type"] for p in pages} == {"step", "alert"}


async def test_unscored_is_not_zero(async_client_admin, db_session) -> None:
    order = WorkOrder(id=1, sn="TEST")
    db_session.add(order)
    await db_session.flush()
    for payload in ({}, {"similarity_score": 0.0}):
        row = _completion_row(order, {"result": "REVIEW", **payload})
        assert isinstance(row, CompletionCheck)
        db_session.add(row)
        await db_session.flush()
    await db_session.commit()
    rows = (await async_client_admin.get("/api/completion-check/")).json()["items"]
    assert [row["similarity_score"] for row in rows] == [0.0, None]
