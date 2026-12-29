"""目标检测统一接口。

默认优先使用 YOLOX ONNX 后端；原 Ultralytics 实现仅作为迁移期兼容路径，避免
没有 YOLOX 模型的既有工位直接中断。
"""

import os
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from loguru import logger

STABLE_THRESHOLD = 8


@dataclass
class Detection:
    class_id: int
    class_name: str
    confidence: float
    bbox: tuple
    center: tuple
    track_id: int | None = None
    velocity: tuple[float, float] = (0.0, 0.0)
    part_no: str | None = None
    identity: str = "unknown"
    product_id: str | None = None
    product_identity: str = "unknown"


@dataclass
class TrackedObject:
    class_name: str
    present: bool
    present_counter: int = 0
    absent_counter: int = 0


class YOLODetector:
    """迁移期 Ultralytics 检测器；新部署应使用 YOLOXONNXDetector。"""

    def __init__(self, model_path: str = "yolo11n.pt", conf_threshold: float = 0.4, device: str = "auto") -> None:
        from ultralytics import YOLO

        self.model = YOLO(model_path)
        self.conf_threshold = conf_threshold
        if device == "auto":
            try:
                import torch
                if torch.cuda.is_available():
                    self.device = "cuda:0"
                elif hasattr(torch.backends, "mps") and torch.backends.mps.is_available():
                    self.device = "mps"
                else:
                    self.device = "cpu"
            except ImportError:
                self.device = "cpu"
        else:
            self.device = device
        logger.info("YOLO 模型已加载: {} (device={})", model_path, self.device)

    def detect(self, frame: np.ndarray) -> list[Detection]:
        results = self.model(frame, conf=self.conf_threshold, device=self.device, verbose=False)
        detections = []
        for r in results:
            for box in r.boxes:
                x1, y1, x2, y2 = box.xyxy[0].cpu().numpy()
                cls_id = int(box.cls[0])
                conf = float(box.conf[0])
                name = self.model.names.get(cls_id, f"class_{cls_id}")
                cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
                detections.append(Detection(
                    class_id=cls_id, class_name=name, confidence=conf,
                    bbox=(int(x1), int(y1), int(x2), int(y2)),
                    center=(int(cx), int(cy)),
                ))
        return detections

    def has_operation(self, detections: list[Detection], target_objects: list[str] | None = None) -> bool:
        if target_objects:
            return any(d.class_name in target_objects for d in detections)
        return len(detections) > 0

    def crop_roi(self, frame: np.ndarray, detection: Detection, padding: int = 50) -> np.ndarray:
        h, w = frame.shape[:2]
        x1 = max(0, detection.bbox[0] - padding)
        y1 = max(0, detection.bbox[1] - padding)
        x2 = min(w, detection.bbox[2] + padding)
        y2 = min(h, detection.bbox[3] + padding)
        return frame[y1:y2, x1:x2]


def create_detector(
    *,
    backend: str | None = None,
    model_path: str | None = None,
    yolox_model_path: str | Path | None = None,
    conf_threshold: float = 0.4,
    station_model: dict | None = None,
):
    """按配置创建检测器。

    ``auto`` 在 YOLOX ONNX 文件存在时使用宽松许可证链路，否则明确告警并回退
    旧后端。生产环境可设置 ``SOP_DETECTOR_BACKEND=yolox`` 禁止静默回退。
    """
    selected = (backend or os.environ.get("SOP_DETECTOR_BACKEND", "yolox")).strip().lower()
    yolox_path = Path(
        yolox_model_path
        or os.environ.get("SOP_YOLOX_MODEL", "models/yolox_tiny.onnx")
    )
    if station_model is not None:
        from src.inference.yolox_onnx import YOLOXONNXDetector

        return YOLOXONNXDetector(station_model["path"], conf_threshold=conf_threshold, station_model=station_model)
    if selected in {"yolox", "auto"} and yolox_path.exists():
        from src.inference.yolox_onnx import YOLOXONNXDetector

        return YOLOXONNXDetector(
            model_path=yolox_path,
            conf_threshold=conf_threshold,
        )
    if selected == "yolox":
        raise FileNotFoundError(
            f"未找到 YOLOX ONNX 模型: {yolox_path}；请配置 SOP_YOLOX_MODEL"
        )
    if selected not in {"auto", "ultralytics", "legacy"}:
        raise ValueError(f"不支持的检测后端: {selected}")
    legacy_path = model_path or os.environ.get("SOP_YOLO_MODEL", "yolo11n.pt")
    if selected == "auto":
        logger.warning(
            "YOLOX 模型不存在，临时回退 Ultralytics 后端；生产部署请安装 YOLOX ONNX 模型"
        )
    return YOLODetector(model_path=str(legacy_path), conf_threshold=conf_threshold)


class ObjectTracker:

    def __init__(self, stable_threshold: int = STABLE_THRESHOLD) -> None:
        self.stable_threshold = stable_threshold
        self.tracked: dict[str, TrackedObject] = {}

    def update(self, detections: list[Detection]) -> list[dict]:
        current_names = {d.class_name for d in detections}
        events = []
        for name, obj in list(self.tracked.items()):
            if name in current_names:
                obj.absent_counter = 0
                obj.present_counter += 1
                if not obj.present and obj.present_counter >= self.stable_threshold:
                    obj.present = True
                    events.append({"type": "object_placed", "object": name})
            else:
                obj.present_counter = 0
                obj.absent_counter += 1
                if obj.present and obj.absent_counter >= self.stable_threshold:
                    obj.present = False
                    events.append({"type": "object_removed", "object": name})
        for name in current_names:
            if name not in self.tracked:
                self.tracked[name] = TrackedObject(class_name=name, present=False, present_counter=1)
        return events

    def reset(self) -> None:
        self.tracked.clear()
