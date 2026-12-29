"""槽位证据：质量不合格、类别不确定和已识别错料分开处理。"""

from abc import ABC, abstractmethod
from pathlib import Path

import cv2
import numpy as np
from loguru import logger

from src.inference.embedding import ActionEmbeddingComparator
from src.inference.model_manager import ModelManager


def crop(frame: np.ndarray, roi: list[float]) -> np.ndarray:
    x, y, u, v = roi
    if not (0 <= x < u <= 1 and 0 <= y < v <= 1):
        raise ValueError("ROI 越界")
    h, w = frame.shape[:2]
    patch = frame[int(y * h) : int(v * h), int(x * w) : int(u * w)]
    if not patch.size:
        raise ValueError("ROI 为空")
    return patch


class SlotVisualClassifier(ABC):
    def __init__(self, model_version: str, threshold: float = 0.9) -> None:
        if not model_version or not 0 < threshold <= 1:
            raise ValueError("分类版本或阈值无效")
        self.version, self.threshold = model_version, threshold

    def classify(
        self,
        frame: np.ndarray,
        roi: list[float],
        expected: str | set[str] | list[str] | tuple[str, ...] | None = None,
        *,
        occluded: bool = False,
    ) -> dict:
        patch = crop(frame, roi)
        gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
        state, part, score = "occluded", None, 0.0
        allowed = _allowed_labels(expected)
        if not occluded and 20 < gray.mean() < 235 and cv2.Laplacian(gray, cv2.CV_64F).var() >= 15:
            label, score = self.predict(patch)
            if not np.isfinite(score):
                score = 0.0
            state = "unknown"
            if self.threshold <= score <= 1 and label:
                if label in ("empty", "occluded", "unknown"):
                    state = label
                else:
                    part = label
                    state = "wrong_part" if allowed and part not in allowed else "present"
        return dict(
            state=state,
            part_no=part,
            confidence=float(score),
            model_version=self.version,
            extractor=type(self).__name__,
            identity="confirmed" if part else "unknown",
        )

    @abstractmethod
    def predict(self, patch: np.ndarray) -> tuple[str, float]: ...


def _allowed_labels(expected: str | set[str] | list[str] | tuple[str, ...] | None) -> set[str]:
    if expected is None:
        return set()
    if isinstance(expected, str):
        return {expected} if expected else set()
    return {str(item) for item in expected if item}


def quality_gate(frame: np.ndarray, roi: list[float], *, occluded: bool = False) -> dict:
    """未配置槽位分类器时只做画质/遮挡门控，不伪造类别。"""
    patch = crop(frame, roi)
    gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
    blocked = occluded or not (20 < gray.mean() < 235 and cv2.Laplacian(gray, cv2.CV_64F).var() >= 15)
    return dict(
        state="occluded" if blocked else "no_model",
        part_no=None,
        confidence=0.0,
        model_version="quality-only",
        extractor="QualityGate",
        identity="unknown",
    )


class QualityOnlySlotClassifier(SlotVisualClassifier):
    def __init__(self) -> None:
        super().__init__("quality-only", 0.9)

    def classify(
        self,
        frame: np.ndarray,
        roi: list[float],
        expected: str | set[str] | list[str] | tuple[str, ...] | None = None,
        *,
        occluded: bool = False,
    ) -> dict:
        return quality_gate(frame, roi, occluded=occluded)

    def predict(self, patch: np.ndarray) -> tuple[str, float]:
        return "unknown", 0.0


class ONNXSlotClassifier(SlotVisualClassifier):
    """输入 NCHW RGB [0,1]，输出按 labels 排列的概率。"""

    def __init__(
        self,
        path: str,
        sha256: str,
        labels: list[str],
        model_version: str,
        threshold: float = 0.9,
        apply_softmax: bool = False,
    ) -> None:
        import onnxruntime as ort

        super().__init__(model_version, threshold)
        if (
            ModelManager._sha256_file(Path(path)) != sha256
            or not labels
            or not all(isinstance(x, str) and x.strip() for x in labels)
        ):
            raise ValueError("分类模型摘要或类别无效")
        self.session = ort.InferenceSession(path, providers=["CPUExecutionProvider"])
        self.labels = labels
        self.apply_softmax = apply_softmax is True

    def predict(self, patch: np.ndarray) -> tuple[str, float]:
        inp = self.session.get_inputs()[0]
        shape = list(inp.shape or [])
        if len(shape) != 4:
            logger.warning("槽位模型输入维度不是 NCHW")
            return "unknown", 0.0
        h, w = shape[2], shape[3]
        if type(h) is not int or type(w) is not int or h <= 0 or w <= 0:
            logger.warning("槽位模型空间尺寸不是固定正整数")
            return "unknown", 0.0
        tensor = cv2.resize(patch, (w, h))[:, :, ::-1].transpose(2, 0, 1)[None].astype(np.float32) / 255
        scores = np.asarray(self.session.run(None, {inp.name: tensor})[0], dtype=np.float64).ravel()
        if self.apply_softmax and scores.size:
            shifted = scores - np.max(scores)
            exp = np.exp(shifted)
            scores = exp / exp.sum()
        if len(scores) != len(self.labels) or np.any(scores < 0) or not np.isclose(scores.sum(), 1, atol=0.001):
            logger.warning("槽位模型输出不是可用概率分布")
            return "unknown", 0.0
        i = int(scores.argmax())
        return self.labels[i], float(scores[i])


class EmbeddingSlotMatcher(SlotVisualClassifier):
    def __init__(self, references: dict[str, np.ndarray], model_version: str, threshold: float = 0.95) -> None:
        super().__init__(model_version, threshold)
        self.comparator = ActionEmbeddingComparator(threshold)
        self.labels = list(references)
        for i, patch in enumerate(references.values()):
            self.comparator.set_reference(i, self.features(patch))

    @staticmethod
    def features(patch: np.ndarray) -> np.ndarray:
        pixels = cv2.resize(patch, (32, 32)).astype(np.float32)
        return (pixels - pixels.mean()).ravel()

    def predict(self, patch: np.ndarray) -> tuple[str, float]:
        vector = self.features(patch)
        scores = sorted(
            (
                (min(1.0, float(self.comparator.compare(i, vector)["similarity"])), label)
                for i, label in enumerate(self.labels)
            ),
            reverse=True,
        )
        if not scores or (len(scores) > 1 and scores[0][0] - scores[1][0] < 0.03):
            return "unknown", 0.0
        return scores[0][1], max(0.0, scores[0][0])
