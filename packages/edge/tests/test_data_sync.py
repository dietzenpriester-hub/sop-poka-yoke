"""数据同步 / MinIO 上传安全名单元测试（不连真实服务）"""

import json
import time
from unittest.mock import MagicMock, patch

import pytest

from src.comm.data_sync import MinIOUploader, OfflineDataSync, Priority
from src.storage.sqlite_store import SQLiteStore


@pytest.fixture
def mock_minio_env(monkeypatch, tmp_path):
    """提供 MinIO 凭证与假本地文件，避免真实连接。"""
    monkeypatch.setenv("SOP_MINIO_ACCESS_KEY", "test-ak")
    monkeypatch.setenv("SOP_MINIO_SECRET_KEY", "test-sk")
    f = tmp_path / "clip.mp4"
    f.write_bytes(b"fake")
    return f


@patch("src.comm.data_sync.Minio")
def test_path_traversal_rejected(mock_minio_cls, mock_minio_env):
    """object_name 含 .. 或以 / 开头时拒绝上传。"""
    mock_client = MagicMock()
    mock_client.bucket_exists.return_value = True
    mock_minio_cls.return_value = mock_client
    up = MinIOUploader(endpoint="localhost:9000", bucket="b", secure=False)
    with pytest.raises(ValueError, match="不安全"):
        up.upload_file(str(mock_minio_env), object_name="../etc/passwd")
    with pytest.raises(ValueError, match="不安全"):
        up.upload_file(str(mock_minio_env), object_name="/abs/path")


@patch("src.comm.data_sync.Minio")
def test_valid_object_name(mock_minio_cls, mock_minio_env):
    """合法对象名通过校验并调用 fput_object。"""
    mock_client = MagicMock()
    mock_client.bucket_exists.return_value = True
    mock_minio_cls.return_value = mock_client
    up = MinIOUploader(endpoint="localhost:9000", bucket="my-bucket", secure=False)
    url = up.upload_file(str(mock_minio_env), object_name="safe/prefix/clip.mp4")
    assert url == "my-bucket/safe/prefix/clip.mp4"
    mock_client.fput_object.assert_called_once()
    call_kw = mock_client.fput_object.call_args
    assert call_kw[0][1] == "safe/prefix/clip.mp4"


def test_sync_task_is_persisted_before_background_send(tmp_path):
    store = SQLiteStore(str(tmp_path / "edge.db"))
    sync = OfflineDataSync(lambda payload: None, dead_letter_store=store)

    sync.enqueue(Priority.P0, {"type": "step_event", "event_id": "evt-1"})

    pending = store.list_pending_sync_tasks()
    assert len(pending) == 1
    assert pending[0]["status"] == "pending"
    store.close()


def test_pending_task_is_restored_and_deleted_after_success(tmp_path):
    store = SQLiteStore(str(tmp_path / "edge.db"))
    store.save_sync_task(0, {"type": "step_event", "event_id": "evt-2"})
    sent = []
    sync = OfflineDataSync(sent.append, dead_letter_store=store)

    sync.start_worker()
    deadline = time.monotonic() + 1.0
    while not sent and time.monotonic() < deadline:
        time.sleep(0.01)
    sync.stop_worker()

    assert sent == [{"type": "step_event", "event_id": "evt-2"}]
    assert store.list_pending_sync_tasks() == []
    store.close()


def test_business_ack_keeps_task_until_server_receives_it(tmp_path):
    store = SQLiteStore(str(tmp_path / "edge.db"))
    sent = []
    sync = OfflineDataSync(sent.append, dead_letter_store=store)
    sync.ack_timeout_s = 30
    sync.start_worker()
    sync.enqueue(
        Priority.P0,
        {"type": "step_event", "event_id": "evt-ack", "require_ack": True, "payload": {"event_id": "evt-ack"}},
    )
    deadline = time.monotonic() + 1.0
    while not sent and time.monotonic() < deadline:
        time.sleep(0.01)
    assert store.list_pending_sync_tasks()
    assert sync.acknowledge("evt-ack") is True
    assert store.list_pending_sync_tasks() == []
    sync.stop_worker()
    store.close()


