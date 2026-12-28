"""工艺约束和多周期学习：禁止跨件补动作、篡改证据和把未知当通过。"""

import base64
import json
from unittest.mock import Mock

import cv2
import numpy as np
import pytest
from pydantic import ValidationError

from src.api import learning
from src.models.learning_task import LearningTask
from src.models.sop import SOPTemplate
from src.schemas.learning import LearningGuide
from src.services.ai.frame_extractor import tray_boundaries
from src.services.ai.vlm_service import VLMService
from src.services.learning_checks import action_key, cycle_check, reviewed_edits
from src.services.learning_service import LearningService


def step(i: int, name: str, cycle: int = 1) -> dict:
    start = 10 * (cycle - 1) + i % 2 * 4
    return {
        "name": name, "index": i, "cycle_no": cycle, "start_sec": start, "end_sec": start + 3,
        "segment_ids": [i], "grounding_supported": True, "grounding_confidence": 0.95,
        "reference_frame_b64": "sample", "visual_fingerprint": {"test": i},
        "review_status": "confirmed", "evidence_status": "supported",
        "ok_criteria": "目标位置存在物料", "ng_criteria": "目标位置缺料",
    }


def detail() -> dict:
    return {
        "learning_version": 2, "duration_sec": 20, "cycle_cuts": [10], "boundaries_confirmed": True,
        "guide": {"required_actions": ["安装", "扫码"], "scan_required": True},
    }


def test_unknown_even_with_positive_visual_check() -> None:
    s = step(0, "无法确认动作")
    raw = VLMService._apply_grounding_result(s, {"supported": True, "confidence": 0.95, "name": "调整"})
    assert not raw["grounding_supported"] and not raw["ok_criteria"]
    clean = LearningService._prepare_steps_for_review([s], manual_reviewed=True)[0]
    assert clean["evidence_status"] == "missing" and clean["review_status"] != "confirmed"
    assert not clean["ok_criteria"] and not clean["ng_criteria"]
    assert not LearningService._evaluate_quality([s], {}, manual_reviewed=True)["passed"]
    with pytest.raises(ValueError, match="证据"):
        reviewed_edits([s], [step(0, "已完成")])


def test_edit_cannot_move_evidence_to_another_cycle() -> None:
    s = step(0, "拿取")
    edit = {**step(0, "扫码", 2), "visual_fingerprint": {}, "reference_frame_b64": "forged"}
    row = reviewed_edits([s], [edit])[0]
    for key in ("cycle_no", "start_sec", "reference_frame_b64", "visual_fingerprint"):
        assert row[key] == s[key]
    assert cycle_check([row], {"guide": {"scan_required": True}})[0][0]["missing"] == ["扫码"]
    with pytest.raises(ValueError, match="数量"):
        reviewed_edits([s], [])


def test_no_cross_cycle_or_long_merged_steps() -> None:
    results = [
        dict(segment_id=i, start_sec=i * 5, end_sec=(i + 1) * 5, action="调整",
             is_same_as_previous=True, cycle_no=1 if i < 3 else 2, confidence=0.8)
        for i in range(6)
    ]
    merged = VLMService._merge_segment_results(results)
    assert [s["segment_ids"] for s in merged] == [[0, 1], [2], [3, 4], [5]]
    old = {**step(0, "调整"), "segment_ids": list(range(11))}
    assert not LearningService._evaluate_quality([old], {}, manual_reviewed=True)["passed"]


def test_cycles_require_independent_ordered_actions() -> None:
    rows, errors = cycle_check([step(0, "安装"), step(1, "扫码", 2)], detail())
    assert [x["missing"] for x in rows] == [["扫码"], ["安装"]]
    assert errors
    reversed_steps = [step(0, "扫码"), step(1, "安装"), step(2, "安装", 2), step(3, "扫码", 2)]
    assert cycle_check(reversed_steps, detail())[1]
    crossed = {**step(0, "安装"), "end_sec": 11}
    assert any("跨界" in msg for msg in cycle_check([crossed], detail())[1])


def test_tray_signal_ignores_spikes_and_keeps_repeated_returns() -> None:
    levels = [200.] * 60
    levels[3] = 110
    levels[19:22] = [120.] * 3
    levels[54:57] = [120.] * 3
    assert tray_boundaries(levels, [i / 3 for i in range(60)]) == [22, 57]
    assert tray_boundaries([150.] * 60, list(range(60))) == []


