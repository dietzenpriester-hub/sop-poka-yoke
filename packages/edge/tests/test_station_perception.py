import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from src.inference.slot_classifier import EmbeddingSlotMatcher, ONNXSlotClassifier
from src.inference.yolox_onnx import YOLOXONNXDetector


def test_label_whitelist_and_digest(tmp_path: Path) -> None:
    path = tmp_path / "det.onnx"
    path.write_bytes(b"test")
    labels = tmp_path / "labels.json"
    labels.write_text(json.dumps(dict(class_names=["clip", "box"], class_to_part_no={"clip": "P"})))
    config = dict(
        labels=str(labels),
        model_version="v2",
        model_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        labels_sha256=hashlib.sha256(labels.read_bytes()).hexdigest(),
    )
    pred = np.array([[10, 10, 8, 8, 1, 0.97, 0.01]], np.float32)
    session = SimpleNamespace(get_inputs=lambda: [SimpleNamespace(name="x")], run=lambda *_: [pred])

    def load() -> YOLOXONNXDetector:
        return YOLOXONNXDetector(path, session=session, station_model=config, decode_outputs=False)

    detector = load()
    frame = np.zeros((64, 64, 3), np.uint8)
    assert detector.detect(frame)[0].part_no == "P"
    for scores in [[0.01, 0.99], [0.55, 0.01]]:
        pred[0, 5:] = scores
        item = detector.detect(frame)[0]
        assert item.identity == "unknown" and item.part_no is None
    for field in ["labels_sha256", "model_sha256"]:
        old = config[field]
        config[field] = "0" * 64
        with pytest.raises(ValueError, match="SHA256"):
            load()
        config[field] = old


def test_roi_match_mismatch_and_quality() -> None:
    img = np.random.default_rng(7).integers(0, 255, (40, 40, 3), dtype=np.uint8)
    classifier = EmbeddingSlotMatcher({"P": img}, "v1")
    roi = [0, 0, 1, 1]
    good = classifier.classify(img, roi, "P")
    assert good["state"] == "present" and good["part_no"] == "P"
    assert classifier.classify(img, roi, "Q")["state"] == "wrong_part"
    assert classifier.classify(255 - img, roi)["state"] == "unknown"
    assert classifier.classify(img, roi, occluded=True)["state"] == "occluded"
    assert classifier.classify(img * 0, roi)["state"] == "occluded"
    with pytest.raises(ValueError):
        classifier.classify(img, [-1, 0, 1, 1])


def test_slot_onnx_gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    model = tmp_path / "slot.onnx"
    model.write_bytes(b"slot")
    scores = np.array([0.99, 0.01])
    session = SimpleNamespace(
        get_inputs=lambda: [SimpleNamespace(name="x", shape=[1, 3, 16, 16])], run=lambda *_: [scores]
    )
    monkeypatch.setattr("onnxruntime.InferenceSession", lambda *a, **kw: session)
    clf = ONNXSlotClassifier(str(model), hashlib.sha256(b"slot").hexdigest(), ["P", "empty"], "v1")
    img = np.random.default_rng(4).integers(0, 255, (40, 40, 3), dtype=np.uint8)
    assert clf.classify(img, [0, 0, 1, 1])["part_no"] == "P"
    scores[:] = 0.5
    assert clf.classify(img, [0, 0, 1, 1])["state"] == "unknown"
