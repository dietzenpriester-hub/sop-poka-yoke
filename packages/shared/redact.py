"""敏感值脱敏：摄像头与服务地址中的账号密码不得进入响应体或日志。

RTSP 地址通常形如 ``rtsp://user:pass@192.168.1.20:554/stream1``。这类 URL 一旦
出现在普通用户可见的 API 响应或保留 30 天的日志里，就等于把摄像头凭据分发给了
所有操作员和日志备份接收方，进而可以观看/篡改视频或横向移动。
"""

from __future__ import annotations

from urllib.parse import urlsplit, urlunsplit

MASK = "***"


def redact_url_credentials(url: str) -> str:
    """移除 URL 中的 userinfo，保留协议、主机、端口与路径。

    非 URL 形式的取值（如本地摄像头序号 ``0``）原样返回，便于日志排查。
    """
    raw = (url or "").strip()
    if not raw or "://" not in raw:
        return raw

    try:
        parts = urlsplit(raw)
    except ValueError:
        # 无法解析时宁可整体遮蔽，也不要把潜在凭据透出去。
        return MASK

    if not parts.hostname:
        return raw
    if not parts.username and not parts.password:
        return raw

    netloc = parts.hostname
    if parts.port:
        netloc = f"{netloc}:{parts.port}"
    return urlunsplit((parts.scheme, f"{MASK}@{netloc}", parts.path, parts.query, parts.fragment))


def is_redacted(url: str) -> bool:
    """判断取值是否已是脱敏结果。

    前端编辑表单会回填脱敏地址，若原样提交就会把 ``***`` 写回数据库并弄丢真实凭据，
    因此写入路径必须能识别并忽略这类取值。
    """
    return MASK in (url or "")
