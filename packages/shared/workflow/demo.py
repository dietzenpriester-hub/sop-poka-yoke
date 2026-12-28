"""双工位合成样例：只生成观察轨迹和身份，不写入预期步骤结论。"""

from __future__ import annotations

from copy import deepcopy
from typing import Any
from uuid import uuid4

DEMO_DOCUMENT: dict[str, Any] = {
    "schema_version": "workflow.v1",
    "mode": "offline_shadow",
    "process": {
        "id": "demo_pack",
        "revision": "demo-1",
        "steps": [
            {
                "step_id": "load_a",
                "capability": "place",
                "version": 1,
                "part_no": "A",
                "slot_id": "S1",
                "required_qty": 1,
                "depends_on": [],
            },
            {
                "step_id": "load_b",
                "capability": "place",
                "version": 1,
                "part_no": "B",
                "slot_id": "S2",
                "required_qty": 1,
                "depends_on": [],
            },
            {
                "step_id": "before_close",
                "capability": "inspect",
                "version": 1,
                "depends_on": ["load_a", "load_b"],
                "require_current_slots": ["S1", "S2"],
            },
        ],
        "materials": [
            {"part_no": "A", "allowed_slots": ["S1"]},
            {"part_no": "B", "allowed_slots": ["S2"]},
        ],
        "controlled_slots": ["S1", "S2"],
        "forbid_extra_parts": True,
        "invalidate_dependents_on_removal": True,
    },
    "station_profiles": [
        {
            "station_code": "DEMO-A",
            "source": "sim-a",
            "slots": {"S1": [0.1, 0.3, 0.4, 0.8], "S2": [0.6, 0.3, 0.9, 0.8]},
        },
        {
            "station_code": "DEMO-B",
            "source": "sim-b",
            "slots": {"S1": [0.6, 0.3, 0.9, 0.8], "S2": [0.1, 0.3, 0.4, 0.8]},
        },
    ],
}

FIXTURE_DOCUMENT: dict[str, Any] = {
    "schema_version": "workflow.v1",
    "mode": "offline_shadow",
    "process": {
        "id": "demo_fixture",
        "revision": "demo-1",
        "steps": [
            {
                "step_id": "pick",
                "capability": "pick",
                "version": 1,
                "part_no": "P",
                "source_slot": "SRC",
                "slot_id": "SRC",
                "depends_on": [],
            },
            {
                "step_id": "into_fixture",
                "capability": "place",
                "version": 1,
                "part_no": "P",
                "slot_id": "FIX",
                "depends_on": ["pick"],
            },
            {
                "step_id": "unload",
                "capability": "place",
                "version": 1,
                "part_no": "P",
                "slot_id": "OUT",
                "depends_on": ["into_fixture"],
            },
            {
                "step_id": "final",
                "capability": "inspect",
                "version": 1,
                "depends_on": ["unload"],
                "require_current_slots": ["OUT"],
            },
        ],
        "materials": [{"part_no": "P", "allowed_slots": ["SRC", "FIX", "OUT"]}],
        "controlled_slots": ["SRC", "FIX", "OUT"],
        "forbid_extra_parts": True,
        "invalidate_dependents_on_removal": True,
    },
    "station_profiles": [
        {
            "station_code": "FIX-1",
            "source": "sim-fix",
            "slots": {
                "SRC": [0.05, 0.3, 0.3, 0.8],
                "FIX": [0.35, 0.3, 0.65, 0.8],
                "OUT": [0.7, 0.3, 0.95, 0.8],
            },
        }
    ],
}


def new_identity(station_code: str, *, product_model: str = "DEMO") -> dict[str, Any]:
    token = uuid4().hex
    return {
        "workorder_id": int(token[:6], 16) % 100000 + 1,
        "work_order_sn": f"TEST-{token[:8]}",
        "run_id": str(uuid4()),
        "attempt_id": uuid4().hex,
        "station_code": station_code,
        "sop_template_id": 0,
        "product_model": product_model,
        "evidence_source": "simulated",
        "simulated_detector": True,
    }


def _center_of(roi: list[float]) -> list[float]:
    return [(roi[0] + roi[2]) / 2, (roi[1] + roi[3]) / 2]


def _lerp(start: list[float], end: list[float], ratio: float) -> list[float]:
    return [
        start[0] + (end[0] - start[0]) * ratio,
        start[1] + (end[1] - start[1]) * ratio,
    ]


