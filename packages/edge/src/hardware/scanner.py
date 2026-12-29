"""扫码枪（USB / Serial）"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

from loguru import logger

try:
    import serial
except ImportError:
    serial = None  # type: ignore


class BarcodeScanner:
    def __init__(self, port: str = "/dev/ttyUSB0", baudrate: int = 9600) -> None:
        self.port = port
        self.baudrate = baudrate
        self._serial: serial.Serial | None = None
        self._running = False
        self._callback = None
        self._thread: threading.Thread | None = None
        self.seq = 0
        self._buffer = bytearray()
        self._discard = False
        self._on_sample: Callable[[dict], None] | None = None

    def start(self, on_scan: Callable[[str], None], *, on_sample: Callable[[dict], None] | None = None) -> None:
        if self._running:
            return
        if serial is None:
            logger.warning("pyserial 未安装，扫码枪功能不可用")
            return
        self._callback = on_scan
        self._on_sample = on_sample
        self._running = True
        self._thread = threading.Thread(target=self._read_loop, daemon=True)
        self._thread.start()
        logger.info("扫码枪已启动: {}", self.port)

    def stop(self) -> None:
        self._running = False
        if self._thread:
            self._thread.join(timeout=3)
        if self._serial:
            self._serial.close()

    def feed(self, packet: bytes) -> None:
        for byte in packet:
            if byte not in (10, 13):
                if len(self._buffer) < 4096:
                    self._buffer.append(byte)
                else:
                    self._discard = True
                continue
            raw = bytes(self._buffer)
            self._buffer.clear()
            if self._discard:
                self._discard = False
                continue
            try:
                code = raw.decode("utf-8").strip()
            except UnicodeDecodeError:
                continue
            if not code or not code.isprintable():
                continue
            self.seq += 1
            captured = time.time()
            if self._callback:
                self._callback(code)
            if self._on_sample:
                self._on_sample(dict(seq=self.seq, code=code, captured_at=captured, received_at=time.time()))

    def _read_loop(self) -> None:
        while self._running:
            try:
                with serial.Serial(self.port, self.baudrate, timeout=1) as device:
                    self._serial = device
                    while self._running:
                        self.feed(device.read_until(size=4096))
            except Exception as e:
                logger.warning("扫码中断，等待重连: {}", e)
                time.sleep(0.5)
            finally:
                self._buffer.clear()
                self._discard = False
                self._serial = None
