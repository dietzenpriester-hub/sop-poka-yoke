"""R4-1 ~ R4-6 返修验收：先锁定失败行为，再核对修复。"""

from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import hashlib
import json
import math
import time

import numpy as np
import pytest

from src.engine.workflow_runner import WorkflowShadowRunner
from src.hardware.device_adapters import ScaleOrIOEventAdapter
from src.inference.slot_classifier import ONNXSlotClassifier
from src.inference.yolo_detector import Detection
from shared.workflow.demo import DEMO_DOCUMENT, new_identity
from shared.workflow.schema import compile_station, geometry_hash


def _calibrated(doc: dict, station: str = "DEMO-A") -> dict:
    station_cfg = next(item for item in doc["station_profiles"] if item["station_code"] == station)
    station_cfg["camera_id"] = "cam"
    station_cfg["calibration"] = dict(
        station_code=station,
        source=station_cfg["source"],
        source_id=station_cfg["source"],
        revision="rev",
        slots=station_cfg["slots"],
        camera_id="cam",
        slot_geometry_hash=geometry_hash(station_cfg),
        image_sha256="a" * 64,
        frame_width=100,
        frame_height=100,
        calibrated_at="2026-12-28",
        calibrated_by="qa",
    )
    return station_cfg


def _context(doc: dict, station: str = "DEMO-A", last: int = 5) -> dict:
    identity = new_identity(station)
    identity["template_revision"] = compile_station(doc, station)["config_revision"]
    return dict(identity=identity, recording_id="rec", clock_sync=True, checkpoints={str(last): "before_close"})


def _image() -> np.ndarray:
    return np.random.default_rng(3).integers(0, 255, (100, 100, 3), dtype=np.uint8)


def _dets(parts: list[tuple[str, int]], y: int = 31) -> list[Detection]:
    return [
        Detection(j, p, 0.99, (x - 5, y - 8, x + 5, y + 8), (x, y), part_no=p, identity="confirmed")
        for j, (p, x) in enumerate(parts)
    ]


def test_custom_detector_without_slot_models_matches_and_quality_still_reviews() -> None:
    doc = deepcopy(DEMO_DOCUMENT)
    _calibrated(doc)
    image = _image()
    detector = SimpleNamespace(metadata={"model_version": "custom"}, identity_threshold=0.85)
    runner = WorkflowShadowRunner(doc, "DEMO-A", _context(doc), detector)
    for i in range(6):
        y = 29 if i == 0 else 31
        runner.observe(image, i, i / 10, i / 10, _dets([("A", 25), ("B", 75)], y))
    ok = runner.report()
    assert ok["result"] == "MATCH", ok["reasons"]
    assert ok["release_allowed"] is False
    assert all(row["visible"] and not row["occluded"] for row in ok["events"][-1]["instances"])

    dark = WorkflowShadowRunner(doc, "DEMO-A", _context(doc), detector)
    for i in range(6):
        y = 29 if i == 0 else 31
        frame = image * 0 if i == 5 else image
        dark.observe(frame, i, i / 10, i / 10, _dets([("A", 25), ("B", 75)], y))
    blocked = dark.report()
    assert blocked["result"] == "REVIEW"
    assert blocked["release_allowed"] is False


def test_shared_slot_substitute_and_unapproved_part() -> None:
    doc = deepcopy(DEMO_DOCUMENT)
    doc["process"]["steps"][1]["slot_id"] = "S1"
    doc["process"]["materials"] = [
        {"part_no": "A", "allowed_slots": ["S1"], "substitutes": ["A_ALT"]},
        {"part_no": "B", "allowed_slots": ["S1"]},
    ]
    doc["process"]["steps"][2]["require_current_slots"] = ["S1"]
    doc["process"]["controlled_slots"] = ["S1"]
    station = _calibrated(doc)
    station["slots"] = {"S1": [0.1, 0.3, 0.9, 0.8]}
    station["calibration"]["slots"] = station["slots"]
    station["calibration"]["slot_geometry_hash"] = geometry_hash(station)
    image = _image()
    detector = SimpleNamespace(metadata={"model_version": "custom"}, identity_threshold=0.85)

    def run(frames: list[list[tuple[str, int, int]]]) -> dict:
        runner = WorkflowShadowRunner(doc, "DEMO-A", _context(doc, last=len(frames) - 1), detector)
        for i, parts in enumerate(frames):
            dets = [
                Detection(j, p, 0.99, (x - 5, y - 8, x + 5, y + 8), (x, y), part_no=p, identity="confirmed")
                for j, (p, x, y) in enumerate(parts)
            ]
            runner.observe(image, i, i / 10, i / 10, dets)
        return runner.report()

    shared_frames = (
        [[("A", 30, 29)]]
        + [[("A", 30, 31)]] * 4
        + [[("A", 30, 31), ("B", 70, 29)]]
        + [[("A", 30, 31), ("B", 70, 31)]] * 4
    )
    shared = run(shared_frames)
    assert shared["result"] == "MATCH", shared["reasons"]
    alt = run(
        [[("A_ALT", 30, 29)]]
        + [[("A_ALT", 30, 31)]] * 4
        + [[("A_ALT", 30, 31), ("B", 70, 29)]]
        + [[("A_ALT", 30, 31), ("B", 70, 31)]] * 4
    )
    assert alt["result"] == "MATCH", alt["reasons"]
    bad = run([[("BAD_PART", 30, 29)]] + [[("BAD_PART", 30, 31)]] * 5)
    assert bad["result"] == "NG"
    assert any(item.get("code") == "slot_mismatch" for item in bad["failures"])
    assert bad["release_allowed"] is False


