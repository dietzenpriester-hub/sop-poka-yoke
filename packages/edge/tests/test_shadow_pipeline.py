import json
from pathlib import Path
import time
from copy import deepcopy
from types import SimpleNamespace

import numpy as np
import pytest
from src.engine.shadow_worker import ShadowWorker
from src.engine.workflow_runner import WorkflowShadowRunner
from src.hardware import scanner
from src.hardware.device_adapters import FastenerEventAdapter, ScannerEventAdapter, ScaleOrIOEventAdapter
from src.inference.slot_classifier import EmbeddingSlotMatcher
from src.inference.yolo_detector import Detection
from shared.tests.test_workflow_round3 import _fasten_run, _fixture_with_products
from shared.workflow.demo import DEMO_DOCUMENT, FIXTURE_DOCUMENT, new_identity
from shared.workflow.engine import compile_and_replay
from shared.workflow.schema import compile_station, geometry_hash


def test_serial_reconnect_partial_and_double_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    reader = scanner.BarcodeScanner()
    samples = []
    legacy = []
    reader._callback = legacy.append
    reader._on_sample = samples.append
    reader._running = True
    chunks = iter([b"discard", None, b"pro", b"duct\r\n\xff\ncamera\n"])

    class Port:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read_until(self, **kwargs):
            packet = next(chunks)
            if packet is None:
                raise OSError("disconnect")
            if packet.endswith(b"camera\n"):
                reader._running = False
            return packet

    monkeypatch.setattr(scanner, "serial", SimpleNamespace(Serial=lambda *a, **kw: Port()))
    monkeypatch.setattr(scanner.time, "sleep", lambda _: None)
    reader._read_loop()
    assert legacy == ["product", "camera"]
    identity = new_identity("A")
    identity["template_revision"] = "r"
    adapter = ScannerEventAdapter("reader", identity)
    events = list(adapter.lines(json.dumps(s) for s in samples))
    assert [e["sequence"] for e in events] == [1, 2]
    assert all(e["captured_at"] <= e["received_at"] and not e["trusted"] for e in events)
    direct = []
    adapter.serial_callback(direct.append, trusted=True, clock_sync=True)(samples[0])
    assert direct[0]["kind"] == "scan" and direct[0]["trusted"] and direct[0]["clock_trusted"]
    io = ScaleOrIOEventAdapter("sensor", identity)
    assert io.event({"weight": 1, "unit": "g"})["kind"] == "sensor"
    with pytest.raises(ValueError):
        io.event({"weight": 1})


def test_local_fastener_stream_mapping() -> None:
    from socket import socketpair, SHUT_WR

    _, identity, _, _ = _fasten_run([1, 2, 3])
    adapter = FastenerEventAdapter("driver", identity)
    a, b = socketpair()
    with a, b:
        a.sendall(b'{"cycle":7,"program":"P"}\n{"cycle":')
        a.shutdown(SHUT_WR)
        events = adapter.tcp_lines(b, {"cycle": "tool_cycle"})
        row = next(events)
        assert row["tool_cycle"] == 7 and "receipt_id" not in row
        with pytest.raises(ValueError):
            next(events)


@pytest.mark.parametrize(
    "case,expected",
    [
        ("ok", "MATCH"),
        ("retry", "MATCH"),
        ("reordered", "MATCH"),
        ("wrong", "NG"),
        ("missing", "REVIEW"),
        ("clock", "REVIEW"),
        ("receipt", "REVIEW"),
    ],
)
def test_fastener_lines_and_engine(case: str, expected: str) -> None:
    doc, identity, events, _ = _fasten_run([1, 2, 3], retry=case == "retry")
    adapter = FastenerEventAdapter("driver", identity)
    data = [dict(e, clock_sync=True, torque=1.5, angle=30, unit="Nm") for e in events if e["kind"] == "device_result"]
    if case == "wrong":
        data[0]["program"] = "other"
    if case in ("missing", "receipt", "clock"):
        data[0].pop({"missing": "tool_cycle", "receipt": "receipt_id", "clock": "clock_sync"}[case])
    if case == "reordered":
        data.reverse()
    normalized = list(adapter.lines(json.dumps(e).encode() for e in data))
    assert normalized[0]["torque"] == 1.5
    if case == "missing":
        assert "tool_cycle" not in normalized[0]
    result = compile_and_replay(doc, "T", identity, normalized + events[-2:])
    assert result["result"] == expected, result["reasons"]
    assert result["release_allowed"] is False


