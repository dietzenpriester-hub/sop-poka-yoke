"""MinIO 上传 + 离线补传队列（P0-P3 优先级）"""

from __future__ import annotations

import heapq
import io
import json
import os
import threading
import time
from dataclasses import dataclass, field
from enum import IntEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from loguru import logger
from minio import Minio

if TYPE_CHECKING:
    from src.storage.sqlite_store import SQLiteStore

MAX_SEND_RETRIES = 5


class MinIOUploader:
    def __init__(
        self,
        endpoint: str = "localhost:9000",
        access_key: str | None = None,
        secret_key: str | None = None,
        bucket: str = "sop-videos",
        secure: bool = False,
    ) -> None:
        access_key = access_key if access_key is not None else os.environ.get("SOP_MINIO_ACCESS_KEY")
        secret_key = secret_key if secret_key is not None else os.environ.get("SOP_MINIO_SECRET_KEY")
        if not access_key or not secret_key:
            logger.error("MinIO 凭证未配置：请设置环境变量 SOP_MINIO_ACCESS_KEY 与 SOP_MINIO_SECRET_KEY（无默认密钥）")
            raise ValueError("SOP_MINIO_ACCESS_KEY and SOP_MINIO_SECRET_KEY must be set")
        self.client = Minio(endpoint, access_key, secret_key, secure=secure)
        self.bucket = bucket
        self._ensure_bucket()

    def _ensure_bucket(self) -> None:
        if not self.client.bucket_exists(self.bucket):
            self.client.make_bucket(self.bucket)
            logger.info("MinIO bucket 已创建: {}", self.bucket)

    def upload_file(self, local_path: str, object_name: str | None = None) -> str:
        p = Path(local_path)
        if not object_name:
            object_name = p.name
        if ".." in object_name or object_name.startswith("/"):
            raise ValueError(f"不安全的 object_name: {object_name}")
        content_type = "video/mp4" if p.suffix == ".mp4" else "image/jpeg"
        self.client.fput_object(self.bucket, object_name, str(p), content_type=content_type)
        url = f"{self.bucket}/{object_name}"
        logger.info("已上传: {}", url)
        return url

    def upload_bytes(self, data: bytes, object_name: str, content_type: str = "image/jpeg") -> str:
        self.client.put_object(self.bucket, object_name, io.BytesIO(data), len(data), content_type=content_type)
        return f"{self.bucket}/{object_name}"


class Priority(IntEnum):
    P0 = 0
    P1 = 1
    P2 = 2
    P3 = 3


@dataclass(order=True)
class SyncTask:
    priority: int
    seq: int
    payload: dict[str, Any] = field(compare=False)
    store_id: int | None = field(default=None, compare=False)


