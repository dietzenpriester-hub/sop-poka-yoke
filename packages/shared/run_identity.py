"""冻结 SOP 快照的内容标识；边缘与服务端必须使用相同规范。"""

import hashlib
import json


def template_revision(snapshot: dict) -> str:
    """整个快照参与校验，包括判据、参考证据和放行策略。"""
    if not isinstance(snapshot, dict) or not snapshot:
        raise ValueError("SOP 快照不能为空")
    canonical = json.dumps(
        snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
