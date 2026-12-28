"""把旧步骤或示范动作整理成可审核候选，不自动变成硬性要求。"""

from __future__ import annotations

from copy import deepcopy

from shared.workflow.capabilities import capability_implemented
from shared.workflow.errors import WorkflowValidationError

_ACTION_MAP = {
    "pick": "pick",
    "pickup": "pick",
    "place": "place",
    "put": "place",
    "transfer": "transfer",
    "inspect": "inspect",
    "scan": "scan",
    "bind": "bind",
    "fasten": "fasten",
    "tighten": "fasten",
}


def classify_reuse(
    capability: str | None, *, calibrated: bool = False, trained: bool = False
) -> str:
    if not capability_implemented(capability):
        return "UNRESOLVED"
    if not calibrated and not trained:
        return "REUSED"
    if calibrated and not trained:
        return "CALIBRATED"
    if trained:
        return "TRAINED"
    return "UNRESOLVED"


def candidates_from_legacy_steps(steps: list[dict]) -> list[dict]:
    candidates = []
    for index, raw in enumerate(steps or []):
        if not isinstance(raw, dict):
            continue
        action = (
            str(raw.get("action_type") or raw.get("capability") or "").strip().lower()
        )
        capability = _ACTION_MAP.get(action)
        status = classify_reuse(capability)
        candidates.append(
            {
                "source_index": index,
                "name": raw.get("name") or f"步骤{index + 1}",
                "capability": capability,
                "status": status,
                "reason": "已有能力可复用"
                if status == "REUSED"
                else "现有能力无法覆盖，保留为未解决项",
                "required": raw.get("is_optional") is not True,
            }
        )
    return candidates


def _unique_station_code(existing: set[str], station_code: str) -> str:
    base = f"{station_code}-COPY"
    if base not in existing:
        return base
    index = 2
    while f"{base}-{index}" in existing:
        index += 1
    return f"{base}-{index}"


def copy_process_for_station(
    document: dict, station_code: str, *, new_station_code: str | None = None
) -> dict:
    copied = deepcopy(document)
    profiles = [
        deepcopy(item)
        for item in copied.get("station_profiles") or []
        if isinstance(item, dict)
    ]
    source = next(
        (item for item in profiles if item.get("station_code") == station_code), None
    )
    if source is None:
        raise WorkflowValidationError(
            [{"path": "station_code", "reason": f"未找到源工位: {station_code}"}]
        )
    existing = {
        str(item.get("station_code")) for item in profiles if item.get("station_code")
    }
    clone = deepcopy(source)
    clone["station_code"] = new_station_code or _unique_station_code(
        existing, station_code
    )
    if clone["station_code"] in existing:
        raise WorkflowValidationError(
            [
                {
                    "path": "station_code",
                    "reason": f"目标工位编码已存在: {clone['station_code']}",
                }
            ]
        )
    clone["source"] = ""
    clone["devices"] = {}
    clone.pop("camera_id", None)
    clone.pop("calibration_revision", None)
    clone.pop("calibration", None)
    clone.pop("model_ref", None)
    clone.pop("acceptance", None)
    clone["copied_from"] = station_code
    clone["requires_calibration"] = True
    clone["needs_recalibration"] = True
    profiles.append(clone)
    copied["station_profiles"] = profiles
    return copied
