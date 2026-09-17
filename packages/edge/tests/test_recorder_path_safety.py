"""录像路径安全测试：工单号不得让写入逃出录像目录。"""

import numpy as np
import pytest

from src.capture.recorder import VideoRecorder, sanitize_name_segment


@pytest.mark.parametrize(
    "raw",
    [
        "../../tmp/security_probe",
        "/etc/passwd",
        "..\\..\\windows",
        "SN/with/slash",
    ],
)
def test_sanitize_strips_path_separators(raw):
    cleaned = sanitize_name_segment(raw)
    assert "/" not in cleaned
    assert "\\" not in cleaned
    assert ".." not in cleaned


def test_sanitize_falls_back_when_everything_stripped():
    assert sanitize_name_segment("///", fallback="nosn") == "nosn"


def test_traversal_workorder_sn_stays_inside_output_dir(tmp_path):
    recorder = VideoRecorder(output_dir=str(tmp_path / "clips"))
    clip_path = recorder.trigger_save("STEP_NG", "../../tmp/security_probe", 0)
    assert clip_path.startswith(str((tmp_path / "clips").resolve()))


def test_snapshot_path_stays_inside_output_dir(tmp_path):
    recorder = VideoRecorder(output_dir=str(tmp_path / "clips"))
    frame = np.zeros((8, 8, 3), dtype=np.uint8)
    snapshot_path = recorder.save_snapshot(frame, "../../etc/shadow", 1)
    assert snapshot_path.startswith(str((tmp_path / "clips" / "snapshots").resolve()))