def test_tray_synonyms_and_time_conflict_from_replay() -> None:
    guide = {"tray_roi": [37.5, 58.3, 63, 74.5], "required_actions": ["装盘"]}
    meta = {**detail(), "duration_sec": 114.7, "cycle_cuts": [52.0], "guide": guide}
    first = {**step(0, "将装配好的眼镜组件放入托盘"), "start_sec": 43.67, "end_sec": 51.67}
    second = {**step(1, "装盘", 2), "start_sec": 68.67, "end_sec": 76.0}
    rows, errors = cycle_check([first, second], meta)
    assert rows[0]["actions"] == ["装盘"] and not rows[0]["missing"]
    assert rows[1]["missing"] == ["装盘"] and any("76 秒" in error for error in errors)
    second.update(start_sec=105.0, end_sec=114.33)
    assert cycle_check([first, second], meta)[1] == []
    for name in ("没有放入托盘", "待放入托盘", "将产品放入零件盒", "疑似放入托盘"):
        assert action_key(name) != "装盘"


@pytest.mark.parametrize("guide", [
    {"cycle_cuts": [12, 10]}, {"cycle_cuts": [0]}, {"quantity": 2}, {"required_actions": [" "]},
    {"tray_roi": [70, 1, 40, 80]}, {"tray_roi": [1, 1, 40, 40], "cycle_cuts": [12]},
    {"cycle_cuts": [float("nan")]}, {"standard_image": "forged"},
])
def test_invalid_guide_rejected(guide: dict) -> None:
    with pytest.raises(ValidationError):
        LearningGuide.model_validate(guide)


async def test_guide_and_photo_upload(async_client_admin, monkeypatch) -> None:
    monkeypatch.setattr(learning, "Minio", Mock())
    monkeypatch.setattr(learning._service, "start_analysis", Mock())
    url = "/api/learning/upload-video?product_model=A1&process_name=装配"
    photo = cv2.imencode(".png", np.zeros((16, 16, 3), dtype=np.uint8))[1].tobytes()
    files = {"video": ("demo.mp4", b"\0\0\0\x18ftypisom", "video/mp4"), "standard": ("a.png", photo, "image/png")}
    data = {"guide": json.dumps({"required_actions": ["装盘"], "cycle_cuts": [10]})}
    r = await async_client_admin.post(url, files=files, data=data)
    assert r.status_code == 200
    task_id = r.json()["task_id"]
    items = (await async_client_admin.get("/api/learning/tasks")).json()["items"]
    assert "standard_image" not in items[0]["analysis_detail"]["guide"]
    item = (await async_client_admin.get(f"/api/learning/task/{task_id}")).json()
    guide = item["analysis_detail"]["guide"]
    assert guide["required_actions"] == ["装盘"] and guide["cycle_cuts"] == [10]
    assert base64.b64decode(guide["standard_image"]).startswith(b"\xff\xd8")
    files["standard"] = ("bad.png", b"broken", "image/png")
    assert (await async_client_admin.post(url, files=files, data=data)).status_code == 422
    assert (await async_client_admin.get("/api/learning/tasks")).json()["total"] == 1


async def test_recheck_stale_pass_on_confirm(db_session) -> None:
    task = LearningTask(task_id="stale", product_model="A1", process_name="校验", status="completed",
                        steps=[step(0, "无法确认动作")], analysis_detail={"quality": {"passed": True}})
    db_session.add(task)
    await db_session.commit()
    with pytest.raises(ValueError, match="证据"):
        await LearningService().confirm_and_generate(task.task_id, db_session)
    assert task.template_id is None


async def test_only_one_cycle_exported_after_boundary_review(db_session) -> None:
    steps = [step(0, "安装"), step(1, "扫码"), step(2, "安装", 2), step(3, "扫码", 2)]
    task = LearningTask(task_id="two", product_model="A1", process_name="装配", status="needs_review",
                        steps=steps, analysis_detail=detail())
    db_session.add(task)
    await db_session.commit()
    svc = LearningService()
    await svc.update_steps("two", steps, db_session)
    assert task.status == "needs_review"
    await svc.update_steps("two", steps, db_session, boundaries_confirmed=True)
    assert task.status == "completed"
    result = await svc.confirm_and_generate("two", db_session)
    template = await db_session.get(SOPTemplate, result["template_id"])
    assert [s["name"] for s in template.steps] == ["安装", "扫码"]
    assert template.steps[0]["visual_fingerprint"] == {"test": 0}
    assert not template.is_active
