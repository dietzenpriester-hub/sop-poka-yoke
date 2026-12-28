"""服务端独立复核旁路报告，不信任客户端总结果，也不产生放行。"""

from __future__ import annotations

from src.core.protocol import _ensure_shared_importable

_ensure_shared_importable()
from shared.workflow.engine import review_claimed_report  # noqa: E402


def review_shadow_report(snapshot: dict, identity: dict, events: list[dict], claimed: dict) -> dict:
    result = review_claimed_report(snapshot, identity, events, claimed)
    result["release_allowed"] = False
    return result
