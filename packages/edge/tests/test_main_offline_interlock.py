"""运行真实主循环，替换设备、网络、文件写入与时钟，验证节流不能干扰联锁。"""

import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest

from src import main as edge
from src.comm import mjpeg_server
from src.engine import capture_interlock
from src.engine.model_identity import ModelIdentity
from src.hardware.quality_interlock import QualityInterlock


@pytest.mark.parametrize("scenario", ["steady", "idle", "disconnect", "stale", "freeze", "conflict"])
def test_main_loop_quality_and_heartbeat(monkeypatch, tmp_path, scenario):
    tick = -1
    writes = []
    heartbeats = []
    clock = SimpleNamespace(
        time=lambda: 1000.0 + tick / 10,
        monotonic=lambda: 100.0 + tick / 10,
        strftime=time.strftime,
        sleep=lambda _: None,
    )
    monkeypatch.setattr(edge, "time", clock)
    monkeypatch.setattr(capture_interlock, "time", clock)
    monkeypatch.setattr(edge, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(
        edge,
        "os",
        SimpleNamespace(
            environ={
                "SOP_ENV": "test",
                "SOP_AUTO_START": "0" if scenario == "idle" else "1",
                "SOP_METRICS_ENABLE": "0",
            }
        ),
    )
    for name in (
        "logger",
        "threading",
        "RTSPStream",
        "_try_init_minio",
        "_try_init_modbus",
        "VideoRecorder",
        "SQLiteStore",
        "OfflineDataSync",
        "MQTTClient",
        "create_detector",
        "KeyframeExtractor",
    ):
        monkeypatch.setattr(edge, name, MagicMock())
    monkeypatch.setattr(mjpeg_server, "MJPEGServer", MagicMock())
    monkeypatch.setattr(edge, "resolve_model_identity", lambda **kw: ModelIdentity(True, "", "test", "1", "", ""))
    monkeypatch.setattr(edge, "_try_init_vlm", lambda: None)
    if scenario == "conflict":
        monkeypatch.setattr(edge, "_try_init_vlm", MagicMock())
        worker = MagicMock(is_idle=False, avg_infer_ms=1)

        def poll():
            return {
                "_request_meta": {"frame_timestamp": clock.time()},
                "action": "检查",
                "confidence": 0.98,
                "matches_expected": tick > 0,
                "needs_human_review": tick == 0,
                "review_reason": "match_ng_conflict" if tick == 0 else "",
            }

        worker.poll_result.side_effect = poll
        monkeypatch.setattr(edge, "_VLMWorker", lambda _: worker)
        # 此分支只检验冲突保持。身份与源帧年龄另有独立测试。
        monkeypatch.setattr(edge, "_accept_online_vlm_result", lambda *a, **kw: True)
    edge.create_detector.return_value.detect.return_value = []
    edge.OfflineDataSync.return_value.pending_depth.return_value = 0
    edge.KeyframeExtractor.return_value.is_keyframe.return_value = True
    stream = edge.RTSPStream.return_value

    def frame(**kw):
        nonlocal tick
        tick += 1
        if tick > 60:
            raise KeyboardInterrupt
        stream.connected = not (scenario == "disconnect" and 5 <= tick < 15)
        if tick == 1 or not stream.connected or (scenario == "stale" and 5 <= tick < 30):
            return None
        value = 1 if scenario == "freeze" and 5 <= tick < 40 else tick * 3
        return np.full((40, 48, 3), value, dtype=np.uint8), clock.time()

    class SimulatedPLC:
        def write_register(self, address, value):
            writes.append((tick, address, value))
            return True

        def read_register(self, address, count=1):
            return [2 if writes[-1][2] else 1]

    def publish(topic, payload):
        if topic.endswith("/status") and payload.get("event") == "heartbeat":
            heartbeats.append((tick, payload))
        return True

    stream.get_frame.side_effect = frame
    edge.MQTTClient.return_value.publish.side_effect = publish
    monkeypatch.setattr(
        edge, "build_quality_interlock_from_env", lambda: QualityInterlock(SimulatedPLC(), required=True)
    )
    edge.main()
    assert [t for t, _ in heartbeats] == [0, 20, 40, 60]
    assert all(value == 0 for _, addr, value in writes if addr == 3)
    permits = [(t, value) for t, addr, value in writes if addr == 1 and 0 <= t <= 60]
    if scenario == "idle":
        assert not any(value for _, value in permits)
        assert all(not hb["snapshot"] for _, hb in heartbeats)
    elif scenario == "conflict":
        assert permits[-1][1] == 0
        assert all(not value for t, value in permits if t > 0)
    else:
        assert (0, 1) in permits and (1, 0) not in permits
        assert permits[-1][1] == 1
        if scenario == "steady":
            assert all(value == 1 for _, value in permits)
        else:
            assert ({"disconnect": 5, "stale": 20, "freeze": 25}[scenario], 0) in permits
    assert writes[-1][1:] == (2, 1)
