"""YOLOX ONNX 后端测试。"""

from pathlib import Path

import numpy as np

from src.inference.yolox_onnx import YOLOXONNXDetector


class _Input:
    name = "images"
    shape = [1, 3, 100, 100]


class MockSession:
    def __init__(self, output):
        self.output = output
        self.feed = None

    def get_inputs(self):
        return [_Input()]

    def run(self, _, feed):
        self.feed = feed
        return [self.output]


def test_yolox_decoded_output_and_nms():
    # xywh + objectness + 两个类别分数；第二个框与第一个框重叠，应被 NMS 去除。
    output = np.array(
        [[[50, 50, 20, 20, 0.9, 0.9, 0.1], [51, 51, 20, 20, 0.8, 0.8, 0.2]]],
        dtype=np.float32,
    )
    session = MockSession(output)
    detector = YOLOXONNXDetector(
        Path("unused.onnx"),
        conf_threshold=0.4,
        nms_threshold=0.45,
        input_size=(100, 100),
        class_names=("cup", "cell phone"),
        session=session,
        decode_outputs=False,
    )

    detections = detector.detect(np.zeros((100, 100, 3), dtype=np.uint8))

    assert len(detections) == 1
    assert detections[0].class_name == "cup"
    assert detections[0].bbox == (40, 40, 60, 60)
    assert session.feed["images"].shape == (1, 3, 100, 100)


def test_yolox_preprocess_keeps_opencv_bgr_order():
    session = MockSession(np.zeros((1, 1, 7), dtype=np.float32))
    detector = YOLOXONNXDetector(
        "unused.onnx",
        class_names=("cup", "cell phone"),
        session=session,
        decode_outputs=False,
    )
    frame = np.zeros((100, 100, 3), dtype=np.uint8)
    frame[0, 0] = [10, 20, 30]

    detector.detect(frame)

    assert session.feed["images"][0, :, 0, 0].tolist() == [10.0, 20.0, 30.0]


def test_yolox_rejects_unexpected_output_shape():
    session = MockSession(np.zeros((1, 10, 4), dtype=np.float32))
    detector = YOLOXONNXDetector(
        "unused.onnx",
        session=session,
        decode_outputs=False,
    )

    try:
        detector.detect(np.zeros((100, 100, 3), dtype=np.uint8))
    except ValueError as exc:
        assert "输出形状" in str(exc)
    else:
        raise AssertionError("异常输出形状应被拒绝")
