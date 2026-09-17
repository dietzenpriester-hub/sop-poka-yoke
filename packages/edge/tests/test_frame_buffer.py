"""帧缓冲区的新帧消费语义。"""

from src.capture.frame_buffer import RingFrameBuffer


def test_get_newer_does_not_return_same_frame_twice():
    buffer = RingFrameBuffer(max_len=2)
    first = object()
    second = object()

    buffer.append((first, 1.0))
    assert buffer.get_newer(None) == (first, 1.0)
    assert buffer.get_newer(1.0) is None

    buffer.append((second, 2.0))
    assert buffer.get_newer(1.0) == (second, 2.0)


def test_get_latest_keeps_backward_compatible_snapshot_behavior():
    buffer = RingFrameBuffer(max_len=1)
    frame = object()
    buffer.append((frame, 3.0))

    assert buffer.get_latest() == (frame, 3.0)
    assert buffer.get_latest() == (frame, 3.0)
