"""workflow.v1 配置校验与不可变工位快照编译。"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from shared.run_identity import template_revision
from shared.workflow.capabilities import capability_spec
from shared.workflow.compat import WORKFLOW_SCHEMA
from shared.workflow.errors import WorkflowValidationError

RULE_VERSION = "workflow.v1"
FORBIDDEN_KEYS = frozenset(
    {
        "script",
        "eval",
        "exec",
        "import",
        "expr",
        "expression",
        "python",
        "code",
        "__import__",
    }
)
PROCESS_KEYS = frozenset(
    {
        "id",
        "revision",
        "product_model",
        "steps",
        "materials",
        "controlled_slots",
        "forbid_extra_parts",
        "invalidate_dependents_on_removal",
        "branches",
        "code_specs",
        "retain_slots",
    }
)
STEP_KEYS = frozenset(
    {
        "step_id",
        "name",
        "capability",
        "version",
        "part_no",
        "slot_id",
        "source_slot",
        "required_qty",
        "depends_on",
        "require_current_slots",
        "stable_frames",
        "optional",
        "branch_when",
        "hole_id",
        "program",
        "code_role",
        "same_instance_as",
        "subject_role",
        "expected_from",
        "bind_roles",
        "allow_duplicate",
    }
)
STATION_KEYS = frozenset(
    {
        "station_code",
        "source",
        "slots",
        "devices",
        "model_ref",
        "calibration_revision",
        "camera_id",
        "needs_recalibration",
        "acceptance",
        "copied_from",
        "requires_calibration",
        "forbidden_zones",
        "calibration",
    }
)
CALIBRATION_KEYS = frozenset(
    {
        "station_code",
        "source",
        "camera_id",
        "revision",
        "slots",
        "source_id",
        "frame_width",
        "frame_height",
        "image_sha256",
        "slot_geometry_hash",
        "calibrated_by",
        "calibrated_at",
    }
)
MATERIAL_KEYS = frozenset({"part_no", "allowed_slots", "allowed_lots", "substitutes"})
DOC_KEYS = frozenset(
    {"schema_version", "mode", "rule_version", "process", "station_profiles"}
)
BRANCH_KEYS = frozenset({"attribute", "equals", "enable_steps"})


def _issue(path: str, reason: str) -> dict[str, str]:
    return {"path": path, "reason": reason}


def _walk_forbidden(node: Any, path: str, issues: list[dict[str, str]]) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            child = f"{path}.{key}" if path else str(key)
            if str(key) in FORBIDDEN_KEYS:
                issues.append(_issue(child, "禁止配置脚本、动态导入或表达式执行"))
            _walk_forbidden(value, child, issues)
    elif isinstance(node, list):
        for index, value in enumerate(node):
            _walk_forbidden(value, f"{path}[{index}]", issues)


def _unknown_keys(
    payload: dict, allowed: frozenset[str], path: str, issues: list[dict[str, str]]
) -> None:
    for key in payload:
        if key not in allowed:
            issues.append(
                _issue(f"{path}.{key}" if path else key, "未知关键字段，拒绝运行")
            )


def _roi_ok(value: object) -> bool:
    if not isinstance(value, list) or len(value) != 4:
        return False
    try:
        x1, y1, x2, y2 = (float(item) for item in value)
    except (TypeError, ValueError):
        return False
    return 0 <= x1 < x2 <= 1 and 0 <= y1 < y2 <= 1


def _positive_int(value: object) -> bool:
    return type(value) is int and value >= 1


def _cycle(steps: dict[str, dict]) -> list[str] | None:
    visiting: set[str] = set()
    visited: set[str] = set()
    stack: list[str] = []

    def dfs(step_id: str) -> list[str] | None:
        visiting.add(step_id)
        stack.append(step_id)
        for dep in steps[step_id].get("depends_on") or []:
            if dep not in steps:
                continue
            if dep in visiting:
                return stack[stack.index(dep) :] + [dep]
            if dep not in visited:
                found = dfs(dep)
                if found:
                    return found
        visiting.remove(step_id)
        stack.pop()
        visited.add(step_id)
        return None

    for step_id in steps:
        if step_id not in visited:
            found = dfs(step_id)
            if found:
                return found
    return None


def _reachable(steps: dict[str, dict]) -> set[str]:
    ready = {
        step_id for step_id, step in steps.items() if not (step.get("depends_on") or [])
    }
    changed = True
    while changed:
        changed = False
        for step_id, step in steps.items():
            if step_id in ready:
                continue
            deps = step.get("depends_on") or []
            if deps and all(dep in ready for dep in deps):
                ready.add(step_id)
                changed = True
    return ready


def _slots_fingerprint(slots: object) -> dict[str, list[float]] | None:
    if not isinstance(slots, dict):
        return None
    packed: dict[str, list[float]] = {}
    for slot_id, roi in slots.items():
        if not _roi_ok(roi):
            return None
        packed[str(slot_id)] = [float(item) for item in roi]
    return packed


def geometry_hash(station: dict) -> str:
    return template_revision(
        {
            "slots": station["slots"],
            "forbidden_zones": station.get("forbidden_zones", {}),
        }
    )


def _station_needs_calibration(station: dict) -> bool:
    return bool(
        station.get("requires_calibration") is True
        or station.get("copied_from")
        or station.get("camera_id")
        or isinstance(station.get("calibration"), dict)
    )


def _calibration_gaps(station: dict, path: str) -> list[dict[str, str]]:
    gaps: list[dict[str, str]] = []
    if not _station_needs_calibration(station):
        return gaps
    record = station.get("calibration")
    if not isinstance(record, dict):
        gaps.append(
            _issue(f"{path}.calibration", "复制或视觉工位缺少可核验的同站标定记录")
        )
        return gaps
    if str(record.get("station_code") or "") != str(station.get("station_code") or ""):
        gaps.append(_issue(f"{path}.calibration.station_code", "标定记录不属于本站"))
    if str(record.get("source") or "") != str(station.get("source") or ""):
        gaps.append(_issue(f"{path}.calibration.source", "标定采集源与当前工位不一致"))
    station_camera = station.get("camera_id")
    record_camera = record.get("camera_id")
    if station_camera and str(record_camera or "") != str(station_camera):
        gaps.append(_issue(f"{path}.calibration.camera_id", "标定相机与当前工位不一致"))
    if not str(record.get("revision") or "").strip():
        gaps.append(_issue(f"{path}.calibration.revision", "缺少标定版本"))
    expected_slots = _slots_fingerprint(station.get("slots"))
    actual_slots = _slots_fingerprint(record.get("slots"))
    if expected_slots is None or actual_slots != expected_slots:
        gaps.append(_issue(f"{path}.calibration.slots", "标定区域与当前工位区域不一致"))
    if (
        "image_sha256" in record
        or "slot_geometry_hash" in record
        or station.get("forbidden_zones")
    ):
        if (
            not expected_slots
            or record.get("slot_geometry_hash") != geometry_hash(station)
            or not station_camera
            or record.get("source_id") != station.get("source")
            or not all(
                type(record.get(k)) is int and record[k] > 0
                for k in ("frame_width", "frame_height")
            )
            or not all(
                isinstance(record.get(k), str) and record[k].strip()
                for k in ("calibrated_by", "calibrated_at", "image_sha256")
            )
            or len(record["image_sha256"]) != 64
            or any(c not in "0123456789abcdef" for c in record["image_sha256"])
            or (
                station.get("calibration_revision")
                and (
                    station["calibration_revision"] != record.get("revision")
                    or record.get("revision")
                    != template_revision(
                        {k: v for k, v in record.items() if k != "revision"}
                    )
                )
            )
        ):
            gaps.append(_issue(f"{path}.calibration", "标定底图或区域摘要失效"))
    return gaps


def validate_workflow(
    document: object, *, draft: bool = False, station_code: str | None = None
) -> dict[str, Any]:
    """校验通用配置。draft=True 时允许保存未就绪草稿并返回缺口。"""
    issues: list[dict[str, str]] = []
    gaps: list[dict[str, str]] = []
    if not isinstance(document, dict):
        raise WorkflowValidationError([_issue("$", "配置必须是对象")])
    _walk_forbidden(document, "", issues)
    _unknown_keys(document, DOC_KEYS, "", issues)
    if document.get("schema_version") != WORKFLOW_SCHEMA:
        issues.append(
            _issue("schema_version", "仅支持 workflow.v1，且不得与旧 SOP 版本号混用")
        )
    if document.get("mode") != "offline_shadow":
        issues.append(_issue("mode", "首批只允许 offline_shadow 旁路模式"))
    process = document.get("process")
    stations = document.get("station_profiles")
    if not isinstance(process, dict):
        issues.append(_issue("process", "缺少工艺模板"))
        process = {}
    else:
        _unknown_keys(process, PROCESS_KEYS, "process", issues)
    if not isinstance(stations, list) or not stations:
        target = gaps if draft else issues
        target.append(_issue("station_profiles", "至少需要一个工位配置"))
        stations = []

    steps_raw = process.get("steps") if isinstance(process, dict) else None
    steps: dict[str, dict] = {}
    if not isinstance(steps_raw, list) or not steps_raw:
        issues.append(_issue("process.steps", "工艺至少包含一个步骤"))
        steps_raw = []
    for index, raw in enumerate(steps_raw):
        path = f"process.steps[{index}]"
        if not isinstance(raw, dict):
            issues.append(_issue(path, "步骤必须是对象"))
            continue
        _unknown_keys(raw, STEP_KEYS, path, issues)
        step_id = raw.get("step_id")
        if not isinstance(step_id, str) or not step_id.strip():
            issues.append(_issue(f"{path}.step_id", "步骤 ID 不能为空"))
            continue
        if step_id in steps:
            issues.append(_issue(f"{path}.step_id", f"步骤 ID 重复: {step_id}"))
            continue
        capability = raw.get("capability")
        version = raw.get("version")
        if (
            not isinstance(capability, str)
            or capability_spec(capability, version if type(version) is int else -1)
            is None
        ):
            issues.append(_issue(f"{path}.capability", "能力缺失或版本不兼容"))
        qty = raw.get("required_qty", 1)
        if "required_qty" in raw and not _positive_int(qty):
            issues.append(_issue(f"{path}.required_qty", "数量必须为正整数"))
        if "stable_frames" in raw and not _positive_int(raw.get("stable_frames")):
            issues.append(_issue(f"{path}.stable_frames", "稳定帧数必须为正整数"))
        spec = capability_spec(
            str(capability or ""), version if type(version) is int else -1
        )
        for param in (spec or {}).get("required_params") or []:
            if raw.get(param) in (None, "", []):
                issues.append(
                    _issue(f"{path}.{param}", f"能力 {capability} 缺少必填参数 {param}")
                )
        depends = raw.get("depends_on", [])
        if depends is None:
            depends = []
        if not isinstance(depends, list) or any(
            not isinstance(item, str) or not item for item in depends
        ):
            issues.append(_issue(f"{path}.depends_on", "依赖必须是步骤 ID 列表"))
            depends = []
        steps[step_id] = {
            **raw,
            "depends_on": list(depends),
            "required_qty": qty if _positive_int(qty) else 1,
        }

    for step_id, step in steps.items():
        for dep in step.get("depends_on") or []:
            if dep not in steps:
                issues.append(
                    _issue(f"process.steps.{step_id}.depends_on", f"依赖不存在: {dep}")
                )
            if dep == step_id:
                issues.append(
                    _issue(f"process.steps.{step_id}.depends_on", "步骤不能依赖自身")
                )
    cycle = _cycle(steps) if steps else None
    if cycle:
        issues.append(_issue("process.steps", "依赖成环: " + " -> ".join(cycle)))
    reachable = _reachable(steps) if steps and not cycle else set()
    for step_id, step in steps.items():
        if step.get("optional") is True:
            continue
        if steps and not cycle and step_id not in reachable:
            issues.append(_issue(f"process.steps.{step_id}", "必做项不可达"))

    materials = process.get("materials") if isinstance(process, dict) else None
    material_map: dict[str, dict] = {}
    if materials is None:
        materials = []
    if not isinstance(materials, list):
        issues.append(_issue("process.materials", "物料清单必须是数组"))
        materials = []
    for index, raw in enumerate(materials):
        path = f"process.materials[{index}]"
        if not isinstance(raw, dict):
            issues.append(_issue(path, "物料必须是对象"))
            continue
        _unknown_keys(raw, MATERIAL_KEYS, path, issues)
        part_no = raw.get("part_no")
        allowed = raw.get("allowed_slots")
        if not isinstance(part_no, str) or not part_no.strip():
            issues.append(_issue(f"{path}.part_no", "物料号不能为空"))
            continue
        if (
            not isinstance(allowed, list)
            or not allowed
            or any(not isinstance(item, str) for item in allowed)
        ):
            issues.append(_issue(f"{path}.allowed_slots", "必须声明允许槽位"))
            continue
        material_map[part_no] = raw

    controlled = process.get("controlled_slots") if isinstance(process, dict) else None
    if controlled is None:
        controlled = []
    if not isinstance(controlled, list) or any(
        not isinstance(item, str) or not item for item in controlled
    ):
        issues.append(_issue("process.controlled_slots", "受控槽位必须是字符串列表"))
        controlled = []

    branches = process.get("branches") if isinstance(process, dict) else None
    if branches is None:
        branches = []
    if not isinstance(branches, list):
        issues.append(_issue("process.branches", "换型分支必须是数组"))
        branches = []
    for index, raw in enumerate(branches):
        path = f"process.branches[{index}]"
        if not isinstance(raw, dict):
            issues.append(_issue(path, "分支必须是对象"))
            continue
        _unknown_keys(raw, BRANCH_KEYS, path, issues)
        enable = raw.get("enable_steps")
        if not isinstance(raw.get("attribute"), str) or not raw.get("attribute"):
            issues.append(_issue(f"{path}.attribute", "分支只能读取已冻结产品属性"))
        if not isinstance(enable, list) or any(item not in steps for item in enable):
            issues.append(_issue(f"{path}.enable_steps", "分支引用了未知步骤"))

    station_codes: set[str] = set()
    for index, raw in enumerate(stations):
        path = f"station_profiles[{index}]"
        if not isinstance(raw, dict):
            issues.append(_issue(path, "工位配置必须是对象"))
            continue
        _unknown_keys(raw, STATION_KEYS, path, issues)
        zones = raw.get("forbidden_zones", {})
        if not isinstance(zones, dict) or not all(
            _roi_ok(roi) for roi in zones.values()
        ):
            issues.append(_issue(f"{path}.forbidden_zones", "禁止区坐标无效"))
        code = raw.get("station_code")
        if not isinstance(code, str) or not code.strip():
            issues.append(_issue(f"{path}.station_code", "工位编码不能为空"))
            continue
        source_id = raw.get("source")
        if not isinstance(source_id, str) or not source_id.strip():
            target = gaps if draft else issues
            target.append(_issue(f"{path}.source", "工位必须绑定采集源"))
        if code in station_codes:
            issues.append(_issue(f"{path}.station_code", f"工位编码重复: {code}"))
        station_codes.add(code)
        slots = raw.get("slots")
        if not isinstance(slots, dict) or not slots:
            target = gaps if draft else issues
            target.append(_issue(f"{path}.slots", "工位必须绑定逻辑槽位到区域"))
            slots = {}
        for slot_id, roi in slots.items():
            if not _roi_ok(roi):
                issues.append(
                    _issue(
                        f"{path}.slots.{slot_id}",
                        "区域必须是 0~1 归一化且 x2/y2 大于 x1/y1",
                    )
                )
        for slot_id in controlled:
            if slot_id not in slots:
                target = gaps if draft else issues
                target.append(
                    _issue(f"{path}.slots.{slot_id}", "受控槽位未绑定本站区域")
                )
        if raw.get("needs_recalibration") is True:
            target = gaps if draft else issues
            target.append(
                _issue(f"{path}.needs_recalibration", "复制工位须重新标定后才能就绪")
            )
        target = gaps if draft else issues
        target.extend(_calibration_gaps(raw, path))
        calibration = raw.get("calibration")
        if isinstance(calibration, dict):
            _unknown_keys(calibration, CALIBRATION_KEYS, f"{path}.calibration", issues)
        devices = raw.get("devices") if isinstance(raw.get("devices"), dict) else {}
        for step_id, step in steps.items():
            spec = capability_spec(
                str(step.get("capability") or ""), int(step.get("version") or 0) or 0
            )
            slot_id = step.get("slot_id")
            source_slot = step.get("source_slot")
            if slot_id and slot_id not in slots:
                target = gaps if draft else issues
                target.append(
                    _issue(
                        f"process.steps.{step_id}.slot_id",
                        f"工位 {code} 未绑定槽位 {slot_id}",
                    )
                )
            if source_slot and source_slot not in slots:
                target = gaps if draft else issues
                target.append(
                    _issue(
                        f"process.steps.{step_id}.source_slot",
                        f"工位 {code} 未绑定来源槽位 {source_slot}",
                    )
                )
            part_no = step.get("part_no")
            if part_no and material_map:
                allowed = material_map.get(str(part_no), {}).get("allowed_slots") or []
                if slot_id and allowed and slot_id not in allowed:
                    issues.append(
                        _issue(
                            f"process.steps.{step_id}.slot_id",
                            f"物料 {part_no} 与槽位 {slot_id} 不匹配",
                        )
                    )
            for needed in (spec or {}).get("devices") or []:
                if needed not in devices:
                    target = gaps if draft else issues
                    target.append(
                        _issue(
                            f"{path}.devices.{needed}",
                            f"步骤 {step_id} 需要设备 {needed}",
                        )
                    )
            for required_slot in step.get("require_current_slots") or []:
                if required_slot not in slots:
                    target = gaps if draft else issues
                    target.append(
                        _issue(
                            f"process.steps.{step_id}.require_current_slots",
                            f"检查点引用未知槽位 {required_slot}",
                        )
                    )

    if issues:
        raise WorkflowValidationError(issues)
    scoped = gaps
    if station_code:
        index = next(
            (
                idx
                for idx, item in enumerate(stations)
                if isinstance(item, dict) and item.get("station_code") == station_code
            ),
            None,
        )
        prefix = f"station_profiles[{index}]" if index is not None else None
        scoped = []
        for item in gaps:
            path = str(item.get("path") or "")
            reason = str(item.get("reason") or "")
            if prefix and (
                path == prefix
                or path.startswith(prefix + ".")
                or path.startswith(prefix + "[")
            ):
                scoped.append(item)
            elif path.startswith("station_profiles["):
                continue
            elif f"工位 {station_code}" in reason:
                scoped.append(item)
            elif "工位 " not in reason:
                scoped.append(item)
    ready = not scoped
    if not draft and not ready:
        raise WorkflowValidationError(scoped)
    return {
        "ready": ready,
        "gaps": scoped if station_code else gaps,
        "all_gaps": gaps,
        "document": deepcopy(document),
        "rule_version": str(document.get("rule_version") or RULE_VERSION),
    }


def compile_station(
    document: dict, station_code: str, *, draft: bool = False
) -> dict[str, Any]:
    """把工艺逻辑位置编译到指定工位的不可变运行快照。"""
    checked = validate_workflow(document, draft=True, station_code=station_code)
    if not checked["ready"] and not draft:
        raise WorkflowValidationError(checked["gaps"])
    stations = {
        item["station_code"]: item
        for item in document.get("station_profiles") or []
        if isinstance(item, dict) and item.get("station_code")
    }
    if station_code not in stations:
        raise WorkflowValidationError(
            [_issue("station_code", f"未找到工位配置: {station_code}")]
        )
    station = deepcopy(stations[station_code])
    snapshot = {
        "schema_version": WORKFLOW_SCHEMA,
        "mode": "offline_shadow",
        "rule_version": checked["rule_version"],
        "process": deepcopy(document["process"]),
        "station": station,
        "release_allowed": False,
        "ready": checked["ready"],
        "gaps": list(checked["gaps"]),
    }
    snapshot["config_revision"] = template_revision(
        {key: value for key, value in snapshot.items() if key != "config_revision"}
    )
    return snapshot
