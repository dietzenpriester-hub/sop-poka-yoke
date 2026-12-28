"""边缘进程内指标，同时给本地 /metrics 和心跳转发使用。"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


@dataclass
class EdgeMetrics:
    frame_age_seconds: float = 0.0
    inference_ms: float = 0.0
    stale_results_dropped: int = 0
    sync_queue_depth: int = 0
    interlock_locked: int = 0
    interlock_reasons: list[str] = field(default_factory=list)

    def snapshot(self) -> dict:
        return {
            "frame_age_seconds": round(self.frame_age_seconds, 4),
            "inference_ms": round(self.inference_ms, 2),
            "stale_results_dropped": self.stale_results_dropped,
            "sync_queue_depth": self.sync_queue_depth,
            "interlock_locked": self.interlock_locked,
            "interlock_reasons": list(self.interlock_reasons),
        }

    def render(self) -> str:
        snap = self.snapshot()
        lines = [
            "# HELP sop_edge_frame_age_seconds 最近一帧相对采集时刻的年龄",
            "# TYPE sop_edge_frame_age_seconds gauge",
            f"sop_edge_frame_age_seconds {snap['frame_age_seconds']}",
            "# HELP sop_edge_inference_ms 最近一次推理耗时",
            "# TYPE sop_edge_inference_ms gauge",
            f"sop_edge_inference_ms {snap['inference_ms']}",
            "# HELP sop_edge_stale_results_dropped 丢弃的过期推理结果",
            "# TYPE sop_edge_stale_results_dropped counter",
            f"sop_edge_stale_results_dropped {snap['stale_results_dropped']}",
            "# HELP sop_edge_sync_queue_depth 待业务确认的补传深度",
            "# TYPE sop_edge_sync_queue_depth gauge",
            f"sop_edge_sync_queue_depth {snap['sync_queue_depth']}",
            "# HELP sop_edge_interlock_locked 采集或模型闭锁",
            "# TYPE sop_edge_interlock_locked gauge",
            f"sop_edge_interlock_locked {snap['interlock_locked']}",
            "",
        ]
        return "\n".join(lines)


def start_metrics_server(metrics: EdgeMetrics, host: str = "127.0.0.1", port: int = 9108) -> ThreadingHTTPServer:
    """只监听本机，供工位侧 Prometheus 或人工 curl 抓取。"""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.path.split("?", 1)[0] != "/metrics":
                self.send_response(404)
                self.end_headers()
                return
            body = metrics.render().encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt: str, *args) -> None:
            return

    server = ThreadingHTTPServer((host, port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True, name="edge-metrics").start()
    return server
