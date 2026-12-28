"""仅显式试点使用的冻结协议。历史工单不补推模式、检查项或成品图。"""

import base64
from typing import Any


def is_pilot(snapshot: dict | None) -> bool:
    policy = (snapshot or {}).get("release_policy")
    return isinstance(policy, dict) and "pilot" in policy


def decode_reference(encoded: str) -> Any:
    import cv2
    import numpy as np

    if not isinstance(encoded, str) or not 0 < len(encoded) <= 2_800_000:
        raise ValueError("缺少试点成品图或图片过大")
    try:
        raw = base64.b64decode(encoded, validate=True)
        if not raw.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n")):
            raise ValueError("仅支持 JPEG 或 PNG")
        image = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
    except (ValueError, cv2.error) as exc:
        raise ValueError("试点成品图无法解码") from exc
    if image is None or max(image.shape[:2]) > 4096:
        raise ValueError("试点成品图无效或边长超过 4096")
    return image


def validate_pilot(snapshot: dict) -> None:
    if not is_pilot(snapshot):
        return
    policy = snapshot["release_policy"]
    pilot = policy["pilot"]
    if not isinstance(pilot, dict) or pilot.get("mode") != "strict_shadow":
        raise ValueError("试点只允许强顺序旁路模式")
    if policy.get("completion_check_required") is not True or policy.get("material_check_required") is not True:
        raise ValueError("试点必须开启物料和完工检查")
    steps = snapshot.get("steps")
    if not isinstance(steps, list) or not 3 <= len(steps) <= 5 or any(
        not isinstance(step, dict) or step.get("is_optional", False) is not False for step in steps
    ):
        raise ValueError("试点要求 3 至 5 个必做步骤")
    for names in (pilot.get("items"), policy.get("required_bom_items")):
        if (not isinstance(names, list) or not names
                or any(not isinstance(n, str) or not n.strip() or n != n.strip() for n in names)
                or len(set(names)) != len(names)):
            raise ValueError("试点检查项和物料必须非空且无重复")
    decode_reference(pilot.get("reference_b64"))
