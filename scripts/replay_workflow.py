#!/usr/bin/env python3
"""通用 SOP 旁路离线回放入口。只读配置与模拟/观察事件，不连接生产设备。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages"))

from shared.workflow.demo import play_pack  # noqa: E402
from shared.workflow.engine import compile_and_replay  # noqa: E402
from shared.workflow.schema import compile_station, validate_workflow  # noqa: E402


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser(description="workflow.v1 旁路回放")
    parser.add_argument("--config", default=str(ROOT / "eval/workflow_demo.v1.json"))
    parser.add_argument("--station", default="")
    parser.add_argument(
        "--events", help="观察事件 JSON 数组；缺省则生成该站正常合成轨迹"
    )
    parser.add_argument("--out", help="报告输出路径")
    parser.add_argument(
        "--all-demo", action="store_true", help="对该配置中的全部工位各跑一条正常合成件"
    )
    args = parser.parse_args()

    config_path = Path(args.config)
    if not config_path.is_file():
        print(f"配置文件不存在: {config_path}", file=sys.stderr)
        return 2
    document = _load(config_path)
    validate_workflow(document)
    profiles = [
        item.get("station_code")
        for item in document.get("station_profiles") or []
        if item.get("station_code")
    ]
    if args.all_demo:
        stations = profiles
    elif args.station:
        stations = [args.station]
    elif profiles:
        stations = [profiles[0]]
    else:
        print("配置中没有工位", file=sys.stderr)
        return 2
    reports = []
    for station in stations:
        compile_station(document, station)
        if args.events:
            identity_events = _load(Path(args.events))
            identity = identity_events["identity"]
            events = identity_events["events"]
        else:
            identity, events = play_pack(document, station)
        report = compile_and_replay(document, station, identity, events)
        report["station_code"] = station
        reports.append(report)
        print(
            f"{station} {report['result']} release_allowed={report['release_allowed']}"
        )
    payload = reports if args.all_demo else reports[0]
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    return 0 if all(item["release_allowed"] is False for item in reports) else 2


if __name__ == "__main__":
    raise SystemExit(main())
