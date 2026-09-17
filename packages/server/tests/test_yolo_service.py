"""历史 SOP 学习的 YOLO 兼容降级测试。"""

import numpy as np

from src.services.ai.yolo_service import YOLOService


def test_detect_frames_returns_empty_results_when_legacy_backend_is_unavailable():
    service = YOLOService()
    service._unavailable = True
    frames = [np.zeros((16, 16, 3), dtype=np.uint8) for _ in range(2)]

    results = service.detect_frames(frames)

    assert [item.frame_index for item in results] == [0, 1]
    assert all(item.detections == [] for item in results)
