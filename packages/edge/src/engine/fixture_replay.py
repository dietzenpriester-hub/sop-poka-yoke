"""仅消费离线帧。所有输出留在内存，不实例化工位主循环或设备。"""

from collections.abc import Iterable
from copy import deepcopy
from typing import Any
from uuid import uuid4

import numpy as np

from src.engine.capture_interlock import CaptureInterlock
from src.engine.completion_check import VisualInspector
from src.engine.motion_evidence import MotionEvidenceEngine
from src.engine.run_admission import admit_run
from src.engine.state_machine import SOPStateMachine
from src.engine.station_evidence import MaterialWindow, completion_payload
from src.main import _start_bound_run
from src.tracking.byte_tracker import ByteTrackLite


class FixtureReplay:
    def __init__(self, command: dict, station: str) -> None:
        self.command = deepcopy(command)
        self.station = station
        self.fsm = SOPStateMachine({"name": "待扫码", "steps": []}, transition_guard_enabled=True)
        self.identity: dict = {}
        self.consumed = False

    def start(self, scanned: str) -> dict:
        if self.identity:
            raise ValueError("同一运行不能重复启动")
        admit_run(self.command, require_scan=True, scanned_code=scanned)
        self.identity = _start_bound_run(self.fsm, self.command, self.station, isolated_replay=True)
        return dict(self.identity)

    def run(self, frames: Iterable[tuple[float, np.ndarray]], detector: Any, vlm: Any) -> dict:
        if not self.identity or self.consumed:
            raise ValueError("必须先扫码，每次运行只允许回放一次")
        self.consumed = True
        snapshot = self.command["template_snapshot"]
        policy = snapshot["release_policy"]
        tracker = ByteTrackLite(high_threshold=0.25, lost_buffer=30)
        motion = MotionEvidenceEngine()
        material = MaterialWindow()
        guard = CaptureInterlock()
        guard.set_stream_open(True)
        guard.set_model_ready(True)
        messages: list[dict] = []
        sequence = samples = 0
        previous = None
        started = 0.0
        reason = "录像结束仍未判定"

        def emit(kind: str, payload: dict, timestamp: float) -> None:
            messages.append({"kind": kind, "time": timestamp, "payload": {
                **payload, **self.identity, "event_id": uuid4().hex,
            }})

        for timestamp, frame in frames:
            guard.observe_frame(frame, timestamp, now=timestamp)
            decision = guard.decide(now=timestamp)
            index = self.fsm.current_step_index
            step = self.fsm.get_current_step()
            if step is None or step.evidence_mode != "geometry":
                raise ValueError("治具回放只支持经标定的几何步骤")
            if decision.locked or (previous is not None and (timestamp <= previous or timestamp - previous > 0.21)):
                reason = "视频联锁：" + ",".join(decision.reasons or ("frame_gap",))
                material.reset()
                result = {"event": "step_review"}
            else:
                detections = tracker.update(detector.detect(frame), timestamp=timestamp)
                if samples < 15:
                    samples += 1
                    report = material.observe(policy, [d.class_name for d in detections])
                    if report:
                        emit("material", report, timestamp)
                evidence = motion.update(
                    step_index=index, step=step, detections=detections,
                    frame_shape=frame.shape, timestamp=timestamp,
                )
                result = self.fsm.process_action(evidence.as_action_result(step_elapsed_seconds=timestamp - started))
                if result.get("needs_human_review"):
                    reason = result.get("message", "动作需复核")
                    result = {"event": "step_review"}
            previous = timestamp
            event = result.get("event")
            outcomes = {"step_ok": "OK", "complete": "OK", "step_review": "REVIEW", "step_ng": "NG"}
            if event not in outcomes:
                continue
            sequence += 1
            emit("step", {"event": event, "step_index": index, "step_name": step.name,
                          "sequence": sequence, "result": outcomes[event]}, timestamp)
            if event == "step_ok":
                motion.reset(keep_history=True)
                started = timestamp
                continue
            if event == "complete":
                inspected = VisualInspector(vlm, detector).inspect_pilot(frame, snapshot)
                # 外观直接失败时检测器可能仅返回项目名称，不能当作逐项判断入库。
                inspected["check_items"] = [
                    item for item in inspected.get("check_items", []) if isinstance(item, dict)
                ]
                report = completion_payload(policy, inspected)
                if report:
                    emit("completion", report, timestamp)
                reason = inspected.get("message", "")
            elif event == "step_ng":
                reason = result["message"]
            break
        if previous is None:
            raise ValueError("无可用视频帧")
        return {"started": self.identity, "messages": messages, "material_samples": samples, "reason": reason}
