"""由边缘心跳转发来的工位健康，供 Prometheus 和多工位大屏读取。"""

from __future__ import annotations

import time

_snapshots: dict[str, dict] = {}


def note_edge_status(station_id: str, payload: dict) -> None:
    if not isinstance(payload, dict):
        return
    metrics = payload.get("metrics") if isinstance(payload.get("metrics"), dict) else {}
    _snapshots[station_id] = {
        "station_code": station_id,
        "updated_at": time.time(),
        "status": payload.get("status") or payload.get("event") or "",
        "quality_interlock": payload.get("quality_interlock") or "",
        "frame_age_seconds": metrics.get("frame_age_seconds"),
        "inference_ms": metrics.get("inference_ms"),
        "stale_results_dropped": metrics.get("stale_results_dropped"),
        "sync_queue_depth": metrics.get("sync_queue_depth"),
        "interlock_locked": metrics.get("interlock_locked"),
        "interlock_reasons": metrics.get("interlock_reasons") or [],
        "protocols": list(payload.get("protocols") or []) if isinstance(payload.get("protocols"), list) else [],
    }


def station_snapshots() -> dict[str, dict]:
    return dict(_snapshots)


def render_prometheus() -> str:
    lines = [
        "# HELP sop_edge_forward_frame_age_seconds 服务端收到的边缘帧龄",
        "# TYPE sop_edge_forward_frame_age_seconds gauge",
    ]
    for station, snap in _snapshots.items():
        age = snap.get("frame_age_seconds")
        depth = snap.get("sync_queue_depth")
        locked = snap.get("interlock_locked")
        if isinstance(age, (int, float)):
            lines.append(f'sop_edge_forward_frame_age_seconds{{station="{station}"}} {float(age)}')
        if isinstance(depth, (int, float)):
            lines.append(f'sop_edge_forward_sync_queue_depth{{station="{station}"}} {float(depth)}')
        if isinstance(locked, (int, float)):
            lines.append(f'sop_edge_forward_interlock_locked{{station="{station}"}} {float(locked)}')
    lines.append("")
    return "\n".join(lines)
