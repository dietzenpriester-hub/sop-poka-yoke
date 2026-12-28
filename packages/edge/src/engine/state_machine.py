"""SOP 有限状态机（含防抖机制）"""

import time
from dataclasses import dataclass, field, fields
from enum import Enum

from loguru import logger

from src.engine.transition_guard import StepTransitionGuard


class SOPStatus(Enum):
    IDLE = "idle"
    RUNNING = "running"
    STEP_OK = "step_ok"
    STEP_NG = "step_ng"
    ERROR = "error"
    OVERRIDE = "override"
    TIMEOUT = "timeout"
    COMPLETE = "complete"


@dataclass
class StepDefinition:
    index: int
    name: str
    description: str = ""
    required_objects: list[str] = field(default_factory=list)
    action_type: str = ""
    timeout_seconds: float = 120.0
    is_optional: bool = False
    ok_criteria: str = ""
    ng_criteria: str = ""
    reference_frame_url: str = ""
    reference_frame_b64: str = ""
    reference_frame_timestamp: float = 0.0
    evidence_mode: str = "vlm"
    object_class: str = ""
    detection_classes: list[str] = field(default_factory=list)
    source_roi: list[float] = field(default_factory=list)
    target_roi: list[float] = field(default_factory=list)
    min_displacement: float = 0.06
    stable_frames: int = 3
    allow_disappearance: bool = False
    visual_fingerprint: dict = field(default_factory=dict)
    reference_clip: dict = field(default_factory=dict)


@dataclass
class StepResult:
    step_index: int
    step_name: str
    result: str
    confidence: float
    timestamp: float
    video_clip_url: str = ""
    snapshot_url: str = ""


_STEP_KW_FIELDS = {f.name for f in fields(StepDefinition)} - {"index"}


