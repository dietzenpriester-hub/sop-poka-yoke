"""一个实例只处理一件，输入为离线原帧或只读采集副本。"""

from __future__ import annotations

import json
import math
import time
from bisect import bisect_left
from dataclasses import asdict
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from src.engine.workflow_observer import detections_to_observe_event
from src.hardware.device_adapters import FastenerEventAdapter, ScannerEventAdapter, ScaleOrIOEventAdapter, DeviceAdapter
from src.inference.model_manager import ModelManager
from src.inference.slot_classifier import (
    EmbeddingSlotMatcher,
    ONNXSlotClassifier,
    QualityOnlySlotClassifier,
    SlotVisualClassifier,
)
from src.inference.yolo_detector import create_detector
from src.tracking.byte_tracker import ByteTrackLite
from shared.workflow.hints import operator_hints
from shared.workflow.identity import identity_snapshot_issues, finite_number
from shared.workflow.runtime import StationRuntime


def classifier_from(config: dict) -> SlotVisualClassifier:
    if not config or not (config.get("backend") or config.get("references") or config.get("path")):
        return QualityOnlySlotClassifier()
    if config.get("backend") == "onnx":
        return ONNXSlotClassifier(**{k: v for k, v in config.items() if k != "backend"})
    if config.get("backend", "embedding") != "embedding":
        raise ValueError("不支持的槽位模型")
    refs = {}
    for label, path in config.get("references", {}).items():
        image = cv2.imread(path)
        if image is None:
            raise ValueError("无法读取参考图")
        refs[label] = image
    if not refs:
        return QualityOnlySlotClassifier()
    return EmbeddingSlotMatcher(refs, config.get("model_version", "quality-only"), config.get("threshold", 0.95))


def legal_parts_for_slot(snapshot: dict, slot_id: str) -> set[str]:
    names: set[str] = set()
    for material in snapshot.get("process", {}).get("materials") or []:
        if not isinstance(material, dict):
            continue
        allowed = {str(item) for item in material.get("allowed_slots") or [] if item}
        if slot_id not in allowed:
            continue
        if material.get("part_no"):
            names.add(str(material["part_no"]))
        names.update(str(item) for item in material.get("substitutes") or [] if item)
    return names


