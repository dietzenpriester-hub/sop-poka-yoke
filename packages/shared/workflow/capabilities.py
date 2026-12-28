"""首批通用能力注册表。工作台后续按此生成配置表单。"""

from __future__ import annotations

from typing import Any

CAPABILITIES: dict[str, dict[str, Any]] = {
    "pick": {
        "version": 1,
        "implemented": True,
        "params": [
            "part_no",
            "source_slot",
            "slot_id",
            "required_qty",
            "stable_frames",
        ],
        "required_params": ["part_no", "source_slot"],
        "inputs": ["instance_track"],
        "facts": ["departed_source"],
        "missing": ["source_not_visible", "identity_unknown", "track_lost"],
    },
    "place": {
        "version": 1,
        "implemented": True,
        "params": ["part_no", "slot_id", "required_qty", "stable_frames"],
        "required_params": ["part_no", "slot_id"],
        "inputs": ["instance_track"],
        "facts": ["placed_in_slot"],
        "missing": [
            "target_not_visible",
            "identity_unknown",
            "already_in_place",
            "track_lost",
        ],
    },
    "transfer": {
        "version": 1,
        "implemented": True,
        "params": [
            "part_no",
            "source_slot",
            "slot_id",
            "required_qty",
            "stable_frames",
        ],
        "required_params": ["part_no", "source_slot", "slot_id"],
        "inputs": ["instance_track"],
        "facts": ["transferred"],
        "missing": ["source_not_visible", "target_not_visible", "identity_unknown"],
    },
    "presence": {
        "version": 1,
        "implemented": True,
        "params": ["part_no", "slot_id", "required_qty"],
        "inputs": ["slot_state"],
        "facts": ["present"],
        "missing": ["occluded", "identity_unknown"],
    },
    "count": {
        "version": 1,
        "implemented": True,
        "params": ["part_no", "slot_id", "required_qty"],
        "inputs": ["instance_ids"],
        "facts": ["counted"],
        "missing": ["occluded", "identity_unknown"],
    },
    "inspect": {
        "version": 1,
        "implemented": True,
        "params": ["require_current_slots"],
        "inputs": ["slot_state", "identities"],
        "facts": ["checkpoint_clear"],
        "missing": ["occluded", "identity_unknown", "track_lost"],
    },
    "scan": {
        "version": 1,
        "implemented": True,
        "params": ["part_no", "code_role", "expected_from"],
        "inputs": ["trusted_scan"],
        "facts": ["code_read"],
        "missing": ["scanner_unavailable", "untrusted_source"],
        "devices": ["scanner"],
    },
    "bind": {
        "version": 1,
        "implemented": True,
        "params": ["bind_roles"],
        "inputs": ["scan", "receipt"],
        "facts": ["bound"],
        "missing": ["receipt_missing"],
        "devices": ["scanner", "mes"],
    },
    "fasten": {
        "version": 1,
        "implemented": True,
        "params": ["hole_id", "program"],
        "required_params": ["hole_id", "program"],
        "inputs": ["device_result"],
        "facts": ["fastened"],
        "missing": ["receipt_missing", "late_receipt"],
        "devices": ["driver"],
    },
}


def capability_spec(name: str, version: int) -> dict[str, Any] | None:
    spec = CAPABILITIES.get(name)
    if spec is None or int(spec["version"]) != int(version):
        return None
    return spec


def capability_implemented(name: str | None) -> bool:
    spec = CAPABILITIES.get(name or "")
    return bool(spec and spec.get("implemented") is True)
