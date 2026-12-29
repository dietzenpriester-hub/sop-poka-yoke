"""只读采集；设备业务字段和传输信封分离。"""

import json
import time
from collections.abc import Callable, Iterable, Iterator
from socket import socket
from uuid import uuid4

from src.protocol import _ensure_shared_importable

_ensure_shared_importable()
from shared.workflow.identity import REQUIRED_IDENTITY_KEYS, finite_number  # noqa: E402


class DeviceAdapter:
    kind = "sensor"

    def __init__(self, source_id: str, identity: dict) -> None:
        self.source = source_id
        self.identity = {key: identity[key] for key in REQUIRED_IDENTITY_KEYS}
        self.sequence = 0

    def event(self, data: dict) -> dict:
        if not isinstance(data, dict) or data.get("source_id", self.source) != self.source:
            raise ValueError("设备来源不匹配")
        if any(data.get(k, v) != v for k, v in self.identity.items()):
            raise ValueError("设备事件不属于本次运行")
        self.sequence += 1
        event = {**self.identity, **data, "kind": self.kind, "source_id": self.source}
        event.setdefault("sequence", data.get("seq", self.sequence))
        event.setdefault("event_id", uuid4().hex)
        event.setdefault("evidence_id", uuid4().hex)
        event.setdefault("received_at", time.time())
        event["clock_trusted"] = data.get("clock_sync") is True and data.get("clock_trusted", True) is True
        return event

    def lines(self, stream: Iterable[str | bytes | dict]) -> Iterator[dict]:
        """文件、模拟字典或 socket.makefile('rb')，由调用方管理连接。"""
        for line in stream:
            yield self.event(line if isinstance(line, dict) else json.loads(line))


class ScannerEventAdapter(DeviceAdapter):
    kind = "scan"

    def event(self, data: dict) -> dict:
        event = super().event(data)
        if not isinstance(event.get("code"), str) or not event["code"].strip():
            raise ValueError("缺少读码")
        event["trusted"] = data.get("trusted") is True
        return event

    def serial_callback(
        self, sink: Callable[[dict], None], *, trusted: bool = False, clock_sync: bool | None = None
    ) -> Callable[[dict], None]:
        """作为 BarcodeScanner.start 的 on_sample；时钟状态须由采集端明确提供。"""

        def emit(sample: dict) -> None:
            raw = dict(sample, trusted=trusted)
            if clock_sync is not None:
                raw["clock_sync"] = clock_sync
            sink(self.event(raw))

        return emit


class FastenerEventAdapter(DeviceAdapter):
    kind = "device_result"

    def tcp_lines(self, connection: socket, field_map: dict[str, str] | None = None) -> Iterator[dict]:
        """从已经建立的只读行流接收；字段映射为设备字段到标准字段。"""
        with connection.makefile("rb") as stream:
            while packet := stream.readline(65537):
                if len(packet) > 65536 or not packet.endswith(b"\n"):
                    raise ValueError("电批行超长或未完整接收")
                row = json.loads(packet)
                if not isinstance(row, dict):
                    raise ValueError("电批行格式无效")
                for key, name in (field_map or {}).items():
                    if key in row:
                        if name in row and row[name] != row[key]:
                            raise ValueError("电批字段映射冲突")
                        row[name] = row[key]
                yield self.event(row)


class ScaleOrIOEventAdapter(DeviceAdapter):
    """仅用于辅助追溯，不充当锁付、扫码或安装确认。"""

    def event(self, data: dict) -> dict:
        event = super().event(data)
        unit = data.get("unit")
        weighed = finite_number(data.get("weight")) and isinstance(unit, str) and bool(unit.strip())
        if not (weighed or type(data.get("active")) is bool):
            raise ValueError("称重缺单位或 IO 状态无效")
        return event
