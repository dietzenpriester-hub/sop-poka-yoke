"""步骤状态转移门控。

VLM 很擅长判断“当前看起来是什么状态”，但仅凭结果态无法证明动作是在本步骤
开始后发生的。例如录像一开始手机已经拿在手里，静态画面仍会满足“取起手机”。
本模块要求先看到前置状态，再看到结果状态，避免把历史遗留状态当成本次动作。
"""

from __future__ import annotations

from dataclasses import dataclass


_PICK_TYPES = frozenset({"pick", "pickup", "pick_up", "take", "grab", "取件", "取起", "拿取", "拿起"})
_PLACE_TYPES = frozenset({"place", "put", "put_down", "drop", "release", "unload", "放置", "放下", "回放"})
_ASSEMBLY_TYPES = frozenset(
    {
        "screw", "fasten", "tighten", "assemble", "install", "insert", "mount", "fit", "press", "pick_place",
        "拧紧", "装配", "安装", "插入", "压合",
    }
)


@dataclass(frozen=True)
class ObjectState:
    visible: bool | None = None
    held: bool | None = None
    touching_surface: bool | None = None
    at_target: bool | None = None

    @classmethod
    def from_result(cls, result: dict) -> "ObjectState":
        raw = result.get("object_state")
        if not isinstance(raw, dict):
            return cls()
        return cls(
            visible=_optional_bool(raw.get("visible")),
            held=_optional_bool(raw.get("held")),
            touching_surface=_optional_bool(raw.get("touching_surface")),
            at_target=_optional_bool(raw.get("at_target")),
        )

    @property
    def has_evidence(self) -> bool:
        return any(v is not None for v in (self.visible, self.held, self.touching_surface, self.at_target))


@dataclass(frozen=True)
class TransitionDecision:
    allowed: bool
    reason: str
    precondition_seen: bool
    transition_seen: bool


class StepTransitionGuard:
    """在结果态通过前验证步骤前置状态和状态转移。"""

    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled
        self._step_index: int | None = None
        self._action_type = ""
        self._precondition_seen = False
        self._transition_seen = False
        self._last_state = ObjectState()

    def reset(self) -> None:
        self._step_index = None
        self._action_type = ""
        self._precondition_seen = False
        self._transition_seen = False
        self._last_state = ObjectState()

    def evaluate(self, step_index: int, action_type: str, result: dict) -> TransitionDecision:
        normalized = (action_type or "").strip().lower()
        state = ObjectState.from_result(result)

        if not self.enabled or not self.requires_transition(normalized):
            if state.has_evidence:
                self._last_state = state
            return TransitionDecision(True, "not_required", True, True)

        if self._step_index != step_index:
            # 保留上一步的最终物件状态：pick 的 held=true 正好是下一步 place 的前置状态。
            carry = self._last_state
            self._step_index = step_index
            self._action_type = normalized
            self._precondition_seen = self._is_precondition(normalized, carry)
            self._transition_seen = False

        if not state.has_evidence:
            return TransitionDecision(False, "object_state_missing", self._precondition_seen, self._transition_seen)

        if self._is_precondition(normalized, state):
            self._precondition_seen = True

        if self._precondition_seen and self._is_completion(normalized, state):
            self._transition_seen = True

        self._last_state = state
        if not self._precondition_seen:
            return TransitionDecision(False, "precondition_not_seen", False, False)
        if not self._transition_seen:
            return TransitionDecision(False, "transition_not_seen", True, False)
        return TransitionDecision(True, "transition_verified", True, True)

    @staticmethod
    def requires_transition(action_type: str) -> bool:
        return action_type in _PICK_TYPES | _PLACE_TYPES | _ASSEMBLY_TYPES

    @staticmethod
    def _is_precondition(action_type: str, state: ObjectState) -> bool:
        if action_type in _PICK_TYPES:
            return state.visible is not False and state.held is False and state.touching_surface is True
        if action_type in _PLACE_TYPES:
            return state.visible is not False and state.held is True
        if action_type in _ASSEMBLY_TYPES:
            return state.visible is not False and state.at_target is False
        return True

    @staticmethod
    def _is_completion(action_type: str, state: ObjectState) -> bool:
        if action_type in _PICK_TYPES:
            return state.visible is not False and state.held is True and state.touching_surface is not True
        if action_type in _PLACE_TYPES:
            return state.visible is not False and state.held is False and state.touching_surface is True
        if action_type in _ASSEMBLY_TYPES:
            return state.visible is not False and state.at_target is True
        return True


def _optional_bool(value: object) -> bool | None:
    if isinstance(value, bool):
        return value
    return None
