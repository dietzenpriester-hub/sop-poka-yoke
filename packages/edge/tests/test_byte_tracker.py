"""轻量两阶段目标跟踪测试。"""

from src.inference.yolo_detector import Detection
from src.tracking.byte_tracker import ByteTrackLite


def _det(confidence, bbox=(10, 10, 30, 30), name="cup"):
    x1, y1, x2, y2 = bbox
    return Detection(
        class_id=41,
        class_name=name,
        confidence=confidence,
        bbox=bbox,
        center=((x1 + x2) // 2, (y1 + y2) // 2),
    )


def test_low_confidence_detection_recovers_existing_track():
    tracker = ByteTrackLite(high_threshold=0.5, low_threshold=0.1, match_iou=0.2)
    first = tracker.update([_det(0.9)], timestamp=1.0)[0]
    recovered = tracker.update([_det(0.3, (12, 10, 32, 30))], timestamp=2.0)[0]

    assert first.track_id == 1
    assert recovered.track_id == first.track_id
    assert recovered.velocity == (2.0, 0.0)


def test_tracker_does_not_cross_classes():
    tracker = ByteTrackLite(class_agnostic=False)
    cup = tracker.update([_det(0.9)], timestamp=1.0)[0]
    phone = tracker.update([_det(0.9, name="cell phone")], timestamp=2.0)[0]

    assert cup.track_id != phone.track_id


def test_class_agnostic_tracking_survives_detector_label_flicker():
    tracker = ByteTrackLite(class_agnostic=True)
    cup = tracker.update([_det(0.9)], timestamp=1.0)[0]
    mislabeled = tracker.update(
        [_det(0.8, (11, 10, 31, 30), name="cell phone")],
        timestamp=2.0,
    )[0]

    assert mislabeled.track_id == cup.track_id


def test_fast_motion_keeps_track_by_center_proximity():
    tracker = ByteTrackLite(match_iou=0.2)
    first = tracker.update([_det(0.9, (10, 10, 30, 30))], timestamp=1.0)[0]
    moved = tracker.update([_det(0.9, (35, 10, 55, 30))], timestamp=2.0)[0]

    assert moved.track_id == first.track_id


def test_tracker_removes_lost_track_after_buffer():
    tracker = ByteTrackLite(lost_buffer=1)
    first = tracker.update([_det(0.9)], timestamp=1.0)[0]
    tracker.update([], timestamp=2.0)
    tracker.update([], timestamp=3.0)
    later = tracker.update([_det(0.9)], timestamp=4.0)[0]

    assert later.track_id != first.track_id
