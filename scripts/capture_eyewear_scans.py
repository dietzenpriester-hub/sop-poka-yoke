"""独立试验扫码枪的只读记录器。仅供获批的专用串口，不和生产进程共用。"""

import argparse
import json
import os
import time
import uuid
from pathlib import Path

import serial


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def collect(device: serial.Serial, station: str, scanner: str, seconds: int) -> dict:
    start = now_ms()
    tick = time.monotonic()
    events = []
    while time.monotonic() - tick < seconds:
        raw = device.read_until(expected=b"\n", size=512)
        if not raw:
            continue
        if not raw.endswith(b"\n"):
            raise ValueError("扫码记录超长或超时截断，整次采集不可用")
        sn = raw[:-1].removesuffix(b"\r").decode("utf-8")
        if not sn or not sn.isprintable() or sn != sn.strip():
            raise ValueError("扫码内容不完整，整次采集不可用")
        events.append({"seq": len(events) + 1, "at_ms": now_ms(), "sn": sn})
    end = now_ms()
    if abs(end - start - (time.monotonic() - tick) * 1000) > 50:
        raise ValueError("采集期间系统时间发生跳变")
    return {
        "station_id": station,
        "scanner_id": scanner,
        "session_id": uuid.uuid4().hex,
        "start_ms": start,
        "end_ms": end,
        "events": events,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", required=True)
    parser.add_argument("--baud", type=int, default=9600)
    parser.add_argument("--station", required=True)
    parser.add_argument("--scanner", required=True)
    parser.add_argument("--seconds", type=int, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if not 1 <= args.seconds <= 3600 or args.out.exists():
        parser.error("采集时长须在 1–3600 秒，输出文件不能已存在")
    with serial.Serial(args.port, args.baud, timeout=0.5, exclusive=True) as device:
        capture = collect(device, args.station, args.scanner, args.seconds)
    # 只在完整采集后落盘，原始 SN 不打印到终端。
    fd = os.open(args.out, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(capture, stream, ensure_ascii=False, indent=2)
    print(f"已记录 {len(capture['events'])} 次读码，采集会话：{capture['session_id']}")


if __name__ == "__main__":
    main()
