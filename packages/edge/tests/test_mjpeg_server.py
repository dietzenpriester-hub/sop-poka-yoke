"""MJPEG 预览不得阻塞视觉主线程。"""

import numpy as np

from src.comm.mjpeg_server import MJPEGServer


def test_update_frame_only_replaces_pending_frame(monkeypatch):
    server = MJPEGServer(max_fps=10)
    encoded_inline = False

    def fail_if_called(*args, **kwargs):
        nonlocal encoded_inline
        encoded_inline = True
        raise AssertionError("update_frame 不应同步编码")

    monkeypatch.setattr("src.comm.mjpeg_server.cv2.imencode", fail_if_called)
    frame = np.zeros((32, 32, 3), dtype=np.uint8)

    server.update_frame(frame)

    assert not encoded_inline
    assert server.get_jpeg() == b""
