"""手机/水杯快速轨迹证据测试。"""

from types import SimpleNamespace

from src.engine.motion_evidence import MotionEvidenceEngine
from src.inference.yolo_detector import Detection


FRAME_SHAPE = (100, 100, 3)


def _step(action_type, **kwargs):
    values = {
        "action_type": action_type,
        "evidence_mode": "geometry",
        "object_class": "cup",
        "detection_classes": [],
        "required_objects": [],
        "source_roi": [],
        "target_roi": [],
        "min_displacement": 0.1,
        "stable_frames": 2,
        "allow_disappearance": False,
    }
    values.update(kwargs)
    return SimpleNamespace(**values)


def _det(center, *, velocity=(0.0, 0.0), track_id=7):
    x, y = center
    return Detection(
        class_id=41,
        class_name="cup",
        confidence=0.95,
        bbox=(x - 5, y - 5, x + 5, y + 5),
        center=center,
        track_id=track_id,
        velocity=velocity,
    )


def test_pick_requires_source_then_stable_departure():
    engine = MotionEvidenceEngine()
    step = _step("pick", source_roi=[0.0, 0.5, 0.4, 1.0])

    before = engine.update(step_index=0, step=step, detections=[_det((20, 80))], frame_shape=FRAME_SHAPE)
    candidate = engine.update(step_index=0, step=step, detections=[_det((55, 45))], frame_shape=FRAME_SHAPE)
    verified = engine.update(step_index=0, step=step, detections=[_det((60, 40))], frame_shape=FRAME_SHAPE)

    assert before.status == "observing"
    assert candidate.status == "candidate"
    assert verified.verified
    assert verified.object_state["held"] is True


def test_pick_rejects_preexisting_object_outside_source():
    engine = MotionEvidenceEngine()
    step = _step("pick", source_roi=[0.0, 0.5, 0.4, 1.0], stable_frames=1)

    evidence = engine.update(step_index=0, step=step, detections=[_det((70, 20))], frame_shape=FRAME_SHAPE)

    assert not evidence.verified
    assert evidence.reason == "waiting_source_state"


def test_place_requires_outside_then_stable_inside_target():
    engine = MotionEvidenceEngine(max_stable_speed=0.05)
    step = _step("place", target_roi=[0.6, 0.5, 1.0, 1.0])

    outside = engine.update(step_index=1, step=step, detections=[_det((30, 30))], frame_shape=FRAME_SHAPE)
    moving = engine.update(
        step_index=1,
        step=step,
        detections=[_det((80, 80), velocity=(30.0, 0.0))],
        frame_shape=FRAME_SHAPE,
    )
    stable1 = engine.update(step_index=1, step=step, detections=[_det((80, 80))], frame_shape=FRAME_SHAPE)
    stable2 = engine.update(step_index=1, step=step, detections=[_det((80, 80))], frame_shape=FRAME_SHAPE)

    assert outside.status == "observing"
    assert moving.status == "candidate"
    assert stable1.status == "candidate"
    assert stable2.verified


def test_geometry_mode_requires_roi_and_track_id():
    engine = MotionEvidenceEngine()
    no_roi = engine.update(
        step_index=0,
        step=_step("pick"),
        detections=[_det((20, 80))],
        frame_shape=FRAME_SHAPE,
    )
    no_track = engine.update(
        step_index=1,
        step=_step("pick", source_roi=[0.0, 0.5, 0.4, 1.0]),
        detections=[_det((20, 80), track_id=None)],
        frame_shape=FRAME_SHAPE,
    )

    assert no_roi.reason == "source_roi_missing"
    assert no_track.reason == "track_id_missing"


def test_detector_aliases_accept_station_specific_model_labels():
    engine = MotionEvidenceEngine()
    step = _step(
        "pick",
        source_roi=[0.0, 0.5, 0.4, 1.0],
        detection_classes=["cell phone", "bottle"],
        stable_frames=1,
    )
    mislabeled = _det((20, 80))
    mislabeled.class_name = "cell phone"
    engine.update(step_index=0, step=step, detections=[mislabeled], frame_shape=FRAME_SHAPE)
    moved = _det((70, 20))
    moved.class_name = "bottle"

    evidence = engine.update(step_index=0, step=step, detections=[moved], frame_shape=FRAME_SHAPE)

    assert evidence.verified


