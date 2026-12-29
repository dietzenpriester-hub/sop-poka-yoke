"""边缘端入口：串联 capture / inference / engine / comm。

支持降级模式：
- 无 PLC 硬件时自动跳过 Modbus
- 内存不足时仅使用 YOLO（跳过 VLM）
- 支持 RTSP / HTTP MJPEG / 本地摄像头
"""

from __future__ import annotations

import base64
import copy
import dataclasses
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
from queue import Empty, Full, Queue

import cv2
import numpy as np
from loguru import logger

from src.capture.motion_detect import KeyframeExtractor
from src.capture.recorder import VideoRecorder
from src.capture.rtsp_client import RTSPStream
from src.capture.temporal_sampler import TemporalFrameSampler
from src.comm.data_sync import OfflineDataSync, Priority
from src.comm.mqtt_client import MQTTClient
from src.engine.capture_interlock import CaptureInterlock, block_positive_action
from src.engine.eval_baseline import alignment_mode_for_baseline, load_baseline
from src.engine.model_identity import resolve_model_identity
from src.engine.motion_evidence import MotionEvidenceEngine
from src.engine.reference_alignment import ReferenceAlignmentEngine
from src.engine.run_admission import admit_run, require_calibration
from src.engine.state_machine import SOPStateMachine, SOPStatus
from src.engine.station_evidence import MaterialWindow, completion_payload
from src.engine.vlm_gate import VLMTriggerGate
from src.inference.frame_policy import select_frames_for_step
from src.inference.yolo_detector import create_detector
from src.protocol import (
    AlertCode,
    CommandAuthError,
    ReplayGuard,
    redact_url_credentials,
    verify_command,
)
from src.storage.sqlite_store import SQLiteStore
from src.hardware.quality_interlock import build_quality_interlock_from_env
from src.observability.metrics import EdgeMetrics, start_metrics_server
from src.tracking.byte_tracker import ByteTrackLite
from shared.fixture_pilot import is_pilot, validate_pilot
from shared.run_identity import template_revision
from shared.workflow.compat import EDGE_PROTOCOLS, is_workflow_snapshot

# 项目根目录：sop-poka-yoke/packages/edge/src/main.py → parents[2] = sop-poka-yoke/packages/edge
EDGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = EDGE_ROOT.parent.parent


def _load_sop_template(template_id: int | str | None = None) -> dict:
    """读取唯一指定模板；加载失败时拒绝替换为其他模板或演示模板。"""
    import requests

    api_base = os.environ.get("SOP_API_BASE", "http://localhost:8000")
    headers = {"X-Edge-Secret": _get_edge_secret()}

    tid = str(template_id) if template_id is not None else os.environ.get("SOP_TEMPLATE_ID", "")
    if not tid.isdigit() or int(tid) <= 0:
        raise ValueError("必须指定有效的 SOP 模板 ID，禁止自动选取模板")

    def _fetch(url: str) -> dict | list | None:
        try:
            resp = requests.get(url, headers=headers, timeout=10, proxies={"http": None, "https": None})
            if resp.status_code == 200:
                return resp.json()
            logger.warning("请求失败 (HTTP {}): {}", resp.status_code, url)
        except Exception as e:
            logger.warning("请求异常: {} — {}", url, e)
        return None

    data = _fetch(f"{api_base}/api/edge/sop-templates/{tid}")
    if not isinstance(data, dict):
        raise ValueError(f"指定模板 ID={tid} 加载失败，工单不得启动")
    _validate_template_snapshot(data, int(tid))
    logger.info("从 API 加载指定 SOP 模板: {} (ID={})", data["name"], tid)
    return data


def _demo_template() -> dict:
    """仅供显式非生产演示使用，与真实工单启动路径隔离。"""
    return {
        "name": "演示 SOP",
        "steps": [
            {"name": "拿起螺丝刀", "description": "从工具架取螺丝刀"},
            {"name": "拧螺丝", "description": "拧入 PCB"},
        ],
    }


def _validate_template_snapshot(snapshot: dict, expected_id: int) -> None:
    if not isinstance(snapshot, dict) or type(snapshot.get("id")) is not int:
        raise ValueError("模板快照缺少有效 id")
    if snapshot["id"] != expected_id:
        raise ValueError("模板快照 id 与工单指定模板不一致")
    if not isinstance(snapshot.get("name"), str) or not snapshot["name"].strip():
        raise ValueError("模板快照缺少名称")
    if not isinstance(snapshot.get("version"), str) or not snapshot["version"].strip():
        raise ValueError("模板快照缺少版本")
    if not isinstance(snapshot.get("release_policy"), dict):
        raise ValueError("模板快照缺少放行策略")
    steps = snapshot.get("steps")
    if not isinstance(steps, list) or not steps:
        raise ValueError("模板快照必须包含非空步骤")
    if any(
        not isinstance(step, dict) or not isinstance(step.get("name"), str) or not step["name"].strip()
        for step in steps
    ):
        raise ValueError("模板步骤格式或名称无效")


def _validate_run_command(command: dict, station_id: str) -> tuple[dict, dict]:
    """校验已鉴权命令中的冻结快照及执行身份，不读取可变模板。"""
    workorder_id = command.get("workorder_id")
    template_id = command.get("sop_template_id")
    if type(workorder_id) is not int or workorder_id <= 0:
        raise ValueError("启动命令缺少有效 workorder_id")
    if type(template_id) is not int or template_id <= 0:
        raise ValueError("启动命令缺少有效 sop_template_id")
    run_id = command.get("run_id")
    if not isinstance(run_id, str):
        raise ValueError("启动命令缺少 run_id")
    try:
        if str(uuid.UUID(run_id)) != run_id:
            raise ValueError("run_id 必须使用规范 UUID 格式")
    except (ValueError, AttributeError) as exc:
        raise ValueError("启动命令的 run_id 无效") from exc
    if command.get("station_code") != station_id:
        raise ValueError("启动命令工位与当前边缘工位不一致")
    sn = command.get("work_order_sn", command.get("sn"))
    if not isinstance(sn, str) or not sn.strip():
        raise ValueError("启动命令缺少 work_order_sn")
    revision = command.get("template_revision")
    if not isinstance(revision, str) or re.fullmatch(r"[0-9a-f]{64}", revision) is None:
        raise ValueError("启动命令缺少有效 template_revision")
    snapshot = copy.deepcopy(command.get("template_snapshot"))
    _validate_template_snapshot(snapshot, template_id)
    if template_revision(snapshot) != revision:
        raise ValueError("模板快照摘要不匹配，拒绝启动")
    identity = {
        "workorder_id": workorder_id,
        "work_order_sn": sn,
        "run_id": run_id,
        "station_code": station_id,
        "sop_template_id": template_id,
        "template_revision": revision,
    }
    return identity, snapshot


def _start_bound_run(
    fsm: SOPStateMachine, command: dict, station_id: str, *, isolated_replay: bool = False,
) -> dict:
    """验证成功后一次性绑定执行身份；验证失败保留原状态。"""
    if fsm.status != SOPStatus.IDLE:
        raise ValueError("状态机非 IDLE，不能替换活动工单")
    identity, snapshot = _validate_run_command(command, station_id)
    if is_workflow_snapshot(snapshot):
        raise ValueError("workflow.v1 新模板只能通过旁路回放入口执行，禁止降级到旧状态机")
    if is_pilot(snapshot) != isolated_replay:
        raise ValueError("试点与现场执行入口不可混用")
    if isolated_replay:
        validate_pilot(snapshot)
        if fsm.global_detect:
            raise ValueError("试点禁止全局无序识别")
        identity["attempt_id"] = uuid.uuid4().hex
    # 先验证步骤能完整构造，避免 load_template 中途失败留下半份模板。
    SOPStateMachine(snapshot)
    fsm.load_template(snapshot)
    fsm.start(identity["work_order_sn"])
    fsm.run_identity = identity
    return identity


def _bind_event_identity(payload: dict, identity: dict) -> dict:
    """身份在产生事件时冻结；离线补传不得套用当前工单身份。"""
    bound = {**payload, **identity, "demo": bool(identity.get("demo", False))}
    if payload.get("event") == "complete":
        bound.update(operation_complete=True, quality_release_status="pending")
    return bound


def _control_matches_run(command: dict, identity: dict, station_id: str) -> bool:
    """控制命令必须命中当前执行，防止旧放行/重置命令作用于重测工单。"""
    if command.get("station_code") != station_id:
        return False
    if not identity:
        return command.get("command") == "reset" and not command.get("run_id")
    return all(
        command.get(key) == identity.get(key)
        for key in (
            "run_id",
            "workorder_id",
            "sop_template_id",
            "template_revision",
            "station_code",
        )
    )


def _handle_step_ack(sync: OfflineDataSync, payload: object) -> bool:
    """生产业务 ACK 仅接受 received is True，且核验待确认任务的 event_id/run_id/workorder_id。"""
    if not isinstance(payload, dict) or payload.get("received") is not True:
        return False
    return sync.acknowledge(payload, require_identity=True)


