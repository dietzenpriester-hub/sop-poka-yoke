"""合成时间轴只验证接线，不能充当盲测。"""

import sys
from pathlib import Path
from uuid import uuid4

import cv2
import pytest

from src.engine.fixture_replay import FixtureReplay
from src.engine.state_machine import SOPStateMachine
from src.main import _start_bound_run
from shared.run_identity import template_revision

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from fixture_sim import Detector, Semantic, frame, frames, template  # noqa: E402


def command():
    snapshot = template()
    snapshot["id"] = 1
    return dict(station_code="TEST", workorder_id=1, work_order_sn="TEST-01", run_id=str(uuid4()),
                sop_template_id=1, template_snapshot=snapshot, template_revision=template_revision(snapshot))


def test_start_and_isolation():
    cmd = command()
    trial = FixtureReplay(cmd, "TEST")
    with pytest.raises(ValueError, match="扫码"):
        trial.start("")
    trial.start("TEST-01")
    with pytest.raises(ValueError, match="重复"):
        trial.start("TEST-01")
    fsm = SOPStateMachine(cmd["template_snapshot"], global_detect=True)
    with pytest.raises(ValueError, match="混用"):
        _start_bound_run(fsm, cmd, "TEST")
    with pytest.raises(ValueError, match="无序"):
        _start_bound_run(fsm, cmd, "TEST", isolated_replay=True)


def test_isolated_cycle():
    trial = FixtureReplay(command(), "TEST")
    trial.start("TEST-01")
    output = trial.run(frames(), Detector(), Semantic())
    messages = output["messages"]
    assert [m["payload"]["sequence"] for m in messages if m["kind"] == "step"] == [1, 2, 3]
    assert output["material_samples"] == 15
    assert messages[-1]["kind"] == "completion"
    assert messages[-1]["payload"]["result"] == "PASS"
    with pytest.raises(ValueError, match="一次"):
        trial.run([], Detector(), Semantic())


@pytest.mark.parametrize("times", [[0, .1, 1.0], [i / 10 for i in range(25)], [0, .1]])
def test_interlock_and_short_window(times):
    trial = FixtureReplay(command(), "TEST")
    trial.start("TEST-01")
    messages = trial.run([(t, frame(40)) for t in times], Detector(), Semantic())["messages"]
    if len(times) == 2:
        assert not messages
    else:
        assert messages[-1]["payload"]["result"] == "REVIEW"
    assert not any(m["kind"] == "completion" for m in messages)


def test_local_video_worker_without_network(tmp_path, monkeypatch):
    import fixture_edge
    from pilot_baseline import sha

    class EmptyDetector:
        def detect(self, image):
            return []

    path = tmp_path / "fixture.avi"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 25, (240, 180))
    assert writer.isOpened()
    for x in range(40, 90):
        writer.write(frame(x))
    writer.release()
    model = tmp_path / "models/yolo/yolox_tiny.onnx"
    model.parent.mkdir(parents=True)
    model.write_bytes(b"mock-detector")
    monkeypatch.setattr(fixture_edge, "ROOT", tmp_path)
    monkeypatch.setattr(fixture_edge, "YOLOXONNXDetector", lambda *a, **kw: EmptyDetector())
    monkeypatch.setattr(fixture_edge, "VLMClient", lambda **kw: pytest.fail("不能连接外部推理"))
    request = dict(command=command(), station="TEST", scan="TEST-01", mode="offline_video",
                   path=str(path), sha256=sha(path), detector_sha256=sha(model))
    output = fixture_edge.run(request)
    assert output["duration"] == 2 and output["material_samples"] == 15
    assert output["messages"][0]["payload"]["result"] == "REVIEW"
    assert not any(m["kind"] == "completion" for m in output["messages"])
    with pytest.raises(ValueError, match="指纹"):
        fixture_edge.run(dict(request, sha256="0" * 64))
