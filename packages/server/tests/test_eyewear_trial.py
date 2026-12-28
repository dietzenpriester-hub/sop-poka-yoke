"""工位回放与草稿、生产库隔离。"""

import json
from unittest.mock import Mock

import pytest
from sqlalchemy import func, select

from src.api import eyewear_trial, learning
from src.models.completion_check import CompletionCheck, EyewearReview, EyewearTrial
from src.models.learning_task import LearningTask
from src.models.sop import SOPTemplate
from src.models.station import Station
from src.models.workorder import WorkOrder
from src.services.eyewear_trial import ENGINE, TrialConfig, fingerprint, segmentation_warning

URL = "/api/eyewear-trials"
CONFIG = dict(source_id="test", reference_id="test", station="A", revision="A1")


async def test_source_upload_never_calls_vlm(monkeypatch, async_client_admin, db_session):
    monkeypatch.setattr(learning, "Minio", Mock())
    monkeypatch.setattr(learning._service, "start_analysis", Mock())
    response = await async_client_admin.post(
        "/api/learning/upload-video?product_model=A1&process_name=工位验证",
        data={"source_only": "true"}, files={"video": ("clip.mp4", b"\0\0\0\x18ftypisom", "video/mp4")},
    )
    assert response.status_code == 200 and response.json()["status"] == "source"
    learning._service.start_analysis.assert_not_called()
    assert (await async_client_admin.get("/api/learning/tasks")).json()["total"] == 0
    assert (await async_client_admin.get(URL)).json()["sources"][0]["task_id"] == response.json()["task_id"]
    task = await db_session.scalar(select(LearningTask))
    assert (await async_client_admin.get(f"/api/learning/task/{task.task_id}")).status_code == 404
    with pytest.raises(ValueError):
        await learning._service.confirm_and_generate(task.task_id, db_session)


async def test_trial_requires_admin(async_client_operator):
    response = await async_client_operator.post(
        "/api/learning/upload-video?product_model=A1&process_name=工位验证",
        data={"source_only": "true"}, files={"video": ("clip.mp4", b"\0\0\0\x18ftypisom", "video/mp4")},
    )
    assert response.status_code == 403
    assert (await async_client_operator.get(URL)).status_code == 403
    assert (await async_client_operator.get(URL + "/1")).status_code == 403
    assert (await async_client_operator.post(URL, data={"config": json.dumps(CONFIG)})).status_code == 403
    assert (await async_client_operator.post(URL + "/1/cycles/C01/review", json={})).status_code == 403


@pytest.fixture
async def trial_db(db_session):
    db_session.add_all([
        Station(name="模拟", edge_device_id="A"),
        LearningTask(task_id="test", video_path="sop-learning/demo.mp4", product_model="A1", process_name="装配"),
    ])
    await db_session.commit()
    return db_session


async def test_trial_deduplicates_and_never_publishes(async_client_admin, trial_db, monkeypatch):
    report = {
        "config": CONFIG, "release_allowed": False, "video_sha256": "a"*64,
        "cycles": [{"result": "REVIEW", "images": [{"jpeg": "photo"}]}],
    }
    monkeypatch.setattr(eyewear_trial, "run_trial", Mock(return_value=report))
    payload = {"config": json.dumps(CONFIG)}
    first = (await async_client_admin.post(URL, data=payload)).json()
    assert first["created"]
    assert (await async_client_admin.post(URL, data=payload)).json() == {"id": first["id"], "created": False}
    assert "photo" not in (await async_client_admin.get(URL)).text
    saved = (await async_client_admin.get(f"{URL}/{first['id']}")).json()
    assert saved["cycles"] == report["cycles"] and saved["release_allowed"] is False
    old = await async_client_admin.post(f"{URL}/{first['id']}/cycles/C01/review",
                                        json={"evidence": {"tape": {"status": "OK", "sec": 3}}})
    assert old.status_code == 409
    for model in (CompletionCheck, WorkOrder, SOPTemplate, EyewearReview):
        assert await trial_db.scalar(select(func.count(model.id))) == 0


async def test_invalid_trials_do_not_create_results(async_client_admin, trial_db):
    for bad in ({"station": "no"}, {"order": "unknown"}, {"regions": {"left": [1, 1, 50, 50]}},
                {"source_id": "missing"}, {"release_allowed": True}, {"min_correlation": 0}):
        result = await async_client_admin.post(URL, data={"config": json.dumps({**CONFIG, **bad})})
        assert result.status_code == 422
    response = await async_client_admin.post(
        URL, data={"config": json.dumps(CONFIG)}, files={"capture": ("bad.json", b"{}")},
    )
    assert response.status_code == 422
    assert await trial_db.scalar(select(func.count(EyewearTrial.id))) == 0


def test_threshold_normalization_and_segmentation() -> None:
    keys = {fingerprint(TrialConfig.model_validate_json(json.dumps({**CONFIG, **details})).model_dump())
            for details in ({}, {"max_mean_difference": 18}, {"max_mean_difference": 18.0})}
    assert len(keys) == 1
    segment = {"start": 0, "end": 5, "id": "C01", "patch": [], "scanner": []}
    assert "C01" in segmentation_warning([segment])
    segment["patch"] = [{"start": 1, "end": 2}, {"start": 3, "end": 4}]
    assert segmentation_warning([segment]) is None
    segment["scanner"] = [{"start": 4, "end": 5.1}]
    assert segmentation_warning([segment])


async def test_review_is_append_only_and_keeps_machine_evidence(async_client_admin, trial_db, monkeypatch):
    report = {
        "engine": ENGINE, "config": CONFIG, "release_allowed": False,
        "cycles": [{"id": "C01", "start": 0, "end": 9, "steps": [], "sides": {},
                    "automatic": {"pending": ["缺回执"], "defects": []},
                    "receipt": {"result": "REVIEW"}, "result": "REVIEW"}],
    }
    monkeypatch.setattr(eyewear_trial, "run_trial", Mock(return_value=report))
    first = (await async_client_admin.post(URL, data={"config": json.dumps(CONFIG)})).json()["id"]
    url = f"{URL}/{first}/cycles/C01/review"
    for entry in ({"connector": {"sec": 9, "status": "OK"}}, {"binding": {"sec": 3, "status": "OK"}},
                  {"connector": {"sec": 2, "status": "MATCH"}}, {}):
        assert (await async_client_admin.post(url, json={"evidence": entry})).status_code == 422
    body = {"evidence": {"connector": {"sec": 3, "status": "NG"}}}
    saved = (await async_client_admin.post(url, json=body)).json()
    assert saved["created"] and saved["id"] != first
    assert (await async_client_admin.post(url, json=body)).json() == {"created": False, "id": saved["id"]}
    original = (await async_client_admin.get(f"{URL}/{first}")).json()
    assert original["cycles"][0]["steps"] == []
    derived = (await async_client_admin.get(f"{URL}/{saved['id']}")).json()
    assert derived["review"]["parent_id"] == first and derived["review"]["user_id"] == 1
    assert derived["cycles"][0]["result"] == "NG" and not derived["release_allowed"]
    assert "缺回执" in derived["cycles"][0]["pending"]
    body["evidence"]["connector"]["status"] = "OK"
    assert (await async_client_admin.post(f"{URL}/{saved['id']}/cycles/C01/review", json=body)).status_code == 409
