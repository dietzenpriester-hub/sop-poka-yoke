"""把检测/跟踪结果转成 workflow.v1 观察事件。跟踪号不能当作料号。"""

from __future__ import annotations

from typing import Any, Callable
from uuid import uuid4

from src.protocol import _ensure_shared_importable

_ensure_shared_importable()


def _center(det: dict, frame_shape: tuple[int, ...] | list[int]) -> list[float] | None:
    height, width = int(frame_shape[0]), int(frame_shape[1])
    if width <= 0 or height <= 0:
        return None
    if "center" in det and isinstance(det["center"], (list, tuple)) and len(det["center"]) == 2:
        x, y = float(det["center"][0]), float(det["center"][1])
        if x > 1 or y > 1:
            return [x / width, y / height]
        return [x, y]
    bbox = det.get("bbox") or det.get("xyxy")
    if isinstance(bbox, (list, tuple)) and len(bbox) == 4:
        x1, y1, x2, y2 = (float(v) for v in bbox)
        return [((x1 + x2) / 2) / width, ((y1 + y2) / 2) / height]
    return None


def detections_to_observe_event(
    detections: list[dict],
    *,
    frame_shape: tuple[int, ...] | list[int],
    identity: dict,
    source_id: str,
    sequence: int,
    captured_at: float,
    received_at: float,
    resolve_part: Callable[[dict], tuple[str | None, str]] | None = None,
    slot_states: dict | None = None,
    slots: dict | None = None,
) -> dict[str, Any]:
    """生成观察事件。resolve_part 必须独立给出料号，缺省视为身份未知。"""
    instances = []
    for det in detections:
        if not isinstance(det, dict):
            continue
        track_id = det.get("track_id")
        if track_id is None:
            continue
        center = _center(det, frame_shape)
        if center is None:
            continue
        part_no, ident = (None, "unknown")
        if resolve_part is not None:
            part_no, ident = resolve_part(det)
        payload = {
            "instance_id": f"track-{track_id}",
            "track_id": track_id,
            "part_no": part_no,
            "identity": ident if part_no else "unknown",
            "center": center,
            "visible": det.get("visible", True) is not False,
            "occluded": det.get("occluded") is True,
        }
        product_id = det.get("product_id")
        if product_id not in (None, "") and det.get("product_identity") == "confirmed":
            payload["product_id"] = product_id
        instances.append(payload)
    if slot_states is not None:
        for slot, visual in slot_states.items():
            x, y, u, v = (slots or {})[slot]
            hits = [row for row in instances if x <= row["center"][0] <= u and y <= row["center"][1] <= v]
            if visual["state"] == "no_model":
                continue
            if visual["state"] in ("unknown", "occluded") or (hits and visual["state"] == "empty"):
                for row in hits:
                    row.update(visible=False, occluded=True)
                if hits and visual["state"] == "empty":
                    visual.update(state="unknown", identity="unknown", part_no=None)
            elif visual["state"] in ("present", "wrong_part"):
                if len(hits) != 1 or hits[0]["part_no"] != visual["part_no"]:
                    # 无独立实例，不能从槽位位置推断跟踪身份。
                    visual["unresolved"] = True
        uncertain = any(v.get("unresolved") or v["state"] in ("unknown", "occluded") for v in slot_states.values())
    event = {
        "event_id": uuid4().hex,
        "source_id": source_id,
        "sequence": sequence,
        "captured_at": captured_at,
        "received_at": received_at,
        "kind": "observe",
        "evidence_id": uuid4().hex,
        "run_id": identity["run_id"],
        "attempt_id": identity["attempt_id"],
        "station_code": identity["station_code"],
        "workorder_id": identity.get("workorder_id"),
        "work_order_sn": identity.get("work_order_sn"),
        "clock_trusted": True,
        "instances": instances,
    }
    if identity.get("template_revision"):
        event["template_revision"] = identity["template_revision"]
    if slot_states is not None:
        event.update(slot_states=slot_states, occluded=uncertain)
    return event
