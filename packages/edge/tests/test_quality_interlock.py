from src.hardware.quality_interlock import QualityInterlock


class FakePlc:
    def __init__(self, echo: int | None):
        self.echo = echo
        self.writes: list[tuple[int, int]] = []

    def write_register(self, address: int, value: int) -> bool:
        self.writes.append((address, value))
        return True

    def read_register(self, address: int, count: int = 1):
        if self.echo is None:
            return None
        return [self.echo]


def test_release_coil_stays_off_and_ack_must_match():
    plc = FakePlc(echo=1)
    gate = QualityInterlock(plc)
    assert gate.apply(allow_work=True) == "allow"
    assert (3, 0) in plc.writes


def test_missing_ack_forces_hold():
    plc = FakePlc(echo=None)
    gate = QualityInterlock(plc)
    assert gate.apply(allow_work=True) == "comm_fail"
    assert plc.writes[-3:] == [(3, 0), (1, 0), (2, 1)]


def test_unwired_plc_does_not_look_like_permission_when_required():
    gate = QualityInterlock(None, required=True)
    assert gate.apply(allow_work=True) == "comm_fail"


def test_read_register_exception_after_allow_write_forces_best_effort_hold():
    """PLC 已写入 allow=1 后 read_register 抛异常，必须再次尽力写 release=0、allow=0、hold=1 并置 comm_fail。"""

    class ReadRaisePlc:
        def __init__(self):
            self.writes: list[tuple[int, int]] = []

        def write_register(self, address: int, value: int) -> bool:
            self.writes.append((address, value))
            return True

        def read_register(self, address: int, count: int = 1):
            raise OSError("modbus read timeout")

    plc = ReadRaisePlc()
    gate = QualityInterlock(plc)
    state = gate.apply(allow_work=True)
    assert state == "comm_fail"
    assert gate.last_state == "comm_fail"
    assert "读取异常" in gate.last_error
    # 前三次为尝试下发 (3,0), (1,1), (2,0)，异常后必须回退写入 (3,0), (1,0), (2,1)
    assert plc.writes == [(3, 0), (1, 1), (2, 0), (3, 0), (1, 0), (2, 1)]
    assert all(val == 0 for addr, val in plc.writes if addr == 3)


def test_no_short_circuit_and_each_fallback_write_is_independent():
    """任一寄存器写入失败或抛异常不能因短路跳过 hold=1，且回退各次写入互不阻断。"""

    class FlakyWritePlc:
        def __init__(self):
            self.calls: list[tuple[int, int]] = []

        def write_register(self, address: int, value: int) -> bool:
            self.calls.append((address, value))
            # 让 allow_addr (1) 始终抛异常，验证 hold_addr (2) 仍然被独立写入
            if address == 1:
                raise RuntimeError("allow register fault")
            if address == 3 and len(self.calls) > 3:
                return False
            return True

        def read_register(self, address: int, count: int = 1):
            return [2]

    plc = FlakyWritePlc()
    gate = QualityInterlock(plc)
    state = gate.apply(allow_work=False)
    assert state == "comm_fail"
    # 初次下发时即使 (1, 0) 抛异常，(2, 1) 也未被短路跳过；回退时 (3, 0)、(1, 0)、(2, 1) 同样全部尝试
    assert plc.calls == [(3, 0), (1, 0), (2, 1), (3, 0), (1, 0), (2, 1)]
    assert all(val == 0 for addr, val in plc.calls if addr == 3)


def test_allow_path_stops_before_permission_when_release_or_allow_fails():
    """release 或 allow 失败时不得继续下发允许或清除 hold。"""

    class ReleaseFails:
        def __init__(self):
            self.writes: list[tuple[int, int]] = []

        def write_register(self, address: int, value: int) -> bool:
            self.writes.append((address, value))
            if address == 3 and len([item for item in self.writes if item[0] == 3]) == 1:
                raise OSError("release write failed")
            return True

        def read_register(self, address: int, count: int = 1):
            raise AssertionError("release 失败后不应读取允许回执")

    release_plc = ReleaseFails()
    release_gate = QualityInterlock(release_plc)
    assert release_gate.apply(allow_work=True) == "comm_fail"
    assert release_gate.last_state == "comm_fail"
    assert (1, 1) not in release_plc.writes
    assert (2, 0) not in release_plc.writes
    assert release_plc.writes[-3:] == [(3, 0), (1, 0), (2, 1)]

    class AllowFails:
        def __init__(self):
            self.writes: list[tuple[int, int]] = []

        def write_register(self, address: int, value: int) -> bool:
            self.writes.append((address, value))
            if address == 1 and value == 1:
                return False
            return True

        def read_register(self, address: int, count: int = 1):
            raise AssertionError("allow 失败后不应继续确认允许")

    allow_plc = AllowFails()
    allow_gate = QualityInterlock(allow_plc)
    assert allow_gate.apply(allow_work=True) == "comm_fail"
    assert (2, 0) not in allow_plc.writes
    assert allow_plc.writes == [(3, 0), (1, 1), (3, 0), (1, 0), (2, 1)]
    assert all(value == 0 for address, value in allow_plc.writes if address == 3)
