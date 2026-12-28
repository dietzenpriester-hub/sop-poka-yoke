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
                "subject_role": "product",
            },
            {
                "step_id": "into_fixture",
                "capability": "place",
                "version": 1,
                "part_no": "P",
                "slot_id": "FIX",
                "depends_on": ["pick"],
                "same_instance_as": "pick",
                "subject_role": "product",
            },
            {
                "step_id": "unload",
                "capability": "place",
                "version": 1,
                "part_no": "P",
                "slot_id": "OUT",
                "depends_on": ["into_fixture"],
                "same_instance_as": "into_fixture",
                "subject_role": "product",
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
        self._source_seq: dict[str, int] = {}

    def _base(self, kind: str) -> dict:
        source = self.source_id
        if source not in self._source_seq:
            self._source_seq[source] = int(self.sequence or 0) if not self.events else 0
        self._source_seq[source] += 1
        self.sequence = self._source_seq[source]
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

    def bind_snapshot(self, snapshot: dict) -> None:
        revision = snapshot.get("config_revision")
        self.identity["template_revision"] = revision
        self.identity["source_id"] = (snapshot.get("station") or {}).get("source")
        self.identity["station_code"] = (snapshot.get("station") or {}).get(
            "station_code"
        ) or self.identity.get("station_code")
        for event in self.events:
            event["template_revision"] = revision
            event["station_code"] = self.identity["station_code"]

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


def _ordered_steps(document: dict) -> list[dict]:
    steps = [
        step
        for step in (document.get("process") or {}).get("steps") or []
        if isinstance(step, dict) and step.get("step_id")
    ]
    remaining = {str(step["step_id"]): step for step in steps}
    ordered: list[dict] = []
    while remaining:
        ready = [
            step
            for step in steps
            if str(step["step_id"]) in remaining
            and all(dep not in remaining for dep in step.get("depends_on") or [])
        ]
        if not ready:
            ordered.extend(remaining.values())
            break
        for step in ready:
            ordered.append(step)
            remaining.pop(str(step["step_id"]), None)
    return ordered


def play_pack(
    document: dict,
    station_code: str,
    *,
    order: tuple[str, ...] | None = None,
    spatial_from: str | None = None,
) -> tuple[dict, list[dict]]:
    """按依赖、主体关系和工位区域生成合成观察，不写入预期判定。"""
    from shared.workflow.schema import compile_station

    snapshot = compile_station(document, station_code, draft=True)
    identity = new_identity(station_code)
    identity["template_revision"] = snapshot["config_revision"]
    identity["source_id"] = snapshot["station"].get("source")
    source = str(snapshot["station"].get("source") or "sim")
    factory = EventFactory(identity, source)
    visual_slots = station_slots(document, spatial_from or station_code)
    steps = _ordered_steps(document)
    if order:
        ranked = {part: index for index, part in enumerate(order)}
        place_like = [
            step
            for step in steps
            if step.get("capability") in {"place", "transfer", "presence", "count"}
        ]
        others = [step for step in steps if step not in place_like]
        place_like = sorted(
            place_like,
            key=lambda step: ranked.get(str(step.get("part_no")), len(ranked)),
        )
        steps = place_like + others
    placed: list[dict] = []
    bound_instances: dict[str, str] = {}
    factory.observe([])
    uncovered: list[str] = []
    devices = snapshot["station"].get("devices") or {}
    for step in steps:
        capability = step.get("capability")
        step_id = str(step["step_id"])
        if capability == "pick":
            part = str(step.get("part_no") or "")
            source_slot = str(step.get("source_slot") or step.get("slot_id") or "")
            if not part or source_slot not in visual_slots:
                uncovered.append(step_id)
                continue
            start = _center_of(visual_slots[source_slot])
            instance_id = f"{identity['attempt_id']}-{part}-{step_id}"
            for _ in range(4):
                factory.observe(placed + [_instance(instance_id, part, start)])
            factory.observe(placed + [_instance(instance_id, part, [start[0], 0.1])])
            bound_instances[step_id] = instance_id
            continue
        if capability in {"place", "transfer", "presence", "count"}:
            part = str(step.get("part_no") or "")
            slot_id = str(step.get("slot_id") or "")
            if not part or slot_id not in visual_slots:
                uncovered.append(step_id)
                continue
            target = _center_of(visual_slots[slot_id])
            qty = int(step.get("required_qty") or 1)
            reuse = step.get("same_instance_as")
            for index in range(qty):
                if reuse and index == 0 and str(reuse) in bound_instances:
                    instance_id = bound_instances[str(reuse)]
                    start = [target[0], 0.1]
                    current = next(
                        (
                            item["center"]
                            for item in placed
                            if item["instance_id"] == instance_id
                        ),
                        None,
                    )
                    if current is None:
                        # 取起后物件离开原槽，从画面上方进入目标槽
                        start = [target[0], 0.1]
                    else:
                        start = list(current)
                    held = [
                        item for item in placed if item["instance_id"] != instance_id
                    ]
                    move_and_stable(
                        factory, instance_id, part, start, target, hold=held
                    )
                else:
                    instance_id = (
                        f"{identity['attempt_id']}-{part}-{slot_id}-{index + 1}"
                    )
                    offset = [target[0] + index * 0.02, target[1]]
                    move_and_stable(
                        factory,
                        instance_id,
                        part,
                        [offset[0], 0.1],
                        offset,
                        hold=placed,
                    )
                    target = offset
                placed = [item for item in placed if item["instance_id"] != instance_id]
                placed.append(
                    _instance(instance_id, part, target if index == 0 else offset)
                )
                bound_instances[step_id] = instance_id
            continue
        if capability == "inspect":
            factory.checkpoint(step_id)
            continue
        if capability == "scan":
            expected = identity.get("work_order_sn")
            role = step.get("code_role") or "product"
            if (
                step.get("expected_from")
                and step.get("expected_from") != "work_order_sn"
            ):
                expected = identity.get(str(step.get("expected_from"))) or (
                    (identity.get("product_attrs") or {}).get(
                        str(step.get("expected_from")).replace("product_attrs.", "")
                    )
                )
            if not expected:
                uncovered.append(step_id)
                continue
            scan_source = str(devices.get("scanner") or source)
            factory.source_id = scan_source
            factory.raw("scan", code=str(expected), trusted=True, code_role=role)
            factory.source_id = source
            continue
        if capability == "bind":
            bind_source = str(devices.get("mes") or source)
            factory.source_id = bind_source
            bind_payload = {
                "result": "SUCCESS",
                "work_order_sn": identity.get("work_order_sn"),
                "product": identity.get("work_order_sn"),
                "binding_id": f"bind-{identity['attempt_id']}-{step_id}",
            }
            roles = list(step.get("bind_roles") or [])
            if "camera" in roles and identity.get("camera_sn"):
                bind_payload["camera"] = identity.get("camera_sn")
                bind_payload["camera_sn"] = identity.get("camera_sn")
            factory.raw("bind", **bind_payload)
            factory.source_id = source
            continue
        if capability == "fasten":
            driver = str(devices.get("driver") or source)
            factory.source_id = driver
            factory.raw(
                "device_result",
                receipt_id=f"fasten-{identity['attempt_id']}-{step_id}",
                hole_id=step.get("hole_id") or step_id,
                program=step.get("program"),
                result="OK",
                tool_cycle=len(bound_instances) + 1,
            )
            factory.source_id = source
            bound_instances[step_id] = str(step.get("hole_id") or step_id)
            continue
        uncovered.append(step_id)
    if uncovered:
        identity["simulation_uncovered"] = uncovered
    factory.end()
    factory.bind_snapshot(snapshot)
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
