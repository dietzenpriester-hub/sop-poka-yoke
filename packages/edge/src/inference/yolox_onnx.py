"""YOLOX 的 ONNX Runtime 推理后端。

该实现只依赖模型导出的 ONNX 文件，不依赖 Ultralytics。YOLOX 官方项目采用
Apache-2.0，ONNX Runtime 采用 MIT；部署时仍需保留各自许可证与第三方声明。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Sequence

import cv2
import numpy as np
from loguru import logger

from src.inference.yolo_detector import Detection


COCO80 = (
    "person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck", "boat", "traffic light",
    "fire hydrant", "stop sign", "parking meter", "bench", "bird", "cat", "dog", "horse", "sheep", "cow",
    "elephant", "bear", "zebra", "giraffe", "backpack", "umbrella", "handbag", "tie", "suitcase", "frisbee",
    "skis", "snowboard", "sports ball", "kite", "baseball bat", "baseball glove", "skateboard", "surfboard",
    "tennis racket", "bottle", "wine glass", "cup", "fork", "knife", "spoon", "bowl", "banana", "apple",
    "sandwich", "orange", "broccoli", "carrot", "hot dog", "pizza", "donut", "cake", "chair", "couch",
    "potted plant", "bed", "dining table", "toilet", "tv", "laptop", "mouse", "remote", "keyboard",
    "cell phone", "microwave", "oven", "toaster", "sink", "refrigerator", "book", "clock", "vase", "scissors",
    "teddy bear", "hair drier", "toothbrush",
)


class YOLOXONNXDetector:
    def __init__(
        self,
        model_path: str | Path,
        conf_threshold: float = 0.4,
        nms_threshold: float = 0.45,
        input_size: tuple[int, int] = (640, 640),
        class_names: Sequence[str] = COCO80,
        *,
        session: Any | None = None,
        decode_outputs: bool = True,
        station_model: dict | None = None,
    ) -> None:
        self.model_path = Path(model_path)
        self.conf_threshold = float(conf_threshold)
        self.nms_threshold = float(nms_threshold)
        self.input_size = input_size
        self.metadata = {}
        self.identity_threshold = 1.0
        if station_model is not None:
            from src.engine.model_identity import verify_detector

            self.metadata = verify_detector(self.model_path, station_model)
            self.identity_threshold = float(station_model.get("identity_threshold", 0.85))
            if not 0 < self.identity_threshold <= 1:
                raise ValueError("身份阈值非法")
            class_names = self.metadata.get("class_names", COCO80)
        self.class_names = tuple(class_names)
        self.decode_outputs = decode_outputs
        if session is None:
            try:
                import onnxruntime as ort
            except ImportError as exc:
                raise RuntimeError(
                    "YOLOX 后端需要 onnxruntime，请安装 edge 项目最新依赖"
                ) from exc
            ort.disable_telemetry_events()
            if not self.model_path.exists():
                raise FileNotFoundError(f"YOLOX ONNX 模型不存在: {self.model_path}")
            available = set(ort.get_available_providers())
            provider_order = ["CUDAExecutionProvider"]
            if os.environ.get("SOP_ONNX_USE_COREML", "0") == "1":
                provider_order.append("CoreMLExecutionProvider")
            provider_order.append("CPUExecutionProvider")
            preferred = [p for p in provider_order if p in available]
            try:
                session = ort.InferenceSession(str(self.model_path), providers=preferred)
            except Exception as exc:
                # CoreML 在部分受限 macOS 服务账号下无法创建编译目录。
                # 显式回退 CPU，避免因可选加速器失效导致边缘服务无法启动。
                if "CoreMLExecutionProvider" not in preferred or "CPUExecutionProvider" not in available:
                    raise
                logger.warning("CoreML 加载失败，回退 ONNX Runtime CPU: {}", exc)
                session = ort.InferenceSession(
                    str(self.model_path),
                    providers=["CPUExecutionProvider"],
                )
        self.session = session
        model_input = self.session.get_inputs()[0]
        self.input_name = model_input.name
        shape = getattr(model_input, "shape", None) or []
        if len(shape) == 4 and isinstance(shape[2], int) and isinstance(shape[3], int):
            self.input_size = (shape[2], shape[3])
        logger.info("YOLOX ONNX 模型已加载: {} (input={})", self.model_path, self.input_size)

    def detect(self, frame: np.ndarray) -> list[Detection]:
        tensor, ratio = self._preprocess(frame)
        raw = np.asarray(self.session.run(None, {self.input_name: tensor})[0])
        predictions = raw[0] if raw.ndim == 3 else raw
        if self.metadata and predictions.shape[-1] != 5 + len(self.class_names):
            raise ValueError("模型类别数与标签不一致")
        if self.decode_outputs:
            predictions = self._decode(predictions)
        boxes, scores, class_ids = self._postprocess(predictions, ratio)
        detections: list[Detection] = []
        for box, score, class_id in zip(boxes, scores, class_ids, strict=True):
            x1, y1, x2, y2 = (int(round(v)) for v in box)
            class_name = (
                self.class_names[int(class_id)]
                if 0 <= int(class_id) < len(self.class_names)
                else f"class_{int(class_id)}"
            )
            part = None
            if self.identity_threshold <= score <= 1 and 0 <= class_id < len(self.class_names):
                part = self.metadata.get("class_to_part_no", {}).get(class_name)
            detections.append(
                Detection(
                    part_no=part,
                    identity="confirmed" if part else "unknown",
                    class_id=int(class_id),
                    class_name=class_name,
                    confidence=float(score),
                    bbox=(x1, y1, x2, y2),
                    center=((x1 + x2) // 2, (y1 + y2) // 2),
                )
            )
        return detections

    def _preprocess(self, image: np.ndarray) -> tuple[np.ndarray, float]:
        height, width = image.shape[:2]
        target_h, target_w = self.input_size
        ratio = min(target_h / height, target_w / width)
        resized = cv2.resize(
            image,
            (int(width * ratio), int(height * ratio)),
            interpolation=cv2.INTER_LINEAR,
        )
        padded = np.full((target_h, target_w, 3), 114, dtype=np.uint8)
        padded[: resized.shape[0], : resized.shape[1]] = resized
        # YOLOX 官方 ONNX 预处理保留 OpenCV BGR 通道顺序，且输入 0..255，
        # 不做 ImageNet 归一化。转成 RGB 会显著拉低 COCO 类别召回率。
        tensor = padded.transpose(2, 0, 1).astype(np.float32)
        return np.ascontiguousarray(tensor[None]), ratio

    def _decode(self, outputs: np.ndarray) -> np.ndarray:
        grids: list[np.ndarray] = []
        expanded_strides: list[np.ndarray] = []
        target_h, target_w = self.input_size
        strides = (8, 16, 32)
        for stride in strides:
            hsize, wsize = target_h // stride, target_w // stride
            yv, xv = np.meshgrid(np.arange(hsize), np.arange(wsize), indexing="ij")
            grid = np.stack((xv, yv), axis=2).reshape(1, -1, 2)
            grids.append(grid)
            expanded_strides.append(np.full((*grid.shape[:2], 1), stride))
        grid = np.concatenate(grids, axis=1)[0]
        stride_values = np.concatenate(expanded_strides, axis=1)[0]
        if outputs.shape[0] != grid.shape[0]:
            raise ValueError(
                f"YOLOX 输出候选数 {outputs.shape[0]} 与输入尺寸 {self.input_size} 不匹配"
            )
        decoded = outputs.copy()
        decoded[:, :2] = (decoded[:, :2] + grid) * stride_values
        decoded[:, 2:4] = np.exp(decoded[:, 2:4]) * stride_values
        return decoded

    def _postprocess(self, predictions: np.ndarray, ratio: float):
        if predictions.ndim != 2 or predictions.shape[1] < 6:
            raise ValueError(f"无法解析 YOLOX 输出形状: {predictions.shape}")
        boxes_xywh = predictions[:, :4]
        objectness = predictions[:, 4]
        class_scores = predictions[:, 5:]
        class_ids = class_scores.argmax(axis=1)
        scores = objectness * class_scores[np.arange(len(class_scores)), class_ids]
        keep_conf = scores >= self.conf_threshold
        boxes_xywh = boxes_xywh[keep_conf]
        scores = scores[keep_conf]
        class_ids = class_ids[keep_conf]
        if not len(scores):
            return np.empty((0, 4)), np.empty((0,)), np.empty((0,), dtype=int)

        boxes = np.empty_like(boxes_xywh)
        boxes[:, 0] = boxes_xywh[:, 0] - boxes_xywh[:, 2] / 2
        boxes[:, 1] = boxes_xywh[:, 1] - boxes_xywh[:, 3] / 2
        boxes[:, 2] = boxes_xywh[:, 0] + boxes_xywh[:, 2] / 2
        boxes[:, 3] = boxes_xywh[:, 1] + boxes_xywh[:, 3] / 2
        boxes /= ratio

        kept: list[int] = []
        for class_id in np.unique(class_ids):
            indices = np.where(class_ids == class_id)[0]
            class_keep = _nms(boxes[indices], scores[indices], self.nms_threshold)
            kept.extend(indices[class_keep].tolist())
        kept_array = np.asarray(sorted(kept, key=lambda i: scores[i], reverse=True), dtype=int)
        return boxes[kept_array], scores[kept_array], class_ids[kept_array]

    def has_operation(self, detections: list[Detection], target_objects: list[str] | None = None) -> bool:
        if target_objects:
            return any(d.class_name in target_objects for d in detections)
        return bool(detections)

    @staticmethod
    def crop_roi(frame: np.ndarray, detection: Detection, padding: int = 50) -> np.ndarray:
        height, width = frame.shape[:2]
        x1 = max(0, detection.bbox[0] - padding)
        y1 = max(0, detection.bbox[1] - padding)
        x2 = min(width, detection.bbox[2] + padding)
        y2 = min(height, detection.bbox[3] + padding)
        return frame[y1:y2, x1:x2]


def _nms(boxes: np.ndarray, scores: np.ndarray, threshold: float) -> np.ndarray:
    if not len(boxes):
        return np.empty((0,), dtype=int)
    order = scores.argsort()[::-1]
    keep: list[int] = []
    while order.size:
        current = int(order[0])
        keep.append(current)
        if order.size == 1:
            break
        rest = order[1:]
        iou = _box_iou(boxes[current], boxes[rest])
        order = rest[iou <= threshold]
    return np.asarray(keep, dtype=int)


def _box_iou(box: np.ndarray, boxes: np.ndarray) -> np.ndarray:
    top_left = np.maximum(box[:2], boxes[:, :2])
    bottom_right = np.minimum(box[2:], boxes[:, 2:])
    intersection = np.prod(np.maximum(0.0, bottom_right - top_left), axis=1)
    area_a = max(0.0, float((box[2] - box[0]) * (box[3] - box[1])))
    area_b = np.maximum(0.0, (boxes[:, 2] - boxes[:, 0]) * (boxes[:, 3] - boxes[:, 1]))
    return intersection / np.maximum(area_a + area_b - intersection, 1e-9)
