"""工作台辅助、专项迁移映射与多工位隔离。"""

from shared.workflow.demo import DEMO_DOCUMENT, play_pack
from shared.workflow.hints import operator_hints
from shared.workflow.migrate import EYEWEAR_PROCESS, PACK_PROCESS, document_for
from shared.workflow.runtime import StationRuntime
from shared.workflow.teach import candidates_from_legacy_steps, classify_reuse


def test_legacy_pick_place_are_reused_unknown_stays_unresolved():
    rows = candidates_from_legacy_steps([
        {"name": "取起", "action_type": "pick"},
        {"name": "点胶", "action_type": "dispense"},
    ])
    assert rows[0]["status"] == "REUSED"
    assert rows[1]["status"] == "UNRESOLVED"
    assert classify_reuse("place", calibrated=True) == "CALIBRATED"


def test_operator_hints_never_imply_release():
    identity, events = play_pack(DEMO_DOCUMENT, "DEMO-A")
    runtime = StationRuntime()
    runtime.load(DEMO_DOCUMENT, "DEMO-A")
    report = runtime.replay("DEMO-A", identity, events)
    hints = operator_hints(report)
    assert report["result"] == "MATCH"
    assert report["release_allowed"] is False
    assert any("不得作为生产放行" in item for item in hints)


def test_pack_and_eyewear_documents_share_kernel_shape():
    pack = document_for(PACK_PROCESS, DEMO_DOCUMENT["station_profiles"])
    eyewear = document_for(EYEWEAR_PROCESS, [{
        "station_code": "EYE-1",
        "source": "sim-eye",
        "slots": {"LEFT": [0.1, 0.3, 0.4, 0.8], "RIGHT": [0.6, 0.3, 0.9, 0.8]},
    }])
    runtime = StationRuntime()
    runtime.load(pack, "DEMO-A")
    runtime.load(eyewear, "EYE-1")
    identity, events = play_pack(pack, "DEMO-A")
    report = runtime.replay("DEMO-A", identity, events)
    assert report["result"] == "MATCH"
    runtime.stop("DEMO-A")
    stopped = runtime.replay("DEMO-A", identity, events)
    assert stopped["result"] == "REVIEW"
    assert runtime.snapshot_of("EYE-1")["station"]["station_code"] == "EYE-1"
