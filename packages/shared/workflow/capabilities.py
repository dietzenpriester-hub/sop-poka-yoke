"""首批通用能力注册表。工作台后续按此生成配置表单。"""

from __future__ import annotations

from typing import Any

CAPABILITIES: dict[str, dict[str, Any]] = {
    "pick": {
        "version": 1,
        "params": ["part_no", "source_slot", "slot_id", "required_qty", "stable_frames"],
        "inputs": ["instance_track"],
        "facts": ["departed_source"],
        "missing": ["source_not_visible", "identity_unknown", "track_lost"],
    },
    "place": {
        "version": 1,
        "params": ["part_no", "slot_id", "required_qty", "stable_frames"],
        "inputs": ["instance_track"],
        "facts": ["placed_in_slot"],
        "missing": ["target_not_visible", "identity_unknown", "already_in_place", "track_lost"],
    },
    "transfer": {
        "version": 1,
        "params": ["part_no", "source_slot", "slot_id", "required_qty", "stable_frames"],
        "inputs": ["instance_track"],
        "facts": ["transferred"],
        "missing": ["source_not_visible", "target_not_visible", "identity_unknown"],
    },
    "presence": {
        "version": 1,
        "params": ["part_no", "slot_id", "required_qty"],
        "inputs": ["slot_state"],
        "facts": ["present"],
        "missing": ["occluded", "identity_unknown"],
    },
    "count": {
        "version": 1,
        "params": ["part_no", "slot_id", "required_qty"],
        "inputs": ["instance_ids"],
        "facts": ["counted"],
        "missing": ["occluded", "identity_unknown"],
    },
    "inspect": {
        "version": 1,
        "params": ["require_current_slots"],
        "inputs": ["slot_state", "identities"],
        "facts": ["checkpoint_clear"],
        "missing": ["occluded", "identity_unknown", "track_lost"],
    },
    "scan": {
        "version": 1,
        "params": ["part_no"],
        "inputs": ["trusted_scan"],
        "facts": ["code_read"],
        "missing": ["scanner_unavailable", "untrusted_source"],
        "devices": ["scanner"],
    },
    "bind": {
        "version": 1,
        "params": [],
        "inputs": ["scan", "receipt"],
        "facts": ["bound"],
        "missing": ["receipt_missing"],
        "devices": ["scanner", "mes"],
    },
}


def capability_spec(name: str, version: int) -> dict[str, Any] | None:
    spec = CAPABILITIES.get(name)
    if spec is None or int(spec["version"]) != int(version):
        return None
    return spec
