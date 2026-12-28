"""把旧步骤或示范动作整理成可审核候选，不自动变成硬性要求。"""

from __future__ import annotations

from copy import deepcopy

from shared.workflow.capabilities import CAPABILITIES

_ACTION_MAP = {
    "pick": "pick",
    "pickup": "pick",
    "place": "place",
    "put": "place",
    "transfer": "transfer",
    "inspect": "inspect",
    "scan": "scan",
}


def classify_reuse(capability: str | None, *, calibrated: bool = False, trained: bool = False) -> str:
    if capability in CAPABILITIES and not calibrated and not trained:
        return "REUSED"
    if capability in CAPABILITIES and calibrated and not trained:
        return "CALIBRATED"
    if trained:
        return "TRAINED"
    return "UNRESOLVED"


def candidates_from_legacy_steps(steps: list[dict]) -> list[dict]:
    candidates = []
    for index, raw in enumerate(steps or []):
        if not isinstance(raw, dict):
            continue
        action = str(raw.get("action_type") or raw.get("capability") or "").strip().lower()
        capability = _ACTION_MAP.get(action)
        status = classify_reuse(capability)
        candidates.append({
            "source_index": index,
            "name": raw.get("name") or f"步骤{index + 1}",
            "capability": capability,
            "status": status,
            "reason": "已有能力可复用" if status == "REUSED" else "现有能力无法覆盖，保留为未解决项",
            "required": raw.get("is_optional") is not True,
        })
    return candidates


def copy_process_for_station(document: dict, station_code: str) -> dict:
    copied = deepcopy(document)
    profiles = []
    for profile in copied.get("station_profiles") or []:
        item = deepcopy(profile)
        if item.get("station_code") != station_code:
            item["station_code"] = f"{station_code}-COPY"
            item["source"] = f"{item.get('source', 'sim')}-copy"
        profiles.append(item)
    copied["station_profiles"] = profiles
    return copied
