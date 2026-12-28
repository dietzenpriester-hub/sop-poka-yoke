"""单件旁路判定：依赖图、实例计数、失效传播与检查点结论。"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from shared.workflow.compat import WORKFLOW_SCHEMA
from shared.workflow.devices import judge_fasten
from shared.workflow.events import ingest_events, order_events
from shared.workflow.geometry import locate_slot
from shared.workflow.schema import compile_station

STEP_WAITING = "waiting"
STEP_READY = "ready"
STEP_PASSED = "passed"
STEP_INVALID = "invalidated"
STEP_NG = "ng"
STEP_REVIEW = "review"
PLACE_LIKE = {"place", "transfer", "presence", "count"}


def _reason(code: str, message: str, **extra: Any) -> dict[str, Any]:
    payload = {"code": code, "message": message}
    payload.update(extra)
    return payload


class WorkflowRun:
    """一件产品在一个工位快照上的旁路执行。结果永不放行。"""

    def __init__(self, snapshot: dict, identity: dict) -> None:
        if snapshot.get("schema_version") != WORKFLOW_SCHEMA:
            raise ValueError("只能在 workflow.v1 快照上启动旁路运行")
        if (
            snapshot.get("mode") != "offline_shadow"
            or snapshot.get("release_allowed") is not False
        ):
            raise ValueError("旁路运行必须保持 offline_shadow 且禁止放行")
        self.snapshot = deepcopy(snapshot)
        self.identity = deepcopy(identity)
        self.process = self.snapshot["process"]
        self.station = self.snapshot["station"]
        self.slots: dict[str, list[float]] = dict(self.station.get("slots") or {})
        self.steps = {
            step["step_id"]: deepcopy(step) for step in self.process.get("steps") or []
        }
        self.materials = {
            item["part_no"]: item
            for item in self.process.get("materials") or []
            if isinstance(item, dict)
        }
        self.controlled = list(self.process.get("controlled_slots") or list(self.slots))
        self.step_state = {step_id: STEP_WAITING for step_id in self.steps}
        self.step_evidence: dict[str, list[dict]] = {
            step_id: [] for step_id in self.steps
        }
        self.step_instances: dict[str, list[str]] = {
            step_id: [] for step_id in self.steps
        }
        self.invalidations: list[dict] = []
        self.failures: list[dict] = []
        self.reviews: list[dict] = []
        self.undecided: list[dict] = []
        self.timeline: list[dict] = []
        self.tracks: dict[str, dict] = {}
        self.used_instances: dict[str, str] = {}
        self.retain_slots = {
            slot_id
            for step in self.steps.values()
            for slot_id in (step.get("require_current_slots") or [])
        }
        self.counted_events: set[str] = set()
        self.checkpoint_seen = False
        self.ended = False
        self.positive_blocked = False
        self.started = False
        self.branch_blocked = False
        self.rework_blocked = False
        self.fasten_receipts: list[dict] = []
        self.scan_codes: list[str] = []
        self._apply_branches()
        self._refresh_ready()

    def _apply_branches(self) -> None:
        branches = self.process.get("branches") or []
        if not branches:
            return
        frozen = self.identity.get("product_attrs")
        if not isinstance(frozen, dict):
            self.branch_blocked = True
            self.reviews.append(
                _reason(
                    "branch_basis_missing", "换型分支缺少已冻结产品属性，不得默认跳过"
                )
            )
            return
        enabled: set[str] = set()
        matched = False
        for branch in branches:
            attribute = branch.get("attribute")
            if attribute not in frozen:
                self.branch_blocked = True
                self.reviews.append(
                    _reason(
                        "branch_basis_missing",
                        f"缺少冻结属性 {attribute}，不得默认跳过",
                    )
                )
                return
            if frozen.get(attribute) == branch.get("equals"):
                matched = True
                enabled.update(branch.get("enable_steps") or [])
        if not matched:
            self.branch_blocked = True
            self.reviews.append(
                _reason("branch_unmatched", "冻结属性未命中任何分支，不得默认跳过")
            )
            return
        for step_id in list(self.steps):
            if step_id not in enabled:
                self.steps[step_id]["optional"] = True

    def _deps_satisfied(self, step: dict) -> bool:
        return all(
            self.step_state.get(dep) == STEP_PASSED
            for dep in step.get("depends_on") or []
        )

    def _refresh_ready(self) -> None:
        for step_id, step in self.steps.items():
            if self.step_state[step_id] in {
                STEP_PASSED,
                STEP_NG,
                STEP_INVALID,
                STEP_REVIEW,
            }:
                continue
            self.step_state[step_id] = (
                STEP_READY if self._deps_satisfied(step) else STEP_WAITING
            )

    def _accepted_parts(self, part_no: str | None) -> set[str]:
        if not part_no:
            return set()
        accepted = {str(part_no)}
        material = self.materials.get(str(part_no)) or {}
        accepted.update(str(item) for item in material.get("substitutes") or [] if item)
        return accepted

    def _allowed_slots(self, part_no: str | None) -> list[str]:
        if not part_no:
            return []
        allowed: list[str] = []
        for material in self.materials.values():
            names = {str(material.get("part_no"))}
            names.update(
                str(item) for item in material.get("substitutes") or [] if item
            )
            if str(part_no) in names:
                allowed.extend(material.get("allowed_slots") or [])
        if not allowed:
            allowed.extend(
                (self.materials.get(str(part_no)) or {}).get("allowed_slots") or []
            )
        return allowed

    def _followup_slot_pending(self, track: dict, previous_slot: str) -> bool:
        part_no = track.get("part_no")
        for step_id, step in self.steps.items():
            if step.get("capability") not in PLACE_LIKE:
                continue
            if self.step_state.get(step_id) in {STEP_PASSED, STEP_INVALID, STEP_NG}:
                continue
            slot_id = step.get("slot_id")
            if not slot_id or slot_id == previous_slot:
                continue
            accepted = self._accepted_parts(step.get("part_no"))
            if not accepted or part_no in accepted:
                return True
        return False

    def _lot_issue(self, part_no: str | None, lot: object) -> str | None:
        if not part_no:
            return None
        material = self.materials.get(str(part_no))
        if material is None:
            for item in self.materials.values():
                if str(part_no) in {str(sub) for sub in item.get("substitutes") or []}:
                    material = item
                    break
        allowed = list((material or {}).get("allowed_lots") or [])
        if not allowed:
            return None
        if lot in (None, ""):
            return "missing"
        if str(lot) not in {str(item) for item in allowed}:
            return "mismatch"
        return None

    def _mark_ng(
        self, step_id: str | None, code: str, message: str, **extra: Any
    ) -> None:
        if (
            step_id
            and step_id in self.step_state
            and self.step_state[step_id] not in {STEP_PASSED, STEP_INVALID}
        ):
            self.step_state[step_id] = STEP_NG
        self.failures.append(_reason(code, message, step_id=step_id, **extra))

    def _mark_review(self, code: str, message: str, **extra: Any) -> None:
        self.reviews.append(_reason(code, message, **extra))

    def _invalidate(self, step_id: str, reason: str, event_id: str) -> None:
        if step_id not in self.step_state:
            return
        previous = self.step_state[step_id]
        if previous == STEP_INVALID:
            return
        self.step_state[step_id] = STEP_INVALID
        self.rework_blocked = True
        record = {
            "step_id": step_id,
            "from": previous,
            "reason": reason,
            "event_id": event_id,
        }
        self.invalidations.append(record)
        self.timeline.append({"kind": "invalidate", **record})
        if self.process.get("invalidate_dependents_on_removal", True):
            for other_id, step in self.steps.items():
                if step_id in (step.get("depends_on") or []) and self.step_state[
                    other_id
                ] in {STEP_PASSED, STEP_READY, STEP_WAITING}:
                    if self.step_state[other_id] == STEP_PASSED:
                        self._invalidate(
                            other_id, f"前置步骤 {step_id} 已失效", event_id
                        )
        for instance_id, owner in list(self.used_instances.items()):
            if owner == step_id:
                self.used_instances.pop(instance_id, None)
        self.step_instances[step_id] = []

    def _track(self, instance_id: str) -> dict:
        track = self.tracks.get(instance_id)
        if track is None:
            track = {
                "instance_id": instance_id,
                "part_no": None,
                "lot": None,
                "identity": "unknown",
                "outside": {slot_id: False for slot_id in self.slots},
                "stable": {slot_id: 0 for slot_id in self.slots},
                "departed": {slot_id: False for slot_id in self.slots},
                "seen_in": {slot_id: False for slot_id in self.slots},
                "last_slot": None,
                "last_visible_at": None,
                "occluded": False,
                "visible": False,
                "confirmed_slots": set(),
            }
            self.tracks[instance_id] = track
        return track

    def _observe(self, event: dict) -> None:
        instances = event.get("instances")
        if not isinstance(instances, list):
            self._mark_review(
                "observe_invalid",
                "观察事件缺少实例列表",
                event_id=event.get("event_id"),
            )
            return
        visible_ids = set()
        occupancy: dict[str, list[str]] = {slot_id: [] for slot_id in self.slots}
        unknown_in_control = False
        occluded_slots: set[str] = set()
        for raw in instances:
            if not isinstance(raw, dict) or not raw.get("instance_id"):
                self._mark_review(
                    "instance_invalid",
                    "观察实例缺少 instance_id",
                    event_id=event.get("event_id"),
                )
                continue
            instance_id = str(raw["instance_id"])
            visible_ids.add(instance_id)
            track = self._track(instance_id)
            part_no = raw.get("part_no")
            identity_state = str(
                raw.get("identity") or ("confirmed" if part_no else "unknown")
            )
            if part_no:
                track["part_no"] = str(part_no)
            if "lot" in raw:
                track["lot"] = raw.get("lot")
            track["identity"] = identity_state
            occluded = raw.get("occluded") is True
            visible = raw.get("visible") is not False and not occluded
            track["occluded"] = occluded
            track["visible"] = visible
            if visible:
                track["last_visible_at"] = event.get("captured_at")
            slot_id = locate_slot(raw.get("center"), self.slots) if visible else None
            if occluded:
                if track["last_slot"]:
                    occluded_slots.add(track["last_slot"])
                continue
            if not visible:
                continue
            for known in self.slots:
                if slot_id != known:
                    track["outside"][known] = True
                    track["stable"][known] = 0
                    if track["seen_in"][known]:
                        track["departed"][known] = True
            if slot_id:
                track["seen_in"][slot_id] = True
                track["stable"][slot_id] = track["stable"].get(slot_id, 0) + 1
                occupancy[slot_id].append(instance_id)
                if identity_state != "confirmed" or not track["part_no"]:
                    unknown_in_control = True
            previous_slot = track["last_slot"]
            if (
                previous_slot
                and previous_slot != slot_id
                and previous_slot in track["confirmed_slots"]
            ):
                if not self._followup_slot_pending(track, previous_slot):
                    owner = self.used_instances.get(instance_id)
                    if owner:
                        self._invalidate(
                            owner, "已装物料被取出或换位", str(event.get("event_id"))
                        )
                track["confirmed_slots"].discard(previous_slot)
            track["last_slot"] = slot_id

        for instance_id, track in self.tracks.items():
            if instance_id in visible_ids:
                continue
            if track.get("occluded"):
                continue
            previous_slot = track.get("last_slot")
            if (
                previous_slot
                and previous_slot in track["confirmed_slots"]
                and track.get("visible")
            ):
                if not self._followup_slot_pending(track, previous_slot):
                    owner = self.used_instances.get(instance_id)
                    if owner:
                        self._invalidate(
                            owner,
                            "已装物料离开视野且目标槽可见为空",
                            str(event.get("event_id")),
                        )

        self._evaluate_place_like(event, occupancy)
        self._evaluate_pick(event)
        if unknown_in_control:
            self._mark_review(
                "identity_unknown",
                "受控区出现无法确认身份的相似物料",
                event_id=event.get("event_id"),
            )
        self.timeline.append(
            {
                "kind": "observe",
                "event_id": event.get("event_id"),
                "captured_at": event.get("captured_at"),
                "occupancy": occupancy,
                "occluded_slots": sorted(occluded_slots),
            }
        )

    def _evaluate_pick(self, event: dict) -> None:
        for step_id, step in self.steps.items():
            if (
                step.get("capability") != "pick"
                or self.step_state[step_id] != STEP_READY
            ):
                continue
            source = step.get("source_slot") or step.get("slot_id")
            accepted = self._accepted_parts(step.get("part_no"))
            for track in self.tracks.values():
                if accepted and track.get("part_no") not in accepted:
                    continue
                if track.get("identity") != "confirmed":
                    continue
                if not source or not track["seen_in"].get(source):
                    continue
                if (
                    track["departed"].get(source)
                    and track["stable"].get(source, 0) == 0
                ):
                    if track.get("last_slot") != source:
                        self._confirm_instances(
                            step_id, [track], event, "departed_source"
                        )
                        break

    def _record_evidence(
        self, step_id: str, track: dict, event: dict, fact: str
    ) -> None:
        slot_id = self.steps[step_id].get("slot_id")
        if slot_id and self.steps[step_id].get("capability") in PLACE_LIKE:
            track["confirmed_slots"].add(slot_id)
        evidence = {
            "step_id": step_id,
            "fact": fact,
            "instance_id": track["instance_id"],
            "part_no": track.get("part_no"),
            "lot": track.get("lot"),
            "slot_id": slot_id,
            "event_id": event.get("event_id"),
            "captured_at": event.get("captured_at"),
        }
        self.step_evidence[step_id].append(evidence)
        self.timeline.append({"kind": "step_evidence", **evidence})

    def _confirm_instances(
        self, step_id: str, tracks: list[dict], event: dict, fact: str
    ) -> None:
        if self.rework_blocked or self.step_state.get(step_id) == STEP_INVALID:
            return
        qty = int(self.steps[step_id].get("required_qty") or 1)
        current_slot = self.steps[step_id].get("slot_id")
        for track in tracks:
            instance_id = track["instance_id"]
            owner = self.used_instances.get(instance_id)
            owner_slot = self.steps.get(owner or "", {}).get("slot_id")
            if (
                owner
                and owner != step_id
                and owner_slot
                and track.get("last_slot") == owner_slot
            ):
                self._mark_ng(
                    step_id,
                    "instance_reused",
                    "同一个实例不能同时填满两处要求",
                    instance_id=instance_id,
                )
                return
            if instance_id in self.step_instances[step_id]:
                continue
            lot_issue = self._lot_issue(track.get("part_no"), track.get("lot"))
            if lot_issue == "missing":
                self._mark_review(
                    "lot_missing",
                    "工艺要求批次但观察未提供批次",
                    instance_id=instance_id,
                )
                return
            if lot_issue == "mismatch":
                self._mark_ng(
                    step_id,
                    "lot_mismatch",
                    "物料批次不在工艺允许范围",
                    instance_id=instance_id,
                    lot=track.get("lot"),
                )
                return
            self.step_instances[step_id].append(instance_id)
            self.used_instances[instance_id] = step_id
            self._record_evidence(step_id, track, event, fact)
        if (
            len(self.step_instances[step_id]) >= qty
            and self.step_state[step_id] != STEP_PASSED
        ):
            self.step_state[step_id] = STEP_PASSED
            self.timeline.append(
                {
                    "kind": "step_passed",
                    "step_id": step_id,
                    "fact": fact,
                    "slot_id": current_slot,
                    "event_id": event.get("event_id"),
                    "captured_at": event.get("captured_at"),
                    "instances": list(self.step_instances[step_id]),
                }
            )
            self._refresh_ready()

    def _evaluate_place_like(
        self, event: dict, occupancy: dict[str, list[str]]
    ) -> None:
        ready_ids = [
            step_id
            for step_id, step in self.steps.items()
            if step.get("capability") in PLACE_LIKE
            and self.step_state[step_id] in {STEP_READY, STEP_WAITING}
        ]
        for step_id in ready_ids:
            step = self.steps[step_id]
            capability = step.get("capability")
            slot_id = step.get("slot_id")
            accepted = self._accepted_parts(step.get("part_no"))
            stable_needed = int(step.get("stable_frames") or 3)
            if not slot_id:
                continue
            matched: list[dict] = []
            for instance_id in occupancy.get(slot_id) or []:
                track = self.tracks[instance_id]
                if track.get("identity") != "confirmed" or not track.get("part_no"):
                    continue
                if accepted and track.get("part_no") not in accepted:
                    allowed = self._allowed_slots(str(track.get("part_no")))
                    if slot_id not in allowed:
                        self._mark_ng(
                            step_id,
                            "slot_mismatch",
                            f"槽位 {slot_id} 检测到物料 {track.get('part_no')}，与工艺不符",
                            slot_id=slot_id,
                            part_no=track.get("part_no"),
                            instance_id=instance_id,
                        )
                    continue
                if capability in {"place", "transfer"} and not track["outside"].get(
                    slot_id
                ):
                    continue
                if capability == "transfer":
                    source = step.get("source_slot")
                    if (
                        source
                        and not track["departed"].get(source)
                        and not track["seen_in"].get(source)
                    ):
                        continue
                if track["stable"].get(slot_id, 0) >= stable_needed:
                    matched.append(track)
            if (
                self.step_state[step_id] == STEP_WAITING
                and matched
                and capability in {"place", "transfer"}
            ):
                self._mark_ng(
                    step_id,
                    "sequence_violation",
                    "前置条件未完成时后续动作不得记成功，后补不能追认",
                    event_id=event.get("event_id"),
                )
                continue
            if self.step_state[step_id] != STEP_READY:
                continue
            unique = []
            seen_ids = set()
            for track in matched:
                if track["instance_id"] in seen_ids:
                    continue
                seen_ids.add(track["instance_id"])
                unique.append(track)
            if unique:
                self._confirm_instances(step_id, unique, event, "placed_in_slot")

        self._check_wrong_slot_parts(event, occupancy)

    def _check_wrong_slot_parts(
        self, event: dict, occupancy: dict[str, list[str]]
    ) -> None:
        for slot_id, instance_ids in occupancy.items():
            for instance_id in instance_ids:
                track = self.tracks[instance_id]
                part_no = track.get("part_no")
                if track.get("identity") != "confirmed" or not part_no:
                    continue
                allowed = self._allowed_slots(str(part_no))
                if (
                    allowed
                    and slot_id not in allowed
                    and track["stable"].get(slot_id, 0) >= 3
                ):
                    self._mark_ng(
                        None,
                        "slot_mismatch",
                        f"物料 {part_no} 进入不允许的槽位 {slot_id}",
                        slot_id=slot_id,
                        part_no=part_no,
                        instance_id=instance_id,
                        event_id=event.get("event_id"),
                    )

    def _slot_requirements(self) -> dict[str, dict[str, Any]]:
        required: dict[str, dict[str, Any]] = {}
        for step in self.steps.values():
            if step.get("capability") not in PLACE_LIKE or not step.get("slot_id"):
                continue
            slot_id = str(step["slot_id"])
            item = required.setdefault(slot_id, {"parts": set(), "qty": 0})
            item["parts"].update(self._accepted_parts(step.get("part_no")))
            item["qty"] += int(step.get("required_qty") or 1)
        return required

    def _checkpoint(self, event: dict) -> None:
        self.checkpoint_seen = True
        inspect_steps = [
            step_id
            for step_id, step in self.steps.items()
            if step.get("capability") == "inspect"
        ]
        checkpoint_id = event.get("checkpoint_id")
        if checkpoint_id:
            targets = [step_id for step_id in inspect_steps if step_id == checkpoint_id]
            if not targets:
                self._mark_review(
                    "checkpoint_unknown",
                    "检查点未对应独立 inspect 步骤",
                    event_id=event.get("event_id"),
                )
                targets = []
        elif len(inspect_steps) == 1:
            targets = list(inspect_steps)
        else:
            self._mark_review(
                "checkpoint_unspecified",
                "存在多个检查点时必须提供 checkpoint_id",
                event_id=event.get("event_id"),
            )
            targets = []

        occupancy: dict[str, list[dict]] = {slot_id: [] for slot_id in self.controlled}
        unknown = False
        occluded = False
        for track in self.tracks.values():
            if track.get("occluded"):
                occluded = True
                continue
            slot_id = track.get("last_slot")
            if slot_id in occupancy and track.get("visible"):
                occupancy[slot_id].append(track)
                if track.get("identity") != "confirmed" or not track.get("part_no"):
                    unknown = True
        if event.get("tracking_lost") is True:
            self._mark_review(
                "track_lost",
                "产品跟踪中断，检查点不能确认",
                event_id=event.get("event_id"),
            )
        if event.get("occluded") is True or occluded:
            self._mark_review(
                "occluded",
                "合盒前关键位置被遮挡，不能把遮挡当作已移除或漏装",
                event_id=event.get("event_id"),
            )
        if unknown:
            self._mark_review(
                "identity_unknown",
                "必要的物料身份不能确认",
                event_id=event.get("event_id"),
            )

        requirements = self._slot_requirements()
        check_slots = set(self.retain_slots) if self.retain_slots else set(requirements)
        for slot_id in self.controlled:
            holders = occupancy.get(slot_id) or []
            confirmed = [
                item for item in holders if item.get("identity") == "confirmed"
            ]
            requirement = requirements.get(slot_id) if slot_id in check_slots else None
            if requirement:
                matching = [
                    item
                    for item in confirmed
                    if item.get("part_no") in requirement["parts"]
                ]
                wrong = [
                    item
                    for item in confirmed
                    if item.get("part_no") not in requirement["parts"]
                ]
                if wrong:
                    self._mark_ng(
                        None, "mix", f"槽位 {slot_id} 出现错料", slot_id=slot_id
                    )
                if len(matching) > requirement["qty"] or (
                    len(confirmed) > requirement["qty"]
                    and self.process.get("forbid_extra_parts", True)
                ):
                    self._mark_ng(
                        None, "over_qty", f"槽位 {slot_id} 物料超量", slot_id=slot_id
                    )
                if len(matching) < requirement["qty"] and not occluded and not unknown:
                    self._mark_ng(
                        None,
                        "missing",
                        f"检查点确认槽位 {slot_id} 缺少规定数量物料",
                        slot_id=slot_id,
                    )
            elif confirmed and self.process.get("forbid_extra_parts", True):
                self._mark_ng(
                    None, "extra", f"受控槽位 {slot_id} 出现多余物料", slot_id=slot_id
                )

        allowed_parts = set()
        for step in self.steps.values():
            allowed_parts.update(self._accepted_parts(step.get("part_no")))
        for track in self.tracks.values():
            if (
                not track.get("visible")
                or track.get("occluded")
                or track.get("last_slot") not in self.controlled
            ):
                continue
            part_no = track.get("part_no")
            if (
                part_no
                and allowed_parts
                and part_no not in allowed_parts
                and self.process.get("forbid_extra_parts", True)
            ):
                self._mark_ng(
                    None,
                    "mix",
                    f"受控区混入物料 {part_no}",
                    part_no=part_no,
                    slot_id=track.get("last_slot"),
                )
            lot_issue = self._lot_issue(part_no, track.get("lot"))
            if lot_issue == "mismatch":
                self._mark_ng(
                    None,
                    "lot_mismatch",
                    "物料批次不在工艺允许范围",
                    part_no=part_no,
                    lot=track.get("lot"),
                )
            elif lot_issue == "missing":
                self._mark_review(
                    "lot_missing", "工艺要求批次但检查点未见批次", part_no=part_no
                )

        for step_id in targets:
            step = self.steps[step_id]
            if not self._deps_satisfied(step):
                missing_deps = [
                    dep
                    for dep in step.get("depends_on") or []
                    if self.step_state.get(dep) != STEP_PASSED
                ]
                if missing_deps:
                    self._mark_ng(
                        step_id,
                        "checkpoint_precondition",
                        "检查点前置步骤当前无效",
                        missing=missing_deps,
                    )
            require_slots = step.get("require_current_slots") or []
            for slot_id in require_slots:
                holders = occupancy.get(slot_id) or []
                if not holders and not occluded and not unknown:
                    self._mark_ng(
                        step_id,
                        "missing",
                        f"检查点要求槽位 {slot_id} 当前有效",
                        slot_id=slot_id,
                    )
            if (
                self.step_state[step_id] == STEP_READY
                and not self.failures
                and not self.reviews
            ):
                self.step_state[step_id] = STEP_PASSED
                self.timeline.append(
                    {
                        "kind": "step_passed",
                        "step_id": step_id,
                        "fact": "checkpoint_clear",
                        "event_id": event.get("event_id"),
                        "captured_at": event.get("captured_at"),
                    }
                )
        self.timeline.append(
            {
                "kind": "checkpoint",
                "event_id": event.get("event_id"),
                "checkpoint_id": checkpoint_id,
            }
        )
        self._refresh_ready()

    def _scan(self, event: dict) -> None:
        scan_steps = [
            step_id
            for step_id, step in self.steps.items()
            if step.get("capability") == "scan"
        ]
        if not scan_steps:
            self._mark_review(
                "capability_unused",
                "本事件类型需对应能力步骤消费",
                event_id=event.get("event_id"),
            )
            return
        if event.get("trusted") is not True:
            self._mark_review(
                "untrusted_scan", "读码来源不可信", event_id=event.get("event_id")
            )
            return
        code = event.get("code")
        expected = self.identity.get("work_order_sn")
        if not isinstance(code, str) or not code:
            self._mark_review(
                "scan_empty", "读码结果为空", event_id=event.get("event_id")
            )
            return
        if expected and code != expected:
            self._mark_ng(
                scan_steps[0], "scan_mismatch", "实读码与本件预期 SN 不符", scanned=code
            )
            return
        if code in self.scan_codes:
            self._mark_ng(
                scan_steps[0], "scan_duplicate", "同一 SN 重复读码", scanned=code
            )
            return
        self.scan_codes.append(code)
        for step_id in scan_steps:
            if self.step_state[step_id] == STEP_READY:
                self.step_state[step_id] = STEP_PASSED
                self.step_evidence[step_id].append(
                    {
                        "step_id": step_id,
                        "fact": "code_read",
                        "code": code,
                        "event_id": event.get("event_id"),
                        "captured_at": event.get("captured_at"),
                    }
                )
                self.timeline.append(
                    {"kind": "step_passed", "step_id": step_id, "fact": "code_read"}
                )
                break
        self._refresh_ready()

    def _bind(self, event: dict) -> None:
        bind_steps = [
            step_id
            for step_id, step in self.steps.items()
            if step.get("capability") == "bind"
        ]
        if not bind_steps:
            self._mark_review(
                "capability_unused",
                "本事件类型需对应能力步骤消费",
                event_id=event.get("event_id"),
            )
            return
        expected = self.identity.get("work_order_sn")
        sn = event.get("work_order_sn") or event.get("code")
        if event.get("result") == "FAILED":
            self._mark_ng(bind_steps[0], "bind_failed", "绑定回执明确失败")
            return
        if not self.scan_codes:
            self._mark_review(
                "receipt_missing", "绑定前缺少可信读码", event_id=event.get("event_id")
            )
            return
        if expected and sn != expected:
            self._mark_ng(bind_steps[0], "bind_mismatch", "绑定回执 SN 与本件不符")
            return
        if event.get("result") != "SUCCESS":
            self._mark_review(
                "receipt_missing", "缺少成功绑定回执", event_id=event.get("event_id")
            )
            return
        for step_id in bind_steps:
            if self.step_state[step_id] == STEP_READY:
                self.step_state[step_id] = STEP_PASSED
                self.step_evidence[step_id].append(
                    {
                        "step_id": step_id,
                        "fact": "bound",
                        "event_id": event.get("event_id"),
                        "captured_at": event.get("captured_at"),
                    }
                )
                self.timeline.append(
                    {"kind": "step_passed", "step_id": step_id, "fact": "bound"}
                )
        self._refresh_ready()

    def _fasten(self, event: dict) -> None:
        fasten_steps = [
            step_id
            for step_id, step in self.steps.items()
            if step.get("capability") == "fasten"
        ]
        if not fasten_steps:
            self._mark_review(
                "capability_unused",
                "本事件类型需对应能力步骤消费",
                event_id=event.get("event_id"),
            )
            return
        receipt = {
            "receipt_id": event.get("receipt_id") or event.get("event_id"),
            "run_id": event.get("run_id"),
            "hole_id": event.get("hole_id"),
            "program": event.get("program"),
            "result": event.get("result"),
        }
        self.fasten_receipts.append(receipt)
        holes = [
            str(self.steps[step_id].get("hole_id") or step_id)
            for step_id in fasten_steps
        ]
        programs = {
            str(self.steps[step_id].get("program") or "") for step_id in fasten_steps
        }
        program = (
            next(iter(programs))
            if len(programs) == 1
            else str(event.get("program") or "")
        )
        judged = judge_fasten(
            self.fasten_receipts,
            run_id=str(self.identity.get("run_id") or ""),
            holes=holes,
            program=program,
        )
        if any(
            "重复" in item or "程序不符" in item or "工具 NG" in item
            for item in judged["failures"]
            if "漏孔" not in item
        ):
            for item in judged["failures"]:
                if "漏孔" not in item:
                    self._mark_ng(None, "fasten_conflict", item)
        for step_id in fasten_steps:
            hole = str(self.steps[step_id].get("hole_id") or step_id)
            matched = [
                item
                for item in self.fasten_receipts
                if item.get("hole_id") == hole
                and item.get("result") == "OK"
                and item.get("run_id") == self.identity.get("run_id")
            ]
            if (
                matched
                and self.step_state[step_id] == STEP_READY
                and not any("重复锁付" in item for item in judged["failures"])
            ):
                self.step_state[step_id] = STEP_PASSED
                self.step_evidence[step_id].append(
                    {
                        "step_id": step_id,
                        "fact": "fastened",
                        "hole_id": hole,
                        "event_id": event.get("event_id"),
                        "captured_at": event.get("captured_at"),
                    }
                )
        self._refresh_ready()

    def apply(self, event: dict) -> None:
        kind = event.get("kind")
        if kind == "observe":
            self._observe(event)
        elif kind == "checkpoint":
            self._checkpoint(event)
        elif kind == "stream_gap":
            self.positive_blocked = True
            self._mark_review(
                "stream_gap", "采集断流，连续性未核清", event_id=event.get("event_id")
            )
        elif kind == "restart":
            if event.get("continuity_proven") is not True:
                self.positive_blocked = True
                self._mark_review(
                    "restart_unproven",
                    "程序重启后无法证明连续性，停止正向确认",
                    event_id=event.get("event_id"),
                )
        elif kind == "end":
            self.ended = True
        elif kind == "scan":
            self._scan(event)
        elif kind == "bind":
            self._bind(event)
        elif kind == "device_result":
            self._fasten(event)
        self._refresh_ready()

    def conclude(self) -> dict[str, Any]:
        required = [
            step_id
            for step_id, step in self.steps.items()
            if step.get("optional") is not True
        ]
        unfinished = [
            step_id
            for step_id in required
            if self.step_state[step_id] not in {STEP_PASSED}
        ]
        if not self.checkpoint_seen:
            self.undecided.append(_reason("no_checkpoint", "录像提前结束且未到检查点"))
        if self.positive_blocked and not self.failures:
            self._mark_review("positive_blocked", "连续性或时钟未核清，不得正向确认")
        if self.rework_blocked and not self.failures:
            self._mark_review(
                "rework_required", "本件已发生取出或换位，须另建关联运行重新取证"
            )
        if unfinished and self.checkpoint_seen and not self.reviews:
            for step_id in unfinished:
                if self.step_state[step_id] not in {STEP_NG, STEP_INVALID}:
                    self._mark_ng(
                        step_id, "incomplete", f"检查点时步骤 {step_id} 未完成"
                    )
        if self.failures:
            result = "NG"
        elif self.reviews:
            result = "REVIEW"
        elif not self.checkpoint_seen or self.undecided:
            result = "UNDECIDED"
        elif unfinished:
            result = "UNDECIDED"
        else:
            result = "MATCH"
        return {
            "schema_version": WORKFLOW_SCHEMA,
            "mode": "offline_shadow",
            "release_allowed": False,
            "result": result,
            "identity": {
                key: self.identity.get(key)
                for key in (
                    "workorder_id",
                    "run_id",
                    "station_code",
                    "sop_template_id",
                    "template_revision",
                    "attempt_id",
                    "product_model",
                    "work_order_sn",
                )
            },
            "config_revision": self.snapshot.get("config_revision"),
            "rule_version": self.snapshot.get("rule_version"),
            "steps": [
                {
                    "step_id": step_id,
                    "state": self.step_state[step_id],
                    "depends_on": list(self.steps[step_id].get("depends_on") or []),
                    "evidence": list(self.step_evidence[step_id]),
                }
                for step_id in self.steps
            ],
            "timeline": list(self.timeline),
            "failures": list(self.failures),
            "reviews": list(self.reviews),
            "undecided": list(self.undecided),
            "invalidations": list(self.invalidations),
            "reasons": [
                item["message"]
                for item in self.failures + self.reviews + self.undecided
            ],
            "evidence_source": self.identity.get("evidence_source") or "simulated",
            "independent_verification": False,
            "simulated_detector": bool(self.identity.get("simulated_detector", True)),
        }


def replay_events(snapshot: dict, identity: dict, events: list[dict]) -> dict[str, Any]:
    expected_revision = snapshot.get("config_revision")
    bound = dict(identity)
    if expected_revision and bound.get("template_revision") not in (
        None,
        expected_revision,
    ):
        run = WorkflowRun(snapshot, bound)
        run._mark_review("revision_mismatch", "运行身份中的配置版本与快照不一致")
        report = run.conclude()
        report["result"] = "REVIEW"
        report["release_allowed"] = False
        return report
    if expected_revision and not bound.get("template_revision"):
        bound["template_revision"] = expected_revision
    source = (snapshot.get("station") or {}).get("source")
    if source and not bound.get("source_id"):
        bound["source_id"] = source
    ingested = ingest_events(events, bound)
    run = WorkflowRun(snapshot, bound)
    if ingested["invalid"]:
        run.reviews.append(_reason("invalid_input", "输入本身损坏，另计无效样本"))
        report = run.conclude()
        report["result"] = "REVIEW"
        report["invalid"] = ingested["invalid"]
        report["release_allowed"] = False
        return report
    if ingested["conflicts"]:
        for item in ingested["conflicts"]:
            run._mark_review(
                "event_conflict", item["reason"], event_id=item["event_id"]
            )
        run.positive_blocked = True
    if ingested["foreign"]:
        run.timeline.append(
            {"kind": "foreign_ignored", "event_ids": list(ingested["foreign"])}
        )
    ordered, order_issues = order_events(ingested["accepted"])
    if order_issues:
        run.positive_blocked = True
        for item in order_issues:
            run._mark_review("continuity", item["reason"], path=item["path"])
    for event in ordered:
        run.apply(event)
    report = run.conclude()
    report["duplicates"] = ingested["duplicates"]
    report["conflicts"] = ingested["conflicts"]
    report["foreign_events"] = ingested["foreign"]
    report["release_allowed"] = False
    return report


def review_claimed_report(
    snapshot: dict, identity: dict, events: list[dict], claimed: dict
) -> dict[str, Any]:
    """服务端独立复核：重放同一份有序证据，不信任客户端总结果。"""
    recomputed = replay_events(snapshot, identity, events)
    matched = (
        claimed.get("result") == recomputed.get("result")
        and claimed.get("release_allowed") is False
        and recomputed.get("release_allowed") is False
    )
    return {
        "matched": matched,
        "recomputed": recomputed,
        "claimed_result": claimed.get("result"),
        "release_allowed": False,
    }


def compile_and_replay(
    document: dict, station_code: str, identity: dict, events: list[dict]
) -> dict[str, Any]:
    snapshot = compile_station(document, station_code)
    identity = {
        **identity,
        "template_revision": snapshot["config_revision"],
        "station_code": station_code,
        "source_id": snapshot["station"]["source"],
    }
    return replay_events(snapshot, identity, events)