class WorkflowShadowRunner:
    def __init__(
        self,
        document: dict,
        station: str,
        context: dict,
        detector: Any = None,
        classifiers: dict[str, SlotVisualClassifier] | None = None,
    ) -> None:
        self.runtime = StationRuntime()
        self.snapshot = self.runtime.load(document, station)
        self.station = self.snapshot["station"]
        self.cal = self.station.get("calibration") or {}
        if not self.cal.get("slot_geometry_hash") or not self.station.get("camera_id"):
            raise ValueError("缺少同站底图标定")
        self.context = context
        self.identity = dict(
            context["identity"], simulated_detector=detector is not None, evidence_source="live_shadow"
        )
        if (
            any(
                not isinstance(self.identity.get(k), str) or not self.identity[k].strip()
                for k in ("run_id", "attempt_id", "work_order_sn")
            )
            or type(self.identity.get("workorder_id")) is not int
        ):
            raise ValueError("需要完整运行身份")
        if identity_snapshot_issues(self.identity, self.snapshot) or not str(context.get("recording_id") or "").strip():
            raise ValueError("身份、录制编号或快照版本无效")
        if detector is None and not isinstance(context.get("detector"), dict):
            raise ValueError("未指定经校验的旁路检测器")
        self.detector = detector if detector is not None else create_detector(station_model=context["detector"])
        if self.station.get("model_ref") and self.station["model_ref"] != self.detector.metadata["model_version"]:
            raise ValueError("工位模型版本与旁路模型不一致")
        self.decoded_frames = 0
        self.models = (
            classifiers
            if classifiers is not None
            else {k: classifier_from(context.get("slot_models", {}).get(k, {})) for k in self.station["slots"]}
        )
        self.tracker = ByteTrackLite()
        self.frames: list[dict] = []
        self.devices: list[dict] = []
        self.adapters: dict[tuple, DeviceAdapter] = {}
        self.video_sha256 = None
        self.fps = context.get("source_fps")
        self.stride = context.get("stride", 1)
        if type(self.stride) is not int or self.stride < 1:
            raise ValueError("采样步长非法")
        self.expected = {slot: legal_parts_for_slot(self.snapshot, slot) for slot in self.station["slots"]}

    def device(self, raw: dict) -> None:
        kind, source = raw["kind"], raw["source_id"]
        adapter = {
            "scan": ScannerEventAdapter,
            "fasten": FastenerEventAdapter,
            "device_result": FastenerEventAdapter,
            "sensor": ScaleOrIOEventAdapter,
            "bind": DeviceAdapter,
        }[kind]
        key = (adapter, source)
        if key not in self.adapters:
            self.adapters[key] = adapter(source, self.identity)
        event = self.adapters[key].event(raw)
        if kind == "bind":
            event["kind"] = "bind"
        self.devices.append(event)

    def observe(
        self,
        frame: np.ndarray,
        index: int,
        captured_at: float,
        received_at: float,
        detections: list | None = None,
        dropped_frames: int = 0,
    ) -> None:
        if frame.shape[:2] != (self.cal["frame_height"], self.cal["frame_width"]):
            raise ValueError("画面尺寸与标定不一致")
        if (
            not finite_number(captured_at)
            or not finite_number(received_at)
            or type(index) is not int
            or index < 0
            or type(dropped_frames) is not int
            or dropped_frames < 0
        ):
            raise ValueError("帧时间或编号无效")
        if self.frames:
            last = self.frames[-1]
            if index <= last["frame_index"] or captured_at <= last["captured_at"]:
                raise ValueError("重复帧或时间倒退")
            dropped_frames = max(dropped_frames, index - last["frame_index"] - self.stride)
        if dropped_frames:
            self.tracker.reset()
        detected = self.detector.detect(frame) if detections is None else detections
        tracks = self.tracker.update(detected, timestamp=captured_at)
        states = {
            k: self.models[k].classify(frame, roi, self.expected.get(k) or None)
            for k, roi in self.station["slots"].items()
        }
        rows = []
        h, w = frame.shape[:2]
        for track in tracks:
            row = asdict(track)
            if not getattr(self.detector, "identity_threshold", 0.85) <= track.confidence <= 1:
                row.update(identity="unknown", part_no=None, product_identity="unknown", product_id=None)
            row["center"] = [track.center[0] / w, track.center[1] / h]
            rows.append(row)
        event = detections_to_observe_event(
            rows,
            frame_shape=frame.shape,
            identity=self.identity,
            source_id=self.station["source"],
            sequence=len(self.frames) + 1,
            captured_at=captured_at,
            received_at=received_at,
            resolve_part=lambda d: (d["part_no"], d["identity"]) if d["identity"] == "confirmed" else (None, "unknown"),
            slots=self.station["slots"],
            slot_states=states,
        )
        event.update(
            frame_index=index,
            frame_id=index,
            dropped_frames=dropped_frames,
            clock_trusted=self.context.get("clock_sync") is True,
            model_version=self.detector.metadata["model_version"],
            calibration_revision=self.cal["revision"],
        )
        if self.context.get("clock_sync") is True:
            event["clock_sync"] = True
        checkpoint = self.context.get("checkpoints", {}).get(str(index))
        if checkpoint:
            event["checkpoint_id"] = checkpoint
        self.frames.append(event)

    def video(self, path: Path) -> dict:
        if not path.is_file() or path.suffix.lower() not in (".mp4", ".avi", ".mov", ".mkv"):
            raise ValueError("需要本地视频文件")
        self.video_sha256 = ModelManager._sha256_file(path)
        self.identity["evidence_source"] = "recorded_video"
        cap = cv2.VideoCapture(str(path.resolve()))
        try:
            self.fps = cap.get(cv2.CAP_PROP_FPS)
            if not math.isfinite(self.fps) or self.fps <= 0:
                raise ValueError("无有效帧率")
            index = 0
            while True:
                ok, frame = cap.read()
                if not ok:
                    break
                if (
                    index % self.stride == 0
                    or str(index) in self.context.get("checkpoints", {})
                    or index == int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) - 1
                ):
                    pts = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000
                    t = pts + self.context.get("time_origin", 0)
                    gap = 0
                    if self.frames:
                        prev = self.frames[-1]
                        gap = max(0, round((t - prev["captured_at"]) * self.fps) - (index - prev["frame_index"]))
                    self.observe(frame, index, t, time.time(), dropped_frames=gap)
                index += 1
            self.decoded_frames = index
            if index < int(cap.get(cv2.CAP_PROP_FRAME_COUNT)):
                raise ValueError("视频未完整解码")
        finally:
            cap.release()
        return self.report()

    def report(self) -> dict:
        if not self.frames:
            raise ValueError("无可用帧")
        times = [f["captured_at"] for f in self.frames]
        events = self.frames + self.devices
        report = self.runtime.replay(self.station["station_code"], self.identity, events)
        report.update(
            report_schema="workflow_report.v1",
            release_allowed=False,
            recording_id=self.context["recording_id"],
            video_sha256=self.video_sha256,
            source_fps=self.fps,
            decoded_frames=self.decoded_frames if self.video_sha256 else None,
            sampled_frames=len(self.frames),
            frame_index=self.frames[-1]["frame_index"],
            captured_at=times[-1],
            received_at=self.frames[-1]["received_at"],
            model_version=self.detector.metadata["model_version"],
            model=self.detector.metadata,
            calibration_revision=self.cal["revision"],
            slots=self.station["slots"],
            sop_revision=self.snapshot["process"]["revision"],
            events=events,
            dropped_frames=sum(f["dropped_frames"] for f in self.frames),
        )
        if (
            self.frames[-1]["occluded"]
            or report.get("foreign_events")
            or any(
                not finite_number(d.get("captured_at")) or not times[0] <= d["captured_at"] <= times[-1]
                for d in self.devices
            )
        ):
            report["reviews"].append(dict(code="visual_or_device_gap", message="槽位不可确认或设备证据超出本件范围"))
        if report["reviews"] and report["result"] != "NG":
            report["result"] = "REVIEW"
        report["reasons"] = list(dict.fromkeys(report["reasons"] + [r["message"] for r in report["reviews"]]))
        lookup = {e["event_id"]: e for e in events}
        keys = {self.frames[-1]["frame_index"]}
        for f in self.frames:
            if f.get("checkpoint_id") or f["dropped_frames"]:
                keys.add(f["frame_index"])
        for item in (
            report["timeline"]
            + report["failures"]
            + report["reviews"]
            + [ev for s in report["steps"] for ev in s["evidence"]]
        ):
            event = lookup.get(item.get("event_id") or item.get("path"))
            if event is None:
                item.update(decision_frame_index=self.frames[-1]["frame_index"], decision_captured_at=times[-1])
                continue
            t = event.get("captured_at")
            if not finite_number(t):
                continue
            pos = min(len(times) - 1, bisect_left(times, t))
            if pos and abs(times[pos - 1] - t) < abs(times[pos] - t):
                pos -= 1
            idx = self.frames[pos]["frame_index"]
            item.update(frame_index=idx, captured_at=t, frame_captured_at=times[pos])
            if item.get("kind") != "observe":
                keys.add(idx)
        report["key_frames"] = sorted(keys)
        report["operator_hints"] = list(dict.fromkeys(operator_hints(report)))
        return report


def load_runner(config: Path, station: str) -> WorkflowShadowRunner:
    document = json.loads(config.read_text())
    context = document.pop("shadow", None)
    if context is None:
        context = json.loads(config.with_suffix(".shadow.json").read_text())
    return WorkflowShadowRunner(document, station, context)
