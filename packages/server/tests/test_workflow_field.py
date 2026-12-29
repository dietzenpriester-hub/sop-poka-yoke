import hashlib
import json
import time
from pathlib import Path
from unittest.mock import AsyncMock

import cv2
import numpy as np
import pytest
from httpx import AsyncClient
from shared.workflow.demo import DEMO_DOCUMENT
from src.services.mes_adapter import MESAdapter, MesNotConfigured
from src.services.workflow_service import calibration_image


async def test_mes_queries_match_and_fail_closed() -> None:
    mock = AsyncMock()
    client = MESAdapter("https://example.invalid", mock)
    with pytest.raises(MesNotConfigured):
        await MESAdapter().fetch_workorder_expectations("X", "T")
    mock.get_json.return_value = dict(
        sn="X", station_code="T", bom=[{"part_no": "P", "qty": 1}], expected_codes={"product": "X"}
    )
    assert (await client.fetch_workorder_expectations("X", "T"))["expected_codes"]["product"] == "X"
    mock.get_json.return_value.pop("expected_codes")
    with pytest.raises(ValueError):
        await client.fetch_workorder_expectations("X", "T")
    mock.get_json.return_value = dict(run_id="R", work_order_sn="X", product="X", result="SUCCESS", binding_id="B")
    assert (await client.fetch_binding_receipt("R", "X"))["binding_id"] == "B"
    mock.get_json.return_value.pop("binding_id")
    with pytest.raises(ValueError):
        await client.fetch_binding_receipt("R", "X")
    mock.get_json.side_effect = TimeoutError()
    with pytest.raises(RuntimeError):
        await client.fetch_binding_receipt("R", "X")
    mock.post_json.assert_not_called()


async def test_image_calibration_and_source_change(async_client_admin: AsyncClient) -> None:
    client = async_client_admin
    image = cv2.imencode(".png", np.zeros((48, 64, 3), dtype=np.uint8))[1].tobytes()
    files = {"file": ("frame.png", image, "image/png")}
    preview = (await client.post("/api/workflow/calibration-image", files=files)).json()
    assert preview["frame_width"] == 64
    doc = json.loads(json.dumps(DEMO_DOCUMENT))
    station = doc["station_profiles"][0]
    station["camera_id"] = "c1"
    data = dict(document=json.dumps(doc), station_code=station["station_code"], image_sha256=preview["image_sha256"])
    result = await client.post("/api/workflow/calibrate", files=files, data=data)
    assert result.status_code == 200, result.text
    calibrated = result.json()
    assert calibrated["ready"] and not calibrated["release_allowed"]
    assert calibrated["calibration_record"]["calibrated_by"] == "1"
    payload = {"document": calibrated["document"]}
    assert (await client.post("/api/workflow/validate", json=payload)).json()["ready"]
    payload["document"]["station_profiles"][0]["source"] = "new"
    assert not (await client.post("/api/workflow/validate", json=payload)).json()["ready"]
    data["image_sha256"] = "x"
    assert (await client.post("/api/workflow/calibrate", files=files, data=data)).status_code == 422
    assert (await client.post("/api/workflow/calibration-image", files={"file": b"invalid"})).status_code == 422
    with pytest.raises(ValueError):
        calibration_image(bytes(32 * 1024 * 1024 + 1))


async def test_operator_hud_fresh_stale_and_readonly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, async_client_operator: AsyncClient
) -> None:
    monkeypatch.setenv("SOP_WORKFLOW_HUD_DIR", str(tmp_path))
    path = tmp_path / (hashlib.sha256(b"T").hexdigest() + ".json")
    for age, expected in [(0, "MATCH"), (10, "REVIEW")]:
        path.write_text(
            json.dumps(
                dict(
                    identity={"station_code": "T"},
                    updated_at=time.time() - age,
                    release_allowed=False,
                    result="MATCH",
                    steps=[],
                    operator_hints=["ok"],
                )
            )
        )
        response = await async_client_operator.get("/api/workflow/hud/T")
        assert response.json()["result"] == expected
        assert response.json()["release_allowed"] is False
    assert (
        await async_client_operator.post("/api/workflow/calibration-image", files={"file": b"x"})
    ).status_code == 403