def test_failed_persisted_task_moves_to_dead_letter(tmp_path):
    store = SQLiteStore(str(tmp_path / "edge.db"))

    def always_fail(payload):
        raise ConnectionError("offline")

    sync = OfflineDataSync(always_fail, dead_letter_store=store)
    sync.start_worker()
    sync.enqueue(Priority.P0, {"type": "step_event", "event_id": "evt-fail"})
    deadline = time.monotonic() + 1.0
    while store.count_dead_letters() == 0 and time.monotonic() < deadline:
        time.sleep(0.01)
    sync.stop_worker()

    rows = store.list_dead_letters()
    assert len(rows) == 1
    assert rows[0]["status"] == "dead_letter"
    assert store.list_pending_sync_tasks() == []
    store.close()


def test_inline_synchronous_ack_inside_sender_succeeds(tmp_path):
    """_sender 执行期间同步到达的业务 ACK 必须能命中已预先登记的 _awaiting。"""
    store = SQLiteStore(str(tmp_path / "edge.db"))
    ack_results: list[bool] = []
    sync_ref: list[OfflineDataSync] = []

    def sender_with_inline_ack(payload):
        ack_results.append(
            sync_ref[0].acknowledge(
                {
                    "event_id": payload["event_id"],
                    "received": True,
                    "run_id": payload["payload"]["run_id"],
                    "workorder_id": payload["payload"]["workorder_id"],
                },
                require_identity=True,
            )
        )

    sync = OfflineDataSync(sender_with_inline_ack, dead_letter_store=store)
    sync_ref.append(sync)
    sync.start_worker()
    sync.enqueue(
        Priority.P0,
        {
            "type": "step_event",
            "event_id": "evt-inline",
            "require_ack": True,
            "payload": {
                "event_id": "evt-inline",
                "run_id": "run-inline-1",
                "workorder_id": 101,
            },
        },
    )
    deadline = time.monotonic() + 1.0
    while not ack_results and time.monotonic() < deadline:
        time.sleep(0.01)
    sync.stop_worker()

    assert ack_results == [True]
    assert sync.pending_depth() == 0
    assert store.list_pending_sync_tasks() == []
    store.close()


def test_require_ack_without_valid_event_id_is_isolated_not_deleted(tmp_path):
    """require_ack=True 但缺少有效 event_id 时，禁止走成功删除分支，必须转入死信隔离。"""
    store = SQLiteStore(str(tmp_path / "edge.db"))
    sent = []
    sync = OfflineDataSync(sent.append, dead_letter_store=store)
    sync.start_worker()
    sync.enqueue(
        Priority.P0,
        {
            "type": "step_event",
            "require_ack": True,
            "payload": {"step_index": 0},
        },
    )
    deadline = time.monotonic() + 1.0
    while store.count_dead_letters() == 0 and time.monotonic() < deadline:
        time.sleep(0.01)
    sync.stop_worker()

    assert sent == []
    assert store.list_pending_sync_tasks() == []
    dead = store.list_dead_letters()
    assert len(dead) == 1
    assert dead[0]["status"] == "dead_letter"
    isolated = json.loads(dead[0]["payload"])
    assert "event_id" in isolated["_last_sync_error"]
    store.close()


