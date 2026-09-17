"""共享协议接入层。

服务端不再自行定义报警代码，统一从 ``packages/shared`` 消费，
使 shared 包成为 edge / server / web 三端唯一的协议真相源。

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

    # src/core/protocol.py → packages/
    packages_dir = Path(__file__).resolve().parents[3]
    if str(packages_dir) not in sys.path:
        sys.path.insert(0, str(packages_dir))


_ensure_shared_importable()

from shared.alert_codes import (  # noqa: E402
    UNKNOWN_ALERT_CODE,
    AlertCode,
    alert_code_catalog,
    describe_alert_code,
    normalize_alert_code,
)
from shared.command_auth import (  # noqa: E402
    CommandAuthError,
    issue_ticket,
    sign_command,
)
from shared.redact import is_redacted, redact_url_credentials  # noqa: E402

__all__ = [
    "UNKNOWN_ALERT_CODE",
    "AlertCode",
    "CommandAuthError",
    "alert_code_catalog",
    "describe_alert_code",
    "is_redacted",
    "issue_ticket",
    "normalize_alert_code",
    "redact_url_credentials",
    "sign_command",
]