def test_place_can_use_recent_same_track_path_from_previous_step():
    engine = MotionEvidenceEngine(history_seconds=2.0)
    pick = _step("pick", source_roi=[0.0, 0.5, 0.4, 1.0], stable_frames=1)
    place = _step("place", target_roi=[0.6, 0.5, 1.0, 1.0], stable_frames=2)
    engine.update(
        step_index=0,
        step=pick,
        detections=[_det((20, 80))],
        frame_shape=FRAME_SHAPE,
        timestamp=1.0,
    )
    engine.update(
        step_index=0,
        step=pick,
        detections=[_det((70, 80))],
        frame_shape=FRAME_SHAPE,
        timestamp=1.5,
    )
    engine.reset(keep_history=True)

    first = engine.update(
        step_index=1,
        step=place,
        detections=[_det((80, 80))],
        frame_shape=FRAME_SHAPE,
        timestamp=1.6,
    )
    second = engine.update(
        step_index=1,
        step=place,
        detections=[_det((80, 80))],
        frame_shape=FRAME_SHAPE,
        timestamp=1.7,
    )

    assert first.status == "candidate"
    assert second.verified


def test_place_ignores_stale_path_from_previous_step():
    engine = MotionEvidenceEngine(history_seconds=1.0)
    step = _step("place", target_roi=[0.6, 0.5, 1.0, 1.0], stable_frames=1)
    engine.update(
        step_index=0,
        step=step,
        detections=[_det((20, 80))],
        frame_shape=FRAME_SHAPE,
        timestamp=1.0,
    )
    engine.reset(keep_history=True)

    evidence = engine.update(
        step_index=1,
        step=step,
        detections=[_det((80, 80))],
        frame_shape=FRAME_SHAPE,
        timestamp=3.0,
    )

    assert evidence.reason == "preexisting_in_target"


def test_pick_disappearance_requires_explicit_opt_in_and_motion():
    engine = MotionEvidenceEngine()
    step = _step(
        "pick",
        source_roi=[0.0, 0.5, 0.4, 1.0],
        stable_frames=2,
        allow_disappearance=True,
    )
    engine.update(
        step_index=0,
        step=step,
        detections=[_det((20, 80))],
        frame_shape=FRAME_SHAPE,
    )
    engine.update(
        step_index=0,
        step=step,
        detections=[_det((22, 78))],
        frame_shape=FRAME_SHAPE,
    )

    no_motion = engine.update(
        step_index=0,
        step=step,
        detections=[],
        frame_shape=FRAME_SHAPE,
        motion_active=False,
    )
    movement = engine.update(
        step_index=0,
        step=step,
        detections=[_det((55, 45))],
        frame_shape=FRAME_SHAPE,
        motion_active=True,
    )
    verified = engine.update(
        step_index=0,
        step=step,
        detections=[],
        frame_shape=FRAME_SHAPE,
        motion_active=True,
    )

    assert no_motion.reason == "target_not_visible"
    assert movement.status == "candidate"
    assert verified.verified


def test_pick_disappearance_rejects_plain_detector_dropout():
    engine = MotionEvidenceEngine()
    step = _step(
        "pick",
        source_roi=[0.0, 0.5, 0.4, 1.0],
        stable_frames=2,
        allow_disappearance=True,
    )
    engine.update(step_index=0, step=step, detections=[_det((20, 80))], frame_shape=FRAME_SHAPE)
    engine.update(step_index=0, step=step, detections=[_det((22, 78))], frame_shape=FRAME_SHAPE)

    evidence = engine.update(
        step_index=0,
        step=step,
        detections=[],
        frame_shape=FRAME_SHAPE,
        motion_active=True,
    )

    assert not evidence.verified
    assert evidence.reason == "waiting_departure_evidence"


def test_verified_confidence_combines_geometry_without_fixed_floor():
    engine = MotionEvidenceEngine()
    step = _step("pick", source_roi=[0.0, 0.5, 0.4, 1.0], stable_frames=1)
    source = _det((20, 80))
    source.confidence = 0.2
    moved = _det((70, 20))
    moved.confidence = 0.2
    engine.update(step_index=0, step=step, detections=[source], frame_shape=FRAME_SHAPE)

    evidence = engine.update(step_index=0, step=step, detections=[moved], frame_shape=FRAME_SHAPE)
    action = evidence.as_action_result(step_elapsed_seconds=1.0)

    assert evidence.verified
    assert 0.75 <= action["confidence"] < 0.9
    assert action["geometry_evidence"]["detection_confidence"] == 0.2
