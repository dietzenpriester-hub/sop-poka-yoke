"""单件旁路判定：依赖图、实例计数、失效传播与检查点结论。"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from shared.workflow.compat import WORKFLOW_SCHEMA
from shared.workflow.devices import judge_fasten
from shared.workflow.events import group_events_by_time, ingest_events, order_events
from shared.workflow.geometry import locate_slot, point_in_roi
from shared.workflow.identity import identity_snapshot_issues, present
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
        self.forbidden_zones: dict[str, list[float]] = dict(
            self.station.get("forbidden_zones") or {}
        )
        self.forbidden_policy = str(
            self.station.get("forbidden_zone_policy") or "NG"
        ).upper()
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
        self.retain_slots = set(self.process.get("retain_slots") or [])
        self.retain_slots.update(
            slot_id
            for step in self.steps.values()
            for slot_id in (step.get("require_current_slots") or [])
        )
        self.counted_events: set[str] = set()
        self.checkpoint_seen = False
        self.ended = False
        self.end_event: dict | None = None
        self.post_end_events: list[dict] = []
        self.positive_blocked = False
        self.started = False
        self.branch_blocked = False
        self.rework_blocked = False
        self.fasten_receipts: list[dict] = []
        self.scan_records: list[dict] = []
        self.used_receipts: set[str] = set()
        self.bound_subject: str | None = None
        self.bound_product_id: str | None = None
        self.bound_track_id: object | None = None
        self.subject_uncertain = False
        self.counted_frames: set[tuple] = set()
        self.slot_state: dict[str, dict[str, Any]] = {
            slot_id: {
                "last_trusted": None,
                "occluded": False,
                "tracking_lost": False,
                "confirmed_empty": False,
            }
            for slot_id in self.slots
        }
        self.frozen_report: dict[str, Any] | None = None
        self.post_end_risks: list[dict] = []
        self.group_frozen: dict[str, str] | None = None
        self.group_passed: set[str] = set()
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

    def _deps_satisfied(self, step: dict, states: dict[str, str] | None = None) -> bool:
        current = states or self.group_frozen or self.step_state
        return all(
            current.get(dep) == STEP_PASSED for dep in step.get("depends_on") or []
        )

    def _same_time_dep_unproven(self, step: dict) -> bool:
        if not self.group_frozen:
            return False
        return any(
            dep in self.group_passed and self.group_frozen.get(dep) != STEP_PASSED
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

    def _legal_parts_in_slot(self, slot_id: str) -> set[str]:
        legal: set[str] = set()
        for material in self.materials.values():
            allowed = {
                str(item) for item in material.get("allowed_slots") or [] if item
            }
            if slot_id not in allowed:
                continue
            if material.get("part_no"):
                legal.add(str(material["part_no"]))
            legal.update(
                str(item) for item in material.get("substitutes") or [] if item
            )
        return legal

    def _part_allowed_in_slot(self, part_no: str | None, slot_id: str) -> bool:
        if not part_no:
            return False
        legal = self._legal_parts_in_slot(slot_id)
        if legal:
            return str(part_no) in legal
        allowed = self._allowed_slots(str(part_no))
        return not allowed or slot_id in allowed

    def _required_instances(self, step: dict) -> set[str] | None:
        ref = step.get("same_instance_as")
        if not ref:
            if step.get("subject_role") == "product" and self.bound_subject:
                return {self.bound_subject}
            return None
        bound = set(self.step_instances.get(str(ref)) or [])
        if self.bound_subject:
            bound.add(self.bound_subject)
        return bound

    def _followup_slot_pending(self, track: dict, previous_slot: str) -> bool:
        instance_id = track.get("instance_id")
        owner = self.used_instances.get(str(instance_id))
        for step_id, step in self.steps.items():
            if step.get("capability") not in PLACE_LIKE | {"pick"}:
                continue
            if self.step_state.get(step_id) in {STEP_PASSED, STEP_INVALID, STEP_NG}:
                continue
            required = self._required_instances(step)
            if required is not None and instance_id not in required:
                continue
            if required is None:
                accepted = self._accepted_parts(step.get("part_no"))
                if accepted and track.get("part_no") not in accepted:
                    continue
                if owner and step.get("same_instance_as"):
                    continue
            slot_id = step.get("slot_id")
            source = step.get("source_slot")
            if slot_id and slot_id != previous_slot:
                return True
            if source and source == previous_slot:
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
                "track_id": None,
                "product_id": None,
                "last_frame_key": None,
                "present": False,
            }
            self.tracks[instance_id] = track
        return track

    def _frame_key(self, event: dict, instance_id: str, slot_id: str | None) -> tuple:
        frame = event.get("frame_id")
        if frame in (None, ""):
            frame = event.get("sequence")
        return (
            str(event.get("run_id") or self.identity.get("run_id") or ""),
            str(event.get("source_id") or ""),
            frame,
            instance_id,
            slot_id or "",
        )

    def _merge_frame_instances(
        self, event: dict, instances: list
    ) -> tuple[list[dict], bool]:
        merged: dict[str, dict] = {}
        conflict = False
        for raw in instances:
            if not isinstance(raw, dict) or not raw.get("instance_id"):
                self._mark_review(
                    "instance_invalid",
                    "观察实例缺少 instance_id",
                    event_id=event.get("event_id"),
                )
                continue
            instance_id = str(raw["instance_id"])
            previous = merged.get(instance_id)
            if previous is None:
                merged[instance_id] = dict(raw)
                continue
            keys = (
                "part_no",
                "lot",
                "identity",
                "visible",
                "occluded",
                "product_id",
                "track_id",
                "center",
            )
            if any(previous.get(key) != raw.get(key) for key in keys):
                conflict = True
        return list(merged.values()), conflict

    def _bind_or_check_product(self, track: dict, raw: dict, event: dict) -> bool:
        product_id = raw.get("product_id")
        track_id = raw.get("track_id")
        if product_id not in (None, ""):
            previous = track.get("product_id")
            if previous not in (None, "") and str(previous) != str(product_id):
                self._mark_ng(
                    None,
                    "subject_mismatch",
                    "同一跟踪实例出现不同产品身份，已阻断本件",
                    instance_id=track["instance_id"],
                    previous_product_id=previous,
                    product_id=product_id,
                    event_id=event.get("event_id"),
                    captured_at=event.get("captured_at"),
                )
                return False
            if (
                self.bound_product_id not in (None, "")
                and str(self.bound_product_id) != str(product_id)
                and (
                    track.get("instance_id") == self.bound_subject
                    or raw.get("identity") == "confirmed"
                )
            ):
                self._mark_ng(
                    None,
                    "subject_mismatch",
                    "已绑定产品身份与后续观察不一致",
                    instance_id=track["instance_id"],
                    previous_product_id=self.bound_product_id,
                    product_id=product_id,
                    event_id=event.get("event_id"),
                    captured_at=event.get("captured_at"),
                )
                return False
            track["product_id"] = product_id
        if track_id is not None:
            previous_track = track.get("track_id")
            if (
                previous_track not in (None, "")
                and previous_track != track_id
                and track.get("product_id") in (None, "")
                and self.bound_subject == track["instance_id"]
            ):
                self.subject_uncertain = True
                self._mark_review(
                    "subject_unproven",
                    "跟踪号变化且缺少独立同件证明",
                    instance_id=track["instance_id"],
                    event_id=event.get("event_id"),
                )
            track["track_id"] = track_id
        return True

    def _observe(self, event: dict) -> None:
        instances = event.get("instances")
        if not isinstance(instances, list):
            self._mark_review(
                "observe_invalid",
                "观察事件缺少实例列表",
                event_id=event.get("event_id"),
            )
            return
        merged, conflict = self._merge_frame_instances(event, instances)
        if conflict:
            self._mark_review(
                "observe_conflict",
                "同一帧重复检测互相矛盾，需复核",
                event_id=event.get("event_id"),
            )
        visible_ids = set()
        occupancy: dict[str, list[str]] = {slot_id: [] for slot_id in self.slots}
        unknown_in_control = False
        occluded_slots: set[str] = set()
        retry = event.get("transport_retry") is True
        for raw in merged:
            instance_id = str(raw["instance_id"])
            visible_ids.add(instance_id)
            track = self._track(instance_id)
            if not self._bind_or_check_product(track, raw, event):
                continue
            part_no = raw.get("part_no")
            if "identity" in raw:
                identity_state = str(raw.get("identity") or "unknown")
            else:
                identity_state = "unknown"
            if part_no:
                track["part_no"] = str(part_no)
            if "lot" in raw:
                track["lot"] = raw.get("lot")
            track["identity"] = identity_state
            occluded = raw.get("occluded") is True
            visible = raw.get("visible") is not False and not occluded
            track["occluded"] = occluded
            track["visible"] = visible
            track["present"] = True
            if visible:
                track["last_visible_at"] = event.get("captured_at")
            slot_id = locate_slot(raw.get("center"), self.slots) if visible else None
            if visible and identity_state == "confirmed" and self.forbidden_zones:
                for zone_id, roi in self.forbidden_zones.items():
                    if point_in_roi(raw.get("center"), roi):
                        payload = dict(
                            zone_id=zone_id,
                            frame_index=event.get("frame_index"),
                            instance_id=instance_id,
                            part_no=part_no,
                            event_id=event.get("event_id"),
                        )
                        message = f"已确认目标进入禁止区 {zone_id}"
                        if self.forbidden_policy == "REVIEW":
                            self._mark_review("forbidden_zone", message, **payload)
                        else:
                            self._mark_ng(None, "forbidden_zone", message, **payload)
            if occluded or not visible:
                if track["last_slot"]:
                    occluded_slots.add(track["last_slot"])
                    state = self.slot_state.setdefault(track["last_slot"], {})
                    state["occluded"] = True
                    state["tracking_lost"] = not occluded
                for known in self.slots:
                    track["stable"][known] = 0
                if self.bound_subject == instance_id:
                    self.subject_uncertain = True
                continue
            for known in self.slots:
                if slot_id != known:
                    track["outside"][known] = True
                    track["stable"][known] = 0
                    if track["seen_in"][known]:
                        track["departed"][known] = True
            if slot_id:
                track["seen_in"][slot_id] = True
                frame_key = self._frame_key(event, instance_id, slot_id)
                if not retry and frame_key not in self.counted_frames:
                    track["stable"][slot_id] = track["stable"].get(slot_id, 0) + 1
                    self.counted_frames.add(frame_key)
                    track["last_frame_key"] = frame_key
                occupancy[slot_id].append(instance_id)
                trusted = self.slot_state.setdefault(slot_id, {})
                trusted["last_trusted"] = {
                    "instance_id": instance_id,
                    "part_no": track.get("part_no"),
                    "event_id": event.get("event_id"),
                    "captured_at": event.get("captured_at"),
                }
                trusted["occluded"] = False
                trusted["confirmed_empty"] = False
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
            for known in self.slots:
                track["stable"][known] = 0
            track["present"] = False
            if track.get("occluded"):
                if self.bound_subject == instance_id:
                    self.subject_uncertain = True
                continue
            previous_slot = track.get("last_slot")
            if self.bound_subject == instance_id and track.get("visible"):
                self.subject_uncertain = True
                self._mark_review(
                    "subject_lost",
                    "产品主体离开视野且无法证明仍为同一件",
                    instance_id=instance_id,
                    event_id=event.get("event_id"),
                )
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
                    state = self.slot_state.setdefault(previous_slot, {})
                    state["confirmed_empty"] = True
            track["visible"] = False

        frozen = dict(self.group_frozen or self.step_state)
        self._evaluate_place_like(event, occupancy, frozen)
        self._evaluate_pick(event, frozen)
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
        self._refresh_ready()

    def _evaluate_pick(self, event: dict, frozen: dict[str, str]) -> None:
        pending: list[tuple[str, dict]] = []
        for step_id, step in self.steps.items():
            if step.get("capability") != "pick":
                continue
            source = step.get("source_slot") or step.get("slot_id")
            accepted = self._accepted_parts(step.get("part_no"))
            chosen = None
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
                    and track.get("last_slot") != source
                ):
                    chosen = track
                    break
            if chosen is None:
                continue
            if frozen.get(step_id) == STEP_WAITING:
                self._mark_ng(
                    step_id,
                    "sequence_violation",
                    "前置条件未完成时后续动作不得记成功，后补不能追认",
                    event_id=event.get("event_id"),
                )
                continue
            if frozen.get(step_id) == STEP_READY:
                pending.append((step_id, chosen))
        completing = {step_id for step_id, _track in pending}
        for step_id, track in pending:
            step = self.steps[step_id]
            ambiguous = [
                dep
                for dep in step.get("depends_on") or []
                if frozen.get(dep) != STEP_PASSED and dep in completing
            ]
            if ambiguous:
                self.step_state[step_id] = STEP_REVIEW
                self._mark_review(
                    "sequence_ambiguous",
                    "同帧无法证明严格先后",
                    step_id=step_id,
                    event_id=event.get("event_id"),
                )
                continue
            self._confirm_instances(step_id, [track], event, "departed_source")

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
            "track_id": track.get("track_id"),
            "product_id": track.get("product_id"),
        }
        self.step_evidence[step_id].append(evidence)
        self.timeline.append({"kind": "step_evidence", **evidence})

    def _confirm_instances(
        self, step_id: str, tracks: list[dict], event: dict, fact: str
    ) -> None:
        if self.rework_blocked or self.step_state.get(step_id) == STEP_INVALID:
            return
        step = self.steps[step_id]
        qty = int(step.get("required_qty") or 1)
        current_slot = step.get("slot_id")
        required = self._required_instances(step)
        for track in tracks:
            instance_id = track["instance_id"]
            if required is not None and instance_id not in required:
                self._mark_ng(
                    step_id,
                    "subject_mismatch",
                    "后续步骤必须沿用已绑定的同一产品主体",
                    instance_id=instance_id,
                    expected=sorted(required),
                )
                return
            if required is not None and self.subject_uncertain:
                self.step_state[step_id] = STEP_REVIEW
                self._mark_review(
                    "subject_unproven",
                    "短时遮挡或跟踪中断后不能证明仍为同一件",
                    instance_id=instance_id,
                    step_id=step_id,
                )
                return
            owner = self.used_instances.get(instance_id)
            owner_slot = self.steps.get(owner or "", {}).get("slot_id")
            owner_step = self.steps.get(owner or "", {})
            if (
                owner
                and owner != step_id
                and owner_slot
                and track.get("last_slot") == owner_slot
                and not step.get("same_instance_as")
                and owner_step.get("capability") in PLACE_LIKE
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
            if (
                step.get("subject_role") == "product"
                or step.get("capability") == "pick"
            ):
                if (
                    self.bound_subject
                    and self.bound_subject != instance_id
                    and track.get("product_id") in (None, "")
                    and self.bound_product_id in (None, "")
                ):
                    self.step_state[step_id] = STEP_REVIEW
                    self._mark_review(
                        "subject_unproven",
                        "更换跟踪号后缺少独立同件证明",
                        instance_id=instance_id,
                        step_id=step_id,
                    )
                    return
                if (
                    self.bound_product_id not in (None, "")
                    and track.get("product_id") not in (None, "")
                    and str(track.get("product_id")) != str(self.bound_product_id)
                ):
                    self._mark_ng(
                        step_id,
                        "subject_mismatch",
                        "后续步骤产品身份与已绑定主体不一致",
                        instance_id=instance_id,
                        previous_product_id=self.bound_product_id,
                        product_id=track.get("product_id"),
                    )
                    return
                self.bound_subject = instance_id
                if track.get("product_id") not in (None, ""):
                    self.bound_product_id = track.get("product_id")
                if track.get("track_id") is not None:
                    self.bound_track_id = track.get("track_id")
                self.subject_uncertain = False
            self._record_evidence(step_id, track, event, fact)
            self.group_passed.add(step_id)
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

    def _place_matches(
        self, step: dict, occupancy: dict[str, list[str]]
    ) -> tuple[list[dict], dict | None]:
        capability = step.get("capability")
        slot_id = step.get("slot_id")
        accepted = self._accepted_parts(step.get("part_no"))
        stable_needed = int(step.get("stable_frames") or 3)
        matched: list[dict] = []
        wrong: dict | None = None
        if not slot_id:
            return matched, wrong
        for instance_id in occupancy.get(slot_id) or []:
            track = self.tracks[instance_id]
            if track.get("identity") != "confirmed" or not track.get("part_no"):
                continue
            if accepted and track.get("part_no") not in accepted:
                allowed = self._allowed_slots(str(track.get("part_no")))
                if slot_id not in allowed:
                    wrong = track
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
            required = self._required_instances(step)
            if required is not None and instance_id not in required:
                wrong = track
                continue
            if track["stable"].get(slot_id, 0) >= stable_needed:
                matched.append(track)
        unique = []
        seen_ids = set()
        for track in matched:
            if track["instance_id"] in seen_ids:
                continue
            seen_ids.add(track["instance_id"])
            unique.append(track)
        return unique, wrong

    def _evaluate_place_like(
        self, event: dict, occupancy: dict[str, list[str]], frozen: dict[str, str]
    ) -> None:
        candidates: list[tuple[str, list[dict]]] = []
        for step_id, step in self.steps.items():
            if step.get("capability") not in PLACE_LIKE:
                continue
            if frozen.get(step_id) not in {STEP_READY, STEP_WAITING}:
                continue
            matched, wrong = self._place_matches(step, occupancy)
            if wrong is not None and step.get("same_instance_as"):
                self._mark_ng(
                    step_id,
                    "subject_mismatch",
                    "目标槽出现的实例不是已绑定的同一产品主体",
                    instance_id=wrong.get("instance_id"),
                    event_id=event.get("event_id"),
                )
            elif wrong is not None and not matched:
                self._mark_ng(
                    step_id,
                    "slot_mismatch",
                    f"槽位 {step.get('slot_id')} 检测到物料 {wrong.get('part_no')}，与工艺不符",
                    slot_id=step.get("slot_id"),
                    part_no=wrong.get("part_no"),
                    instance_id=wrong.get("instance_id"),
                )
            if matched:
                candidates.append((step_id, matched))

        completing = {
            step_id
            for step_id, _matched in candidates
            if frozen.get(step_id) == STEP_READY
        }
        for step_id, matched in candidates:
            step = self.steps[step_id]
            state = frozen.get(step_id)
            deps = list(step.get("depends_on") or [])
            deps_ready = all(frozen.get(dep) == STEP_PASSED for dep in deps)
            deps_same_frame = any(dep in completing for dep in deps)
            if self._same_time_dep_unproven(step) or (
                state == STEP_WAITING or not deps_ready
            ):
                if self._same_time_dep_unproven(step) or (
                    deps_same_frame
                    and all(
                        frozen.get(dep) == STEP_PASSED or dep in completing
                        for dep in deps
                    )
                ):
                    self.step_state[step_id] = STEP_REVIEW
                    self._mark_review(
                        "sequence_ambiguous",
                        "同帧无法证明严格先后",
                        step_id=step_id,
                        event_id=event.get("event_id"),
                    )
                else:
                    self._mark_ng(
                        step_id,
                        "sequence_violation",
                        "前置条件未完成时后续动作不得记成功，后补不能追认",
                        event_id=event.get("event_id"),
                    )
                continue
            if state != STEP_READY:
                continue
            self._confirm_instances(step_id, matched, event, "placed_in_slot")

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
                if (
                    not self._part_allowed_in_slot(str(part_no), slot_id)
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

    def _transitive_deps(self, step_id: str) -> set[str]:
        found: set[str] = set()
        stack = list(self.steps.get(step_id, {}).get("depends_on") or [])
        while stack:
            current = stack.pop()
            if current in found or current not in self.steps:
                continue
            found.add(current)
            stack.extend(self.steps[current].get("depends_on") or [])
        return found

    def _checkpoint_scope(
        self, step: dict
    ) -> tuple[set[str], dict[str, dict[str, Any]]]:
        slots = set(step.get("require_current_slots") or [])
        required: dict[str, dict[str, Any]] = {}
        related = self._transitive_deps(step["step_id"])
        related.add(step["step_id"])
        if not slots:
            for other_id in related:
                other = self.steps[other_id]
                if other.get("capability") in PLACE_LIKE and other.get("slot_id"):
                    slots.add(str(other["slot_id"]))
        for other_id in related:
            other = self.steps[other_id]
            if other.get("capability") not in PLACE_LIKE or not other.get("slot_id"):
                continue
            slot_id = str(other["slot_id"])
            if slot_id not in slots:
                continue
            item = required.setdefault(slot_id, {"parts": set(), "qty": 0})
            item["parts"].update(self._accepted_parts(other.get("part_no")))
            item["qty"] += int(other.get("required_qty") or 1)
        for slot_id in self.process.get("retain_slots") or []:
            slots.add(str(slot_id))
        return slots, required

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
        occluded = event.get("occluded") is True
        tracking_lost = event.get("tracking_lost") is True
        uncertain_slots: set[str] = set()
        for track in self.tracks.values():
            slot_id = track.get("last_slot")
            invisible = track.get("occluded") is True or (
                track.get("present") is True and track.get("visible") is False
            )
            if invisible and slot_id:
                occluded = True
                if slot_id:
                    uncertain_slots.add(str(slot_id))
                    state = self.slot_state.setdefault(str(slot_id), {})
                    state["occluded"] = True
                continue
            if slot_id in occupancy and track.get("visible"):
                occupancy[slot_id].append(track)
                if track.get("identity") != "confirmed" or not track.get("part_no"):
                    unknown = True
        if tracking_lost:
            self._mark_review(
                "track_lost",
                "产品跟踪中断，检查点不能确认",
                event_id=event.get("event_id"),
            )
        if occluded:
            missing_parts = []
            for slot_id in uncertain_slots or list(self.controlled):
                last = (self.slot_state.get(slot_id) or {}).get("last_trusted") or {}
                missing_parts.append(
                    last.get("part_no") or last.get("instance_id") or slot_id
                )
            self._mark_review(
                "occluded",
                "检查点关键位置被遮挡或不可见，不能把缺证当作漏装",
                event_id=event.get("event_id"),
                slot_id=next(iter(uncertain_slots), None),
                part_no=next((item for item in missing_parts if item), None),
            )
        if unknown:
            self._mark_review(
                "identity_unknown",
                "必要的物料身份不能确认",
                event_id=event.get("event_id"),
            )

        for step_id in targets:
            step = self.steps[step_id]
            check_slots, requirements = self._checkpoint_scope(step)
            for slot_id in check_slots:
                holders = occupancy.get(slot_id) or []
                confirmed = [
                    item for item in holders if item.get("identity") == "confirmed"
                ]
                requirement = requirements.get(slot_id)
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
                            step_id, "mix", f"槽位 {slot_id} 出现错料", slot_id=slot_id
                        )
                    if len(matching) > requirement["qty"] or (
                        len(confirmed) > requirement["qty"]
                        and self.process.get("forbid_extra_parts", True)
                    ):
                        self._mark_ng(
                            step_id,
                            "over_qty",
                            f"槽位 {slot_id} 物料超量",
                            slot_id=slot_id,
                        )
                    slot_uncertain = (
                        occluded
                        or unknown
                        or tracking_lost
                        or slot_id in uncertain_slots
                        or (self.slot_state.get(slot_id) or {}).get("occluded")
                    )
                    if len(matching) < requirement["qty"] and slot_uncertain:
                        last = (self.slot_state.get(slot_id) or {}).get(
                            "last_trusted"
                        ) or {}
                        self._mark_review(
                            "occluded",
                            f"槽位 {slot_id} 当前证据不足，不能确认漏装",
                            slot_id=slot_id,
                            part_no=last.get("part_no"),
                            event_id=event.get("event_id"),
                        )
                    elif len(matching) < requirement["qty"]:
                        self._mark_ng(
                            step_id,
                            "missing",
                            f"检查点确认槽位 {slot_id} 缺少规定数量物料",
                            slot_id=slot_id,
                        )
                elif (
                    confirmed
                    and slot_id in (step.get("require_current_slots") or [])
                    and self.process.get("forbid_extra_parts", True)
                ):
                    self._mark_ng(
                        step_id,
                        "extra",
                        f"受控槽位 {slot_id} 出现多余物料",
                        slot_id=slot_id,
                    )
            allowed_parts = set()
            for dep_id in self._transitive_deps(step_id):
                allowed_parts.update(
                    self._accepted_parts(self.steps[dep_id].get("part_no"))
                )
            for track in self.tracks.values():
                if (
                    not track.get("visible")
                    or track.get("occluded")
                    or track.get("last_slot") not in check_slots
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
                        step_id,
                        "mix",
                        f"受控区混入物料 {part_no}",
                        part_no=part_no,
                        slot_id=track.get("last_slot"),
                    )
                lot_issue = self._lot_issue(part_no, track.get("lot"))
                if lot_issue == "mismatch":
                    self._mark_ng(
                        step_id,
                        "lot_mismatch",
                        "物料批次不在工艺允许范围",
                        part_no=part_no,
                        lot=track.get("lot"),
                    )
                elif lot_issue == "missing":
                    self._mark_review(
                        "lot_missing",
                        "工艺要求批次但检查点未见批次",
                        part_no=part_no,
                    )
            if self.group_frozen is not None and any(
                self.group_frozen.get(dep) != STEP_PASSED
                for dep in step.get("depends_on") or []
            ):
                self.step_state[step_id] = STEP_REVIEW
                self._mark_review(
                    "sequence_ambiguous",
                    "同一时刻无法证明检查点与其他事件的先后",
                    step_id=step_id,
                    event_id=event.get("event_id"),
                )
            elif not self._deps_satisfied(step):
                missing_deps = [
                    dep
                    for dep in step.get("depends_on") or []
                    if self.step_state.get(dep) != STEP_PASSED
                ]
                ambiguous = [
                    dep
                    for dep in missing_deps
                    if self.step_state.get(dep)
                    in {STEP_REVIEW, STEP_WAITING, STEP_READY}
                    and self.steps[dep].get("capability") == "fasten"
                    and not self.fasten_receipts
                ]
                review_deps = [
                    dep
                    for dep in missing_deps
                    if self.step_state.get(dep) == STEP_REVIEW
                ]
                continuity_blocked = any(
                    item.get("code") in {"subject_unproven", "subject_lost"}
                    for item in self.reviews
                )
                pending_deps = [
                    dep
                    for dep in missing_deps
                    if self.step_state.get(dep)
                    in {STEP_REVIEW, STEP_WAITING, STEP_READY}
                ]
                if (
                    missing_deps
                    and (ambiguous or review_deps)
                    and len(set(ambiguous + review_deps)) == len(missing_deps)
                ):
                    self.step_state[step_id] = STEP_REVIEW
                    self._mark_review(
                        "sequence_ambiguous",
                        "检查点前置步骤同帧先后无法证明",
                        missing=missing_deps,
                        step_id=step_id,
                    )
                elif (
                    missing_deps
                    and continuity_blocked
                    and len(pending_deps) == len(missing_deps)
                ):
                    self.step_state[step_id] = STEP_REVIEW
                    self._mark_review(
                        "subject_unproven",
                        "检查点前置步骤因主体连续性不明未能确认",
                        missing=missing_deps,
                        step_id=step_id,
                    )
                elif missing_deps and self.positive_blocked:
                    self._mark_review(
                        "sequence_ambiguous",
                        "时序或连续性不足，不能确认前置步骤",
                        missing=missing_deps,
                    )
                elif missing_deps:
                    self._mark_ng(
                        step_id,
                        "checkpoint_precondition",
                        "检查点前置步骤当前无效",
                        missing=missing_deps,
                    )
            require_slots = step.get("require_current_slots") or []
            for slot_id in require_slots:
                holders = occupancy.get(slot_id) or []
                slot_uncertain = (
                    occluded
                    or unknown
                    or tracking_lost
                    or slot_id in uncertain_slots
                    or (self.slot_state.get(slot_id) or {}).get("occluded")
                )
                if not holders and slot_uncertain:
                    self._mark_review(
                        "occluded",
                        f"检查点槽位 {slot_id} 被遮挡或不可见，证据不足",
                        slot_id=slot_id,
                    )
                elif not holders:
                    self._mark_ng(
                        step_id,
                        "missing",
                        f"检查点要求槽位 {slot_id} 当前有效",
                        slot_id=slot_id,
                    )
            if (
                self.step_state[step_id] == STEP_READY
                and not any(item.get("step_id") == step_id for item in self.failures)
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

    def _lookup_expected(self, key: str) -> object:
        if key.startswith("product_attrs."):
            attrs = self.identity.get("product_attrs")
            if isinstance(attrs, dict):
                return attrs.get(key.split(".", 1)[1])
            return None
        if present(self.identity.get(key)):
            return self.identity.get(key)
        attrs = self.identity.get("product_attrs")
        if isinstance(attrs, dict) and present(attrs.get(key)):
            return attrs.get(key)
        return None

    def _expected_code(self, step: dict) -> object:
        role = str(step.get("code_role") or "product")
        declared = step.get("expected_from")
        specs = self.process.get("code_specs") or []
        spec_source = None
        for spec in specs:
            if spec.get("role") == role:
                spec_source = spec.get("expected_from") or spec.get("expected_key")
                break
        if declared and spec_source and str(declared) != str(spec_source):
            return None
        key = declared or spec_source
        if not key:
            if role in {"product", "product_sn"}:
                key = "work_order_sn"
            else:
                return None
        return self._lookup_expected(str(key))

    def _receipt_role_value(self, event: dict, role: str) -> tuple[object, str | None]:
        aliases = [role]
        if role in {"product", "product_sn"}:
            aliases.extend(["product", "product_sn", "work_order_sn"])
        if "camera" in role:
            aliases.extend(["camera", "camera_sn"])
        values = []
        for key in aliases:
            if present(event.get(key)):
                values.append((key, event.get(key)))
        unique = {str(value) for _key, value in values}
        if len(unique) > 1:
            return None, "conflict"
        if not values:
            return None, "missing"
        return values[0][1], None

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
        if not isinstance(code, str) or not code:
            self._mark_review(
                "scan_empty", "读码结果为空", event_id=event.get("event_id")
            )
            return
        role = event.get("code_role")
        declared_roles = {
            str(self.steps[step_id].get("code_role") or "product")
            for step_id in scan_steps
        }
        if role and str(role) not in declared_roles:
            self._mark_review(
                "scan_role_unknown",
                "读码角色未在工艺中声明",
                event_id=event.get("event_id"),
                role=role,
            )
            return
        target = None
        role_matched = False
        waiting_match = None
        for step_id in scan_steps:
            step = self.steps[step_id]
            step_role = str(step.get("code_role") or "product")
            if role and step_role != str(role):
                continue
            if role:
                role_matched = True
            current_state = (self.group_frozen or self.step_state).get(step_id)
            if current_state == STEP_READY or self.step_state[step_id] == STEP_READY:
                target = step_id
                break
            if current_state in {STEP_WAITING, STEP_REVIEW} or self.step_state[
                step_id
            ] in {
                STEP_WAITING,
                STEP_REVIEW,
            }:
                waiting_match = step_id
        if role and not role_matched:
            self._mark_review(
                "scan_role_mismatch",
                "读码角色与待完成步骤不符，禁止改配其他步骤",
                event_id=event.get("event_id"),
                role=role,
            )
            return
        if target is None and waiting_match and self.group_frozen is not None:
            self.step_state[waiting_match] = STEP_REVIEW
            self._mark_review(
                "sequence_ambiguous",
                "同一时刻无法证明扫码与前置检查的先后",
                step_id=waiting_match,
                event_id=event.get("event_id"),
            )
            return
        if target is None:
            if role:
                self._mark_review(
                    "scan_role_mismatch",
                    "显式角色没有对应的就绪扫码步骤",
                    event_id=event.get("event_id"),
                    role=role,
                )
                return
            target = next(
                (
                    step_id
                    for step_id in scan_steps
                    if self.step_state[step_id] == STEP_READY
                ),
                None,
            )
        if target is None:
            self._mark_review(
                "receipt_early",
                "扫码早到或没有对应的待完成步骤",
                event_id=event.get("event_id"),
            )
            return
        step = self.steps[target]
        if self.group_frozen is not None and not self._deps_satisfied(step):
            self.step_state[target] = STEP_REVIEW
            self._mark_review(
                "sequence_ambiguous",
                "同一时刻无法证明扫码与前置检查的先后",
                step_id=target,
                event_id=event.get("event_id"),
            )
            return
        if not self._deps_satisfied(step):
            self._mark_ng(
                target,
                "sequence_violation",
                "前置条件未完成时后续动作不得记成功，后补不能追认",
                event_id=event.get("event_id"),
            )
            return
        expected = self._expected_code(step)
        if not present(expected):
            self._mark_review(
                "expected_missing",
                "缺少独立预期编码，不能用实读值反填",
                event_id=event.get("event_id"),
                step_id=target,
            )
            return
        if code != expected:
            self._mark_ng(
                target,
                "scan_mismatch",
                "实读码与本件独立预期值不符",
                scanned=code,
                role=step.get("code_role") or "product",
            )
            return
        duplicate = any(
            item.get("code") == code
            and item.get("role") == (step.get("code_role") or "product")
            for item in self.scan_records
        )
        if duplicate and step.get("allow_duplicate") is not True:
            self._mark_ng(
                target, "scan_duplicate", "同一角色编码重复读码", scanned=code
            )
            return
        self.scan_records.append(
            {
                "code": code,
                "role": step.get("code_role") or "product",
                "event_id": event.get("event_id"),
                "captured_at": event.get("captured_at"),
                "source_id": event.get("source_id"),
            }
        )
        if event.get("transport_retry") is True:
            self._refresh_ready()
            return
        if self.step_state[target] == STEP_READY:
            self.step_state[target] = STEP_PASSED
            self.group_passed.add(target)
            self.step_evidence[target].append(
                {
                    "step_id": target,
                    "fact": "code_read",
                    "code": code,
                    "role": step.get("code_role") or "product",
                    "event_id": event.get("event_id"),
                    "captured_at": event.get("captured_at"),
                }
            )
            self.timeline.append(
                {"kind": "step_passed", "step_id": target, "fact": "code_read"}
            )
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
        if event.get("transport_retry") is True:
            return
        receipt_key = event.get("binding_id") or event.get("receipt_id")
        if not present(receipt_key):
            self._mark_review(
                "receipt_missing",
                "绑定回执缺少业务流水号，不能用传输事件编号代替",
                event_id=event.get("event_id"),
            )
            return
        receipt_key = str(receipt_key)
        if receipt_key in self.used_receipts:
            self._mark_review(
                "receipt_reused",
                "同一绑定回执不能完成多个绑定步骤",
                event_id=event.get("event_id"),
            )
            return
        if event.get("result") == "FAILED":
            self._mark_ng(bind_steps[0], "bind_failed", "绑定回执明确失败")
            return
        target = next(
            (
                step_id
                for step_id in bind_steps
                if self.step_state[step_id] == STEP_READY
            ),
            None,
        )
        if target is None:
            self._mark_review(
                "receipt_early",
                "绑定回执早到或没有对应的待完成绑定步骤",
                event_id=event.get("event_id"),
            )
            return
        step = self.steps[target]
        roles = list(step.get("bind_roles") or [])
        if not roles:
            scan_roles = [
                self.steps[step_id].get("code_role") or "product"
                for step_id, item in self.steps.items()
                if item.get("capability") == "scan"
            ]
            roles = scan_roles or ["product"]
        scanned = {item["role"]: item["code"] for item in self.scan_records}
        if any(role not in scanned for role in roles):
            self._mark_review(
                "receipt_missing",
                "绑定前缺少对应角色的可信读码",
                event_id=event.get("event_id"),
            )
            return
        last_scan_at = max(
            float(item.get("captured_at") or 0.0)
            for item in self.scan_records
            if item.get("role") in roles
        )
        if float(event.get("captured_at") or 0.0) <= last_scan_at:
            self._mark_review(
                "receipt_early",
                "不能证明绑定回执晚于本次读码",
                event_id=event.get("event_id"),
            )
            return
        mismatches = []
        proven_codes: set[str] = set()
        for role in roles:
            expected = None
            for scan_id, scan_step in self.steps.items():
                if (
                    scan_step.get("capability") == "scan"
                    and (scan_step.get("code_role") or "product") == role
                ):
                    expected = self._expected_code(scan_step)
                    break
            if expected is None and role in {"product", "product_sn"}:
                expected = self.identity.get("work_order_sn")
            receipt_value, receipt_issue = self._receipt_role_value(event, role)
            if receipt_issue == "conflict":
                self._mark_ng(
                    target,
                    "receipt_conflict",
                    f"绑定回执角色 {role} 的别名字段互相冲突",
                    event_id=event.get("event_id"),
                )
                return
            if not present(expected):
                self._mark_review(
                    "expected_missing",
                    "缺少独立预期编码，不能确认绑定",
                    event_id=event.get("event_id"),
                )
                return
            if not present(receipt_value):
                self._mark_review(
                    "receipt_missing",
                    f"绑定回执缺少角色 {role} 的实读值",
                    event_id=event.get("event_id"),
                )
                return
            if str(receipt_value) in proven_codes:
                self._mark_ng(
                    target,
                    "bind_mismatch",
                    "仅有一个实读码不能同时证明两个独立角色",
                    event_id=event.get("event_id"),
                )
                return
            proven_codes.add(str(receipt_value))
            if receipt_value != expected or scanned.get(role) != expected:
                mismatches.append(role)
        for key in ("workorder_id", "work_order_sn", "run_id", "attempt_id"):
            if present(event.get(key)) and not present(self.identity.get(key)):
                continue
            if present(event.get(key)) and str(event.get(key)) != str(
                self.identity.get(key)
            ):
                self._mark_ng(target, "bind_mismatch", "绑定回执运行身份与本件不符")
                return
        if mismatches:
            self._mark_ng(
                target,
                "bind_mismatch",
                "绑定回执中的编码与独立预期或实读值不符",
                roles=mismatches,
            )
            return
        if event.get("result") != "SUCCESS":
            self._mark_review(
                "receipt_missing", "缺少成功绑定回执", event_id=event.get("event_id")
            )
            return
        if present(event.get("run_id")) and event.get("run_id") != self.identity.get(
            "run_id"
        ):
            self._mark_ng(target, "bind_mismatch", "绑定回执运行身份与本件不符")
            return
        self.used_receipts.add(receipt_key)
        self.step_state[target] = STEP_PASSED
        self.step_evidence[target].append(
            {
                "step_id": target,
                "fact": "bound",
                "roles": roles,
                "event_id": event.get("event_id"),
                "captured_at": event.get("captured_at"),
                "receipt_id": receipt_key,
            }
        )
        self.timeline.append(
            {"kind": "step_passed", "step_id": target, "fact": "bound"}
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
        if event.get("transport_retry") is True:
            return
        receipt_id = event.get("receipt_id")
        if not present(receipt_id) or event.get("tool_cycle") in (None, ""):
            for step_id in fasten_steps:
                if (
                    self.steps[step_id].get("hole_id") == event.get("hole_id")
                    and self.step_state[step_id] != STEP_PASSED
                ):
                    self.step_state[step_id] = STEP_REVIEW
            self._mark_review(
                "receipt_missing",
                "锁付回执缺少业务编号或工具周期，不能确认完成",
                event_id=event.get("event_id"),
                hole_id=event.get("hole_id"),
            )
            return
        receipt = {
            "receipt_id": receipt_id,
            "run_id": event.get("run_id"),
            "hole_id": event.get("hole_id"),
            "program": event.get("program"),
            "result": event.get("result"),
            "tool_cycle": event.get("tool_cycle"),
            "torque": event.get("torque"),
            "angle": event.get("angle"),
            "unit": event.get("unit"),
            "event_id": event.get("event_id"),
            "captured_at": event.get("captured_at"),
        }
        hole = str(event.get("hole_id") or "")
        target = next(
            (
                step_id
                for step_id in fasten_steps
                if str(self.steps[step_id].get("hole_id") or step_id) == hole
            ),
            None,
        )
        current = self.group_frozen or self.step_state
        if target and current.get(target) == STEP_WAITING:
            if self.positive_blocked or any(
                current.get(dep) == STEP_REVIEW
                for dep in self.steps[target].get("depends_on", [])
            ):
                self.step_state[target] = STEP_REVIEW
                self._mark_review(
                    "sequence_ambiguous", "前置孔位证据不足，顺序不能确定", hole_id=hole
                )
                return
            self._mark_ng(
                target,
                "sequence_violation",
                "前置孔位未完成时不得提前锁付，后续回执不能追认",
                hole_id=hole,
                event_id=event.get("event_id"),
            )
        if target and self._same_time_dep_unproven(self.steps[target]):
            self.step_state[target] = STEP_REVIEW
            self._mark_review(
                "sequence_ambiguous",
                "同一时刻无法证明锁付先后",
                step_id=target,
                event_id=event.get("event_id"),
            )
        self.fasten_receipts.append(receipt)
        holes = [
            str(self.steps[step_id].get("hole_id") or step_id)
            for step_id in fasten_steps
        ]
        programs = {
            str(self.steps[step_id].get("hole_id") or step_id): str(
                self.steps[step_id].get("program") or ""
            )
            for step_id in fasten_steps
        }
        judged = judge_fasten(
            self.fasten_receipts,
            run_id=str(self.identity.get("run_id") or ""),
            holes=holes,
            programs=programs,
        )
        for item in judged["failures"]:
            self._mark_ng(
                None,
                item.get("code") or "fasten_conflict",
                item.get("message") or "锁付回执冲突",
                hole_id=item.get("hole_id"),
            )
        for item in judged["reviews"]:
            if item.get("code") != "receipt_missing":
                self._mark_review(
                    item.get("code") or "fasten_review",
                    item.get("message") or "锁付证据待复核",
                )
        done = judged.get("done") or {}
        for step_id in fasten_steps:
            hole_id = str(self.steps[step_id].get("hole_id") or step_id)
            matched = done.get(hole_id)
            ready_now = self.step_state[step_id] == STEP_READY or (
                current.get(step_id) == STEP_READY
            )
            if (
                matched
                and ready_now
                and self.step_state[step_id] not in {STEP_NG, STEP_INVALID, STEP_PASSED}
                and str(matched.get("hole_id") or "") == hole_id
            ):
                if self._same_time_dep_unproven(self.steps[step_id]):
                    continue
                self.step_state[step_id] = STEP_PASSED
                self.group_passed.add(step_id)
                self.step_evidence[step_id].append(
                    {
                        "step_id": step_id,
                        "fact": "fastened",
                        "hole_id": hole_id,
                        "program": matched.get("program"),
                        "receipt_id": matched.get("receipt_id"),
                        "tool_cycle": matched.get("tool_cycle"),
                        "event_id": matched.get("event_id"),
                        "captured_at": matched.get("captured_at"),
                    }
                )
        self._refresh_ready()

    def _trace_after_end(self, event: dict) -> None:
        record = {
            "kind": "post_end",
            "event_id": event.get("event_id"),
            "event_kind": event.get("kind"),
            "captured_at": event.get("captured_at"),
            "received_at": event.get("received_at"),
        }
        self.post_end_events.append(record)
        self.timeline.append(record)
        if event.get("kind") in {"scan", "bind", "device_result", "checkpoint"}:
            risk = _reason(
                "post_end_risk",
                "结束后新发生的记录已单列追溯，不改写原判定",
                event_id=event.get("event_id"),
                event_kind=event.get("kind"),
                result=event.get("result"),
            )
            self.post_end_risks.append(risk)

    def apply(self, event: dict) -> None:
        kind = event.get("kind")
        if self.ended:
            end_time = (self.end_event or {}).get("captured_at")
            captured = event.get("captured_at")
            if (
                isinstance(end_time, (int, float))
                and isinstance(captured, (int, float))
                and captured <= end_time
            ):
                self._mark_review(
                    "late_before_end",
                    "结束前发生但窗口或序号未能在冻结前核清",
                    event_id=event.get("event_id"),
                )
            self._trace_after_end(event)
            return
        if event.get("clock_trusted") is False and kind != "observe":
            self._mark_review(
                "clock_sync", "采集时钟未核实", event_id=event["event_id"]
            )
            return
        if kind == "observe":
            for slot, visual in event.get("slot_states", {}).items():
                part_no = visual.get("part_no")
                if visual["state"] in ("present", "wrong_part") and part_no:
                    if not self._part_allowed_in_slot(str(part_no), slot):
                        self._mark_ng(
                            None,
                            "slot_mismatch",
                            "槽位识别到错误物料",
                            slot_id=slot,
                            part_no=part_no,
                            event_id=event["event_id"],
                        )
                elif visual["state"] == "wrong_part":
                    self._mark_ng(
                        None,
                        "slot_mismatch",
                        "槽位识别到错误物料",
                        slot_id=slot,
                        part_no=part_no,
                        event_id=event["event_id"],
                    )
            if event.get("dropped_frames"):
                self.positive_blocked = True
                self._mark_review(
                    "stream_gap", "采集丢帧，连续性未核清", event_id=event["event_id"]
                )
            self._observe(event)
            if event.get("checkpoint_id"):
                if event.get("occluded") or self.positive_blocked:
                    self._mark_review(
                        "occluded", "检查点画面或连续性不足", event_id=event["event_id"]
                    )
                else:
                    self._checkpoint(event)
        elif kind == "sensor":
            self.timeline.append(
                {
                    "kind": "sensor",
                    "event_id": event["event_id"],
                    "captured_at": event["captured_at"],
                }
            )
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
            if self.ended:
                self.post_end_risks.append(
                    _reason(
                        "duplicate_end",
                        "重复结束事件已记录，不改写原判定窗口",
                        event_id=event.get("event_id"),
                    )
                )
                return
            self.ended = True
            self.end_event = event
            self.frozen_report = {
                "steps": deepcopy(self.step_state),
                "evidence": deepcopy(self.step_evidence),
            }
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
        fasten_unfinished = [
            step_id
            for step_id in unfinished
            if self.steps[step_id].get("capability") == "fasten"
        ]
        if fasten_unfinished and not self.fasten_receipts:
            self._mark_review(
                "receipt_missing",
                "锁付步骤缺少工具回执，证据不足，不能确认完成",
            )
        if not self.checkpoint_seen:
            self.undecided.append(_reason("no_checkpoint", "录像提前结束且未到检查点"))
        if self.positive_blocked and not self.failures:
            self._mark_review("positive_blocked", "连续性或时钟未核清，不得正向确认")
        if self.rework_blocked and not self.failures:
            self._mark_review(
                "rework_required", "本件已发生取出或换位，须另建关联运行重新取证"
            )
        blocking_reviews = [
            item
            for item in self.reviews
            if item.get("code")
            not in {
                "post_end_event",
                "late_before_end",
                "post_end_risk",
                "duplicate_end",
            }
        ]
        if unfinished and self.checkpoint_seen and not blocking_reviews:
            for step_id in unfinished:
                if self.step_state[step_id] not in {
                    STEP_NG,
                    STEP_INVALID,
                    STEP_REVIEW,
                }:
                    self._mark_ng(
                        step_id, "incomplete", f"检查点时步骤 {step_id} 未完成"
                    )
        if self.failures:
            result = "NG"
        elif blocking_reviews:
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
                    "instances": list(self.step_instances[step_id]),
                }
                for step_id in self.steps
            ],
            "timeline": list(self.timeline),
            "failures": list(self.failures),
            "reviews": list(self.reviews),
            "undecided": list(self.undecided),
            "invalidations": list(self.invalidations),
            "post_end_events": list(self.post_end_events),
            "post_end_risks": list(self.post_end_risks),
            "frozen": bool(self.ended),
            "reasons": [
                item["message"]
                for item in self.failures + self.reviews + self.undecided
            ],
            "evidence_source": self.identity.get("evidence_source") or "simulated",
            "independent_verification": False,
            "simulated_detector": bool(self.identity.get("simulated_detector", True)),
        }


def replay_events(snapshot: dict, identity: dict, events: list[dict]) -> dict[str, Any]:
    bound = dict(identity)
    issues = identity_snapshot_issues(bound, snapshot)
    if issues:
        run = WorkflowRun(snapshot, bound)
        for item in issues:
            run._mark_review(item["code"], item["reason"])
        report = run.conclude()
        report["result"] = "REVIEW"
        report["release_allowed"] = False
        return report
    ingested = ingest_events(events, bound, snapshot.get("station") or {})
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
            if "回执" in item["reason"]:
                run._mark_ng(None, "receipt_conflict", item["reason"])
        run.positive_blocked = True
    if ingested["foreign"]:
        run.timeline.append(
            {"kind": "foreign_ignored", "event_ids": list(ingested["foreign"])}
        )
        if not ingested["accepted"]:
            run._mark_review("foreign_only", "当前运行没有可接受的本事件证据")
    ordered, order_issues = order_events(ingested["accepted"])
    if order_issues:
        run.positive_blocked = True
        for item in order_issues:
            run._mark_review("continuity", item["reason"], path=item["path"])
    for group in group_events_by_time(ordered):
        if len(group) == 1:
            run.group_frozen = None
            run.group_passed = set()
            _apply_with_origin(run, group[0])
            continue
        run.group_frozen = dict(run.step_state)
        run.group_passed = set()
        for event in group:
            _apply_with_origin(run, event)
        run.group_frozen = None
        run.group_passed = set()
        run._refresh_ready()
    report = run.conclude()
    report["duplicates"] = ingested["duplicates"]
    report["conflicts"] = ingested["conflicts"]
    report["foreign_events"] = ingested["foreign"]
    report["release_allowed"] = False
    return report


def _apply_with_origin(run: WorkflowRun, event: dict) -> None:
    failures, reviews, timeline = len(run.failures), len(run.reviews), len(run.timeline)
    run.apply(event)
    for item in (
        run.failures[failures:] + run.reviews[reviews:] + run.timeline[timeline:]
    ):
        item.setdefault("event_id", event["event_id"])


def _step_index(report: dict) -> tuple[dict[str, dict], list[str]]:
    indexed: dict[str, dict] = {}
    duplicates: list[str] = []
    for item in report.get("steps") or []:
        if not isinstance(item, dict) or not item.get("step_id"):
            continue
        step_id = str(item.get("step_id"))
        if step_id in indexed:
            duplicates.append(step_id)
            continue
        indexed[step_id] = item
    return indexed, duplicates


def _evidence_signature(items: list) -> list[dict[str, Any]]:
    signed = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        signed.append(
            {
                "event_id": item.get("event_id"),
                "instance_id": item.get("instance_id"),
                "fact": item.get("fact"),
                "part_no": item.get("part_no"),
                "slot_id": item.get("slot_id"),
                "hole_id": item.get("hole_id"),
                "receipt_id": item.get("receipt_id"),
                "code": item.get("code"),
                "role": item.get("role"),
            }
        )
    return signed


def review_claimed_report(
    snapshot: dict, identity: dict, events: list[dict], claimed: dict
) -> dict[str, Any]:
    """服务端独立复核：重放同一份有序证据，不信任客户端总结果。"""
    recomputed = replay_events(snapshot, identity, events)
    diffs: list[dict[str, Any]] = []
    if not isinstance(claimed.get("identity"), dict):
        diffs.append({"path": "identity", "reason": "声称报告缺少完整运行身份"})
    if claimed.get("result") != recomputed.get("result"):
        diffs.append(
            {
                "path": "result",
                "claimed": claimed.get("result"),
                "recomputed": recomputed.get("result"),
            }
        )
    if claimed.get("release_allowed") is not False:
        diffs.append(
            {"path": "release_allowed", "claimed": claimed.get("release_allowed")}
        )
    if claimed.get("config_revision") != recomputed.get("config_revision"):
        diffs.append(
            {
                "path": "config_revision",
                "claimed": claimed.get("config_revision"),
                "recomputed": recomputed.get("config_revision"),
            }
        )
    if claimed.get("rule_version") != recomputed.get("rule_version"):
        diffs.append(
            {
                "path": "rule_version",
                "claimed": claimed.get("rule_version"),
                "recomputed": recomputed.get("rule_version"),
            }
        )
    claimed_identity = (
        claimed.get("identity") if isinstance(claimed.get("identity"), dict) else {}
    )
    recomputed_identity = recomputed.get("identity") or {}
    for key in (
        "run_id",
        "workorder_id",
        "work_order_sn",
        "template_revision",
        "station_code",
        "attempt_id",
    ):
        if claimed_identity.get(key) != recomputed_identity.get(key):
            diffs.append(
                {
                    "path": f"identity.{key}",
                    "reason": "运行身份字段缺失或不一致",
                }
            )
    claimed_steps, claimed_dupes = _step_index(claimed)
    recomputed_steps, _recomputed_dupes = _step_index(recomputed)
    if claimed_dupes:
        diffs.append(
            {"path": "steps", "reason": "步骤 ID 重复", "claimed": claimed_dupes}
        )
    if set(claimed_steps) != set(recomputed_steps):
        diffs.append(
            {
                "path": "steps",
                "claimed": sorted(claimed_steps),
                "recomputed": sorted(recomputed_steps),
            }
        )
    for step_id, expected in recomputed_steps.items():
        actual = claimed_steps.get(step_id) or {}
        if actual.get("state") != expected.get("state"):
            diffs.append(
                {
                    "path": f"steps.{step_id}.state",
                    "claimed": actual.get("state"),
                    "recomputed": expected.get("state"),
                }
            )
        if list(actual.get("depends_on") or []) != list(
            expected.get("depends_on") or []
        ):
            diffs.append({"path": f"steps.{step_id}.depends_on"})
        if _evidence_signature(actual.get("evidence") or []) != _evidence_signature(
            expected.get("evidence") or []
        ):
            diffs.append({"path": f"steps.{step_id}.evidence.instance_id"})
        if list(actual.get("instances") or []) != list(expected.get("instances") or []):
            diffs.append(
                {
                    "path": f"steps.{step_id}.instances",
                    "claimed": actual.get("instances"),
                    "recomputed": expected.get("instances"),
                }
            )
    if list(claimed.get("invalidations") or []) != list(
        recomputed.get("invalidations") or []
    ):
        diffs.append({"path": "invalidations"})
    if [item.get("code") for item in claimed.get("failures") or []] != [
        item.get("code") for item in recomputed.get("failures") or []
    ]:
        diffs.append({"path": "failures"})
    if [item.get("code") for item in claimed.get("reviews") or []] != [
        item.get("code") for item in recomputed.get("reviews") or []
    ]:
        diffs.append({"path": "reviews"})
    matched = (
        not diffs
        and claimed.get("release_allowed") is False
        and recomputed.get("release_allowed") is False
    )
    return {
        "matched": matched,
        "diffs": diffs,
        "recomputed": recomputed,
        "claimed_result": claimed.get("result"),
        "release_allowed": False,
    }


def compile_and_replay(
    document: dict, station_code: str, identity: dict, events: list[dict]
) -> dict[str, Any]:
    snapshot = compile_station(document, station_code)
    return replay_events(snapshot, identity, events)