def test_production_ack_verifies_strict_received_and_run_identity(tmp_path):
    """生产 ACK 回调只接受 received is True 且匹配待确认 payload 的 event_id/run_id/workorder_id。"""
    from src.main import _handle_step_ack

    store = SQLiteStore(str(tmp_path / "edge.db"))
    sent = []
    sync = OfflineDataSync(sent.append, dead_letter_store=store)
    sync.ack_timeout_s = 30.0
    sync.start_worker()
    sync.enqueue(
        Priority.P0,
        {
            "type": "step_event",
            "event_id": "evt-ident-1",
            "require_ack": True,
            "payload": {
                "event_id": "evt-ident-1",
                "run_id": "run-expected-1",
                "workorder_id": 42,
            },
        },
    )
    deadline = time.monotonic() + 1.0
    while not sent and time.monotonic() < deadline:
        time.sleep(0.01)

    # 非布尔 truthy 的 received 必须拒绝
    assert _handle_step_ack(
        sync,
        {"event_id": "evt-ident-1", "received": 1, "run_id": "run-expected-1", "workorder_id": 42},
    ) is False
    assert _handle_step_ack(
        sync,
        {"event_id": "evt-ident-1", "received": "true", "run_id": "run-expected-1", "workorder_id": 42},
    ) is False
    # 缺失或不匹配 run_id / workorder_id 必须拒绝且保留待确认任务
    assert _handle_step_ack(
        sync,
        {"event_id": "evt-ident-1", "received": True, "run_id": "run-wrong", "workorder_id": 42},
    ) is False
    assert _handle_step_ack(
        sync,
        {"event_id": "evt-ident-1", "received": True, "run_id": "run-expected-1", "workorder_id": 99},
    ) is False
    assert _handle_step_ack(
        sync,
        {"event_id": "evt-ident-1", "received": True},
    ) is False
    assert len(store.list_pending_sync_tasks()) == 1

    # 匹配真实运行身份与 received is True 后才确认删除
    assert _handle_step_ack(
        sync,
        {"event_id": "evt-ident-1", "received": True, "run_id": "run-expected-1", "workorder_id": 42},
    ) is True
    assert store.list_pending_sync_tasks() == []

    # 重复 ACK 安全返回 False
    assert _handle_step_ack(
        sync,
        {"event_id": "evt-ident-1", "received": True, "run_id": "run-expected-1", "workorder_id": 42},
    ) is False

    sync.stop_worker()
    store.close()


def test_sender_failure_cleans_awaiting_and_retries_until_ack(tmp_path):
    """_sender 抛异常时可靠清理 _awaiting 并重试，重启恢复不丢未确认数据。"""
    store = SQLiteStore(str(tmp_path / "edge.db"))
    attempts = 0

    def flaky_sender(payload):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ConnectionError("first send failed")

    sync = OfflineDataSync(flaky_sender, dead_letter_store=store)
    sync.ack_timeout_s = 30.0
    sync.start_worker()
    sync.enqueue(
        Priority.P0,
        {
            "type": "step_event",
            "event_id": "evt-flaky",
            "require_ack": True,
            "payload": {
                "event_id": "evt-flaky",
                "run_id": "run-flaky",
                "workorder_id": 7,
            },
        },
    )
    deadline = time.monotonic() + 1.5
    while attempts < 2 and time.monotonic() < deadline:
        time.sleep(0.01)

    assert attempts >= 2
    assert len(store.list_pending_sync_tasks()) == 1
    assert sync.acknowledge(
        {"event_id": "evt-flaky", "received": True, "run_id": "run-flaky", "workorder_id": 7},
        require_identity=True,
    ) is True
    assert store.list_pending_sync_tasks() == []
    sync.stop_worker()
    store.close()


def test_ack_sqlite_failure_keeps_task_visible_until_retry_succeeds(tmp_path):
    """本地删除失败时不能丢任务；存储恢复后同一合法 ACK 可以完成，且不误删其他任务。"""
    store = SQLiteStore(str(tmp_path / "edge.db"))
    sync = OfflineDataSync(lambda payload: None, dead_letter_store=store)
    sync.enqueue(Priority.P0, {"type": "step_event", "event_id": "evt-a", "require_ack": True})
    sync.enqueue(Priority.P0, {"type": "step_event", "event_id": "evt-b", "require_ack": True})
    ids = {}
    for row in store.list_pending_sync_tasks():
        ids[json.loads(row["payload"])["event_id"]] = int(row["id"])
    real_delete = store.delete_sync_task

    def fail_only_a(task_id: int) -> bool:
        if task_id == ids["evt-a"]:
            raise OSError("disk full")
        return real_delete(task_id)

    store.delete_sync_task = fail_only_a  # type: ignore[method-assign]
    assert sync.acknowledge("evt-a") is False
    assert sync.acknowledge("evt-b") is True
    assert sync.pending_depth() == 1
    remaining = store.list_pending_sync_tasks()
    assert [json.loads(row["payload"])["event_id"] for row in remaining] == ["evt-a"]

    store.delete_sync_task = real_delete  # type: ignore[method-assign]
    assert sync.acknowledge("evt-a") is True
    assert sync.acknowledge("evt-a") is False
    assert sync.pending_depth() == 0
    assert store.list_pending_sync_tasks() == []
    store.close()
