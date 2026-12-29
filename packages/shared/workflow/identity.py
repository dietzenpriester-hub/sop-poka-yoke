"""运行身份、配置版本与采集时间的统一校验。双方同时缺失不构成相等。"""

from __future__ import annotations

import math

REQUIRED_IDENTITY_KEYS = (
    "workorder_id",
    "work_order_sn",
    "run_id",
    "attempt_id",
    "station_code",
    "template_revision",
)
EVENT_KIND_DEVICE = {
    "scan": "scanner",
    "bind": "mes",
    "device_result": "driver",
}


def present(value: object) -> bool:
    return value not in (None, "")


def finite_number(value: object) -> bool:
    return (
        type(value) in (int, float)
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def values_equal(left: object, right: object) -> bool:
    if not present(left) or not present(right):
        return False
    return left == right or str(left) == str(right)


def missing_identity_fields(identity: dict | None) -> list[str]:
    payload = identity or {}
    return [key for key in REQUIRED_IDENTITY_KEYS if not present(payload.get(key))]


def allowed_sources(kind: str, station: dict | None) -> set[str]:
    profile = station or {}
    camera = str(profile.get("source") or "")
    devices = profile.get("devices") if isinstance(profile.get("devices"), dict) else {}
    if kind == "sensor":
        return {str(devices[k]) for k in ("scale", "io") if devices.get(k)} or {camera}
    device_key = EVENT_KIND_DEVICE.get(kind)
    if device_key:
        bound = devices.get(device_key)
        if present(bound):
            return {str(bound)}
        return {camera} if camera else set()
    return {camera} if camera else set()


def identity_snapshot_issues(identity: dict, snapshot: dict) -> list[dict[str, str]]:
    issues: list[dict[str, str]] = []
    missing = missing_identity_fields(identity)
    if missing:
        issues.append(
            {
                "code": "identity_incomplete",
                "reason": "运行身份缺少 " + ",".join(missing),
            }
        )
    expected_revision = snapshot.get("config_revision")
    actual_revision = identity.get("template_revision")
    if not values_equal(actual_revision, expected_revision):
        issues.append(
            {
                "code": "revision_mismatch",
                "reason": "运行身份中的配置版本与冻结快照不一致或缺失",
            }
        )
    station_code = (snapshot.get("station") or {}).get("station_code")
    if present(identity.get("station_code")) and not values_equal(
        identity.get("station_code"), station_code
    ):
        issues.append(
            {
                "code": "station_mismatch",
                "reason": "运行身份中的工位与快照不一致",
            }
        )
    return issues


def event_time_issues(event: dict, path: str) -> list[dict[str, str]]:
    issues: list[dict[str, str]] = []
    if not finite_number(event.get("captured_at")):
        issues.append({"path": f"{path}.captured_at", "reason": "缺少有效采集时间"})
    if "received_at" in event and not finite_number(event.get("received_at")):
        issues.append({"path": f"{path}.received_at", "reason": "网络到达时间无效"})
    return issues


def event_matches_identity(
    event: dict, identity: dict, station: dict | None = None
) -> tuple[bool, str | None]:
    for key in REQUIRED_IDENTITY_KEYS:
        if not values_equal(event.get(key), identity.get(key)):
            return False, f"{key} 缺失或不一致"
    allowed = allowed_sources(str(event.get("kind") or ""), station)
    source = event.get("source_id")
    if not present(source):
        return False, "缺少设备来源"
    if allowed and str(source) not in allowed:
        return False, "设备来源不在本事件允许范围"
    return True, None


def stamp_simulated_identity(
    identity: dict, snapshot: dict, events: list[dict] | None = None
) -> tuple[dict, list[dict] | None]:
    """仅给明确标记的合成样例补齐测试身份，不覆盖已有冲突字段。"""
    bound = dict(identity)
    if bound.get("evidence_source") in (None, "", "simulated"):
        bound.setdefault("evidence_source", "simulated")
        bound.setdefault("simulated_detector", True)
    station = snapshot.get("station") or {}
    if not present(bound.get("station_code")):
        bound["station_code"] = station.get("station_code")
    if not present(bound.get("source_id")):
        bound["source_id"] = station.get("source")
    if not present(bound.get("template_revision")):
        bound["template_revision"] = snapshot.get("config_revision")
    if events is None:
        return bound, None
    stamped: list[dict] = []
    for event in events:
        item = dict(event)
        for key in REQUIRED_IDENTITY_KEYS:
            if not present(item.get(key)) and present(bound.get(key)):
                item[key] = bound[key]
        if not present(item.get("source_id")) and present(bound.get("source_id")):
            item["source_id"] = bound["source_id"]
        stamped.append(item)
    return bound, stamped


def bind_runtime_identity(identity: dict, snapshot: dict) -> dict:
    """只补齐合成样例缺失字段；已有冲突值保持原样，交由校验拒绝。"""
    bound = dict(identity)
    station = snapshot.get("station") or {}
    simulated = (
        bound.get("evidence_source") in (None, "", "simulated")
        or bound.get("simulated_detector") is True
    )
    if not simulated:
        return bound
    bound.setdefault("evidence_source", "simulated")
    bound.setdefault("simulated_detector", True)
    if not present(bound.get("station_code")):
        bound["station_code"] = station.get("station_code")
    if not present(bound.get("source_id")):
        bound["source_id"] = station.get("source")
    if not present(bound.get("template_revision")):
        bound["template_revision"] = snapshot.get("config_revision")
    return bound
