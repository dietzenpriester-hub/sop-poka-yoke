"""共享协议接入层。

边缘端不再硬编码报警代码字符串，统一从 ``packages/shared`` 消费，
避免 edge 发送的值与 server 入库、web 展示的枚举各说各话。

容器内 ``packages/shared`` 被复制到 ``/app/shared``，可直接 import；
本地开发时回退到 monorepo 的 ``packages/`` 目录。
"""

import sys
from pathlib import Path


def _ensure_shared_importable() -> None:
    try:
        import shared  # noqa: F401

        return
    except ImportError:
        pass

    # src/protocol.py → packages/
    packages_dir = Path(__file__).resolve().parents[2]
    if str(packages_dir) not in sys.path:
        sys.path.insert(0, str(packages_dir))


_ensure_shared_importable()

from shared.alert_codes import AlertCode, normalize_alert_code  # noqa: E402
from shared.command_auth import (  # noqa: E402
    CommandAuthError,
    ReplayGuard,
    verify_command,
    verify_ticket,
)
from shared.redact import redact_url_credentials  # noqa: E402

__all__ = [
    "AlertCode",
    "CommandAuthError",
    "ReplayGuard",
    "normalize_alert_code",
    "redact_url_credentials",
    "verify_command",
    "verify_ticket",
]