def _validate_runtime_mode() -> None:
    if _is_production() and any(os.environ.get(name, "0") == "1" for name in ("SOP_AUTO_START", "SOP_AUTO_RECOVER")):
        raise RuntimeError("生产环境禁止自动演示或 NG 自动恢复")


def _try_init_modbus():
    """尝试初始化 Modbus 控制器，失败则返回空操作替身。"""

    class _NoopAlerter:
        def connect(self):
            logger.info("Modbus 跳过（无硬件）")

        def disconnect(self):
            pass

        def alert_ok(self):
            logger.debug("灯: 绿")

        def alert_warning(self):
            logger.debug("灯: 黄 + 蜂鸣")

        def alert_error(self):
            logger.debug("灯: 红闪 + 蜂鸣")

        def alert_idle(self):
            logger.debug("灯: 关")

    try:
        from src.hardware.alarm import ModbusAlertController

        host = os.environ.get("SOP_MODBUS_HOST", "192.168.1.100")
        alerter = ModbusAlertController(host=host)
        alerter.connect()
        return alerter
    except Exception as e:
        logger.warning("Modbus 初始化失败，使用空操作模式: {}", e)
        return _NoopAlerter()


def _try_init_minio():
    """尝试初始化 MinIO 上传器，未配置凭证或连接失败时返回 None（降级为本地保存）。"""
    try:
        from src.comm.data_sync import MinIOUploader

        uploader = MinIOUploader(
            endpoint=os.environ.get("SOP_MINIO_ENDPOINT", "localhost:9000"),
            bucket=os.environ.get("SOP_MINIO_BUCKET", "sop-videos"),
            secure=os.environ.get("SOP_MINIO_SECURE", "0") == "1",
        )
        logger.info("MinIO 上传器已就绪")
        return uploader
    except Exception as e:
        logger.warning("MinIO 初始化失败，录像仅本地保存、不上传: {}", e)
        return None


_CLIP_NAME_RE = re.compile(r"^(?P<sn>.+)_step(?P<step>\d+)_(?P<event>[A-Za-z_]+)_\d{8}_\d{6}\.mp4$")


def _parse_clip_name(local_path: str) -> tuple[str, int, str] | None:
    """从录像文件名解析 (work_order_sn, step_index, event_type)。

    文件名格式见 VideoRecorder._get_clip_path：{sn}_step{step}_{event}_{ts}.mp4
    """
    name = Path(local_path).name
    m = _CLIP_NAME_RE.match(name)
    if not m:
        return None
    try:
        return m.group("sn"), int(m.group("step")), m.group("event")
    except ValueError:
        return None


def _try_init_vlm():
    """尝试初始化 VLM 客户端，失败则返回 None。"""
    try:
        from src.inference.vlm_recognizer import VLMClient

        vlm = VLMClient(
            base_url=os.environ.get("SOP_OLLAMA_URL", "http://localhost:11434"),
            model=os.environ.get("SOP_VLM_MODEL", "qwen3-vl:8b-instruct"),
            num_ctx=int(os.environ.get("SOP_VLM_NUM_CTX", "2048")),
            use_reference_frame=os.environ.get("SOP_VLM_USE_REFERENCE", "1") == "1",
        )
        warmup_frame = np.zeros((100, 100, 3), dtype=np.uint8)
        result = vlm.classify_action([warmup_frame], {"steps": [{"name": "warmup"}], "current_step_index": 0})
        if result.get("action") != "unknown" or result.get("confidence", 0) > 0:
            logger.info("VLM 预热成功")
        else:
            logger.info("VLM 已连接（预热返回默认结果）")
        return vlm
    except Exception as e:
        logger.warning("VLM 初始化失败，将仅使用 YOLO: {}", e)
        return None


class _VLMWorker:
    """在独立线程中异步执行 VLM 推理，推理完成即可接受下一帧。"""

    def __init__(self, vlm):
        self._vlm = vlm
        self._request_q: Queue = Queue(maxsize=1)
        self._result_q: Queue = Queue(maxsize=1)
        self._running = True
        self._busy = False
        self._infer_count = 0
        self._total_infer_ms = 0.0
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        while self._running:
            try:
                frames, context, request_meta = self._request_q.get(timeout=1.0)
            except Empty:
                continue
            self._busy = True
            t0 = time.monotonic()
            try:
                result = self._vlm.classify_action(frames, context)
            except Exception as e:
                logger.error("VLM 推理异常: {}", e)
                result = {"action": "unknown", "confidence": 0}
            elapsed = (time.monotonic() - t0) * 1000
            self._infer_count += 1
            self._total_infer_ms += elapsed
            result["_infer_ms"] = round(elapsed)
            result["_request_meta"] = request_meta
            while not self._result_q.empty():
                try:
                    self._result_q.get_nowait()
                except Empty:
                    break
            self._result_q.put(result)
            self._busy = False

    @property
    def is_idle(self) -> bool:
        """VLM 线程空闲且无待处理请求时返回 True。"""
        return not self._busy and self._request_q.empty()

    @property
    def avg_infer_ms(self) -> float:
        return self._total_infer_ms / max(self._infer_count, 1)

    def submit(self, frames, context, request_meta: dict | None = None):
        """提交推理请求（丢弃排队中的旧请求，只保留最新一批帧）。"""
        while not self._request_q.empty():
            try:
                self._request_q.get_nowait()
            except Empty:
                break
        self._request_q.put((frames, context, request_meta or {}))

    def poll_result(self):
        """非阻塞获取最新推理结果，无结果返回 None。"""
        try:
            return self._result_q.get_nowait()
        except Empty:
            return None

    def stop(self):
        self._running = False
        self._thread.join(timeout=3)


_DEFAULT_EDGE_SECRET = "sop-edge-internal-secret"


def _is_production() -> bool:
    return os.environ.get("SOP_ENV", "").lower() == "production"


def _get_edge_secret() -> str:
    """读取边缘端共享密钥。生产环境未配置时直接终止，避免用占位密钥上线。"""
    secret = os.environ.get("SOP_EDGE_SECRET", "").strip()
    if secret and secret != _DEFAULT_EDGE_SECRET:
        return secret
    if _is_production():
        raise RuntimeError("生产环境必须设置 SOP_EDGE_SECRET（不能沿用默认占位值），请配置后重新启动边缘端")
    return secret or _DEFAULT_EDGE_SECRET


def _is_current_vlm_result(
    request_meta: dict,
    *,
    work_order_sn: str | None,
    step_index: int,
    perception_generation: int,
    run_id: str,
) -> bool:
    """确认异步推理结果仍属于当前工单和步骤。"""
    if not isinstance(request_meta, dict) or not request_meta:
        return False
    return (
        request_meta.get("work_order_sn") == (work_order_sn or "")
        and request_meta.get("step_index") == step_index
        and request_meta.get("perception_generation") == perception_generation
        and bool(run_id)
        and request_meta.get("run_id") == run_id
    )


def _accept_online_vlm_result(
    request_meta: dict,
    *,
    work_order_sn: str | None,
    step_index: int,
    perception_generation: int,
    run_id: str,
    interlock: CaptureInterlock,
    now: float | None = None,
) -> bool:
    """在线消费 VLM 结果时同时核验身份与请求源帧时龄。"""
    if not _is_current_vlm_result(
        request_meta,
        work_order_sn=work_order_sn,
        step_index=step_index,
        perception_generation=perception_generation,
        run_id=run_id,
    ):
        return False
    frame_timestamp = request_meta.get("frame_timestamp") if isinstance(request_meta, dict) else None
    return interlock.request_source_frame_usable(frame_timestamp, now=now)


def _evidence_mode(step) -> str:
    return str(getattr(step, "evidence_mode", "vlm") or "vlm").strip().lower()


def _make_vlm_advisory_for_geometry(action: dict, step) -> dict:
    """轨迹步骤中 VLM 只作异步复核，不能直接放行或停线。"""
    if _evidence_mode(step) not in {"geometry", "hybrid"}:
        return action
    reviewed = dict(action)
    reviewed["vlm_matches_expected"] = bool(reviewed.get("matches_expected", False))
    reviewed["vlm_ng_violation"] = bool(reviewed.get("ng_violation", False))
    reviewed["matches_expected"] = False
    reviewed["ng_violation"] = False
    reviewed["needs_human_review"] = True
    reviewed["review_reason"] = "geometry_primary"
    return reviewed