def pipeline() -> tuple[WorkflowShadowRunner, np.ndarray]:
    doc = deepcopy(DEMO_DOCUMENT)
    station = doc["station_profiles"][0]
    code = station["station_code"]
    station["camera_id"] = "cam"
    station["calibration"] = dict(
        station_code=code,
        source=station["source"],
        source_id=station["source"],
        revision="rev",
        slots=station["slots"],
        camera_id="cam",
        slot_geometry_hash=geometry_hash(station),
        image_sha256="a" * 64,
        frame_width=100,
        frame_height=100,
        calibrated_at="2026-12-28",
        calibrated_by="qa",
    )
    identity = new_identity(code)
    identity["template_revision"] = compile_station(doc, code)["config_revision"]
    context = dict(identity=identity, recording_id="rec", clock_sync=True, checkpoints={"5": "before_close"})
    image = np.random.default_rng(3).integers(0, 255, (100, 100, 3), dtype=np.uint8)
    from src.inference.slot_classifier import crop

    models = {
        slot: EmbeddingSlotMatcher({part: crop(image, roi)}, "v")
        for (slot, roi), part in zip(station["slots"].items(), ["A", "B"], strict=True)
    }
    detector = SimpleNamespace(metadata={"model_version": "test"})
    return WorkflowShadowRunner(doc, code, context, detector, models), image


@pytest.mark.parametrize(
    "mode,expected",
    [
        ("ok", "MATCH"),
        ("gap", "REVIEW"),
        ("dark", "REVIEW"),
        ("swap", "NG"),
        ("unknown", "REVIEW"),
        ("unsynced", "REVIEW"),
    ],
)
def test_video_frames_and_trace(mode: str, expected: str) -> None:
    runner, image = pipeline()
    if mode == "unsynced":
        runner.context.pop("clock_sync")
    for i in range(6):
        if i == 1 and mode == "gap":
            continue
        y = 29 if i == 0 else 31
        detections = [
            Detection(j, p, 0.99, (x - 5, y - 8, x + 5, y + 8), (x, y), part_no=p, identity="confirmed")
            for j, (p, x) in enumerate([("A", 25), ("B", 75)])
        ]
        detections[0].product_id = "Y" if mode == "swap" and i == 4 else "X"
        detections[0].product_identity = "confirmed"
        if mode == "unknown":
            detections[0].confidence = 0.75
        runner.observe(image * 0 if mode == "dark" and i == 5 else image, i, i / 10, i / 10, detections)
    r = runner.report()
    assert r["result"] == expected, r["reasons"]
    assert r["dropped_frames"] == int(mode == "gap")
    assert r["release_allowed"] is False and 5 in r["key_frames"]
    if mode == "ok":
        assert r["steps"][0]["evidence"][0]["frame_index"] == 3
    if mode == "swap":
        assert any(row["code"] == "subject_mismatch" and row["frame_index"] == 4 for row in r["failures"])
    if mode == "unknown":
        assert r["events"][0]["instances"][0]["identity"] == "unknown"
    with pytest.raises(ValueError):
        runner.observe(image[:20], 6, 1, 1, [])


def test_shadow_failure_isolated() -> None:
    runner, image = pipeline()
    worker = ShadowWorker(runner)
    worker.offer(image, 1, runner.identity)
    assert worker.stopped.wait(2)
    worker.offer(image, 2, runner.identity)
    assert not runner.frames


def test_live_one_run_hud_and_foreign(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOP_WORKFLOW_HUD_DIR", str(tmp_path))
    runner, image = pipeline()
    runner.detector.detect = lambda frame: []
    runner.context["max_samples"] = 1
    worker = ShadowWorker(runner)
    worker.offer(image, 1, dict(runner.identity, run_id="other"))
    assert worker.index == -1
    worker.offer(image, time.time(), runner.identity)
    assert worker.stopped.wait(3)
    data = json.loads(next(tmp_path.glob("*.json")).read_text())
    assert data["identity"]["run_id"] == runner.identity["run_id"] and data["preview"]
    assert data["release_allowed"] is False and data["result"] == "REVIEW"


def test_cli_invalid_and_existing_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "scripts"))
    from run_workflow_video import main

    path = tmp_path / "config.json"
    path.write_text(json.dumps(dict(DEMO_DOCUMENT, shadow={})))
    for output in [tmp_path, tmp_path / "new"]:
        monkeypatch.setattr(
            sys,
            "argv",
            ["run", "--config", str(path), "--station", "DEMO-A", "--video", "unused.mp4", "--output", str(output)],
        )
        assert main() == 2
    assert not (tmp_path / "new").exists()


def test_video_same_track_change() -> None:
    for swap, expected in [(False, "MATCH"), (True, "NG")]:
        identity, events, _ = _fixture_with_products(swap)
        assert compile_and_replay(FIXTURE_DOCUMENT, "FIX-1", identity, events)["result"] == expected