class EventFactory:
    def __init__(self, identity: dict, source_id: str) -> None:
        self.identity = identity
        self.source_id = source_id
        self.sequence = 0
        self.clock = 0.0
        self.events: list[dict] = []

    def _base(self, kind: str) -> dict:
        self.sequence += 1
        self.clock += 0.1
        event = {
            "event_id": uuid4().hex,
            "source_id": self.source_id,
            "sequence": self.sequence,
            "captured_at": round(self.clock, 3),
            "received_at": round(self.clock, 3),
            "kind": kind,
            "evidence_id": uuid4().hex,
            "run_id": self.identity["run_id"],
            "attempt_id": self.identity["attempt_id"],
            "station_code": self.identity["station_code"],
            "workorder_id": self.identity["workorder_id"],
            "work_order_sn": self.identity.get("work_order_sn"),
            "clock_trusted": True,
        }
        if self.identity.get("template_revision"):
            event["template_revision"] = self.identity["template_revision"]
        return event

    def observe(self, instances: list[dict], **extra: Any) -> dict:
        event = self._base("observe")
        event["instances"] = instances
        event.update(extra)
        self.events.append(event)
        return event

    def checkpoint(self, checkpoint_id: str = "before_close", **extra: Any) -> dict:
        event = self._base("checkpoint")
        event["checkpoint_id"] = checkpoint_id
        event.update(extra)
        self.events.append(event)
        return event

    def end(self) -> dict:
        event = self._base("end")
        self.events.append(event)
        return event

    def raw(self, kind: str, **extra: Any) -> dict:
        event = self._base(kind)
        event.update(extra)
        self.events.append(event)
        return event


def _instance(
    instance_id: str, part_no: str | None, center: list[float], **extra: Any
) -> dict:
    payload = {
        "instance_id": instance_id,
        "part_no": part_no,
        "identity": "confirmed" if part_no else "unknown",
        "center": center,
        "visible": True,
        "occluded": False,
    }
    payload.update(extra)
    return payload


def move_and_stable(
    factory: EventFactory,
    instance_id: str,
    part_no: str,
    start: list[float],
    target: list[float],
    *,
    hold: list[dict] | None = None,
    move_frames: int = 4,
    stable_frames: int = 4,
) -> None:
    held = list(hold or [])
    factory.observe(held + [_instance(instance_id, part_no, start)])
    for index in range(1, move_frames + 1):
        factory.observe(
            held
            + [
                _instance(
                    instance_id, part_no, _lerp(start, target, index / move_frames)
                )
            ]
        )
    for _ in range(stable_frames):
        factory.observe(held + [_instance(instance_id, part_no, target)])


def station_slots(document: dict, station_code: str) -> dict[str, list[float]]:
    for profile in document["station_profiles"]:
        if profile["station_code"] == station_code:
            return profile["slots"]
    raise KeyError(station_code)


def _place_steps(document: dict) -> list[dict]:
    steps = []
    for step in (document.get("process") or {}).get("steps") or []:
        if not isinstance(step, dict):
            continue
        if (
            step.get("capability") in {"place", "transfer", "presence", "count"}
            and step.get("part_no")
            and step.get("slot_id")
        ):
            steps.append(step)
    return steps


def play_pack(
    document: dict,
    station_code: str,
    *,
    order: tuple[str, ...] | None = None,
    spatial_from: str | None = None,
) -> tuple[dict, list[dict]]:
    """按工艺步骤和工位槽位生成入槽轨迹，不绑定固定料号或槽位名。"""
    identity = new_identity(station_code)
    source = next(
        item["source"]
        for item in document["station_profiles"]
        if item["station_code"] == station_code
    )
    factory = EventFactory(identity, source)
    visual_slots = station_slots(document, spatial_from or station_code)
    place_steps = _place_steps(document)
    if order:
        ranked = {part: index for index, part in enumerate(order)}
        place_steps = sorted(
            place_steps,
            key=lambda step: ranked.get(str(step.get("part_no")), len(ranked)),
        )
    placed: list[dict] = []
    factory.observe([])
    for step in place_steps:
        part = str(step["part_no"])
        slot_id = str(step["slot_id"])
        if slot_id not in visual_slots:
            raise KeyError(slot_id)
        target = _center_of(visual_slots[slot_id])
        qty = int(step.get("required_qty") or 1)
        for index in range(qty):
            instance_id = f"{identity['attempt_id']}-{part}-{slot_id}-{index + 1}"
            offset = [target[0] + index * 0.02, target[1]]
            move_and_stable(
                factory, instance_id, part, [offset[0], 0.1], offset, hold=placed
            )
            placed.append(_instance(instance_id, part, offset))
    inspect_ids = [
        str(step["step_id"])
        for step in (document.get("process") or {}).get("steps") or []
        if isinstance(step, dict)
        and step.get("capability") == "inspect"
        and step.get("step_id")
    ]
    for checkpoint_id in inspect_ids or ["before_close"]:
        factory.checkpoint(checkpoint_id)
    factory.end()
    return identity, factory.events


def play_process(
    document: dict, station_code: str, **kwargs: Any
) -> tuple[dict, list[dict]]:
    return play_pack(document, station_code, **kwargs)


def clone_events_for_run(
    events: list[dict], identity: dict, source_id: str
) -> list[dict]:
    cloned = []
    for event in events:
        item = deepcopy(event)
        item["event_id"] = uuid4().hex
        item["evidence_id"] = uuid4().hex
        item["run_id"] = identity["run_id"]
        item["attempt_id"] = identity["attempt_id"]
        item["station_code"] = identity["station_code"]
        item["workorder_id"] = identity["workorder_id"]
        item["work_order_sn"] = identity.get("work_order_sn")
        item["source_id"] = source_id
        cloned.append(item)
    return cloned
