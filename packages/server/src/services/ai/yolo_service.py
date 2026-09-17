"""SOP 学习的旧 YOLO 物体检测服务。

实时边缘判定已使用 YOLOX + ONNX Runtime；本服务仅供历史学习管线
兼容，且 Ultralytics 已移到可选 ``legacy-yolo`` 依赖，避免生产默认安装。
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from loguru import logger

BATCH_SIZE = 8


@dataclass
class Detection:
    class_name: str
    confidence: float
    bbox: tuple[int, int, int, int]  # x1, y1, x2, y2


@dataclass
class FrameDetections:
    frame_index: int
    detections: list[Detection] = field(default_factory=list)

    @property
    def object_names(self) -> list[str]:
        return list({d.class_name for d in self.detections})


class YOLOService:
    """YOLO 物体检测封装，支持 Apple Silicon MPS 加速。"""

    def __init__(self, model_name: str = "yolo11n.pt", device: str | None = None, conf: float = 0.35):
        self._model_name = model_name
        self._conf = conf
        self._model = None
        self._unavailable = False
        self._device = device

    def _resolve_device(self) -> str:
        if self._device:
            return self._device
        try:
            import torch
            if torch.backends.mps.is_available():
                return "mps"
        except Exception:
            pass
        return "cpu"

    def _ensure_model(self) -> bool:
        if self._model is not None:
            return True
        if self._unavailable:
            return False
        try:
            from ultralytics import YOLO
        except ImportError:
            self._unavailable = True
            logger.warning(
                "未安装可选 legacy-yolo 后端，SOP 学习将降级为 VLM 分析（无 YOLO 物体标签）。"
                "实时边缘判定不受影响，继续使用 YOLOX + ONNX Runtime。"
            )
            return False
        device = self._resolve_device()
        logger.info("加载 YOLO 模型: {} (device={})", self._model_name, device)
        self._model = YOLO(self._model_name)
        self._model.to(device)
        logger.info("YOLO 模型加载完成")
        return True

    def detect_frames(self, frames: list[np.ndarray]) -> list[FrameDetections]:
        """对一批帧运行 YOLO 检测。"""
        if not self._ensure_model():
            return [FrameDetections(frame_index=index) for index in range(len(frames))]
        results_list: list[FrameDetections] = []

        logger.info("开始 YOLO 检测: {} 帧", len(frames))
        for start in range(0, len(frames), BATCH_SIZE):
            batch = frames[start : start + BATCH_SIZE]
            batch_results = self._model.predict(batch, conf=self._conf, verbose=False)
            for i, result in enumerate(batch_results):
                idx = start + i
                fd = FrameDetections(frame_index=idx)
                if result.boxes is not None:
                    boxes = result.boxes
                    for j in range(len(boxes)):
                        cls_id = int(boxes.cls[j].item())
                        cls_name = result.names.get(cls_id, f"class_{cls_id}")
                        conf_val = float(boxes.conf[j].item())
                        x1, y1, x2, y2 = boxes.xyxy[j].tolist()
                        fd.detections.append(Detection(
                            class_name=cls_name,
                            confidence=round(conf_val, 3),
                            bbox=(int(x1), int(y1), int(x2), int(y2)),
                        ))
                results_list.append(fd)

        total_dets = sum(len(fd.detections) for fd in results_list)
        logger.info("YOLO 检测完成: {} 帧共检测到 {} 个物体", len(frames), total_dets)
        return results_list
