"""质量联锁：只写允许加工/质量保持，放行线圈保持 0。通信失败视为保持。

限制说明：
软件仅能在 Modbus/PLC 通信可达时尽力下发 release=0、allow=0、hold=1。
当网线断开、交换机故障、PLC 掉电或通信完全中断时，软件无法保证物理闭锁；
现场物理安全闭锁必须依赖 PLC 本地通信超时看门狗、默认失电保持及硬件安全回路。
"""

from __future__ import annotations

import os
from typing import Protocol

from loguru import logger


class RegisterDevice(Protocol):
    def write_register(self, address: int, value: int) -> bool: ...
    def read_register(self, address: int, count: int = 1) -> list[int] | None: ...


class QualityInterlock:
    """视觉系统不驱动安全继电器。release 线圈固定写 0。

    任何寄存器写入失败、读取异常或回执不匹配均进入 comm_fail，
    并独立尽力执行 release=0、allow=0、hold=1 回退保持。
    软件无法在物理断线时保证 PLC 侧实际状态，必须配合 PLC 本地安全逻辑。
    """

    def __init__(
        self,
        device: RegisterDevice | None,
        *,
        required: bool = False,
        allow_addr: int = 1,
        hold_addr: int = 2,
        release_addr: int = 3,
        ack_addr: int = 10,
    ) -> None:
        self.device = device
        self.required = required
        self.allow_addr = allow_addr
        self.hold_addr = hold_addr
        self.release_addr = release_addr
        self.ack_addr = ack_addr
        self.last_state = "hold"
        self.last_error = ""

    def _safe_write(self, address: int, value: int) -> tuple[bool, str]:
        if self.device is None:
            return False, "PLC 未连接"
        safe_val = 0 if address == self.release_addr else value
        try:
            ok = bool(self.device.write_register(address, safe_val))
            return ok, "" if ok else f"寄存器 {address} 写入返回 False"
        except Exception as exc:
            return False, f"寄存器 {address} 写入异常: {exc}"

    def _best_effort_hold(self) -> list[str]:
        """独立、尽力执行 release=0、allow=0、hold=1，单次失败不阻止后续写入。"""
        errors: list[str] = []
        for addr, val in (
            (self.release_addr, 0),
            (self.allow_addr, 0),
            (self.hold_addr, 1),
        ):
            ok, err = self._safe_write(addr, val)
            if not ok and err:
                errors.append(err)
        return errors

    def _fail_closed(self, errors: list[str]) -> str:
        for herr in self._best_effort_hold():
            if herr and herr not in errors:
                errors.append(herr)
        self.last_state = "comm_fail"
        self.last_error = "；".join(errors) if errors else "PLC 回执与质量命令不一致"
        logger.warning("质量联锁通信失败，保持质量保持: {}", self.last_error)
        return self.last_state

    def _echo_matches(self, expected: int) -> tuple[bool, str]:
        if self.device is None:
            return False, "PLC 未连接"
        try:
            echo = self.device.read_register(self.ack_addr, 1)
        except Exception as exc:
            return False, f"寄存器 {self.ack_addr} 读取异常: {exc}"
        matched = (
            isinstance(echo, (list, tuple))
            and len(echo) >= 1
            and not isinstance(echo[0], bool)
            and echo[0] == expected
        )
        if matched:
            return True, ""
        return False, "PLC 回执与质量命令不一致"

    def apply(self, *, allow_work: bool) -> str:
        if self.device is None:
            self.last_state = "comm_fail" if self.required else ("allow" if allow_work else "hold")
            self.last_error = "PLC 未连接" if self.required else ""
            return self.last_state

        if allow_work:
            wrote_release, err_release = self._safe_write(self.release_addr, 0)
            if not wrote_release:
                return self._fail_closed([err_release or "release 写入失败"])
            wrote_allow, err_allow = self._safe_write(self.allow_addr, 1)
            if not wrote_allow:
                return self._fail_closed([err_allow or "allow 写入失败"])
            wrote_hold, err_hold = self._safe_write(self.hold_addr, 0)
            echo_ok, echo_err = self._echo_matches(1)
            if wrote_hold and echo_ok:
                self.last_state = "allow"
                self.last_error = ""
                return self.last_state
            errors = [err for err in (err_hold, echo_err) if err]
            return self._fail_closed(errors)

        errors: list[str] = []
        wrote_release, err_release = self._safe_write(self.release_addr, 0)
        wrote_allow, err_allow = self._safe_write(self.allow_addr, 0)
        wrote_hold, err_hold = self._safe_write(self.hold_addr, 1)
        if not wrote_release and err_release:
            errors.append(err_release)
        if not wrote_allow and err_allow:
            errors.append(err_allow)
        if not wrote_hold and err_hold:
            errors.append(err_hold)
        echo_ok, echo_err = self._echo_matches(2)
        if wrote_release and wrote_allow and wrote_hold and echo_ok:
            self.last_state = "hold"
            self.last_error = ""
            return self.last_state
        if echo_err:
            errors.append(echo_err)
        return self._fail_closed(errors)


def build_quality_interlock_from_env() -> QualityInterlock:
    host = os.environ.get("SOP_PLC_HOST", "").strip()
    required = os.environ.get("SOP_PLC_REQUIRED", "0") == "1"
    if not host:
        return QualityInterlock(None, required=required)
    from src.hardware.plc import PLCController

    device = PLCController(host=host, port=int(os.environ.get("SOP_PLC_PORT", "502")))
    try:
        device.connect()
    except Exception as exc:
        logger.warning("PLC 连接失败，质量联锁按通信失败处理: {}", exc)
        return QualityInterlock(None, required=True)
    return QualityInterlock(device, required=required)
