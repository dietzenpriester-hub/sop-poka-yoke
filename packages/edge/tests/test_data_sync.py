"""数据同步 / MinIO 上传安全名单元测试（不连真实服务）"""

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
