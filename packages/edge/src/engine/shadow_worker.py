"""单件旁路有界队列。故障只停止观察线程；不调用生产状态机或控制接口。"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import time
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from queue import Empty, Full, Queue
from threading import Event, Thread
from uuid import uuid4

import cv2
import numpy as np
from loguru import logger

from src.engine.workflow_runner import WorkflowShadowRunner


def _identity_ready(active: dict) -> bool:
    return all(active.get(k) not in (None, "") for k in ("work_order_sn", "station_code", "run_id", "workorder_id"))


def _same_run(active: dict, identity: dict) -> bool:
    keys = ("work_order_sn", "station_code", "run_id", "workorder_id")
    if any(active.get(k) != identity.get(k) for k in keys):
        return False
    return not active.get("attempt_id") or active["attempt_id"] == identity.get("attempt_id")


class ShadowWorker:
    def __init__(self, runner: WorkflowShadowRunner) -> None:
        self.runner = runner
        self.queue: Queue = Queue(6)
        self.stopped = Event()
        self.index = -1
        self.dropped = 0
        self.directory = os.environ.get("SOP_WORKFLOW_HUD_DIR")
        self.hud_every = int(runner.context.get("hud_every", 5) or 5)
        self.last_report: dict | None = None
        self.thread = Thread(target=self.run, daemon=True)
        self.thread.start()

    def offer(self, frame: np.ndarray, ts: float, active: dict, detections: list | None = None) -> None:
        if self.stopped.is_set():
            return
        try:
            if not _same_run(active, self.runner.identity):
                if self.index >= 0:
                    self.close()
                return
            self.index += 1
            if self.index % self.runner.stride and str(self.index) not in self.runner.context.get("checkpoints", {}):
                return
            if self.queue.full():
                self.dropped += 1
                return
            # 主链轨迹只作交叉核对，禁止修改其对象或冒充旁路模型输出。
            primary = [(d.track_id, d.bbox, d.confidence) for d in detections or []]
            self.queue.put_nowait((frame.copy(), self.index, float(ts), time.time(), primary, self.dropped))
            self.dropped = 0
        except Exception:
            self.stopped.set()
            logger.exception("旁路入队停止")

    def scan(self, sample: dict) -> None:
        if self.stopped.is_set() or self.index < 0 or not self.runner.context.get("scanner_source"):
            return
        try:
            self.queue.put_nowait(sample)
        except Full:
            self.dropped += 1
            logger.warning("旁路扫码队列已满，本帧记为待复核")

    def publish(self, report: dict, frame: np.ndarray) -> None:
        logger.info("旁路 {} {}", report["result"], report["operator_hints"][:3])
        self.last_report = report
        if not self.directory:
            return
        code = report["identity"]["station_code"]
        output = Path(self.directory) / (hashlib.sha256(code.encode()).hexdigest() + ".json")
        preview = cv2.resize(frame, (640, max(1, round(640 * frame.shape[0] / frame.shape[1]))))
        ok, image = cv2.imencode(".jpg", preview)
        if not ok:
            raise ValueError("旁路预览不可用")
        payload = {k: report[k] for k in ("identity", "result", "release_allowed", "operator_hints")}
        payload["steps"] = [dict(step_id=s["step_id"], state=s["state"]) for s in report["steps"]]
        payload.update(updated_at=report["received_at"], preview=base64.b64encode(image).decode())
        temporary = output.with_suffix("." + uuid4().hex)
        temporary.write_text(json.dumps(payload, ensure_ascii=False))
        temporary.replace(output)

    def _review_drop(self, report: dict) -> dict:
        report["reviews"].append(dict(code="shadow_queue_gap", message="旁路队列丢帧或跳过，连续性未核清"))
        if report["result"] != "NG":
            report["result"] = "REVIEW"
        report["reasons"] = list(dict.fromkeys(report["reasons"] + ["旁路队列丢帧或跳过，连续性未核清"]))
        report["release_allowed"] = False
        return report

    def run(self) -> None:
        last_frame = None
        try:
            while not self.stopped.is_set():
                try:
                    item = self.queue.get(timeout=0.2)
                except Empty:
                    continue
                if item is None:
                    break
                if isinstance(item, dict):
                    config = self.runner.context
                    self.runner.device(
                        dict(
                            item,
                            kind="scan",
                            source_id=config["scanner_source"],
                            trusted=config.get("scanner_trusted") is True,
                            clock_sync=config.get("scanner_clock_sync") is True,
                        )
                    )
                    continue
                dropped = item[5] if len(item) > 5 else 0
                self.runner.observe(*item[:4], dropped_frames=dropped)
                self.runner.frames[-1]["primary_tracks"] = item[4]
                last_frame = item[0]
                due = (
                    len(self.runner.frames) == 1
                    or len(self.runner.frames) % max(1, self.hud_every) == 0
                    or len(self.runner.frames) >= self.runner.context.get("max_samples", 1200)
                    or dropped
                )
                if due:
                    report = self.runner.report()
                    if dropped:
                        report = self._review_drop(report)
                    if not self.stopped.is_set():
                        self.publish(report, item[0])
                if len(self.runner.frames) >= self.runner.context.get("max_samples", 1200):
                    break
        except Exception:
            logger.exception("旁路观察失败，停止本件采集")
        finally:
            if last_frame is not None and self.runner.frames and self.last_report is None:
                try:
                    self.publish(self.runner.report(), last_frame)
                except Exception:
                    logger.exception("旁路收尾摘要失败")
            self.stopped.set()

    def close(self) -> None:
        self.stopped.set()
        try:
            self.queue.put_nowait(None)
        except Full:
            pass
        self.thread.join(timeout=2)


class ShadowSessionManager:
    """按工单生命周期切换单件旁路实例，异常隔离且不串件。"""

    def __init__(self, factory: Callable[[dict], WorkflowShadowRunner]) -> None:
        self.factory = factory
        self.queue: Queue = Queue(6)
        self.stopped = Event()
        self.worker: ShadowWorker | None = None
        self.completed: list[dict] = []
        self.dropped = 0
        self.thread = Thread(target=self.run, daemon=True)
        self.thread.start()

    def offer(self, frame: np.ndarray, ts: float, active: dict, detections: list | None = None) -> None:
        if self.stopped.is_set() or not _identity_ready(active):
            return
        try:
            if self.queue.full():
                self.dropped += 1
                return
            primary = detections
            self.queue.put_nowait(("frame", frame.copy(), float(ts), dict(active), primary, self.dropped))
            self.dropped = 0
        except Exception:
            logger.exception("旁路会话入队失败，保持主循环")

    def scan(self, sample: dict) -> None:
        if self.stopped.is_set():
            return
        try:
            self.queue.put_nowait(("scan", sample))
        except Full:
            self.dropped += 1
            logger.warning("旁路会话扫码队列已满，后续工单仍继续观察")

    def _finish_piece(self) -> None:
        worker = self.worker
        self.worker = None
        if worker is None:
            return
        worker.close()
        if worker.last_report:
            self.completed.append(worker.last_report)
        elif worker.runner.frames:
            try:
                self.completed.append(worker.runner.report())
            except Exception:
                logger.exception("旁路本件收尾失败，已隔离")

    def _ensure(self, active: dict) -> ShadowWorker | None:
        if self.worker and _same_run(active, self.worker.runner.identity) and not self.worker.stopped.is_set():
            return self.worker
        self._finish_piece()
        try:
            runner = self.factory(dict(active))
            self.worker = ShadowWorker(runner)
            return self.worker
        except Exception:
            logger.exception("旁路本件启动失败，已隔离")
            self.worker = None
            return None

    def run(self) -> None:
        try:
            while not self.stopped.is_set():
                try:
                    item = self.queue.get(timeout=0.2)
                except Empty:
                    continue
                if item is None:
                    break
                try:
                    if item[0] == "scan":
                        if self.worker:
                            self.worker.scan(item[1])
                        continue
                    _, frame, ts, active, detections, dropped = item
                    worker = self._ensure(active)
                    if worker is None:
                        continue
                    if dropped:
                        worker.dropped += dropped
                    worker.offer(frame, ts, active, detections)
                    if worker.stopped.is_set() and worker.last_report:
                        self.completed.append(worker.last_report)
                        self.worker = None
                except Exception:
                    logger.exception("旁路本件异常，继续等待下一工单")
                    self._finish_piece()
        finally:
            self._finish_piece()
            self.stopped.set()

    def wait_run(self, run_id: str, timeout: float) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if any(item.get("identity", {}).get("run_id") == run_id for item in self.completed):
                return True
            if self.worker and self.worker.last_report and self.worker.runner.identity.get("run_id") == run_id:
                return True
            time.sleep(0.05)
        return False

    def close(self) -> None:
        self.stopped.set()
        try:
            self.queue.put_nowait(None)
        except Full:
            pass
        self.thread.join(timeout=3)


def optional_worker() -> ShadowSessionManager | None:
    path = os.environ.get("SOP_WORKFLOW_SHADOW_CONFIG")
    if path:
        try:
            config = Path(path)
            document = json.loads(config.read_text())
            context = document.pop("shadow", None)
            if context is None:
                context = json.loads(config.with_suffix(".shadow.json").read_text())
            station = os.environ["SOP_WORKFLOW_SHADOW_STATION"]

            def factory(identity: dict) -> WorkflowShadowRunner:
                bound = deepcopy(context)
                merged = dict(bound.get("identity") or {})
                merged.update({k: identity[k] for k in identity if identity.get(k) not in (None, "")})
                bound["identity"] = merged
                return WorkflowShadowRunner(deepcopy(document), station, bound)

            return ShadowSessionManager(factory)
        except Exception:
            logger.exception("旁路配置不可用，保持关闭")
    return None
