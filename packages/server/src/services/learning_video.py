"""标准学习专用的本地转码和存储，不修改用户原片。"""

import errno
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import BinaryIO

from fastapi import HTTPException
from minio import Minio
from minio.error import S3Error

BUCKET = "sop-learning"
MAX_UPLOAD_BYTES = 5 * 1024**3
TRANSCODE_BYTES = 100 * 1024**2


def _transcode(source: Path, output: Path) -> None:
    # 先降帧，再等比例限制横、竖屏的长短边。保留时间轴，去除音轨和定位元数据。
    filters = (
        "fps=30,scale=w='min(iw,if(gte(iw,ih),1920,1080))':"
        "h='min(ih,if(gte(iw,ih),1080,1920))':force_original_aspect_ratio=decrease:force_divisible_by=2"
    )
    command = [
        "ffmpeg", "-nostdin", "-v", "error", "-xerror", "-protocol_whitelist", "file",
        "-format_whitelist", "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi",
        "-i", str(source), "-map", "0:v:0", "-an", "-map_metadata", "-1",
        "-vf", filters, "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(output),
    ]
    try:
        subprocess.run(command, check=True, timeout=1800, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except FileNotFoundError as exc:
        raise HTTPException(503, "服务端未安装 FFmpeg，请先使用不超过 100 MB 的 MP4 视频") from exc
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(504, "视频转码超过 30 分钟，请缩短视频后重试") from exc
    except subprocess.CalledProcessError as exc:
        raise HTTPException(422, "视频转码失败，请检查文件完整性或改用 H.264 MP4 视频") from exc
    if not output.is_file() or not 0 < output.stat().st_size <= MAX_UPLOAD_BYTES:
        raise HTTPException(422, "转码未生成可用视频，请检查原片或缩短时长")


def store_video(client: Minio, key: str, stream: BinaryIO, transcode: bool) -> None:
    """在工作线程中使用已落盘的上传流，普通 MP4 不额外复制一份临时文件。"""
    size = stream.seek(0, 2)
    stream.seek(0)
    if not size:
        raise HTTPException(400, "视频文件为空，请重新选择")
    if size > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "视频不能超过 5 GB，请缩短视频后重试")
    if not transcode and size <= TRANSCODE_BYTES:
        # 直存路径不经过解码器，至少核验 MP4 文件头，不只依赖浏览器的 MIME。
        header = stream.read(12)
        stream.seek(0)
        if len(header) < 12 or header[4:8] != b"ftyp":
            raise HTTPException(422, "无法识别 MP4 文件头，请检查视频文件")
    try:
        if not client.bucket_exists(BUCKET):
            try:
                client.make_bucket(BUCKET)
            except S3Error as exc:
                if exc.code != "BucketAlreadyOwnedByYou":
                    raise
        if not transcode and size <= TRANSCODE_BYTES:
            client.put_object(BUCKET, key, stream, size, content_type="video/mp4")
            return
        with tempfile.TemporaryDirectory(prefix="sop-learning-") as work:
            source, output = Path(work) / "original", Path(work) / "analysis.mp4"
            with source.open("wb") as target:
                shutil.copyfileobj(stream, target, length=1024 * 1024)
            _transcode(source, output)
            with output.open("rb") as encoded:
                client.put_object(BUCKET, key, encoded, output.stat().st_size, content_type="video/mp4")
    except HTTPException:
        raise
    except S3Error as exc:
        raise HTTPException(503, f"视频存储失败：{exc.code}，请检查存储服务权限") from exc
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            raise HTTPException(507, "服务端视频临时空间不足") from exc
        raise HTTPException(503, "视频文件读写失败，请检查存储服务和临时目录") from exc
    except Exception as exc:
        raise HTTPException(503, "视频存储服务不可用，请检查 MinIO 连接") from exc