def main() -> None:
    _validate_runtime_mode()
    run_identity: dict = {}
    bound_snapshot: dict = {}
    active_pin: dict = {}
    data_dir = REPO_ROOT / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    log_dir = REPO_ROOT / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)

    if _get_edge_secret() == _DEFAULT_EDGE_SECRET:
        logger.warning("SOP_EDGE_SECRET 使用默认占位值（生产环境将拒绝启动）")
    logger.add(
        str(log_dir / "edge_{time}.log"),
        rotation="100 MB",
        retention="30 days",
        compression="gz",
        level="INFO",
    )

    camera_url = os.environ.get("SOP_RTSP_URL", "0")
    station_id = os.environ.get("SOP_STATION_ID", "ST-01")
    mqtt_broker = os.environ.get("SOP_MQTT_BROKER_HOST", os.environ.get("SOP_MQTT_HOST", "localhost"))
    mqtt_port = int(os.environ.get("SOP_MQTT_BROKER_PORT", os.environ.get("SOP_MQTT_PORT", "1883")))
    mqtt_prefix = os.environ.get("SOP_MQTT_TOPIC_PREFIX", os.environ.get("SOP_MQTT_PREFIX", "sop"))

    logger.info("═══ SOP 边缘计算启动 ═══")
    # 日志保留 30 天且会被备份，RTSP userinfo 不能原样落盘。
    logger.info("  摄像头: {}", redact_url_credentials(camera_url))
    logger.info("  工位: {}", station_id)
    logger.info("  MQTT: {}:{}", mqtt_broker, mqtt_port)

    stream = RTSPStream(
        camera_url,
        use_gstreamer=os.environ.get("SOP_USE_GSTREAMER", "0") == "1",
    )
    motion = KeyframeExtractor()

    detector_backend = os.environ.get("SOP_DETECTOR_BACKEND", "yolox")
    logger.info("加载目标检测模型 (backend={})...", detector_backend)
    detector_model_path = None
    if detector_backend.strip().lower() in {"auto", "yolox"}:
        detector_model_path = os.environ.get(
            "SOP_YOLOX_MODEL",
            str(REPO_ROOT / "models" / "yolo" / "yolox_tiny.onnx"),
        )
    model_identity = resolve_model_identity(
        model_key=os.environ.get("SOP_DETECTOR_MODEL_KEY", "yolox_detector"),
        model_path=Path(detector_model_path) if detector_model_path else None,
        vlm_model=os.environ.get("SOP_VLM_MODEL", ""),
        repo_root=REPO_ROOT,
    )
    if _is_production() and not model_identity.ready:
        raise RuntimeError(f"生产环境模型未通过哈希校验: {model_identity.reason}")
    logger.info(
        "模型身份: ready={} key={} version={} reason={}",
        model_identity.ready,
        model_identity.key,
        model_identity.version or "-",
        model_identity.reason or "ok",
    )
    detector = create_detector(
        backend=detector_backend,
        yolox_model_path=detector_model_path,
        conf_threshold=float(os.environ.get("SOP_DETECTOR_CONFIDENCE", "0.10")),
    )
    tracker = ByteTrackLite(
        high_threshold=float(os.environ.get("SOP_TRACK_HIGH_CONFIDENCE", "0.25")),
        low_threshold=float(os.environ.get("SOP_TRACK_LOW_CONFIDENCE", "0.1")),
        match_iou=float(os.environ.get("SOP_TRACK_MATCH_IOU", "0.25")),
        lost_buffer=int(os.environ.get("SOP_TRACK_LOST_BUFFER", "30")),
        class_agnostic=os.environ.get("SOP_TRACK_CLASS_AGNOSTIC", "1") == "1",
    )
    motion_evidence = MotionEvidenceEngine(max_stable_speed=float(os.environ.get("SOP_TRACK_MAX_STABLE_SPEED", "0.04")))
    reference_alignment = ReferenceAlignmentEngine.from_env()
    reference_alignment.mode = alignment_mode_for_baseline(
        reference_alignment.mode,
        load_baseline(os.environ.get("SOP_EVAL_BASELINE_PATH", "")),
    )
    logger.info("标准视频通用对齐: mode={}", reference_alignment.mode)
    capture_interlock = CaptureInterlock(
        max_frame_age_s=float(os.environ.get("SOP_MAX_FRAME_AGE", "1.5")),
        freeze_seconds=float(os.environ.get("SOP_FRAME_FREEZE_SECONDS", "2.0")),
    )
    capture_interlock.set_model_ready(model_identity.ready, model_identity.reason)
    edge_metrics = EdgeMetrics()
    metrics_server = None
    if os.environ.get("SOP_METRICS_ENABLE", "1") == "1":
        try:
            metrics_server = start_metrics_server(
                edge_metrics,
                host=os.environ.get("SOP_METRICS_HOST", "127.0.0.1"),
                port=int(os.environ.get("SOP_METRICS_PORT", "9108")),
            )
            logger.info(
                "边缘指标监听 {}:{}",
                os.environ.get("SOP_METRICS_HOST", "127.0.0.1"),
                os.environ.get("SOP_METRICS_PORT", "9108"),
            )
        except OSError as exc:
            logger.warning("边缘指标端口未打开: {}", exc)

    warmup_frame = np.zeros((640, 640, 3), dtype=np.uint8)
    detector.detect(warmup_frame)
    logger.info("目标检测预热完成")

    vlm = _try_init_vlm()
    vlm_worker = _VLMWorker(vlm) if vlm else None
    alerter = _try_init_modbus()
    quality = build_quality_interlock_from_env()
    quality.apply(allow_work=False)
    scanned_code = [""]
    shadow = None
    if os.environ.get("SOP_WORKFLOW_SHADOW_CONFIG"):
        try:
            from src.engine.shadow_worker import optional_worker

            shadow = optional_worker()
        except Exception:
            logger.exception("旁路模块不可用，继续原采集流程")
    scanner = None
    scanner_port = os.environ.get("SOP_SCANNER_PORT", "").strip()
    if scanner_port:
        from src.hardware.scanner import BarcodeScanner

        scanner = BarcodeScanner(port=scanner_port, baudrate=int(os.environ.get("SOP_SCANNER_BAUD", "9600")))
        scanner.start(lambda code: scanned_code.__setitem__(0, code.strip()), **({"on_sample": shadow.scan} if shadow else {}))

    from src.comm.mjpeg_server import MJPEGServer

    mjpeg_port = int(os.environ.get("SOP_MJPEG_PORT", "8766"))
    mjpeg_fps = int(os.environ.get("SOP_MJPEG_FPS", "30"))
    # 默认只监听回环：产线画面必须经服务端/Nginx 鉴权后转发，
    # 需要跨主机取流时显式设置 SOP_MJPEG_HOST，并自行限制来源网段。
    mjpeg_host = os.environ.get("SOP_MJPEG_HOST", "127.0.0.1")
    mjpeg = MJPEGServer(
        host=mjpeg_host,
        port=mjpeg_port,
        max_fps=mjpeg_fps,
        jpeg_quality=85,
        max_dim=1280,
        secret=_get_edge_secret(),
        max_clients=int(os.environ.get("SOP_MJPEG_MAX_CLIENTS", "4")),
        allow_origin=os.environ.get("SOP_MJPEG_ALLOW_ORIGIN", ""),
    )
    mjpeg.start()

    mqtt_uid = uuid.uuid4().hex[:8]
    mqtt_client = MQTTClient(broker=mqtt_broker, port=mqtt_port, client_id=f"edge-{station_id}-{mqtt_uid}")
    try:
        mqtt_client.connect()
    except Exception as e:
        logger.error("MQTT 连接失败: {}（检测结果将只记录日志）", e)
        mqtt_client = None

    _SNAPSHOT_MAX_DIM = 320
    _SNAPSHOT_QUALITY = 50

    def _encode_snapshot(frame: np.ndarray) -> str:
        """将帧压缩为小尺寸 base64 JPEG，用于前端实时预览。"""
        h, w = frame.shape[:2]
        if max(h, w) > _SNAPSHOT_MAX_DIM:
            scale = _SNAPSHOT_MAX_DIM / max(h, w)
            frame = cv2.resize(frame, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, _SNAPSHOT_QUALITY])
        return base64.b64encode(buf).decode("ascii") if ok else ""

    _DET_COLORS = {
        "person": (0, 255, 0),
        "default": (255, 165, 0),
    }

    def _draw_detections(frame: np.ndarray, dets: list) -> np.ndarray:
        """在帧上绘制 YOLO 检测框和标签。"""
        overlay = frame.copy()
        for d in dets:
            if isinstance(d, dict):
                bbox = d.get("bbox", d.get("xyxy", []))
                label = d.get("class_name", d.get("label", ""))
                conf = d.get("confidence", 0)
                track_id = d.get("track_id")
            else:
                bbox = getattr(d, "bbox", getattr(d, "xyxy", []))
                label = getattr(d, "class_name", getattr(d, "label", ""))
                conf = getattr(d, "confidence", 0)
                track_id = getattr(d, "track_id", None)
            if len(bbox) < 4:
                continue
            x1, y1, x2, y2 = int(bbox[0]), int(bbox[1]), int(bbox[2]), int(bbox[3])
            if x2 <= x1 or y2 <= y1:
                continue
            color = _DET_COLORS.get(label, _DET_COLORS["default"])
            cv2.rectangle(overlay, (x1, y1), (x2, y2), color, 2)
            text = f"{label} {conf:.0%}" + (f" #{track_id}" if track_id is not None else "")
            (tw, th), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1)
            cv2.rectangle(overlay, (x1, y1 - th - 6), (x1 + tw + 4, y1), color, -1)
            cv2.putText(overlay, text, (x1 + 2, y1 - 4), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)
        return overlay

    def send_detection(payload: dict) -> None:
        payload = _bind_event_identity(payload, run_identity)
        topic = f"{mqtt_prefix}/{station_id}/detection"
        if mqtt_client:
            mqtt_client.publish(topic, payload)
        log_payload = {k: v for k, v in payload.items() if k != "snapshot"}
        logger.info("[检测] {}", json.dumps(log_payload, ensure_ascii=False)[:200])

    def send_status(payload: dict) -> None:
        payload = _bind_event_identity(payload, run_identity)
        topic = f"{mqtt_prefix}/{station_id}/status"
        payload.setdefault("metrics", edge_metrics.snapshot())
        payload.setdefault("quality_interlock", quality.last_state)
        if mqtt_client:
            mqtt_client.publish(topic, payload)
        log_payload = {k: v for k, v in payload.items() if k != "snapshot"}
        logger.info("[状态] {}", json.dumps(log_payload, ensure_ascii=False)[:200])

    def send_alert(payload: dict) -> None:
        payload = _bind_event_identity(payload, run_identity)
        topic = f"{mqtt_prefix}/{station_id}/alert/raise"
        if mqtt_client:
            mqtt_client.publish(topic, payload)
        logger.warning("[报警] {}", json.dumps(payload, ensure_ascii=False)[:200])

    def send_step_event(payload: dict) -> None:
        """发布步骤记录到服务端可消费的 step/complete 主题（数据闭环）。"""
        payload = _bind_event_identity(payload, run_identity)
        if not payload.get("run_id") or payload["demo"]:
            logger.info("[演示/未绑定] 步骤事件仅本地记录，不发送真实工单结果")
            return
        topic = f"{mqtt_prefix}/{station_id}/step/complete"
        payload.setdefault("station_id", station_id)
        # 每次业务事件只生成一次 ID；补传复用同一 payload，服务端据此去重。
        payload.setdefault("event_id", f"{station_id}-{uuid.uuid4().hex}")
        payload.setdefault("model_identity", model_identity.as_dict())
        sync.enqueue(
            Priority.P0,
            {
                "type": "step_event",
                "topic": topic,
                "payload": dict(payload),
                "require_ack": True,
                "event_id": payload["event_id"],
            },
        )
        logger.info("[步骤] {}", json.dumps(payload, ensure_ascii=False)[:200])

    def send_evidence(kind: str, payload: dict) -> None:
        """物料和完工证据走同一可靠队列，入库前不删除。"""
        payload = _bind_event_identity(payload, run_identity)
        if not payload.get("run_id") or payload.get("demo"):
            return
        payload.setdefault("event_id", f"{station_id}-{uuid.uuid4().hex}")
        payload.setdefault("model_identity", model_identity.as_dict())
        topic = f"{mqtt_prefix}/{station_id}/{kind}"
        sync.enqueue(
            Priority.P0,
            {
                "type": "step_event",
                "topic": topic,
                "payload": dict(payload),
                "require_ack": True,
                "event_id": payload["event_id"],
            },
        )

    minio_uploader = _try_init_minio()
    local_db = SQLiteStore(str(data_dir / "edge_local.db"))

    def _sync_send(payload: dict) -> None:
        """补传队列统一发送出口：视频走 MinIO 上传 + URL 回填，其余走检测主题。"""
        if payload.get("type") == "step_event":
            if not mqtt_client:
                raise ConnectionError("MQTT 未连接，步骤事件保留待补传")
            sent = mqtt_client.publish(
                str(payload["topic"]),
                dict(payload["payload"]),
                qos=1,
                wait=True,
            )
            if not sent:
                raise ConnectionError("MQTT 步骤事件未获得发送确认")
            return
        if payload.get("type") == "video":
            local_path = payload.get("local_path", "")
            identity = payload.get("run_identity")
            if not isinstance(identity, dict) or not identity.get("run_id") or identity.get("demo"):
                logger.warning("录像缺少录制时执行身份，拒绝按 SN 猜测回填: {}", local_path)
                return
            if not minio_uploader:
                raise ConnectionError("MinIO 未就绪，保留录像补传任务")
            if not local_path or not Path(local_path).exists():
                logger.warning("录像文件不存在，跳过上传: {}", local_path)
                return
            if not mqtt_client:
                raise ConnectionError("MQTT 未就绪，保留录像回填任务")
            video_url = minio_uploader.upload_file(local_path)
            if mqtt_client:
                sent = mqtt_client.publish(
                    f"{mqtt_prefix}/{station_id}/step/video",
                    {
                        "station_id": station_id,
                        **identity,
                        "step_index": payload["step_index"],
                        "event_type": payload["event_type"],
                        "video_url": video_url,
                    },
                    qos=1,
                    wait=True,
                )
                if not sent:
                    raise ConnectionError("MQTT 视频回填事件未获得发送确认")
            logger.info("录像已上传并回填: {} → {}", local_path, video_url)
            return
        send_detection(payload)

    sync = OfflineDataSync(
        sender=_sync_send,
        dead_letter_store=local_db,
        dead_letter_jsonl=data_dir / "sync_dead_letter.jsonl",
    )
    sync.start_worker()
    if mqtt_client:
        mqtt_client.subscribe(
            f"{mqtt_prefix}/{station_id}/step/ack",
            lambda payload: _handle_step_ack(sync, payload),
        )

    clip_contexts: dict[str, dict] = {}

    def _queue_saved_clip(path: str) -> None:
        context = clip_contexts.pop(path, None)
        if context is None:
            logger.warning("录像缺少绑定上下文，仅保留本地: {}", path)
            return
        sync.enqueue(Priority.P3, {"type": "video", "local_path": path, **context})

    recorder = VideoRecorder(
        output_dir=str(data_dir / "clips"),
        on_clip_saved=_queue_saved_clip,
    )

    def _record_event_clip(event_type: str, step_index: int) -> None:
        # 录制期间工单可能结束，必须在触发时冻结身份，不能在保存回调读取当前工单。
        clip_sn = str(run_identity.get("run_id") or fsm.work_order_sn or "unbound")
        path = recorder.trigger_save(event_type, clip_sn, step_index)
        clip_contexts.clear()  # recorder 同时只保存一段后续片段。
        clip_contexts[path] = {
            "run_identity": dict(run_identity),
            "step_index": step_index,
            "event_type": event_type,
        }

    global_detect = os.environ.get("SOP_GLOBAL_DETECT", "0") == "1"
    timeout_stops_line = os.environ.get("SOP_TIMEOUT_STOPS_LINE", "0") == "1"
    fsm = SOPStateMachine(
        {"name": "等待已绑定工单", "steps": []},
        debounce_seconds=float(os.environ.get("SOP_DEBOUNCE_SEC", "1.0")),
        ng_tolerance=int(os.environ.get("SOP_NG_TOLERANCE", "5")),
        global_detect=global_detect,
        min_consecutive_pass=int(os.environ.get("SOP_MIN_PASS", "3")),
        timeout_stops_line=timeout_stops_line,
        transition_guard_enabled=os.environ.get("SOP_TRANSITION_GUARD_ENABLED", "1") == "1",
        transition_window_seconds=float(os.environ.get("SOP_TRANSITION_WINDOW_SECONDS", "8.0")),
        ng_min_confidence=float(os.environ.get("SOP_NG_MIN_CONFIDENCE", "0.85")),
    )
    vlm_gate = VLMTriggerGate.from_env()
    logger.info(
        "VLM 门控: enabled={}, roi={}, stable_frames={}, cooldown={}s, min_conf={}, targets={}",
        vlm_gate.config.enabled,
        vlm_gate.config.roi or "全画面",
        vlm_gate.config.stable_frames,
        vlm_gate.config.cooldown_seconds,
        vlm_gate.config.min_confidence,
        sorted(vlm_gate.config.target_objects) or "任意",
    )

    vlm_sampler = TemporalFrameSampler(
        window=int(os.environ.get("SOP_VLM_FRAME_WINDOW", "4")),
        interval_seconds=float(os.environ.get("SOP_VLM_FRAME_INTERVAL", "0.4")),
    )
    logger.info(
        "VLM 时序采样: {} 帧 × {}s 间隔（覆盖约 {:.1f}s），自适应分流={}",
        vlm_sampler.window,
        vlm_sampler.interval_seconds,
        (vlm_sampler.window - 1) * vlm_sampler.interval_seconds,
        os.environ.get("SOP_VLM_ADAPTIVE_WINDOW", "1"),
    )
    logger.info("节拍超时停线: {}", "开" if timeout_stops_line else "关（只预警）")

    perception_generation = 0
    geometry_state = {"status": "inactive", "reason": "", "track_id": None}
    reference_state = {
        "mode": reference_alignment.mode,
        "status": "inactive",
        "reason": "",
        "confidence": 0.0,
    }

    def _reset_perception(*, keep_motion_history: bool = False) -> None:
        """清空门控与时序窗口，避免上一步骤的画面影响下一步骤判定。"""
        nonlocal perception_generation
        perception_generation += 1
        vlm_gate.reset()
        vlm_sampler.reset()
        motion_evidence.reset(keep_history=keep_motion_history)
        reference_alignment.reset()
        geometry_state.update(status="inactive", reason="", track_id=None)
        reference_state.update(
            mode=reference_alignment.mode,
            status="inactive",
            reason="",
            confidence=0.0,
        )

    # 外部线程只投递命令；状态机、模板和声光器统一由视觉主线程修改。
    _command_queue: Queue = Queue(maxsize=16)
    _last_polled_run: list[str] = [""]
    _started_runs: set[str] = set()

    def _enqueue_command(command: dict) -> bool:
        try:
            _command_queue.put_nowait(command)
            return True
        except Full:
            logger.warning("边缘命令队列已满，已拒绝: {}", command.get("command", "unknown"))
            return False

    def _poll_workorder_worker() -> None:
        import requests as _req

        api_base = os.environ.get("SOP_API_BASE", "http://localhost:8000")
        headers = {"X-Edge-Secret": _get_edge_secret()}
        url = f"{api_base}/api/edge/workorders/active"
        while True:
            time.sleep(5)
            if fsm.status != SOPStatus.IDLE:
                continue
            try:
                resp = _req.get(
                    url,
                    params={"station_id": station_id},
                    headers=headers,
                    timeout=3,
                    proxies={"http": None, "https": None},
                )
                if resp.status_code == 200:
                    wo = resp.json().get("workorder")
                    if wo and wo.get("run_id") != _last_polled_run[0]:
                        identity, _ = _validate_run_command(wo, station_id)
                        if _enqueue_command(
                            {
                                **wo,
                                "command": "start_workorder",
                                "work_order_sn": identity["work_order_sn"],
                                "source": "poll",
                            }
                        ):
                            _last_polled_run[0] = identity["run_id"]
            except Exception as _e:
                logger.warning("轮询工单失败或执行身份无效: {}", _e)

    threading.Thread(target=_poll_workorder_worker, daemon=True, name="workorder-poll").start()
    logger.info("工单轮询线程已启动（间隔 5s，工位={}）", station_id)

    # 订阅 MQTT override/reset/start_workorder 指令
    #
    # Broker 的账号与 ACL 只能证明连接来自某个账号，无法证明命令由服务端签发，
    # 录制下来的报文也可以重放。因此控制面命令必须带 SOP_EDGE_SECRET 的 HMAC 签名，
    # 并通过 command_id 拒绝重放；校验失败按安全事件记录并丢弃。
    command_guard = ReplayGuard()

    def _on_mqtt_command(payload: dict):
        try:
            verify_command(_get_edge_secret(), payload, guard=command_guard)
        except CommandAuthError as e:
            logger.error(
                "拒绝未通过认证的 MQTT 命令: command={} reason={}",
                payload.get("command", "unknown"),
                e,
            )
            return
        cmd = payload.get("command", "")
        if cmd == "start_workorder":
            try:
                _validate_run_command(payload, station_id)
            except (ValueError, TypeError) as exc:
                logger.error("拒绝启动身份/模板无效的工单: {}", exc)
                return
            _enqueue_command(
                {
                    **payload,
                    "command": "start_workorder",
                    "source": "mqtt",
                }
            )
        elif cmd == "override":
            _enqueue_command(
                {
                    **payload,
                    "command": "override",
                    "reason": payload.get("reason", "MQTT 远程放行"),
                    "operator_id": payload.get("operator_id", "remote"),
                    "source": "mqtt",
                }
            )
        elif cmd == "reset":
            _enqueue_command({**payload, "command": "reset", "source": "mqtt"})

    if mqtt_client:
        cmd_topic = f"{mqtt_prefix}/{station_id}/command"
        mqtt_client.subscribe(cmd_topic, _on_mqtt_command)
        logger.info("已订阅命令主题: {}", cmd_topic)

    stream.start()

    auto_start = os.environ.get("SOP_AUTO_START", "0") == "1"
    # 防呆只停「做错」：STEP_NG 在生产环境必须停线，等待人工 reset / override。
    # 节拍超时默认不停线（SOP_TIMEOUT_STOPS_LINE=1 才卡节拍）。
    # 仅演示/测试模式（SOP_AUTO_START=1 或显式 SOP_AUTO_RECOVER=1）才对 NG 自动恢复。
    auto_recover = auto_start or os.environ.get("SOP_AUTO_RECOVER", "0") == "1"

    material_reported = False
    completion_reported = False
    material_window = MaterialWindow()

    def _drop_bound_context() -> None:
        nonlocal material_reported, completion_reported
        quality.apply(allow_work=False)
        run_identity.clear()
        bound_snapshot.clear()
        active_pin.clear()
        material_reported = False
        completion_reported = False
        material_window.reset()

    def _completion_inspection(current_frame) -> dict | None:
        policy = bound_snapshot.get("release_policy")
        if not isinstance(policy, dict) or policy.get("completion_check_required") is not True:
            return None
        refs: list[str] = []
        names: list[str] = []
        for step in bound_snapshot.get("steps") or []:
            if not isinstance(step, dict):
                continue
            names.append(str(step.get("name") or "检查项"))
            url = step.get("reference_frame_url")
            if isinstance(url, str) and url and not url.startswith(("http://", "https://")):
                refs.append(url)
        if not refs or vlm is None:
            return {"result": "REVIEW", "message": "缺少可用的完工参考或语义复核", "check_items": []}
        from src.engine.completion_check import VisualInspector

        try:
            judged = VisualInspector(vlm, detector).inspect(current_frame, refs, names)
        except Exception as exc:
            logger.warning("完工视觉检查失败，保持待复核: {}", exc)
            return {"result": "REVIEW", "message": str(exc), "check_items": []}
        passed = judged.get("result") == "PASS"
        return {
            "result": judged.get("result") or "REVIEW",
            "message": judged.get("message") or "",
            "similarity_score": judged.get("similarity_score"),
            "defects": "" if passed else str(judged.get("message") or "完工外观未通过"),
            "check_items": [item for item in judged.get("check_items", []) if isinstance(item, dict)],
        }

    def _perception_decision():
        decision = capture_interlock.decide()
        extra: list[str] = []
        if (
            active_pin.get("mode") == "active"
            and (active_pin.get("version") != model_identity.version
                 or active_pin.get("model_key") != model_identity.key
                 or active_pin.get("eval_passed") is not True)
        ):
            extra.append("model_pin_mismatch")
        if run_identity.get("review_hold"):
            extra.append("match_ng_conflict")
        if quality.last_state == "comm_fail":
            extra.append("plc_unacked")
        if extra:
            decision = decision.with_reasons(tuple(extra))
        edge_metrics.interlock_locked = 1 if decision.locked else 0
        edge_metrics.interlock_reasons = list(decision.reasons)
        return decision

    def _guard_perception(action: dict) -> dict:
        return block_positive_action(action, _perception_decision())

    def _start_demo(sn: str) -> None:
        fsm.load_template(_demo_template())
        fsm.start(sn)
        _drop_bound_context()
        run_identity.update(
            {
                "work_order_sn": sn,
                "run_id": str(uuid.uuid4()),
                "station_code": station_id,
                "demo": True,
            }
        )
        fsm.run_identity = dict(run_identity)
        _reset_perception()

    if auto_start:
        auto_sn = os.environ.get("SOP_AUTO_START_SN", f"AUTO-{time.strftime('%Y%m%d-%H%M%S')}")
        _start_demo(auto_sn)
        logger.info("自动启动工单: {} (SOP_AUTO_START=1)", auto_sn)
    else:
        logger.info("边缘端就绪，等待工单启动指令（MQTT command: start_workorder）")

    mqtt_min_interval = float(os.environ.get("SOP_MQTT_INTERVAL", "1.0"))
    vlm_idle_max = float(os.environ.get("SOP_VLM_IDLE_MAX", "5.0"))
    last_mqtt_send_time = 0.0
    last_heartbeat_send_time = 0.0
    last_vlm_submit_time = 0.0
    last_geometry_detect_time = 0.0
    last_reference_align_time = 0.0
    last_frame_timestamp: float | None = None
    last_interlock_refresh = None
    geometry_interval = max(0.03, float(os.environ.get("SOP_GEOMETRY_INTERVAL", "0.10")))
    reference_interval = max(0.03, float(os.environ.get("SOP_REFERENCE_ALIGNMENT_INTERVAL", "0.10")))
    _heartbeat_interval = 2.0

    def _refresh_quality_interlock() -> None:
        """状态变更立即写入，稳态定期回读，不随检测上报节流或空轮询频率反复写入。"""
        nonlocal last_interlock_refresh
        now = time.monotonic()
        decision = _perception_decision()
        if decision.locked:
            material_window.reset()
        age = capture_interlock.frame_age()
        edge_metrics.frame_age_seconds = age if age is not None else -1.0
        edge_metrics.sync_queue_depth = sync.pending_depth()
        allow = not decision.locked and fsm.status in (SOPStatus.RUNNING, SOPStatus.STEP_OK)
        due = last_interlock_refresh is None or now - last_interlock_refresh >= _heartbeat_interval
        change = quality.last_state != ("allow" if allow else "hold")
        if due or (change and quality.last_state != "comm_fail"):
            quality.apply(allow_work=allow)
            last_interlock_refresh = now
            if quality.last_state == "comm_fail":
                _perception_decision()

    def _maybe_send_health_heartbeat(frame) -> None:
        """MQTT 心跳与检测节流分离；空闲也上报健康，不复用断流前的图像。"""
        nonlocal last_heartbeat_send_time
        now_hb = time.monotonic()
        if now_hb - last_heartbeat_send_time < _heartbeat_interval:
            return
        snapshot_b64 = _encode_snapshot(frame) if frame is not None else ""
        cur_step = fsm.get_current_step()
        status_msg = {
            "type": "sop_status",
            "station_id": station_id,
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "work_order_sn": fsm.work_order_sn or "",
            "sop_name": getattr(fsm, "template_name", ""),
            "total_steps": len(fsm.steps),
            "step_names": [s.name for s in fsm.steps],
            "current_step_index": fsm.current_step_index,
            "current_step_name": cur_step.name if cur_step else "",
            "status": fsm.status.value if hasattr(fsm.status, "value") else str(fsm.status),
            "event": "heartbeat",
            "protocols": list(EDGE_PROTOCOLS),
            "vlm_action": "",
            "vlm_confidence": 0.0,
            "vlm_matches": False,
            "yolo_objects": [],
            "geometry_evidence": dict(geometry_state),
            "reference_alignment": dict(reference_state),
            "snapshot": snapshot_b64,
        }
        edge_metrics.inference_ms = vlm_worker.avg_infer_ms if vlm_worker else 0.0
        status_msg["metrics"] = edge_metrics.snapshot()
        status_msg["quality_interlock"] = quality.last_state
        if fsm.global_detect:
            status_msg["completed_indices"] = sorted(fsm.completed_indices)
            status_msg["completed_count"] = len(fsm.completed_indices)
        send_status(status_msg)
        last_heartbeat_send_time = now_hb

    logger.info("═══ 开始实时检测循环 ═══")
    logger.info("  VLM 模式: 推理完成即提交 (空闲超过{}s强制提交), MQTT 最小间隔: {}s", vlm_idle_max, mqtt_min_interval)
    detect_count = 0

    def _apply_pending_commands() -> None:
        for _ in range(8):
            try:
                command = _command_queue.get_nowait()
            except Empty:
                return
            cmd = command.get("command")
            if cmd in {"override", "reset"} and not _control_matches_run(command, run_identity, station_id):
                logger.error("拒绝不属于当前执行的控制命令: command={} run={}", cmd, command.get("run_id"))
                continue
            if cmd == "start_workorder":
                if fsm.status != SOPStatus.IDLE:
                    logger.warning("当前状态 {} 非 IDLE，拒绝启动工单 {}", fsm.status, command.get("work_order_sn"))
                    continue
                if command.get("run_id") in _started_runs:
                    logger.warning("拒绝重复启动已消费的 run_id={}", command.get("run_id"))
                    continue
                try:
                    admit_run(
                        command,
                        require_scan=os.environ.get("SOP_REQUIRE_SCAN", "0") == "1",
                        scanned_code=scanned_code[0],
                    )
                    snapshot = (
                        command.get("template_snapshot") if isinstance(command.get("template_snapshot"), dict) else {}
                    )
                    require_calibration(snapshot, required=os.environ.get("SOP_REQUIRE_CALIBRATION", "0") == "1")
                    identity = _start_bound_run(fsm, command, station_id)
                except (ValueError, TypeError, KeyError) as exc:
                    logger.error("工单启动被阻止，状态机保持待命: {}", exc)
                    alerter.alert_error()
                    continue
                _drop_bound_context()
                scanned_code[0] = ""
                run_identity.update(identity)
                if isinstance(command.get("template_snapshot"), dict):
                    bound_snapshot.update(copy.deepcopy(command["template_snapshot"]))
                pin = bound_snapshot.get("model_pin") if isinstance(bound_snapshot.get("model_pin"), dict) else {}
                active_pin.update(pin)
                _started_runs.add(identity["run_id"])
                _reset_perception()
                alerter.alert_warning()
                logger.info(
                    "工单已启动: {} run={} (source={})",
                    identity["work_order_sn"],
                    identity["run_id"],
                    command.get("source", "unknown"),
                )
            elif cmd == "override":
                result = fsm.override(
                    operator_badge=str(command.get("operator_id", "remote")),
                    reason=str(command.get("reason", "远程放行")),
                )
                if result.get("event") != "error":
                    if fsm.results:
                        override_record = fsm.results[-1]
                        local_db.save_step_record(
                            fsm.work_order_sn or "",
                            override_record.step_index,
                            override_record.step_name,
                            override_record.result,
                            override_record.confidence,
                            "",
                            "",
                        )
                        send_step_event(
                            {
                                "work_order_sn": fsm.work_order_sn or "",
                                "step_index": override_record.step_index,
                                "step_name": override_record.step_name,
                                "result": override_record.result,
                                "confidence": override_record.confidence,
                                "event": result.get("event", "override_ok"),
                                "operator_id": str(command.get("operator_id", "remote")),
                                "reason": str(command.get("reason", "远程放行")),
                            }
                        )
                    _reset_perception()
                    if result.get("event") == "complete":
                        quality.apply(allow_work=False)
                        alerter.alert_warning()
                        logger.info("作业结束（含人工放行），等待服务端质量门禁判定")
                        fsm.reset()
                        _drop_bound_context()
                    else:
                        alerter.alert_warning()
                logger.info("处理 override: {}", result)
            elif cmd == "reset":
                quality.apply(allow_work=False)
                fsm.reset()
                _drop_bound_context()
                _reset_perception()
                alerter.alert_idle()
                logger.info("处理 reset: 状态机已重置")

    try:
        while True:
            _apply_pending_commands()
            timeout_evt = fsm.check_timeout()
            if timeout_evt:
                tidx = int(timeout_evt.get("step_index", fsm.current_step_index))
                tstep = fsm.steps[tidx] if tidx < len(fsm.steps) else None
                if timeout_evt.get("stop"):
                    quality.apply(allow_work=False)
                    logger.warning("SOP 步骤超时停线: {}", timeout_evt)
                    local_db.save_step_record(
                        fsm.work_order_sn or "",
                        tidx,
                        tstep.name if tstep else "",
                        "TIMEOUT",
                        0.0,
                        "",
                        "",
                    )
                    send_step_event(
                        {
                            "work_order_sn": fsm.work_order_sn or "",
                            "step_index": tidx,
                            "step_name": tstep.name if tstep else "",
                            "result": "TIMEOUT",
                            "confidence": 0.0,
                            "event": "timeout",
                        }
                    )
                    alerter.alert_error()
                    send_alert(
                        {
                            "alert_code": AlertCode.STEP_TIMEOUT.value,
                            "severity": AlertCode.STEP_TIMEOUT.default_severity,
                            "message": f"步骤超时: {timeout_evt}",
                            "step_index": fsm.current_step_index,
                        }
                    )
                    if auto_recover and run_identity.get("demo"):
                        fsm.status = SOPStatus.RUNNING
                        fsm.restart_step_timer()
                        logger.info("自动恢复: TIMEOUT → RUNNING（演示/测试模式）")
                    else:
                        logger.warning("步骤超时已停线，等待人工 reset / override（SOP_TIMEOUT_STOPS_LINE=1）")
                else:
                    logger.info("步骤节拍超过建议时长（不停线）: {}", timeout_evt.get("message"))
                    send_alert(
                        {
                            "alert_code": AlertCode.STEP_CYCLE_WARN.value,
                            "severity": AlertCode.STEP_CYCLE_WARN.default_severity,
                            "message": str(timeout_evt.get("message", "")),
                            "step_index": tidx,
                        }
                    )

            item = stream.get_frame(after_timestamp=last_frame_timestamp)
            capture_interlock.set_stream_open(stream.connected)
            frame = None
            if item is not None:
                frame, ts = item
                last_frame_timestamp = float(ts)
                capture_interlock.observe_frame(frame, float(ts))

            # 联锁每轮独立刷新：无新帧但未过期且未掉线时不得反复误停；断流/冻结/过期立即保持。
            _refresh_quality_interlock()
            _maybe_send_health_heartbeat(frame if fsm.status != SOPStatus.IDLE else None)

            if item is None:
                time.sleep(0.02)
                continue

            _last_dets: list = []
            result = {}
            vlm_sampler.offer(frame, ts)

            if fsm.status == SOPStatus.IDLE:
                if shadow:
                    shadow.offer(frame, ts, {})
                mjpeg.update_frame(frame)
                recorder.feed(frame, ts)
                continue

            if fsm.status == SOPStatus.TIMEOUT and auto_recover and run_identity.get("demo"):
                fsm.status = SOPStatus.RUNNING
                fsm.restart_step_timer()
                logger.info("步骤超时自动恢复: TIMEOUT → RUNNING（演示/测试模式）")

            # VLM 结果轮询（不受运动检测约束，确保推理完成后立即处理）
            vlm_action_text = ""
            vlm_confidence = 0.0
            vlm_matches = False
            if vlm_worker:
                action = vlm_worker.poll_result()
                if action is not None:
                    request_meta = action.pop("_request_meta", {})
                    if not _accept_online_vlm_result(
                        request_meta,
                        work_order_sn=fsm.work_order_sn,
                        step_index=fsm.current_step_index,
                        perception_generation=perception_generation,
                        run_id=str(run_identity.get("run_id") or ""),
                        interlock=capture_interlock,
                    ):
                        logger.warning(
                            "丢弃过期或源帧不可用的 VLM 结果: request={}, current_sn={}, current_step={}, generation={}",
                            request_meta,
                            fsm.work_order_sn,
                            fsm.current_step_index,
                            perception_generation,
                        )
                        action = None
                        capture_interlock.note_stale_result()
                        edge_metrics.stale_results_dropped = capture_interlock.dropped_stale_results
                if action is not None:
                    action["_step_elapsed_seconds"] = request_meta.get("step_elapsed_seconds")
                    infer_ms = action.pop("_infer_ms", 0)
                    edge_metrics.inference_ms = float(infer_ms or 0)
                    # 明确的正负冲突需留下可追溯的复核记录，后续帧不得自行消除。
                    if action.get("review_reason") == "match_ng_conflict" and not run_identity.get("review_hold"):
                        run_identity["review_hold"] = True
                        quality.apply(allow_work=False)
                        alerter.alert_warning()
                        send_step_event({
                            "event": "step_review", "result": "REVIEW",
                            "step_index": fsm.current_step_index,
                            "reason": "match_ng_conflict", "confidence": action.get("confidence", 0.0),
                        })
                    if not fsm.global_detect:
                        action = _make_vlm_advisory_for_geometry(action, fsm.get_current_step())
                    vlm_action_text = action.get("action", "")
                    vlm_confidence = float(action.get("confidence", 0))
                    vlm_matches = bool(action.get("vlm_matches_expected", action.get("matches_expected", False)))
                    logger.info(
                        "VLM 动作识别: {} (conf={:.2f}, {}ms, avg {}ms)",
                        vlm_action_text,
                        vlm_confidence,
                        infer_ms,
                        round(vlm_worker.avg_infer_ms),
                    )
                    if fsm.global_detect:
                        result = fsm.process_global_action(_guard_perception(action))
                    else:
                        result = fsm.process_action(_guard_perception(action))

                    cur_step = fsm.get_current_step()
                    snapshot_b64 = _encode_snapshot(frame)
                    send_detection(
                        {
                            "station_id": station_id,
                            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
                            "detect_count": detect_count,
                            "detections": _last_dets,
                            "yolo_objects": [],
                            "vlm_action": vlm_action_text,
                            "vlm_confidence": vlm_confidence,
                            "vlm_matches": vlm_matches,
                            "snapshot": snapshot_b64,
                            "sop_status": fsm.status.value if hasattr(fsm.status, "value") else str(fsm.status),
                            "sop_step_index": fsm.current_step_index,
                            "sop_step_name": cur_step.name if cur_step else "",
                            "sop_total_steps": len(fsm.steps),
                            "event": result.get("event", ""),
                        }
                    )
                    last_mqtt_send_time = time.monotonic()

            def _try_submit_vlm(f, dets):
                nonlocal last_vlm_submit_time
                if not vlm_worker or not vlm_worker.is_idle:
                    return
                # 本帧刚完成步骤时先清空门控/时序窗口，避免立即把同一帧提交给下一步。
                if result.get("event") in {"step_ok", "complete"}:
                    return
                if fsm.status not in (SOPStatus.RUNNING, SOPStatus.STEP_OK):
                    return
                cur = fsm.get_current_step()
                mode = _evidence_mode(cur)
                if not fsm.global_detect:
                    if mode == "geometry":
                        return
                    # hybrid 步骤中只有轨迹证据模糊/不可用时才请求 VLM 复核。
                    if mode == "hybrid" and geometry_state["status"] not in {
                        "candidate",
                        "unavailable",
                    }:
                        return
                decision = vlm_gate.should_submit(dets, f.shape)
                if not decision.allowed:
                    logger.debug(
                        "VLM 门控未触发: reason={}, stable_hits={}, matched={}",
                        decision.reason,
                        decision.stable_hits,
                        decision.matched_objects,
                    )
                    return
                sop_ctx = {
                    "steps": [
                        {
                            "name": s.name,
                            "description": s.description,
                            "required_objects": s.required_objects,
                            "action_type": s.action_type,
                            "timeout_seconds": s.timeout_seconds,
                            "is_optional": s.is_optional,
                            "ok_criteria": s.ok_criteria,
                            "ng_criteria": s.ng_criteria,
                            "reference_frame_url": s.reference_frame_url,
                            "reference_frame_b64": s.reference_frame_b64,
                            "reference_frame_timestamp": s.reference_frame_timestamp,
                            "evidence_mode": s.evidence_mode,
                            "object_class": s.object_class,
                            "detection_classes": s.detection_classes,
                        }
                        for s in fsm.steps
                    ],
                    "current_step_index": fsm.current_step_index,
                }
                if fsm.global_detect:
                    sop_ctx["global_detect"] = True
                    sop_ctx["completed_indices"] = list(fsm.completed_indices)
                sop_ctx["vlm_gate"] = {
                    "reason": decision.reason,
                    "matched_objects": decision.matched_objects,
                }
                # place 类只看当前帧，避免把持握中的位移误读成「已放下」
                action_type = cur.action_type if cur and not fsm.global_detect else ""
                sequence = select_frames_for_step(
                    action_type,
                    vlm_sampler.snapshot(),
                    f,
                )
                vlm_worker.submit(
                    sequence,
                    sop_ctx,
                    {
                        "work_order_sn": fsm.work_order_sn or "",
                        "step_index": fsm.current_step_index,
                        "perception_generation": perception_generation,
                        "run_id": run_identity.get("run_id", ""),
                        "frame_timestamp": float(ts),
                        "step_elapsed_seconds": fsm.step_elapsed_seconds(),
                    },
                )
                logger.debug(
                    "VLM 提交 {} 帧（步骤类型={}），跨度 {:.1f}s，门控={}",
                    len(sequence),
                    action_type or "未标注",
                    vlm_sampler.span_seconds(),
                    decision.reason,
                )
                last_vlm_submit_time = time.monotonic()

            current_step = fsm.get_current_step()
            geometry_due = (
                not fsm.global_detect
                and _evidence_mode(current_step) in {"geometry", "hybrid"}
                and time.monotonic() - last_geometry_detect_time >= geometry_interval
            )
            is_motion_keyframe = motion.is_keyframe(frame)
            reference_due = (
                reference_alignment.enabled
                and not fsm.global_detect
                and current_step is not None
                and bool(current_step.visual_fingerprint)
                and time.monotonic() - last_reference_align_time >= reference_interval
            )
            if reference_due and result.get("event") not in {"step_ok", "complete"}:
                last_reference_align_time = time.monotonic()
                reference_evidence = reference_alignment.update(
                    step_index=fsm.current_step_index,
                    step=current_step,
                    frame_bgr=frame,
                    timestamp=float(ts),
                )
                reference_state.update(reference_evidence.as_dict())
                reference_state["mode"] = reference_alignment.mode
                if reference_alignment.active and reference_evidence.verified:
                    result = fsm.process_action(
                        _guard_perception(
                            reference_evidence.as_action_result(step_elapsed_seconds=fsm.step_elapsed_seconds())
                        )
                    )
                    logger.info(
                        "标准视频对齐证据: status={}, event={}, conf={:.2f}, progress={}/{}",
                        reference_evidence.status,
                        result.get("event"),
                        reference_evidence.confidence,
                        reference_evidence.reference_index + 1,
                        reference_evidence.reference_count,
                    )

            if not is_motion_keyframe and not geometry_due:
                # 即使无运动，VLM 空闲超过阈值也强制提交当前帧
                if vlm_worker and vlm_worker.is_idle and (time.monotonic() - last_vlm_submit_time) >= vlm_idle_max:
                    _try_submit_vlm(frame, [])
                mjpeg.update_frame(frame)
                recorder.feed(frame, ts)
                # VLM 可能在无运动帧完成步骤；继续走统一事件落库流程。
                if not result.get("event"):
                    if shadow:
                        shadow.offer(frame, ts, run_identity)
                    continue

            dets = detector.detect(frame)
            dets = tracker.update(dets, timestamp=float(ts))
            if shadow:
                shadow.offer(frame, ts, run_identity, dets)
            if geometry_due:
                last_geometry_detect_time = time.monotonic()
            detect_count += 1

            det_dicts = [dataclasses.asdict(d) for d in dets] if isinstance(dets, list) else []
            _last_dets = det_dicts
            if not material_reported and fsm.status in (SOPStatus.RUNNING, SOPStatus.STEP_OK):
                if _perception_decision().locked:
                    material_window.reset()
                else:
                    names = [str(item.get("class_name") or item.get("label") or "") for item in det_dicts]
                    evidence = material_window.observe(bound_snapshot.get("release_policy"), names)
                    if evidence is not None:
                        send_evidence("material/check", evidence)
                        material_reported = True
            mjpeg.update_frame(_draw_detections(frame, det_dicts))
            det_classes = [d.get("class_name", d.get("label", "")) for d in det_dicts] if det_dicts else []

            current_step = fsm.get_current_step()
            if (
                current_step is not None
                and not fsm.global_detect
                and _evidence_mode(current_step) in {"geometry", "hybrid"}
                and result.get("event") not in {"step_ok", "complete"}
            ):
                evidence = motion_evidence.update(
                    step_index=fsm.current_step_index,
                    step=current_step,
                    detections=dets,
                    frame_shape=frame.shape,
                    timestamp=float(ts),
                    motion_active=is_motion_keyframe,
                )
                geometry_state.update(
                    status=evidence.status,
                    reason=evidence.reason,
                    track_id=evidence.track_id,
                )
                geometry_result = fsm.process_action(
                    _guard_perception(evidence.as_action_result(step_elapsed_seconds=fsm.step_elapsed_seconds()))
                )
                if geometry_result.get("event") not in {"observing", "ignored"}:
                    logger.info(
                        "轨迹证据: status={}, reason={}, event={}, track_id={}",
                        evidence.status,
                        evidence.reason,
                        geometry_result.get("event"),
                        evidence.track_id,
                    )
                result = geometry_result

            _try_submit_vlm(frame, dets)

            # MQTT 消息节流：YOLO 检测结果定期发送
            now_mqtt = time.monotonic()
            if now_mqtt - last_mqtt_send_time >= mqtt_min_interval:
                snapshot_b64 = _encode_snapshot(frame)
                send_detection(
                    {
                        "station_id": station_id,
                        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
                        "detect_count": detect_count,
                        "detections": det_dicts,
                        "object_count": len(det_dicts),
                        "unique_classes": list(set(det_classes)),
                        "geometry_evidence": dict(geometry_state),
                        "reference_alignment": dict(reference_state),
                        "snapshot": snapshot_b64,
                    }
                )
                cur_step = fsm.get_current_step()
                status_msg = {
                    "type": "sop_status",
                    "station_id": station_id,
                    "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "work_order_sn": fsm.work_order_sn or "",
                    "sop_name": getattr(fsm, "template_name", ""),
                    "total_steps": len(fsm.steps),
                    "step_names": [s.name for s in fsm.steps],
                    "current_step_index": fsm.current_step_index,
                    "current_step_name": cur_step.name if cur_step else "",
                    "status": fsm.status.value if hasattr(fsm.status, "value") else str(fsm.status),
                    "event": "yolo_detect",
                    "vlm_action": vlm_action_text,
                    "vlm_confidence": vlm_confidence,
                    "vlm_matches": vlm_matches,
                    "yolo_objects": list(set(det_classes)),
                    "geometry_evidence": dict(geometry_state),
                    "reference_alignment": dict(reference_state),
                    "snapshot": snapshot_b64,
                }
                if fsm.global_detect:
                    status_msg["completed_indices"] = sorted(fsm.completed_indices)
                    status_msg["completed_count"] = len(fsm.completed_indices)
                send_status(status_msg)
                last_mqtt_send_time = now_mqtt

            if result.get("type") == "blocked":
                if fsm.status in (SOPStatus.STEP_NG, SOPStatus.TIMEOUT) and auto_recover and run_identity.get("demo"):
                    fsm.status = SOPStatus.RUNNING
                    fsm.restart_step_timer()
                    logger.info("自动恢复: STEP_NG/TIMEOUT → RUNNING（演示/测试模式）")
                else:
                    # 防呆核心：NG/超时保持停线状态，红灯常亮，直至人工 reset / override
                    quality.apply(allow_work=False)
                    alerter.alert_error()
                    logger.debug("状态机已停线（待人工处理）: {}", result.get("reason", ""))
                recorder.feed(frame, ts)
                continue

            if result.get("event") == "step_ng":
                quality.apply(allow_work=False)
                cur = fsm.get_current_step()
                ng_conf = float(result.get("confidence", 0) or 0)
                local_db.save_step_record(
                    fsm.work_order_sn or "",
                    fsm.current_step_index,
                    cur.name if cur else "",
                    "NG",
                    ng_conf,
                    "",
                    "",
                )
                send_step_event(
                    {
                        "work_order_sn": fsm.work_order_sn or "",
                        "step_index": fsm.current_step_index,
                        "step_name": cur.name if cur else "",
                        "result": "NG",
                        "confidence": ng_conf,
                        "event": "step_ng",
                    }
                )
                alerter.alert_error()
                _record_event_clip("STEP_NG", fsm.current_step_index)
                send_alert(
                    {
                        "alert_code": AlertCode.STEP_NG.value,
                        "severity": AlertCode.STEP_NG.default_severity,
                        "message": f"步骤 NG: {result}",
                        "step_index": fsm.current_step_index,
                    }
                )
            elif result.get("event") == "step_ok":
                keep_motion_history = False
                if fsm.results:
                    sr = fsm.results[-1]
                    local_db.save_step_record(
                        fsm.work_order_sn or "",
                        sr.step_index,
                        sr.step_name,
                        sr.result,
                        sr.confidence,
                        "",
                        "",
                    )
                    send_step_event(
                        {
                            "work_order_sn": fsm.work_order_sn or "",
                            "step_index": sr.step_index,
                            "step_name": sr.step_name,
                            "result": sr.result,
                            "confidence": sr.confidence,
                            "event": "step_ok",
                        }
                    )
                    completed_mode = _evidence_mode(fsm.steps[sr.step_index])
                    next_mode = _evidence_mode(fsm.get_current_step())
                    keep_motion_history = completed_mode in {"geometry", "hybrid"} and next_mode in {
                        "geometry",
                        "hybrid",
                    }
                _reset_perception(keep_motion_history=keep_motion_history)
                alerter.alert_warning()
            elif result.get("event") == "override_ok":
                if fsm.results:
                    sr = fsm.results[-1]
                    local_db.save_step_record(
                        fsm.work_order_sn or "",
                        sr.step_index,
                        sr.step_name,
                        sr.result,
                        sr.confidence,
                        "",
                        "",
                    )
                    send_step_event(
                        {
                            "work_order_sn": fsm.work_order_sn or "",
                            "step_index": sr.step_index,
                            "step_name": sr.step_name,
                            "result": sr.result,
                            "confidence": sr.confidence,
                            "event": "override_ok",
                        }
                    )
            elif result.get("event") == "complete":
                # 先撤销加工允许，避免等待耗时的完工视觉检查后才请求保持。
                quality.apply(allow_work=False)
                if fsm.results:
                    sr = fsm.results[-1]
                    local_db.save_step_record(
                        fsm.work_order_sn or "",
                        sr.step_index,
                        sr.step_name,
                        sr.result,
                        sr.confidence,
                        "",
                        "",
                    )
                    send_step_event(
                        {
                            "work_order_sn": fsm.work_order_sn or "",
                            "step_index": sr.step_index,
                            "step_name": sr.step_name,
                            "result": sr.result,
                            "confidence": sr.confidence,
                            "event": "complete",
                        }
                    )
                if not completion_reported:
                    inspected = _completion_inspection(frame)
                    evidence = completion_payload(
                        bound_snapshot.get("release_policy")
                        if isinstance(bound_snapshot.get("release_policy"), dict)
                        else None,
                        inspected,
                    )
                    if evidence:
                        send_evidence("completion/check", evidence)
                    completion_reported = True
                alerter.alert_warning()
                logger.info("所有 SOP 步骤已结束，等待服务端质量门禁判定")
                fsm.reset()
                _drop_bound_context()
                _reset_perception()
                if os.environ.get("SOP_AUTO_START") == "1":
                    new_sn = f"AUTO-{time.strftime('%Y%m%d-%H%M%S')}"
                    _start_demo(new_sn)
                    logger.info("自动开始新工单: {} (SOP_AUTO_START=1)", new_sn)
                else:
                    logger.info("状态机已重置为 IDLE，等待下一个工单")

            recorder.feed(frame, ts)

    except KeyboardInterrupt:
        logger.info("用户中断，正在停止...")
    finally:
        quality.apply(allow_work=False)
        if shadow:
            shadow.close()
        stream.stop()
        mjpeg.stop()
        alerter.disconnect()
        if scanner is not None:
            scanner.stop()
        if metrics_server is not None:
            metrics_server.shutdown()
        sync.stop_worker()
        if vlm_worker:
            vlm_worker.stop()
        if mqtt_client:
            mqtt_client.disconnect()
        if vlm:
            vlm.close()
        local_db.close()
        logger.info("═══ 边缘计算已停止（共 {} 次检测）═══", detect_count)


if __name__ == "__main__":
    main()
