"""单件旁路判定：依赖图、实例计数、失效传播与检查点结论。"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from shared.workflow.compat import WORKFLOW_SCHEMA
from shared.workflow.events import ingest_events, order_events
from shared.workflow.geometry import locate_slot
from shared.workflow.schema import compile_station

STEP_WAITING = "waiting"
STEP_READY = "ready"
STEP_PASSED = "passed"
STEP_INVALID = "invalidated"
STEP_NG = "ng"
STEP_REVIEW = "review"


def _reason(code: str, message: str, **extra: Any) -> dict[str, Any]:
    payload = {"code": code, "message": message}
    payload.update(extra)
    return payload


class WorkflowRun:
    """一件产品在一个工位快照上的旁路执行。结果永不放行。"""

    def __init__(self, snapshot: dict, identity: dict) -> None:
        if snapshot.get("schema_version") != WORKFLOW_SCHEMA:
            raise ValueError("只能在 workflow.v1 快照上启动旁路运行")
        if snapshot.get("mode") != "offline_shadow" or snapshot.get("release_allowed") is not False:
            raise ValueError("旁路运行必须保持 offline_shadow 且禁止放行")
        self.snapshot = deepcopy(snapshot)
        self.identity = deepcopy(identity)
        self.process = self.snapshot["process"]
        self.station = self.snapshot["station"]
        self.slots: dict[str, list[float]] = dict(self.station.get("slots") or {})
        self.steps = {step["step_id"]: deepcopy(step) for step in self.process.get("steps") or []}
        self.materials = {
            item["part_no"]: item for item in self.process.get("materials") or [] if isinstance(item, dict)
        }
        self.controlled = list(self.process.get("controlled_slots") or list(self.slots))
        self.step_state = {step_id: STEP_WAITING for step_id in self.steps}
        self.step_evidence: dict[str, list[dict]] = {step_id: [] for step_id in self.steps}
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
        self._apply_branches()
        self._refresh_ready()

    def _apply_branches(self) -> None:
        branches = self.process.get("branches") or []
        if not branches:
            return
        frozen = self.identity.get("product_attrs")
        if not isinstance(frozen, dict):
            self.branch_blocked = True
            self.reviews.append(_reason("branch_basis_missing", "换型分支缺少已冻结产品属性，不得默认跳过"))
            return
        enabled: set[str] = set()
        matched = False
        for branch in branches:
            attribute = branch.get("attribute")
            if attribute not in frozen:
                self.branch_blocked = True
                self.reviews.append(_reason("branch_basis_missing", f"缺少冻结属性 {attribute}，不得默认跳过"))
                return
            if frozen.get(attribute) == branch.get("equals"):
                matched = True
                enabled.update(branch.get("enable_steps") or [])
        if not matched:
            self.branch_blocked = True
            self.reviews.append(_reason("branch_unmatched", "冻结属性未命中任何分支，不得默认跳过"))
            return
        for step_id in list(self.steps):
            if step_id not in enabled:
                self.steps[step_id]["optional"] = True

    def _deps_satisfied(self, step: dict) -> bool:
        return all(self.step_state.get(dep) == STEP_PASSED for dep in step.get("depends_on") or [])

    def _refresh_ready(self) -> None:
        for step_id, step in self.steps.items():
            if self.step_state[step_id] in {STEP_PASSED, STEP_NG, STEP_INVALID, STEP_REVIEW}:
                continue
            self.step_state[step_id] = STEP_READY if self._deps_satisfied(step) else STEP_WAITING

    def _allowed_slots(self, part_no: str | None) -> list[str]:
        if not part_no:
            return []
        material = self.materials.get(part_no) or {}
        allowed = list(material.get("allowed_slots") or [])
        substitutes = material.get("substitutes") or []
        for other in substitutes:
            allowed.extend((self.materials.get(other) or {}).get("allowed_slots") or [])
        return allowed

    def _mark_ng(self, step_id: str | None, code: str, message: str, **extra: Any) -> None:
        if step_id and step_id in self.step_state and self.step_state[step_id] not in {STEP_PASSED, STEP_INVALID}:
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
                if step_id in (step.get("depends_on") or []) and self.step_state[other_id] == STEP_PASSED:
                    self._invalidate(other_id, f"前置步骤 {step_id} 已失效", event_id)
        for instance_id, owner in list(self.used_instances.items()):
            if owner == step_id:
                self.used_instances.pop(instance_id, None)

    def _track(self, instance_id: str) -> dict:
        track = self.tracks.get(instance_id)
        if track is None:
            track = {
                "instance_id": instance_id,
                "part_no": None,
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
            self._mark_review("observe_invalid", "观察事件缺少实例列表", event_id=event.get("event_id"))
            return
        visible_ids = set()
        occupancy: dict[str, list[str]] = {slot_id: [] for slot_id in self.slots}
        unknown_in_control = False
        occluded_slots: set[str] = set()
        for raw in instances:
            if not isinstance(raw, dict) or not raw.get("instance_id"):
                self._mark_review("instance_invalid", "观察实例缺少 instance_id", event_id=event.get("event_id"))
                continue
            instance_id = str(raw["instance_id"])
            visible_ids.add(instance_id)
            track = self._track(instance_id)
            part_no = raw.get("part_no")
            identity_state = str(raw.get("identity") or ("confirmed" if part_no else "unknown"))
            if part_no:
                track["part_no"] = str(part_no)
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
            elif raw.get("center") is not None and locate_slot(raw.get("center"), self.slots) is None:
                pass
            previous_slot = track["last_slot"]
            if (
                previous_slot
                and previous_slot != slot_id
                and previous_slot in track["confirmed_slots"]
                and previous_slot in self.retain_slots
            ):
                owner = self.used_instances.get(instance_id)
                if owner:
                    self._invalidate(owner, "已装物料被取出或换位", str(event.get("event_id")))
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
                and previous_slot in self.retain_slots
                and track.get("visible")
            ):
                owner = self.used_instances.get(instance_id)
                if owner:
                    self._invalidate(owner, "已装物料离开视野且目标槽可见为空", str(event.get("event_id")))

        self._evaluate_place_like(event, occupancy)
        self._evaluate_pick(event)
        if unknown_in_control:
            self._mark_review("identity_unknown", "受控区出现无法确认身份的相似物料", event_id=event.get("event_id"))
        self.timeline.append({
            "kind": "observe",
            "event_id": event.get("event_id"),
            "captured_at": event.get("captured_at"),
            "occupancy": occupancy,
            "occluded_slots": sorted(occluded_slots),
        })

    def _evaluate_pick(self, event: dict) -> None:
        for step_id, step in self.steps.items():
            if step.get("capability") != "pick" or self.step_state[step_id] != STEP_READY:
                continue
            source = step.get("source_slot") or step.get("slot_id")
            part_no = step.get("part_no")
            required = int(step.get("stable_frames") or 3)
            for track in self.tracks.values():
                if part_no and track.get("part_no") != part_no:
                    continue
                if track.get("identity") != "confirmed":
                    continue
                if not source or not track["seen_in"].get(source):
                    continue
                if track["departed"].get(source) and track["stable"].get(source, 0) == 0:
                    if track.get("last_slot") != source:
                        self._confirm_step(step_id, track, event, "departed_source")
                        break
            _ = required

    def _confirm_step(self, step_id: str, track: dict, event: dict, fact: str) -> None:
        instance_id = track["instance_id"]
        owner = self.used_instances.get(instance_id)
        owner_slot = self.steps.get(owner or "", {}).get("slot_id")
        current_slot = track.get("last_slot")
        if owner and owner != step_id and owner_slot and current_slot == owner_slot:
            self._mark_ng(step_id, "instance_reused", "同一个实例不能同时填满两处要求", instance_id=instance_id)
            return
        if self.step_state[step_id] == STEP_PASSED:
            return
        self.step_state[step_id] = STEP_PASSED
        self.used_instances[instance_id] = step_id
        slot_id = self.steps[step_id].get("slot_id")
        if slot_id:
            track["confirmed_slots"].add(slot_id)
        evidence = {
            "step_id": step_id,
            "fact": fact,
            "instance_id": instance_id,
            "part_no": track.get("part_no"),
            "slot_id": slot_id,
            "event_id": event.get("event_id"),
            "captured_at": event.get("captured_at"),
        }
        self.step_evidence[step_id].append(evidence)
        self.timeline.append({"kind": "step_passed", **evidence})
        self._refresh_ready()

    def _evaluate_place_like(self, event: dict, occupancy: dict[str, list[str]]) -> None:
        for step_id, step in self.steps.items():
            capability = step.get("capability")
            if capability not in {"place", "transfer", "presence", "count"}:
                continue
            if self.step_state[step_id] not in {STEP_READY, STEP_WAITING}:
                continue
            slot_id = step.get("slot_id")
            part_no = step.get("part_no")
            stable_needed = int(step.get("stable_frames") or 3)
            qty = int(step.get("required_qty") or 1)
            if not slot_id:
                continue
            matched: list[dict] = []
            for instance_id in occupancy.get(slot_id) or []:
                track = self.tracks[instance_id]
                if track.get("identity") != "confirmed" or not track.get("part_no"):
                    continue
                if part_no and track.get("part_no") != part_no:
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
                if capability in {"place", "transfer"} and not track["outside"].get(slot_id):
                    continue
                if capability == "transfer":
                    source = step.get("source_slot")
                    if source and not track["departed"].get(source) and not track["seen_in"].get(source):
                        continue
                if track["stable"].get(slot_id, 0) >= stable_needed:
                    matched.append(track)
            if self.step_state[step_id] == STEP_WAITING and matched and capability in {"place", "transfer"}:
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
            if len(unique) >= qty:
                self._confirm_step(step_id, unique[0], event, "placed_in_slot")

        self._check_wrong_slot_parts(event, occupancy)

    def _check_wrong_slot_parts(self, event: dict, occupancy: dict[str, list[str]]) -> None:
        for slot_id, instance_ids in occupancy.items():
            for instance_id in instance_ids:
                track = self.tracks[instance_id]
                part_no = track.get("part_no")
                if track.get("identity") != "confirmed" or not part_no:
                    continue
                allowed = self._allowed_slots(str(part_no))
                if allowed and slot_id not in allowed and track["stable"].get(slot_id, 0) >= 3:
                    self._mark_ng(
                        None,
                        "slot_mismatch",
                        f"物料 {part_no} 进入不允许的槽位 {slot_id}",
                        slot_id=slot_id,
                        part_no=part_no,
                        instance_id=instance_id,
                        event_id=event.get("event_id"),
                    )

    def _checkpoint(self, event: dict) -> None:
        self.checkpoint_seen = True
        inspect_steps = [
            step_id for step_id, step in self.steps.items() if step.get("capability") == "inspect"
        ]
        occupancy: dict[str, list[dict]] = {slot_id: [] for slot_id in self.controlled}
        extras: list[dict] = []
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
            elif track.get("visible") and track.get("part_no") and slot_id is None:
                extras.append(track)
        if event.get("tracking_lost") is True:
            self._mark_review("track_lost", "产品跟踪中断，检查点不能确认", event_id=event.get("event_id"))
        if event.get("occluded") is True or occluded:
            self._mark_review("occluded", "合盒前关键位置被遮挡，不能把遮挡当作已移除或漏装", event_id=event.get("event_id"))
        if unknown:
            self._mark_review("identity_unknown", "必要的物料身份不能确认", event_id=event.get("event_id"))

        expected_parts = {
            step.get("slot_id"): step.get("part_no")
            for step in self.steps.values()
            if step.get("capability") in {"place", "transfer", "presence", "count"} and step.get("slot_id")
        }
        retain_slots = self.retain_slots or set(expected_parts)
        for slot_id in self.controlled:
            holders = occupancy.get(slot_id) or []
            expected = expected_parts.get(slot_id) if slot_id in retain_slots else None
            confirmed = [item for item in holders if item.get("identity") == "confirmed"]
            if expected:
                matching = [item for item in confirmed if item.get("part_no") == expected]
                wrong = [item for item in confirmed if item.get("part_no") != expected]
                if wrong:
                    self._mark_ng(None, "mix", f"槽位 {slot_id} 出现错料", slot_id=slot_id)
                if len(matching) > 1 or (len(confirmed) > 1 and self.process.get("forbid_extra_parts", True)):
                    self._mark_ng(None, "over_qty", f"槽位 {slot_id} 物料超量", slot_id=slot_id)
                if not matching and not occluded and not unknown:
                    self._mark_ng(None, "missing", f"检查点确认槽位 {slot_id} 缺少 {expected}", slot_id=slot_id)
            elif confirmed and self.process.get("forbid_extra_parts", True):
                allowed_here = {
                    step.get("part_no")
                    for step in self.steps.values()
                    if step.get("slot_id") == slot_id and step.get("part_no")
                }
                unexpected = [item for item in confirmed if item.get("part_no") not in allowed_here]
                if unexpected:
                    self._mark_ng(None, "extra", f"受控槽位 {slot_id} 出现多余物料", slot_id=slot_id)

        controlled_instances = [
            track for track in self.tracks.values()
            if track.get("visible") and not track.get("occluded") and track.get("last_slot") in self.controlled
        ]
        allowed_parts = {step.get("part_no") for step in self.steps.values() if step.get("part_no")}
        for track in controlled_instances:
            part_no = track.get("part_no")
            if part_no and allowed_parts and part_no not in allowed_parts and self.process.get("forbid_extra_parts", True):
                self._mark_ng(None, "mix", f"受控区混入物料 {part_no}", part_no=part_no, slot_id=track.get("last_slot"))
        part_counts: dict[str, int] = {}
        for track in controlled_instances:
            part_no = track.get("part_no")
            if part_no:
                part_counts[part_no] = part_counts.get(part_no, 0) + 1
        for step in self.steps.values():
            part_no = step.get("part_no")
            qty = int(step.get("required_qty") or 1)
            if part_no and part_counts.get(part_no, 0) > qty:
                self._mark_ng(None, "over_qty", f"受控区物料 {part_no} 超量", part_no=part_no)

        for step_id in inspect_steps:
            step = self.steps[step_id]
            if not self._deps_satisfied(step) and not self.failures:
                missing_deps = [dep for dep in step.get("depends_on") or [] if self.step_state.get(dep) != STEP_PASSED]
                if missing_deps:
                    self._mark_ng(step_id, "checkpoint_precondition", "检查点前置步骤当前无效", missing=missing_deps)
            require_slots = step.get("require_current_slots") or []
            for slot_id in require_slots:
                holders = occupancy.get(slot_id) or []
                if not holders and not occluded and not unknown:
                    self._mark_ng(step_id, "missing", f"检查点要求槽位 {slot_id} 当前有效", slot_id=slot_id)
            if self.step_state[step_id] == STEP_READY and not self.failures and not self.reviews:
                self.step_state[step_id] = STEP_PASSED
                self.timeline.append({
                    "kind": "step_passed",
                    "step_id": step_id,
                    "fact": "checkpoint_clear",
                    "event_id": event.get("event_id"),
                    "captured_at": event.get("captured_at"),
                })
        self.timeline.append({"kind": "checkpoint", "event_id": event.get("event_id")})

    def apply(self, event: dict) -> None:
        kind = event.get("kind")
        if kind == "observe":
            self._observe(event)
        elif kind == "checkpoint":
            self._checkpoint(event)
        elif kind == "stream_gap":
            self.positive_blocked = True
            self._mark_review("stream_gap", "采集断流，连续性未核清", event_id=event.get("event_id"))
        elif kind == "restart":
            if event.get("continuity_proven") is not True:
                self.positive_blocked = True
                self._mark_review("restart_unproven", "程序重启后无法证明连续性，停止正向确认", event_id=event.get("event_id"))
        elif kind == "end":
            self.ended = True
        elif kind in {"scan", "device_result"}:
            self._mark_review("capability_unused", "本事件类型需对应能力步骤消费", event_id=event.get("event_id"))
        self._refresh_ready()

    def conclude(self) -> dict[str, Any]:
        required = [step_id for step_id, step in self.steps.items() if step.get("optional") is not True]
        unfinished = [step_id for step_id in required if self.step_state[step_id] not in {STEP_PASSED}]
        if not self.checkpoint_seen:
            self.undecided.append(_reason("no_checkpoint", "录像提前结束且未到检查点"))
        if self.positive_blocked and not self.failures:
            self._mark_review("positive_blocked", "连续性或时钟未核清，不得正向确认")
        if unfinished and self.checkpoint_seen and not self.reviews:
            for step_id in unfinished:
                if self.step_state[step_id] not in {STEP_NG, STEP_INVALID}:
                    self._mark_ng(step_id, "incomplete", f"检查点时步骤 {step_id} 未完成")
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
                    "workorder_id", "run_id", "station_code", "sop_template_id",
                    "template_revision", "attempt_id", "product_model",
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
            "reasons": [item["message"] for item in self.failures + self.reviews + self.undecided],
            "evidence_source": self.identity.get("evidence_source") or "simulated",
            "independent_verification": False,
            "simulated_detector": bool(self.identity.get("simulated_detector", True)),
        }


def replay_events(snapshot: dict, identity: dict, events: list[dict]) -> dict[str, Any]:
    ingested = ingest_events(events, identity)
    run = WorkflowRun(snapshot, identity)
    if ingested["invalid"]:
        run.reviews.append(_reason("invalid_input", "输入本身损坏，另计无效样本"))
        report = run.conclude()
        report["result"] = "REVIEW"
        report["invalid"] = ingested["invalid"]
        report["release_allowed"] = False
        return report
    if ingested["conflicts"]:
        for item in ingested["conflicts"]:
            run._mark_review("event_conflict", item["reason"], event_id=item["event_id"])
        run.positive_blocked = True
    if ingested["foreign"]:
        run.timeline.append({"kind": "foreign_ignored", "event_ids": list(ingested["foreign"])})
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


def review_claimed_report(snapshot: dict, identity: dict, events: list[dict], claimed: dict) -> dict[str, Any]:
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


def compile_and_replay(document: dict, station_code: str, identity: dict, events: list[dict]) -> dict[str, Any]:
    snapshot = compile_station(document, station_code)
    identity = {**identity, "template_revision": snapshot["config_revision"], "station_code": station_code}
    return replay_events(snapshot, identity, events)
