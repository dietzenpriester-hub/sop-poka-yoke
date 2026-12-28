"""把既有专项能力映射到通用观察/步骤，不改旧模块判定口径。"""

from __future__ import annotations

PACK_PROCESS = {
    "id": "generic_pack",
    "revision": "c3-1",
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
}

EYEWEAR_PROCESS = {
    "id": "generic_eyewear_slots",
    "revision": "c2-1",
    "steps": [
        {
            "step_id": "left_fpc",
            "capability": "place",
            "version": 1,
            "part_no": "FPC",
            "slot_id": "LEFT",
            "depends_on": [],
        },
        {
            "step_id": "right_fpc",
            "capability": "place",
            "version": 1,
            "part_no": "FPC",
            "slot_id": "RIGHT",
            "depends_on": [],
        },
        {
            "step_id": "self_check",
            "capability": "inspect",
            "version": 1,
            "depends_on": ["left_fpc", "right_fpc"],
            "require_current_slots": ["LEFT", "RIGHT"],
        },
    ],
    "materials": [{"part_no": "FPC", "allowed_slots": ["LEFT", "RIGHT"]}],
    "controlled_slots": ["LEFT", "RIGHT"],
    "forbid_extra_parts": True,
    "invalidate_dependents_on_removal": True,
}

FASTEN_PROCESS = {
    "id": "generic_fasten",
    "revision": "c4-1",
    "steps": [
        {
            "step_id": "hole_1",
            "capability": "fasten",
            "version": 1,
            "hole_id": "H1",
            "program": "P1",
            "depends_on": [],
        },
        {
            "step_id": "final",
            "capability": "inspect",
            "version": 1,
            "depends_on": ["hole_1"],
            "require_current_slots": [],
        },
    ],
}


def document_for(process: dict, stations: list[dict]) -> dict:
    return {
        "schema_version": "workflow.v1",
        "mode": "offline_shadow",
        "process": process,
        "station_profiles": stations,
    }