def test_shadow_session_two_runs_and_isolated_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.engine import shadow_worker

    manager_cls = getattr(shadow_worker, "ShadowSessionManager", None)
    assert manager_cls is not None
    monkeypatch.setenv("SOP_WORKFLOW_HUD_DIR", str(tmp_path))
    doc = deepcopy(DEMO_DOCUMENT)
    _calibrated(doc)
    image = _image()
    detector = SimpleNamespace(
        metadata={"model_version": "custom"},
        identity_threshold=0.85,
        detect=lambda frame: [],
    )

    def factory(identity: dict) -> WorkflowShadowRunner:
        context = _context(doc)
        context["identity"] = identity
        context["max_samples"] = 2
        return WorkflowShadowRunner(doc, "DEMO-A", context, detector)

    manager = manager_cls(factory)
    first = new_identity("DEMO-A")
    first["template_revision"] = compile_station(doc, "DEMO-A")["config_revision"]
    second = dict(first, run_id="run-2", attempt_id="attempt-2", work_order_sn="SN-2", workorder_id=2)
    manager.offer(image, time.time(), first)
    time.sleep(0.4)
    manager.offer(image, time.time(), second)
    deadline = time.time() + 3
    payload = {}
    while time.time() < deadline:
        files = list(tmp_path.glob("*.json"))
        if files:
            payload = json.loads(files[0].read_text())
            if payload.get("identity", {}).get("run_id") == "run-2":
                break
        time.sleep(0.05)
    assert payload.get("identity", {}).get("run_id") == "run-2"
    assert payload["release_allowed"] is False
    manager.close()
    assert manager.completed[0]["identity"]["run_id"] == first["run_id"]
    assert manager.completed[1]["identity"]["run_id"] == "run-2"

    broken = manager_cls(factory)
    boom = dict(first, run_id="boom")
    original = WorkflowShadowRunner.observe

    def explode(self, *args, **kwargs):
        if self.identity["run_id"] == "boom":
            raise RuntimeError("piece failed")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(WorkflowShadowRunner, "observe", explode)
    broken.offer(image, time.time(), boom)
    time.sleep(0.3)
    nxt = dict(first, run_id="after-boom", attempt_id="a2")
    broken.offer(image, time.time(), nxt)
    assert broken.wait_run("after-boom", 3)
    broken.close()


def test_scale_rejects_non_finite_and_blank_unit() -> None:
    identity = new_identity("DEMO-A")
    identity["template_revision"] = "r"
    adapter = ScaleOrIOEventAdapter("sensor", identity)
    assert adapter.event({"weight": 1.2, "unit": "g"})["kind"] == "sensor"
    for payload in (
        {"weight": math.nan, "unit": "g"},
        {"weight": math.inf, "unit": "g"},
        {"weight": 1, "unit": "  "},
        {"weight": 1, "unit": ""},
    ):
        with pytest.raises(ValueError):
            adapter.event(payload)


def test_onnx_dynamic_batch_and_softmax(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    model = tmp_path / "slot.onnx"
    model.write_bytes(b"slot")
    logits = np.array([4.0, 0.1], np.float32)
    session = SimpleNamespace(
        get_inputs=lambda: [SimpleNamespace(name="x", shape=[None, 3, 16, 16])],
        run=lambda *_: [logits],
    )
    monkeypatch.setattr("onnxruntime.InferenceSession", lambda *a, **kw: session)
    digest = hashlib.sha256(b"slot").hexdigest()
    silent = ONNXSlotClassifier(str(model), digest, ["P", "empty"], "v1")
    img = np.random.default_rng(4).integers(0, 255, (40, 40, 3), dtype=np.uint8)
    assert silent.classify(img, [0, 0, 1, 1])["state"] == "unknown"
    scored = ONNXSlotClassifier(str(model), digest, ["P", "empty"], "v1", apply_softmax=True)
    assert scored.classify(img, [0, 0, 1, 1])["part_no"] == "P"


def test_training_pack_blind_draft_is_reference_blind_v1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import cv2

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "scripts"))
    from export_training_pack import export_pack

    video = tmp_path / "clip.avi"
    writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"MJPG"), 10, (64, 48))
    for i in range(2):
        writer.write(np.random.default_rng(i).integers(0, 255, (48, 64, 3), dtype=np.uint8))
    writer.release()
    report = dict(
        report_schema="workflow_report.v1",
        result="NG",
        release_allowed=False,
        recording_id="orig",
        video_sha256=hashlib.sha256(video.read_bytes()).hexdigest(),
        sop_revision="v1",
        calibration_revision="c",
        key_frames=[0],
        slots={"A": [0.25, 0.5, 0.75, 1]},
    )
    export_pack(report, video, tmp_path / "export")
    draft = json.loads((tmp_path / "export" / "blind_manifest_draft.json").read_text())
    assert draft["manifest_version"] == "reference_blind.v1"
    assert draft["manifest_role"] == "draft"
    assert draft["human_confirmed"] is False
    assert draft["ground_truth_source"] == "pending_human_review"
    from eval_reference_blind import main

    code = main(["--manifest", str(tmp_path / "export" / "blind_manifest_draft.json"), "--check"])
    assert code == 0
