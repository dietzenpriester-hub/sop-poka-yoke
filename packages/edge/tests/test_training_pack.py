import hashlib
import json
from pathlib import Path

import cv2
import numpy as np
import pytest


def test_training_pack_pixels_source_and_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "scripts"))
    from export_training_pack import export_pack

    video = tmp_path / "clip.avi"
    writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"MJPG"), 10, (64, 48))
    assert writer.isOpened()
    for i in range(3):
        writer.write(np.random.default_rng(i).integers(0, 255, (48, 64, 3), dtype=np.uint8))
    writer.release()
    report = dict(
        report_schema="workflow_report.v1",
        result="NG",
        release_allowed=False,
        recording_id="orig",
        video_sha256=hashlib.sha256(video.read_bytes()).hexdigest(),
        sop_revision="v1",
        calibration_revision="c",
        key_frames=[0, 2],
        slots={"A": [0.25, 0.5, 0.75, 1]},
    )
    out = tmp_path / "export"
    manifest = export_pack(report, video, out)
    assert manifest["recording_id"] == manifest["source_group"] == "orig"
    assert manifest["video_sha256"] == report["video_sha256"]
    draft = json.loads((out / "blind_manifest_draft.json").read_text())
    assert draft["human_confirmed"] is False and draft["ground_truth_source"] == "pending_human_review"
    assert len(list((out / "labels").glob("*.txt"))) == 2
    item = manifest["frames"][1]
    assert item["frame_index"] == 2 and item["crops"][0]["label"] is None
    frame = cv2.imread(str(out / item["image"]))
    patch = cv2.imread(str(out / item["crops"][0]["path"]))
    np.testing.assert_array_equal(patch, frame[24:48, 16:48])
    with pytest.raises(FileExistsError):
        export_pack(report, video, out)
    with pytest.raises(ValueError):
        export_pack(dict(report, video_sha256="wrong"), video, tmp_path / "bad")
    sample = export_pack(dict(report, result="MATCH"), video, tmp_path / "sample", ("MATCH",), 2)
    assert len(sample["frames"]) == 1
