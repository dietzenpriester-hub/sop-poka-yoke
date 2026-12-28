"""完工视觉比对测试。"""

from pathlib import Path

import cv2
import numpy as np

from src.engine.completion_check import VisualInspector


class MockVLM:
    def __init__(self, matches=True, error=""):
        self.matches = matches
        self.error = error
        self.frames = None
        self.context = None

    def classify_action(self, frames, context):
        self.frames = frames
        self.context = context
        return {"matches_expected": self.matches, "confidence": 0.95, "error": self.error}


class MockDetector:
    def detect(self, frame):
        return []


def _sample_image(offset=0):
    image = np.full((180, 240, 3), 120 + offset, dtype=np.uint8)
    cv2.rectangle(image, (60, 45), (180, 140), (20 + offset, 210, 40), -1)
    cv2.circle(image, (120, 90), 20, (230, 30 + offset, 30), -1)
    return image


def _write(path: Path, image):
    assert cv2.imwrite(str(path), image)
    return str(path)


def test_identical_roi_passes_with_semantic_agreement(tmp_path):
    ref = _sample_image()
    ref_path = _write(tmp_path / "ref.jpg", ref)
    vlm = MockVLM(matches=True)
    inspector = VisualInspector(vlm, MockDetector(), allowed_root=tmp_path)

    result = inspector.inspect(ref.copy(), ref_path, ["零件齐全"], roi=(0.1, 0.1, 0.9, 0.9))

    assert result["result"] == "PASS"
    assert result["similarity_score"] >= inspector.pass_threshold
    assert len(vlm.frames) == 1
    assert vlm.context["steps"][0]["reference_frame_b64"]


def test_high_visual_score_with_vlm_disagreement_goes_to_review(tmp_path):
    ref = _sample_image()
    ref_path = _write(tmp_path / "ref.jpg", ref)
    inspector = VisualInspector(MockVLM(matches=False), MockDetector(), allowed_root=tmp_path)

    result = inspector.inspect(ref.copy(), ref_path, ["方向正确"])

    assert result["result"] == "REVIEW"


def test_dissimilar_image_fails_without_vlm_call(tmp_path):
    ref = _sample_image()
    ref_path = _write(tmp_path / "ref.jpg", ref)
    vlm = MockVLM(matches=True)
    inspector = VisualInspector(vlm, MockDetector(), allowed_root=tmp_path)
    current = np.zeros_like(ref)
    cv2.line(current, (0, 0), (239, 179), (255, 255, 255), 8)

    result = inspector.inspect(current, ref_path, ["外观正确"])

    assert result["result"] == "FAIL"
    assert vlm.frames is None


def test_multiple_references_uses_best_match(tmp_path):
    current = _sample_image()
    wrong_path = _write(tmp_path / "wrong.jpg", np.zeros_like(current))
    right_path = _write(tmp_path / "right.jpg", current)
    inspector = VisualInspector(MockVLM(matches=True), MockDetector(), allowed_root=tmp_path)

    result = inspector.inspect(current, [wrong_path, right_path], ["位置正确"])

    assert result["result"] == "PASS"
    assert len(result["reference_scores"]) == 2
    best = max(result["reference_scores"], key=lambda item: item["score"])
    assert best["reference"].endswith("right.jpg")


def test_reference_must_stay_in_allowed_root(tmp_path):
    inspector = VisualInspector(MockVLM(), MockDetector(), allowed_root=tmp_path / "allowed")

    result = inspector.inspect(_sample_image(), str(tmp_path / "outside.jpg"), [])

    assert result["result"] == "ERROR"


def test_visual_pass_needs_separate_semantic_evidence_per_item(tmp_path):
    from src.engine.station_evidence import completion_payload

    ref = _sample_image()
    path = _write(tmp_path / "product.jpg", ref)
    calls = []

    class PerItem:
        def classify_action(self, frames, context):
            calls.append(context["steps"][0]["description"])
            return {"matches_expected": True, "needs_human_review": len(calls) == 2, "confidence": 0.97}

    inspector = VisualInspector(PerItem(), MockDetector(), allowed_root=tmp_path)
    report = inspector.inspect(ref, path, ["外壳", "螺丝"])
    assert len(calls) == 2 and "外壳" in calls[0] and "螺丝" not in calls[0] and "螺丝" in calls[1]
    assert report["result"] == "REVIEW"
    assert [item["passed"] for item in report["check_items"]] == [True, False]
    good = inspector.inspect(ref, path, ["外壳", "螺丝"])
    payload = completion_payload({"completion_check_required": True}, good)
    assert payload["result"] == "PASS" and payload["defects"] == ""
    assert len(payload["check_items"]) == 2
    bad = completion_payload({"completion_check_required": True}, {**good, "defects": "有变形"})
    assert bad["result"] == "REVIEW"


def test_material_window_does_not_decide_from_a_single_frame():
    from src.engine.station_evidence import MaterialWindow

    window = MaterialWindow()
    policy = {"material_check_required": True, "required_bom_items": ["A"]}
    for early, last, expected in [([], ["A"], "REVIEW"), (["A"], [], "REVIEW"), ([], [], "REVIEW"),
                                  (["A"], ["A"], "OK"), (["B"], ["B"], "NG")]:
        for _ in range(14):
            assert window.observe(policy, early) is None
        result = window.observe(policy, last)
        assert result["result"] == result["items"][0]["result"] == expected
        assert result["sample_count"] == 15
    for _ in range(14):
        window.observe(policy, ["A"])
    window.reset()
    assert window.observe(policy, ["A"]) is None
