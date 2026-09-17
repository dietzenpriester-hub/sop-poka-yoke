"""步骤状态转移门控测试。"""

from src.engine.transition_guard import StepTransitionGuard


def _result(*, held, touching, at_target=None):
    return {
        "object_state": {
            "visible": True,
            "held": held,
            "touching_surface": touching,
            "at_target": at_target,
        }
    }


def test_pick_rejects_preexisting_held_state():
    guard = StepTransitionGuard(enabled=True)

    out = guard.evaluate(0, "pick", _result(held=True, touching=False))

    assert out.allowed is False
    assert out.reason == "precondition_not_seen"


def test_pick_allows_after_table_to_hand_transition():
    guard = StepTransitionGuard(enabled=True)

    before = guard.evaluate(0, "pick", _result(held=False, touching=True))
    after = guard.evaluate(0, "pick", _result(held=True, touching=False))

    assert before.allowed is False
    assert before.reason == "transition_not_seen"
    assert after.allowed is True
    assert after.reason == "transition_verified"


def test_pick_completion_carries_into_place_precondition():
    guard = StepTransitionGuard(enabled=True)
    guard.evaluate(0, "pick", _result(held=False, touching=True))
    assert guard.evaluate(0, "pick", _result(held=True, touching=False)).allowed

    placed = guard.evaluate(1, "place", _result(held=False, touching=True, at_target=True))

    assert placed.allowed is True


def test_transition_step_requires_structured_object_state():
    guard = StepTransitionGuard(enabled=True)

    out = guard.evaluate(0, "place", {})

    assert out.allowed is False
    assert out.reason == "object_state_missing"
