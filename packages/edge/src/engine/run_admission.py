"""开测准入：必须有已签发运行身份；启用扫码时序列号必须一致。"""

from __future__ import annotations


def admit_run(command: dict, *, require_scan: bool, scanned_code: str) -> None:
    """拒绝没有运行身份的画面直接进入判定。"""
    run_id = command.get("run_id")
    workorder_id = command.get("workorder_id")
    if not isinstance(run_id, str) or not run_id.strip():
        raise ValueError("缺少已签发的运行身份，禁止开测")
    if type(workorder_id) is not int or workorder_id <= 0:
        raise ValueError("缺少已签发的工单，禁止开测")
    if require_scan:
        expected = str(command.get("work_order_sn") or command.get("sn") or "").strip()
        actual = scanned_code.strip()
        if not expected or actual != expected:
            raise ValueError("需要与工单序列号一致的扫码后才能开测")


def require_calibration(snapshot: dict, *, required: bool) -> None:
    if not required:
        return
    revision = snapshot.get("camera_calibration_revision") if isinstance(snapshot, dict) else None
    if not isinstance(revision, str) or len(revision) != 64:
        raise ValueError("工位要求有效相机标定后才能开测")
