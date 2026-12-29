"""R4-2 / R4-4：槽位合法料号与禁止区由冻结工艺裁决。"""

from copy import deepcopy

from shared.workflow.demo import (
    DEMO_DOCUMENT,
    EventFactory,
    _instance,
    move_and_stable,
    new_identity,
    play_pack,
)
from shared.workflow.engine import compile_and_replay
from shared.workflow.schema import compile_station


def _shared_slot_document() -> dict:
    doc = deepcopy(DEMO_DOCUMENT)
    doc["process"]["steps"][1]["slot_id"] = "S1"
    doc["process"]["materials"] = [
        {"part_no": "A", "allowed_slots": ["S1"], "substitutes": ["A_ALT"]},
        {"part_no": "B", "allowed_slots": ["S1"]},
    ]
    doc["process"]["steps"][2]["require_current_slots"] = ["S1"]
    doc["process"]["controlled_slots"] = ["S1"]
    doc["station_profiles"][0]["slots"] = {"S1": [0.1, 0.3, 0.9, 0.8]}
    doc["station_profiles"][1]["slots"] = {"S1": [0.1, 0.3, 0.9, 0.8]}
    return doc


def _replay_shared(doc: dict, first: str, second: str | None = None) -> dict:
    identity = new_identity("DEMO-A")
    snapshot = compile_station(doc, "DEMO-A")
    factory = EventFactory(identity, snapshot["station"]["source"])
    factory.bind_snapshot(snapshot)
    factory.observe([])
    move_and_stable(factory, "a", first, [0.3, 0.1], [0.3, 0.5])
    held = [_instance("a", first, [0.3, 0.5])]
    if second:
        move_and_stable(factory, "b", second, [0.7, 0.1], [0.7, 0.5], hold=held)
    factory.checkpoint()
    factory.end()
    return compile_and_replay(doc, "DEMO-A", identity, factory.events)


def test_shared_slot_and_substitute_follow_materials() -> None:
    doc = _shared_slot_document()
    ok = _replay_shared(doc, "A", "B")
    assert ok["result"] == "MATCH", ok["reasons"]
    assert ok["release_allowed"] is False
    alt = _replay_shared(doc, "A_ALT", "B")
    assert alt["result"] == "MATCH", alt["reasons"]
    bad = _replay_shared(doc, "BAD_PART")
    assert bad["result"] == "NG"
    assert any(item.get("code") == "slot_mismatch" for item in bad["failures"])
    assert bad["release_allowed"] is False


def test_forbidden_zone_blocks_confirmed_target() -> None:
    doc = deepcopy(DEMO_DOCUMENT)
    doc["station_profiles"][0]["forbidden_zones"] = {
        "keep-out": [0.45, 0.40, 0.55, 0.60]
    }
    identity, events = play_pack(doc, "DEMO-A")
    clear = compile_and_replay(doc, "DEMO-A", identity, events)
    assert clear["result"] == "MATCH", clear["reasons"]

    identity = new_identity("DEMO-A")
    snapshot = compile_station(doc, "DEMO-A")
    factory = EventFactory(identity, snapshot["station"]["source"])
    factory.bind_snapshot(snapshot)
    for index in range(4):
        factory.observe(
            [
                _instance("a", "A", [0.25, 0.50]),
                _instance("b", "B", [0.75, 0.50]),
                _instance("intruder", "A", [0.50, 0.50]),
            ],
            frame_index=index,
        )
    factory.checkpoint()
    factory.end()
    hit = compile_and_replay(doc, "DEMO-A", identity, factory.events)
    assert hit["result"] in {"NG", "REVIEW"}
    items = hit["failures"] + hit["reviews"]
    failure = next(item for item in items if item.get("zone_id") == "keep-out")
    assert failure.get("frame_index") is not None or failure.get("event_id")
    text = " ".join(hit.get("reasons") or [])
    assert "禁止区" in text
    assert hit["release_allowed"] is False
