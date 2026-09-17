"""YOLO 检测器单元测试（Mock）"""

import pytest

from src.inference.yolo_detector import ObjectTracker, Detection, create_detector


def test_object_tracker_place_and_remove():
    tracker = ObjectTracker(stable_threshold=2)
    det = Detection(class_id=0, class_name="screwdriver", confidence=0.9, bbox=(0, 0, 100, 100), center=(50, 50))
    tracker.update([det])
    events = tracker.update([det])
    assert any(e["type"] == "object_placed" for e in events)

    events = tracker.update([])
    events = tracker.update([])
    assert any(e["type"] == "object_removed" for e in events)


def test_yolox_backend_fails_closed_when_model_is_missing(tmp_path):
    with pytest.raises(FileNotFoundError, match="YOLOX ONNX"):
        create_detector(
            backend="yolox",
            yolox_model_path=tmp_path / "missing.onnx",
        )
