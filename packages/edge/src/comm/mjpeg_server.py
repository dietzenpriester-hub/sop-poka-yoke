"""轻量级 MJPEG HTTP 流服务器 —— 供前端经鉴权代理获取实时视频。

产线画面会暴露人员、工艺与在制品，且长连接本身就是一条资源耗尽路径，
因此本服务默认只监听回环地址，并要求请求携带服务端签发的短时票据。
浏览器的 ``<img>`` 无法附加 Authorization 头，票据因此走查询参数
``?ticket=``（也接受 ``X-Stream-Ticket`` 头），由 ``SOP_EDGE_SECRET`` 签名。
"""

from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn
from urllib.parse import parse_qs, urlsplit

import cv2
import numpy as np
from loguru import logger

from src.protocol import CommandAuthError, verify_ticket


class _ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True

_BOUNDARY = b"--frame"
TICKET_SCOPE = "mjpeg-stream"
DEFAULT_MAX_CLIENTS = 4


class MJPEGServer:
    """在独立线程中运行 MJPEG HTTP 流服务器。

    调用 update_frame() 更新最新帧，通过鉴权的客户端可并发使用
    GET /stream 获取 MJPEG 流，并发数受 max_clients 约束。
    """

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 8766,
        max_fps: int = 10,
        jpeg_quality: int = 70,
        max_dim: int = 640,
        secret: str = "",
        max_clients: int = DEFAULT_MAX_CLIENTS,
        allow_origin: str = "",
    ) -> None:
        self.host = host
        self.port = port
        self.max_fps = max_fps
        self.jpeg_quality = jpeg_quality
        self.max_dim = max_dim
        self.secret = secret
        self.max_clients = max(max_clients, 1)
        self.allow_origin = allow_origin

        self._frame: np.ndarray | None = None
        self._jpeg_buf: bytes = b""
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._encoder_thread: threading.Thread | None = None
        self._frame_ready = threading.Event()
        self._stop = threading.Event()
        self._server: HTTPServer | None = None
        self._client_lock = threading.Lock()
        self._client_count = 0

    def authorize(self, ticket: str) -> bool:
        """校验短时票据。未配置密钥时拒绝所有请求，避免静默开放。"""
        if not self.secret:
            logger.error("MJPEG 未配置签名密钥，已拒绝取流请求")
            return False
        try:
            verify_ticket(self.secret, ticket, TICKET_SCOPE)
        except CommandAuthError as e:
            logger.warning("MJPEG 票据校验失败: {}", e)
            return False
        return True

    def _acquire_client_slot(self) -> bool:
        with self._client_lock:
            if self._client_count >= self.max_clients:
                return False
            self._client_count += 1
            return True

    def _release_client_slot(self) -> None:
        with self._client_lock:
            self._client_count = max(0, self._client_count - 1)

    def update_frame(self, frame: np.ndarray) -> None:
        """只替换待编码的最新帧，不在视觉主线程执行 JPEG 编码。"""
        with self._lock:
            self._frame = frame
        self._frame_ready.set()

    def _encode_frame(self, frame: np.ndarray) -> bytes:
        h, w = frame.shape[:2]
        if max(h, w) > self.max_dim:
            scale = self.max_dim / max(h, w)
            frame = cv2.resize(
                frame, (int(w * scale), int(h * scale)),
                interpolation=cv2.INTER_AREA,
            )
        ok, buf = cv2.imencode(
            ".jpg", frame,
            [cv2.IMWRITE_JPEG_QUALITY, self.jpeg_quality],
        )
        return buf.tobytes() if ok else b""

    def _encode_loop(self) -> None:
        interval = 1.0 / max(self.max_fps, 1)
        while not self._stop.is_set():
            self._frame_ready.wait(timeout=0.5)
            self._frame_ready.clear()
            if self._stop.is_set():
                break
            started = time.monotonic()
            with self._lock:
                frame = self._frame
                self._frame = None
            if frame is not None:
                data = self._encode_frame(frame)
                if data:
                    with self._lock:
                        self._jpeg_buf = data
            remaining = interval - (time.monotonic() - started)
            if remaining > 0:
                self._stop.wait(remaining)

    def get_jpeg(self) -> bytes:
        with self._lock:
            return self._jpeg_buf

    def start(self) -> None:
        self._stop.clear()
        server_ref = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                route = urlsplit(self.path)
                if route.path not in ("/stream", "/snapshot"):
                    self.send_error(404)
                    return
                if not server_ref.authorize(self._ticket(route.query)):
                    self.send_error(401, "Unauthorized")
                    return
                if route.path == "/stream":
                    self._stream()
                else:
                    self._snapshot()

            def _ticket(self, query: str) -> str:
                header = self.headers.get("X-Stream-Ticket", "")
                if header:
                    return header
                return (parse_qs(query).get("ticket") or [""])[0]

            def _cors(self):
                if server_ref.allow_origin:
                    self.send_header("Access-Control-Allow-Origin", server_ref.allow_origin)

            def _snapshot(self):
                data = server_ref.get_jpeg()
                if not data:
                    self.send_error(503, "No frame available")
                    return
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(data)))
                self._cors()
                self.end_headers()
                self.wfile.write(data)

            def _stream(self):
                if not server_ref._acquire_client_slot():
                    self.send_error(503, "Too many stream clients")
                    return
                self.send_response(200)
                self.send_header(
                    "Content-Type",
                    "multipart/x-mixed-replace; boundary=frame",
                )
                self._cors()
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                interval = 1.0 / server_ref.max_fps
                try:
                    while not server_ref._stop.is_set():
                        data = server_ref.get_jpeg()
                        if data:
                            self.wfile.write(_BOUNDARY + b"\r\n")
                            self.wfile.write(b"Content-Type: image/jpeg\r\n")
                            self.wfile.write(
                                f"Content-Length: {len(data)}\r\n\r\n".encode()
                            )
                            self.wfile.write(data)
                            self.wfile.write(b"\r\n")
                            self.wfile.flush()
                        time.sleep(interval)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                finally:
                    server_ref._release_client_slot()

            def log_message(self, format, *args):
                pass

        self._server = _ThreadingHTTPServer((self.host, self.port), Handler)
        self._encoder_thread = threading.Thread(
            target=self._encode_loop,
            daemon=True,
            name="mjpeg-encoder",
        )
        self._encoder_thread.start()
        self._thread = threading.Thread(
            target=self._server.serve_forever, daemon=True,
        )
        self._thread.start()
        logger.info("MJPEG 流服务启动: http://{}:{}/stream", self.host, self.port)

    def stop(self) -> None:
        self._stop.set()
        self._frame_ready.set()
        if self._server:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread:
            self._thread.join(timeout=3)
            self._thread = None
        if self._encoder_thread:
            self._encoder_thread.join(timeout=3)
            self._encoder_thread = None
