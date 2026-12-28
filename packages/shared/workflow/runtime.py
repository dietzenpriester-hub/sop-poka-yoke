"""多工位旁路运行隔离。停一站或回滚一站不得改写其他站。"""

from __future__ import annotations

from copy import deepcopy

from shared.workflow.engine import replay_events
from shared.workflow.schema import compile_station


class StationRuntime:
    def __init__(self) -> None:
        self._stations: dict[str, dict] = {}

    def load(self, document: dict, station_code: str) -> dict:
        snapshot = compile_station(document, station_code)
        self._stations[station_code] = {
            "snapshot": snapshot,
            "stopped": False,
            "last_report": None,
        }
        return snapshot

    def stop(self, station_code: str) -> None:
        if station_code in self._stations:
            self._stations[station_code]["stopped"] = True

    def rollback(self, document: dict, station_code: str) -> dict:
        return self.load(document, station_code)

    def replay(self, station_code: str, identity: dict, events: list[dict]) -> dict:
        state = self._stations[station_code]
        if state["stopped"]:
            report = {
                "result": "REVIEW",
                "release_allowed": False,
                "reviews": [{"code": "station_stopped", "message": "本站已停止，保持待复核"}],
            }
            state["last_report"] = report
            return report
        identity = {**identity, "station_code": station_code, "template_revision": state["snapshot"]["config_revision"]}
        report = replay_events(state["snapshot"], identity, events)
        state["last_report"] = deepcopy(report)
        return report

    def snapshot_of(self, station_code: str) -> dict:
        return deepcopy(self._stations[station_code]["snapshot"])