class SOPStateMachine:
    MIN_CONFIDENCE = 0.75

    def __init__(
        self,
        sop_template: dict,
        debounce_seconds: float = 0.5,
        ng_tolerance: int = 3,
        global_detect: bool = False,
        min_consecutive_pass: int = 3,
        timeout_stops_line: bool = False,
        transition_guard_enabled: bool = False,
        transition_window_seconds: float = 8.0,
        ng_min_confidence: float = 0.0,
    ) -> None:
        self.template_name = sop_template["name"]
        self.steps = []
        for i, raw in enumerate(sop_template["steps"]):
            step = raw if isinstance(raw, dict) else {}
            filtered = {k: v for k, v in step.items() if k in _STEP_KW_FIELDS}
            filtered.setdefault("name", f"步骤{i + 1}")
            self.steps.append(StepDefinition(index=i, **filtered))
        self.debounce_seconds = debounce_seconds
        self.ng_tolerance = ng_tolerance
        self.global_detect = global_detect
        self.min_consecutive_pass = max(min_consecutive_pass, 1)
        self.ng_min_confidence = min(1.0, max(0.0, ng_min_confidence))
        self.transition_guard = StepTransitionGuard(enabled=transition_guard_enabled)
        self.transition_window_seconds = max(0.0, float(transition_window_seconds))
        # 默认不停线：防呆判的是动作对错，不是节拍快慢
        self.timeout_stops_line = timeout_stops_line
        self.status = SOPStatus.IDLE
        self.current_step_index = 0
        self.completed_indices: set[int] = set()
        self.results: list[StepResult] = []
        self.work_order_sn: str | None = None
        self.start_time: float | None = None
        self._step_start_time: float | None = None
        self._step_started_monotonic: float | None = None
        self._pending_match: dict | None = None
        self._pending_since: float = 0.0
        self._consecutive_ng: int = 0
        self._pending_ng_type: str = ""
        self._consecutive_ok: int = 0
        self._timeout_warned_index: int | None = None
        self._transition_precondition_elapsed: float | None = None

    def load_template(self, sop_template: dict) -> None:
        """动态加载新的 SOP 模板（仅在 IDLE 状态允许）。"""
        if self.status != SOPStatus.IDLE:
            logger.warning("状态机非 IDLE（当前={}），拒绝重载模板", self.status.value)
            return
        self.template_name = sop_template["name"]
        self.steps = []
        for i, raw in enumerate(sop_template["steps"]):
            step = raw if isinstance(raw, dict) else {}
            filtered = {k: v for k, v in step.items() if k in _STEP_KW_FIELDS}
            filtered.setdefault("name", f"步骤{i + 1}")
            self.steps.append(StepDefinition(index=i, **filtered))
        logger.info("已重载 SOP 模板: {} ({} 步)", self.template_name, len(self.steps))

    def start(self, work_order_sn: str) -> None:
        self.work_order_sn = work_order_sn
        self.status = SOPStatus.RUNNING
        self.current_step_index = 0
        self.completed_indices = set()
        self.results = []
        self.start_time = time.time()
        self.restart_step_timer()
        self._pending_match = None
        self._pending_since = 0.0
        self._consecutive_ng = 0
        self._pending_ng_type = ""
        self._consecutive_ok = 0
        self._timeout_warned_index = None
        self._transition_precondition_elapsed = None
        self.transition_guard.reset()
        logger.info(
            "工单开始: SN={}, SOP={}, 全局检测={}, 连续通过要求={}",
            work_order_sn,
            self.template_name,
            self.global_detect,
            self.min_consecutive_pass,
        )

    def get_current_step(self) -> StepDefinition | None:
        if self.current_step_index < len(self.steps):
            return self.steps[self.current_step_index]
        return None

    def restart_step_timer(self) -> None:
        """同时保留审计壁钟时间，并用单调时钟计算节拍。"""
        self._step_start_time = time.time()
        self._step_started_monotonic = time.monotonic()

    def step_elapsed_seconds(self) -> float:
        if self._step_started_monotonic is None:
            return 0.0
        return max(0.0, time.monotonic() - self._step_started_monotonic)

    def process_action(self, action_result: dict) -> dict:
        if self.status == SOPStatus.STEP_NG:
            return {
                "type": "blocked",
                "reason": "STEP_NG 需要 reset 或 override 后才能继续",
            }
        if self.status == SOPStatus.TIMEOUT:
            return {
                "type": "blocked",
                "reason": "TIMEOUT 需要 reset 或 override 后才能继续",
            }
        if self.status not in (SOPStatus.RUNNING, SOPStatus.STEP_OK):
            return {"event": "ignored", "message": f"当前状态 {self.status.value} 不接受动作（请先 override 或 reset）"}
        current_step = self.get_current_step()
        if not current_step:
            return {"event": "error", "message": "无更多步骤"}

        matches = action_result.get("matches_expected") is True
        confidence = action_result.get("confidence", 0.0)
        ng_violation = bool(action_result.get("ng_violation", False))
        needs_human_review = bool(action_result.get("needs_human_review", False))
        # 匹配与 NG 同时成立、或结果已标记待复核时，不得累计正向步骤。
        if needs_human_review or (matches and ng_violation):
            if self._consecutive_ok > 0:
                logger.info("待复核，清空连续OK计数（步骤 [{}]）", current_step.name)
            self._consecutive_ok = 0
            return {
                "event": "needs_review",
                "message": "判定冲突或待复核，不累计正向步骤",
                "confidence": confidence,
                "needs_human_review": True,
            }
        evidence_source = str(action_result.get("evidence_source") or "")
        # 参考序列对齐已在引擎内验证了开始态 -> 过程 -> 结束态的时序转移，
        # 不再强制它伪造 held/at_target 等动作类别专用字段。
        reference_transition_verified = evidence_source == "reference_alignment" and bool(
            action_result.get("matches_expected", False)
        )
        transition = (
            self.transition_guard.evaluate(self.current_step_index, "", action_result)
            if reference_transition_verified
            else self.transition_guard.evaluate(
                self.current_step_index,
                current_step.action_type,
                action_result,
            )
        )
        step_elapsed = action_result.get("_step_elapsed_seconds")
        if (
            transition.precondition_seen
            and self._transition_precondition_elapsed is None
            and isinstance(step_elapsed, (int, float))
            and not isinstance(step_elapsed, bool)
        ):
            self._transition_precondition_elapsed = float(step_elapsed)
        transition_age = (
            float(step_elapsed) - self._transition_precondition_elapsed
            if isinstance(step_elapsed, (int, float))
            and not isinstance(step_elapsed, bool)
            and self._transition_precondition_elapsed is not None
            else None
        )
        transition_expired = (
            not reference_transition_verified
            and self.transition_guard.enabled
            and self.transition_guard.requires_transition(current_step.action_type.strip().lower())
            and self.transition_window_seconds > 0
            and transition_age is not None
            and transition_age > self.transition_window_seconds
        )
        if matches and confidence >= self.MIN_CONFIDENCE and transition_expired:
            self._consecutive_ok = 0
            self._consecutive_ng = 0
            self._pending_ng_type = ""
            return {
                "event": "transition_expired",
                "message": (
                    f"动作转移超过 {self.transition_window_seconds:.1f}s 有效窗口，"
                    "拒绝用后续重复动作补做旧步骤"
                ),
                "confidence": confidence,
                "step_elapsed_seconds": float(step_elapsed),
                "transition_age_seconds": transition_age,
                "needs_human_review": True,
            }
        if matches and confidence >= self.MIN_CONFIDENCE and not transition.allowed:
            self._consecutive_ok = 0
            self._consecutive_ng = 0
            self._pending_ng_type = ""
            return {
                "event": "transition_pending",
                "message": f"等待步骤状态转移证据: {transition.reason}",
                "confidence": confidence,
                "transition_reason": transition.reason,
            }
        if matches and confidence >= self.MIN_CONFIDENCE:
            self._consecutive_ng = 0
            self._consecutive_ok += 1
            # 几何证据已在 MotionEvidenceEngine 内按 stable_frames 做过时序防抖，
            # 若再套用 VLM 的连续通过次数，会重复防抖并在暂时遮挡时漏判。
            required_passes = (
                1
                if evidence_source in {"geometry", "reference_alignment"}
                else self.min_consecutive_pass
            )
            logger.info(
                "动作匹配 ({}/{}): 步骤 [{}], conf={:.2f}",
                self._consecutive_ok,
                required_passes,
                current_step.name,
                confidence,
            )

            if self._consecutive_ok < required_passes:
                return {
                    "event": "matching",
                    "message": f"动作匹配中 ({self._consecutive_ok}/{required_passes})",
                    "confidence": confidence,
                }

            self._consecutive_ok = 0
            self.results.append(
                StepResult(
                    step_index=self.current_step_index,
                    step_name=current_step.name,
                    result="OK",
                    confidence=confidence,
                    timestamp=time.time(),
                )
            )
            self.current_step_index += 1
            self.restart_step_timer()
            self._timeout_warned_index = None
            self._transition_precondition_elapsed = None
            if self.current_step_index >= len(self.steps):
                self.status = SOPStatus.COMPLETE
                logger.info("工单完成: SN={}", self.work_order_sn)
                return {"event": "complete", "message": "所有步骤已完成"}
            self.status = SOPStatus.STEP_OK
            return {
                "event": "step_ok",
                "message": f"步骤 {current_step.name} 完成",
                "next_step": self.steps[self.current_step_index].name,
            }

        if self._consecutive_ok > 0:
            logger.info("匹配中断 (连续OK {} → 0)，重新计数", self._consecutive_ok)
        self._consecutive_ok = 0
        # 只有明确报出缺陷才算做错。idle=false 但没有 ng_violation，仍是「还没做」
        if not ng_violation:
            if self._consecutive_ng:
                logger.info("未检出缺陷，清空连续 NG 计数（步骤 [{}]）", current_step.name)
            self._consecutive_ng = 0
            self._pending_ng_type = ""
            return {
                "event": "observing",
                "message": f"等待中，尚未执行 [{current_step.name}]",
                "confidence": confidence,
            }

        violation_type = str(action_result.get("violation_type") or "unspecified").strip().lower()
        if confidence < self.ng_min_confidence:
            self._consecutive_ng = 0
            self._pending_ng_type = ""
            return {
                "event": "ng_review",
                "message": f"疑似缺陷但置信度不足 ({confidence:.2f}<{self.ng_min_confidence:.2f})",
                "confidence": confidence,
                "violation_type": violation_type,
            }
        if violation_type != self._pending_ng_type:
            self._pending_ng_type = violation_type
            self._consecutive_ng = 1
        else:
            self._consecutive_ng += 1
        if self._consecutive_ng < self.ng_tolerance:
            logger.info(
                "动作不匹配 ({}/{}): 期望 [{}]，继续观察", self._consecutive_ng, self.ng_tolerance, current_step.name
            )
            return {
                "event": "ng_pending",
                "message": f"动作不匹配 ({self._consecutive_ng}/{self.ng_tolerance})",
                "confidence": confidence,
                "violation_type": violation_type,
            }
        self.status = SOPStatus.STEP_NG
        self._consecutive_ng = 0
        self._pending_ng_type = ""
        return {
            "event": "step_ng",
            "message": f"动作不匹配: 期望 [{current_step.name}]",
            "confidence": confidence,
            "violation_type": violation_type,
        }

    def process_global_action(self, action_result: dict) -> dict:
        """全局检测模式：操作员可以以任意顺序完成步骤。"""
        if self.status not in (SOPStatus.RUNNING, SOPStatus.STEP_OK):
            return {"event": "ignored", "message": f"当前状态 {self.status.value} 不接受动作"}

        matched_step = action_result.get("matched_step", -1)
        confidence = action_result.get("confidence", 0.0)
        action_desc = action_result.get("action", "")
        needs_human_review = bool(action_result.get("needs_human_review", False))
        if type(matched_step) is not int or type(confidence) not in (int, float) or not 0 <= confidence <= 1:
            return {"event": "needs_review", "needs_human_review": True, "message": "无效步骤或置信度"}
        matches_expected = action_result.get("matches_expected", matched_step >= 0)
        idle = bool(action_result.get("idle", False))
        ng_violation = bool(action_result.get("ng_violation", False))
        interlock_reasons = action_result.get("interlock_reasons") or []

        # 闭锁、待复核或匹配/NG 冲突时，不能仅凭 matched_step 记为步骤完成。
        if needs_human_review or (bool(matches_expected) and ng_violation):
            return {
                "event": "needs_review",
                "message": f"全局判定待复核: {action_desc}",
                "confidence": confidence,
                "needs_human_review": True,
            }
        if interlock_reasons or idle or matches_expected is not True:
            return {"event": "observing", "message": f"观察中: {action_desc}"}

        if matched_step < 0 or confidence < self.MIN_CONFIDENCE:
            return {"event": "observing", "message": f"观察中: {action_desc}"}

        if matched_step >= len(self.steps):
            return {"event": "observing", "message": f"无效步骤编号 {matched_step}"}

        if matched_step in self.completed_indices:
            return {"event": "observing", "message": f"步骤 {self.steps[matched_step].name} 已完成，继续观察"}

        step = self.steps[matched_step]
        self.completed_indices.add(matched_step)
        self.results.append(
            StepResult(
                step_index=matched_step,
                step_name=step.name,
                result="OK",
                confidence=confidence,
                timestamp=time.time(),
            )
        )
        logger.info(
            "全局检测: 步骤 {} [{}] 完成 ({}/{})", matched_step, step.name, len(self.completed_indices), len(self.steps)
        )

        if len(self.completed_indices) >= len(self.steps):
            self.status = SOPStatus.COMPLETE
            logger.info("工单完成: SN={}", self.work_order_sn)
            return {"event": "complete", "message": "所有步骤已完成"}

        self.status = SOPStatus.STEP_OK
        remaining = [s.name for i, s in enumerate(self.steps) if i not in self.completed_indices]
        return {
            "event": "step_ok",
            "message": f"步骤 {step.name} 完成",
            "completed": len(self.completed_indices),
            "total": len(self.steps),
            "remaining": remaining,
        }

    def check_timeout(self) -> dict | None:
        """节拍超时。默认只预警不停线；timeout_seconds<=0 时关闭。"""
        if self.global_detect:
            return None
        if self.status not in (SOPStatus.RUNNING, SOPStatus.STEP_OK):
            return None
        current_step = self.get_current_step()
        if not current_step or self._step_started_monotonic is None:
            return None
        if current_step.timeout_seconds <= 0:
            return None
        elapsed = self.step_elapsed_seconds()
        if elapsed <= current_step.timeout_seconds:
            return None
        if self._timeout_warned_index == self.current_step_index:
            return None
        self._timeout_warned_index = self.current_step_index
        message = f"步骤 {current_step.name} 超过建议时长 ({elapsed:.0f}s)"
        if self.timeout_stops_line:
            self.status = SOPStatus.TIMEOUT
            return {
                "event": "timeout",
                "stop": True,
                "message": message,
                "step_index": self.current_step_index,
            }
        logger.info("步骤节拍超时（不停线）: {}", message)
        return {
            "event": "timeout_warn",
            "stop": False,
            "message": message,
            "step_index": self.current_step_index,
        }

    def override(self, operator_badge: str, reason: str) -> dict:
        if self.status not in {
            SOPStatus.RUNNING,
            SOPStatus.STEP_OK,
            SOPStatus.STEP_NG,
            SOPStatus.TIMEOUT,
        } or not self.work_order_sn:
            return {"event": "error", "message": "无法放行：当前没有活动工单"}
        current_step = self.get_current_step()
        if not current_step:
            return {"event": "error", "message": "无法放行：无当前步骤"}
        self.results.append(
            StepResult(
                step_index=self.current_step_index,
                step_name=current_step.name,
                result="OVERRIDE",
                confidence=0.0,
                timestamp=time.time(),
            )
        )
        self.current_step_index += 1
        self.restart_step_timer()
        self._timeout_warned_index = None
        self._consecutive_ng = 0
        self._pending_ng_type = ""
        self._consecutive_ok = 0
        self._transition_precondition_elapsed = None
        self.transition_guard.reset()
        self.status = SOPStatus.RUNNING
        logger.warning("强制放行: step={}, badge={}, reason={}", current_step.name, operator_badge, reason)
        if self.current_step_index >= len(self.steps):
            self.status = SOPStatus.COMPLETE
            return {"event": "complete", "message": "所有步骤已完成（含放行）"}
        return {"event": "override_ok", "message": f"步骤 {current_step.name} 已强制放行"}

    def reset(self) -> None:
        self.status = SOPStatus.IDLE
        self.current_step_index = 0
        self.completed_indices = set()
        self.results = []
        self.work_order_sn = None
        self.start_time = None
        self._step_start_time = None
        self._step_started_monotonic = None
        self._pending_match = None
        self._pending_since = 0.0
        self._consecutive_ng = 0
        self._pending_ng_type = ""
        self._consecutive_ok = 0
        self._timeout_warned_index = None
        self._transition_precondition_elapsed = None
        self.transition_guard.reset()