class OfflineDataSync:
    def __init__(
        self,
        sender: Callable[[dict[str, Any]], None],
        *,
        dead_letter_store: SQLiteStore | None = None,
        dead_letter_jsonl: Path | None = None,
        data_dir: Path | None = None,
    ) -> None:
        self._sender = sender
        self._dead_letter_store = dead_letter_store
        self._dead_letter_jsonl = dead_letter_jsonl
        self._data_dir = data_dir or (dead_letter_jsonl.parent if dead_letter_jsonl else Path("."))
        self._queue: list[SyncTask] = []
        self._lock = threading.Lock()
        self._seq = 0
        self._stop = threading.Event()
        self._has_data = threading.Event()
        self._thread: threading.Thread | None = None
        self._awaiting: dict[str, SyncTask] = {}
        self._ack_deadline: dict[str, float] = {}
        self._claimed: dict[str, SyncTask] = {}
        self.ack_timeout_s = 30.0

    def enqueue(
        self,
        priority: Priority,
        payload: dict[str, Any],
        *,
        persist: bool = True,
        store_id: int | None = None,
    ) -> None:
        if persist and self._dead_letter_store:
            store_id = self._dead_letter_store.save_sync_task(
                int(priority),
                payload,
                object_path=payload.get("local_path"),
            )
        with self._lock:
            self._seq += 1
            heapq.heappush(
                self._queue,
                SyncTask(
                    priority=int(priority),
                    seq=self._seq,
                    payload=payload,
                    store_id=store_id,
                ),
            )
        self._has_data.set()
        logger.debug("入队补传任务 priority={} payload_keys={}", priority.name, list(payload))

    def acknowledge(
        self,
        event_id: str | dict[str, Any],
        *,
        received: Any = True,
        run_id: Any = None,
        workorder_id: Any = None,
        require_identity: bool = False,
    ) -> bool:
        """服务端确认已接管消息且运行身份匹配后，才从可靠队列删除。"""
        if isinstance(event_id, dict):
            ack_payload = event_id
            ack_received = ack_payload.get("received")
            raw_event_id = ack_payload.get("event_id")
            ack_run_id = ack_payload.get("run_id") if run_id is None else run_id
            ack_workorder_id = ack_payload.get("workorder_id") if workorder_id is None else workorder_id
        else:
            ack_received = received
            raw_event_id = event_id
            ack_run_id = run_id
            ack_workorder_id = workorder_id

        if ack_received is not True:
            return False
        if not isinstance(raw_event_id, str) or not raw_event_id.strip():
            return False
        eid = raw_event_id.strip()

        task = self._claim_for_ack(
            eid,
            ack_run_id=ack_run_id,
            ack_workorder_id=ack_workorder_id,
            require_identity=require_identity,
        )
        if task is None:
            return False
        if task.store_id is not None and self._dead_letter_store:
            try:
                self._dead_letter_store.delete_sync_task(task.store_id)
            except Exception as exc:
                logger.error(
                    "业务 ACK 已匹配，但本地持久化删除失败，任务保留可重试: event_id={} error={}",
                    eid,
                    exc,
                )
                self._restore_claimed_task(eid, task)
                return False
        self._commit_claimed_task(eid, task)
        return True

    def _claim_for_ack(
        self,
        eid: str,
        *,
        ack_run_id: Any,
        ack_workorder_id: Any,
        require_identity: bool,
    ) -> SyncTask | None:
        """把待确认任务移入 claimed。身份不匹配或已在确认中时不移除任何任务。"""
        with self._lock:
            if eid in self._claimed:
                return None
            candidate = self._awaiting.get(eid)
            origin = "awaiting"
            if candidate is None:
                found_at: int | None = None
                for idx, queued in enumerate(self._queue):
                    if bool(queued.payload.get("require_ack")) and self._event_id(queued.payload) == eid:
                        found_at = idx
                        candidate = queued
                        origin = "queue"
                        break
                if candidate is None or found_at is None:
                    return None
                if not self._matches_ack_identity(
                    candidate.payload,
                    ack_run_id=ack_run_id,
                    ack_workorder_id=ack_workorder_id,
                    require_identity=require_identity,
                ):
                    return None
                self._queue.pop(found_at)
                heapq.heapify(self._queue)
            else:
                if not self._matches_ack_identity(
                    candidate.payload,
                    ack_run_id=ack_run_id,
                    ack_workorder_id=ack_workorder_id,
                    require_identity=require_identity,
                ):
                    return None
                self._awaiting.pop(eid, None)
            candidate._ack_origin = origin  # type: ignore[attr-defined]
            candidate._ack_deadline_at = self._ack_deadline.get(  # type: ignore[attr-defined]
                eid, time.monotonic() + self.ack_timeout_s
            )
            self._claimed[eid] = candidate
            return candidate

    def _restore_claimed_task(self, eid: str, task: SyncTask) -> None:
        with self._lock:
            current = self._claimed.get(eid)
            if current is not task:
                return
            self._claimed.pop(eid, None)
            origin = getattr(task, "_ack_origin", "awaiting")
            if origin == "queue":
                heapq.heappush(self._queue, task)
            elif self._awaiting.get(eid) is None:
                self._awaiting[eid] = task
                self._ack_deadline[eid] = float(
                    getattr(task, "_ack_deadline_at", time.monotonic() + self.ack_timeout_s)
                )
            else:
                heapq.heappush(self._queue, task)
            self._has_data.set()

    def _commit_claimed_task(self, eid: str, task: SyncTask) -> None:
        with self._lock:
            if self._claimed.get(eid) is task:
                self._claimed.pop(eid, None)
            if self._awaiting.get(eid) is task:
                self._awaiting.pop(eid, None)
            if eid not in self._awaiting and eid not in self._claimed:
                self._ack_deadline.pop(eid, None)
            if any(item is task for item in self._queue):
                self._queue = [item for item in self._queue if item is not task]
                heapq.heapify(self._queue)

    def pending_depth(self) -> int:
        with self._lock:
            return len(self._queue) + len(self._awaiting) + len(self._claimed)

    def start_worker(self) -> None:
        self._stop.clear()
        with self._lock:
            for task in list(self._awaiting.values()):
                heapq.heappush(self._queue, task)
            for task in list(self._claimed.values()):
                heapq.heappush(self._queue, task)
            self._awaiting.clear()
            self._ack_deadline.clear()
            self._claimed.clear()
        self._restore_pending_tasks()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop_worker(self) -> None:
        self._stop.set()
        self._has_data.set()
        if self._thread:
            self._thread.join(timeout=5)

    def _event_id(self, payload: dict[str, Any]) -> str:
        if not isinstance(payload, dict):
            return ""
        direct = payload.get("event_id")
        direct_str = direct.strip() if isinstance(direct, str) else ""
        inner = payload.get("payload")
        inner_raw = inner.get("event_id") if isinstance(inner, dict) else None
        inner_str = inner_raw.strip() if isinstance(inner_raw, str) else ""
        if direct_str and inner_str and direct_str != inner_str:
            return ""
        return direct_str or inner_str

    def _task_identity(self, payload: dict[str, Any]) -> tuple[str | None, int | None]:
        inner = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
        raw_run = inner.get("run_id") if "run_id" in inner else payload.get("run_id")
        raw_wo = inner.get("workorder_id") if "workorder_id" in inner else payload.get("workorder_id")
        run_id = raw_run.strip() if isinstance(raw_run, str) and raw_run.strip() else None
        workorder_id = (
            int(raw_wo)
            if isinstance(raw_wo, int) and not isinstance(raw_wo, bool) and raw_wo > 0
            else None
        )
        return run_id, workorder_id

    def _matches_ack_identity(
        self,
        task_payload: dict[str, Any],
        *,
        ack_run_id: Any,
        ack_workorder_id: Any,
        require_identity: bool,
    ) -> bool:
        expected_run_id, expected_wo_id = self._task_identity(task_payload)
        if require_identity and (expected_run_id is None or expected_wo_id is None):
            return False
        if expected_run_id is not None:
            if not isinstance(ack_run_id, str) or ack_run_id.strip() != expected_run_id:
                return False
        elif ack_run_id is not None:
            return False

        if expected_wo_id is not None:
            if isinstance(ack_workorder_id, bool) or not isinstance(ack_workorder_id, int):
                return False
            if ack_workorder_id != expected_wo_id:
                return False
        elif ack_workorder_id is not None:
            return False

        return True

    def _expire_acks(self) -> None:
        now = time.monotonic()
        expired: list[SyncTask] = []
        with self._lock:
            for event_id, deadline in list(self._ack_deadline.items()):
                if now < deadline:
                    continue
                task = self._awaiting.pop(event_id, None)
                self._ack_deadline.pop(event_id, None)
                if task is not None:
                    expired.append(task)
        for task in expired:
            retries = getattr(task, "_retries", 0) + 1
            if retries >= MAX_SEND_RETRIES:
                self._persist_dead_letter(task, TimeoutError("等待业务 ACK 超时"))
                continue
            task._retries = retries
            logger.warning("业务 ACK 超时 ({}/{})，重新入队", retries, MAX_SEND_RETRIES)
            with self._lock:
                heapq.heappush(self._queue, task)
            self._has_data.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            self._expire_acks()
            task = self._pop_task()
            if task is None:
                self._has_data.wait(timeout=2.0)
                self._has_data.clear()
                continue
            require_ack = bool(task.payload.get("require_ack")) if isinstance(task.payload, dict) else False
            event_id = self._event_id(task.payload) if isinstance(task.payload, dict) else ""
            if require_ack and not event_id:
                self._persist_dead_letter(
                    task,
                    ValueError("require_ack 任务缺少有效或一致的 event_id，拒绝无确认删除"),
                )
                continue
            if require_ack:
                with self._lock:
                    self._awaiting[event_id] = task
                    self._ack_deadline[event_id] = time.monotonic() + self.ack_timeout_s
            try:
                if task.priority == Priority.P3:
                    time.sleep(0.05)
                self._sender(task.payload)
                if require_ack:
                    continue
                if task.store_id is not None and self._dead_letter_store:
                    self._dead_letter_store.delete_sync_task(task.store_id)
            except Exception as e:
                if require_ack:
                    with self._lock:
                        if self._claimed.get(event_id) is task:
                            continue
                        if self._awaiting.get(event_id) is task:
                            self._awaiting.pop(event_id, None)
                            self._ack_deadline.pop(event_id, None)
                        else:
                            # 发送期间已收到合法业务 ACK，不再重复入队或转死信
                            continue
                retries = getattr(task, "_retries", 0) + 1
                if retries >= MAX_SEND_RETRIES:
                    self._persist_dead_letter(task, e)
                    continue
                task._retries = retries
                logger.warning(
                    "补传发送失败 ({}/{}），重新入队: {}",
                    retries,
                    MAX_SEND_RETRIES,
                    e,
                )
                with self._lock:
                    heapq.heappush(self._queue, task)
                self._has_data.set()

    def enqueue_dead_letter_retries(self, store: "SQLiteStore", ids: list[int]) -> int:
        """将死信标记为 pending 后，按记录重新入队到内存补传队列，并标记为 retried。"""
        store.retry_dead_letters(ids)
        rows = store.get_sync_queue_rows_by_ids(ids)
        n = 0
        for row in rows:
            if (row.get("status") or "") != "pending":
                continue
            try:
                payload = json.loads(row["payload"])
            except (json.JSONDecodeError, TypeError) as e:
                logger.warning("死信 payload 解析失败 id={}: {}", row.get("id"), e)
                continue
            self.enqueue(
                Priority(int(row["priority"])),
                payload,
                persist=False,
                store_id=int(row["id"]),
            )
            n += 1
        return n

    def _persist_dead_letter(self, task: SyncTask, err: Exception) -> None:
        """超过重试次数后写入 SQLite 或 JSONL，禁止静默丢弃。"""
        logger.error("补传任务超过最大重试次数，已写入死信队列: {}", err)
        if self._dead_letter_store:
            try:
                if task.store_id is not None:
                    self._dead_letter_store.mark_sync_task_dead_letter(
                        task.store_id,
                        payload=task.payload,
                        last_error=str(err),
                    )
                else:
                    self._dead_letter_store.save_sync_dead_letter(
                        task.priority,
                        task.payload,
                        last_error=str(err),
                        object_path=task.payload.get("local_path"),
                    )
            except Exception as ex:
                logger.critical("死信写入 SQLite 失败: {}", ex)
                try:
                    task_dict = {
                        "priority": task.priority,
                        "seq": task.seq,
                        "payload": task.payload,
                        "error": str(err),
                        "sqlite_error": str(ex),
                        "ts": time.time(),
                    }
                    fallback_path = self._data_dir / "dead_letter_fallback.log"
                    with open(fallback_path, "a", encoding="utf-8") as f:
                        f.write(json.dumps(task_dict, ensure_ascii=False) + "\n")
                except Exception as fb:
                    logger.critical("死信 fallback 日志写入失败: {}", fb)
        if self._dead_letter_jsonl:
            try:
                line = json.dumps(
                    {
                        "priority": task.priority,
                        "payload": task.payload,
                        "error": str(err),
                        "ts": time.time(),
                    },
                    ensure_ascii=False,
                )
                self._dead_letter_jsonl.parent.mkdir(parents=True, exist_ok=True)
                with open(self._dead_letter_jsonl, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
            except Exception as ex:
                logger.critical("死信写入 JSONL 失败: {}", ex)
                try:
                    task_dict = {
                        "priority": task.priority,
                        "seq": task.seq,
                        "payload": task.payload,
                        "error": str(err),
                        "jsonl_error": str(ex),
                        "ts": time.time(),
                    }
                    fallback_path = self._data_dir / "dead_letter_fallback.log"
                    with open(fallback_path, "a", encoding="utf-8") as f:
                        f.write(json.dumps(task_dict, ensure_ascii=False) + "\n")
                except Exception as fb:
                    logger.critical("死信 fallback 日志写入失败: {}", fb)

    def _pop_task(self) -> SyncTask | None:
        with self._lock:
            if not self._queue:
                return None
            return heapq.heappop(self._queue)

    def _restore_pending_tasks(self) -> None:
        if not self._dead_letter_store:
            return
        with self._lock:
            queued_store_ids = {task.store_id for task in self._queue if task.store_id is not None}
        restored = 0
        for row in self._dead_letter_store.list_pending_sync_tasks():
            store_id = int(row["id"])
            if store_id in queued_store_ids:
                continue
            try:
                payload = json.loads(row["payload"])
                priority = Priority(int(row["priority"]))
            except (ValueError, TypeError, json.JSONDecodeError) as exc:
                logger.warning("待补传任务解析失败 id={}: {}", store_id, exc)
                continue
            self.enqueue(priority, payload, persist=False, store_id=store_id)
            restored += 1
        if restored:
            logger.info("已恢复 {} 条未完成补传任务", restored)
