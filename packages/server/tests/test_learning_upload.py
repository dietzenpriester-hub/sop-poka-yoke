"""学习上传的入库、补偿和转码边界，测试不连接真实存储或模型。"""

import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from src.api import learning
from src.services import learning_video

URL = "/api/learning/upload-video?product_model=A1&process_name=验证"
MP4 = b"\x00\x00\x00\x18ftypisom" + b"\0" * 12


@pytest.fixture
def storage(monkeypatch: pytest.MonkeyPatch) -> Mock:
    client = Mock()
    client.bucket_exists.return_value = True
    monkeypatch.setattr(learning, "Minio", Mock(return_value=client))
    monkeypatch.setattr(learning._service, "start_analysis", Mock())
    return client


async def test_upload_creates_dated_task(async_client_admin: AsyncClient, storage: Mock) -> None:
    response = await async_client_admin.post(URL, files={"video": ("preview.mp4", MP4, "video/mp4")})
    assert response.status_code == 200
    task_id = response.json()["task_id"]
    listing = (await async_client_admin.get("/api/learning/tasks")).json()
    assert listing["total"] == 1
    assert listing["items"][0]["created_at"]
    assert listing["items"][0]["task_id"] == task_id
    learning._service.start_analysis.assert_called_once_with(task_id)
    storage.remove_object.assert_not_called()


@pytest.mark.parametrize("cleanup_failed", [False, True])
async def test_commit_failure_cleans_only_new_object(
    async_client_admin: AsyncClient, storage: Mock, monkeypatch: pytest.MonkeyPatch, cleanup_failed: bool,
) -> None:
    monkeypatch.setattr(AsyncSession, "commit", AsyncMock(side_effect=RuntimeError("unknown function: now()")))
    if cleanup_failed:
        storage.remove_object.side_effect = OSError("unavailable")
    response = await async_client_admin.post(URL, files={"video": ("a.mp4", MP4, "video/mp4")})
    assert response.status_code == 500
    assert ("清理异常" if cleanup_failed else "已回收") in response.json()["detail"]
    assert "now()" not in response.text
    bucket, key = storage.put_object.call_args.args[:2]
    storage.remove_object.assert_called_once_with(bucket, key)
    learning._service.start_analysis.assert_not_called()
    assert (await async_client_admin.get("/api/learning/tasks")).json()["total"] == 0


@pytest.mark.parametrize(("mime", "data", "status"), [
    ("text/plain", b"not video", 400),
    ("video/mp4", b"", 400),
    ("video/mp4", b"not an mp4", 422),
    ("video/mp4", MP4 + b"x", 413),
])
async def test_bad_file_rejected_before_storage(
    async_client_admin: AsyncClient, storage: Mock, monkeypatch: pytest.MonkeyPatch, mime: str, data: bytes, status: int,
) -> None:
    monkeypatch.setattr(learning, "MAX_UPLOAD_BYTES", len(MP4))
    response = await async_client_admin.post(URL, files={"video": ("bad.mp4", data, mime)})
    assert response.status_code == status
    storage.put_object.assert_not_called()
    learning._service.start_analysis.assert_not_called()


async def test_failed_write_does_not_create_task(async_client_admin: AsyncClient, storage: Mock) -> None:
    storage.put_object.side_effect = ConnectionError()
    response = await async_client_admin.post(URL, files={"video": ("a.mp4", MP4, "video/mp4")})
    assert response.status_code == 503
    storage.remove_object.assert_not_called()
    learning._service.start_analysis.assert_not_called()
    assert (await async_client_admin.get("/api/learning/tasks")).json()["total"] == 0


@pytest.mark.parametrize(("mime", "threshold", "status"), [
    ("video/quicktime", 1024, 200),
    ("video/mp4", 10, 200),
    ("video/quicktime", 1024, 422),
])
async def test_transcode_before_upload_and_cleanup(
    async_client_admin: AsyncClient, storage: Mock, monkeypatch: pytest.MonkeyPatch,
    mime: str, threshold: int, status: int,
) -> None:
    dirs: list[Path] = []

    def encode(command: list[str], **kwargs: object) -> None:
        source = Path(command[command.index("-i") + 1])
        assert source.read_bytes() == MP4
        dirs.append(source.parent)
        if status == 422:
            raise subprocess.CalledProcessError(1, command)
        Path(command[-1]).write_bytes(b"converted")

    monkeypatch.setattr(learning, "TRANSCODE_BYTES", threshold)
    monkeypatch.setattr(learning_video.subprocess, "run", encode)
    response = await async_client_admin.post(URL, files={"video": ("test.mov", MP4, mime)})
    assert response.status_code == status
    assert len(dirs) == 1 and not dirs[0].exists()
    if status == 200:
        assert storage.put_object.call_args.args[3] == len(b"converted")
        assert storage.put_object.call_args.kwargs["content_type"] == "video/mp4"
    else:
        storage.put_object.assert_not_called()
        learning._service.start_analysis.assert_not_called()
