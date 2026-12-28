"""归一化区域几何。只处理观察坐标，不读取图像。"""

from __future__ import annotations


def as_roi(value: object) -> tuple[float, float, float, float] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    try:
        x1, y1, x2, y2 = (float(item) for item in value)
    except (TypeError, ValueError):
        return None
    if not (0 <= x1 < x2 <= 1 and 0 <= y1 < y2 <= 1):
        return None
    return x1, y1, x2, y2


def point_in_roi(center: object, roi: object) -> bool:
    parsed = as_roi(roi)
    if parsed is None or not isinstance(center, (list, tuple)) or len(center) != 2:
        return False
    try:
        x, y = float(center[0]), float(center[1])
    except (TypeError, ValueError):
        return False
    x1, y1, x2, y2 = parsed
    return x1 <= x <= x2 and y1 <= y <= y2


def locate_slot(center: object, slots: dict[str, list[float]]) -> str | None:
    hits = [slot_id for slot_id, roi in slots.items() if point_in_roi(center, roi)]
    if len(hits) == 1:
        return hits[0]
    return None
