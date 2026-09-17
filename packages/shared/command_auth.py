"""边缘控制面消息认证：HMAC 签名、时效校验与重放防护。

MQTT Broker 即使配置了账号与 ACL，也只能证明「连接来自某个账号」，无法证明
「这条 override / reset / start_workorder 由已认证的服务端签发」。凭据一旦泄露或
报文被录制重放，防呆就会被绕过。

因此控制面消息统一用 ``SOP_EDGE_SECRET`` 做 HMAC-SHA256 签名，携带
``command_id`` / ``issued_at`` / ``expires_at``，由边缘端校验签名、时效与 nonce。
同一份密钥也用于签发 MJPEG 短时票据，避免再引入一套密钥分发。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import uuid
from collections import OrderedDict
from collections.abc import Mapping
from typing import Any

SIGNATURE_FIELD = "signature"
DEFAULT_COMMAND_TTL_SECONDS = 30.0
DEFAULT_TICKET_TTL_SECONDS = 300.0
# 允许的时钟超前量：边缘设备与服务端未必走同一 NTP 源。
DEFAULT_CLOCK_SKEW_SECONDS = 5.0
_ENVELOPE_FIELDS = ("command_id", "issued_at", "expires_at")
_TICKET_PARTS = 3


class CommandAuthError(Exception):
    """签名缺失、签名不匹配、已过期或被判定为重放。"""


def _canonical_bytes(payload: Mapping[str, Any]) -> bytes:
    """生成与字段顺序无关的规范化字节串，签名双方必须一致。"""
    body = {key: value for key, value in payload.items() if key != SIGNATURE_FIELD}
    return json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _digest(secret: str, data: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), data, hashlib.sha256).hexdigest()


def sign_command(
    secret: str,
    payload: Mapping[str, Any],
    *,
    ttl_seconds: float = DEFAULT_COMMAND_TTL_SECONDS,
    now: float | None = None,
) -> dict[str, Any]:
    """为控制命令补齐签名信封，返回可直接 publish 的新字典。"""
    if not secret:
        raise CommandAuthError("签名密钥为空，拒绝签发控制命令")
    issued_at = time.time() if now is None else now
    signed: dict[str, Any] = dict(payload)
    signed["command_id"] = str(payload.get("command_id") or uuid.uuid4())
    signed["issued_at"] = round(issued_at, 3)
    signed["expires_at"] = round(issued_at + max(ttl_seconds, 1.0), 3)
    signed[SIGNATURE_FIELD] = _digest(secret, _canonical_bytes(signed))
    return signed


class ReplayGuard:
    """记录已消费的 command_id，在有效期内拒绝重复命令。

    容量上限保证长时间运行不会无界增长；过期条目在每次校验时顺带清理。
    """

    def __init__(self, max_entries: int = 512) -> None:
        self._max_entries = max(max_entries, 1)
        self._seen: OrderedDict[str, float] = OrderedDict()

    def check_and_remember(self, command_id: str, expires_at: float, *, now: float) -> None:
        for known_id, known_expiry in list(self._seen.items()):
            if known_expiry <= now:
                self._seen.pop(known_id, None)
        if command_id in self._seen:
            raise CommandAuthError(f"命令 {command_id} 已执行过，判定为重放")
        self._seen[command_id] = expires_at
        while len(self._seen) > self._max_entries:
            self._seen.popitem(last=False)


def verify_command(
    secret: str,
    payload: Mapping[str, Any],
    *,
    guard: ReplayGuard | None = None,
    clock_skew_seconds: float = DEFAULT_CLOCK_SKEW_SECONDS,
    now: float | None = None,
) -> dict[str, Any]:
    """校验控制命令的签名、时效与 nonce，失败抛出 ``CommandAuthError``。"""
    if not secret:
        raise CommandAuthError("签名密钥为空，拒绝校验控制命令")
    if not isinstance(payload, Mapping):
        raise CommandAuthError("命令格式非法")

    signature = str(payload.get(SIGNATURE_FIELD) or "")
    if not signature:
        raise CommandAuthError("命令缺少签名")
    for field in _ENVELOPE_FIELDS:
        if payload.get(field) in (None, ""):
            raise CommandAuthError(f"命令缺少 {field}")

    expected = _digest(secret, _canonical_bytes(payload))
    if not hmac.compare_digest(expected, signature):
        raise CommandAuthError("命令签名不匹配")

    try:
        issued_at = float(payload["issued_at"])
        expires_at = float(payload["expires_at"])
    except (TypeError, ValueError) as exc:
        raise CommandAuthError("命令时间戳非法") from exc

    current = time.time() if now is None else now
    if expires_at <= current:
        raise CommandAuthError("命令已过期")
    if issued_at > current + clock_skew_seconds:
        raise CommandAuthError("命令签发时间超前，拒绝执行")

    if guard is not None:
        guard.check_and_remember(str(payload["command_id"]), expires_at, now=current)
    return dict(payload)


def issue_ticket(
    secret: str,
    scope: str,
    *,
    ttl_seconds: float = DEFAULT_TICKET_TTL_SECONDS,
    now: float | None = None,
) -> str:
    """签发短时访问票据，用于无法携带 Authorization 头的场景（如 ``<img>`` 取流）。"""
    if not secret:
        raise CommandAuthError("签名密钥为空，拒绝签发票据")
    issued_at = time.time() if now is None else now
    expires_at = int(issued_at + max(ttl_seconds, 1.0))
    nonce = uuid.uuid4().hex[:16]
    signature = _digest(secret, f"{scope}\n{expires_at}\n{nonce}".encode())
    return f"{expires_at}.{nonce}.{signature}"


def verify_ticket(secret: str, ticket: str, scope: str, *, now: float | None = None) -> None:
    """校验短时票据，失败抛出 ``CommandAuthError``。"""
    if not secret:
        raise CommandAuthError("签名密钥为空，拒绝校验票据")
    parts = (ticket or "").split(".")
    if len(parts) != _TICKET_PARTS:
        raise CommandAuthError("票据格式非法")
    raw_expiry, nonce, signature = parts
    try:
        expires_at = int(raw_expiry)
    except ValueError as exc:
        raise CommandAuthError("票据有效期非法") from exc

    expected = _digest(secret, f"{scope}\n{expires_at}\n{nonce}".encode())
    if not hmac.compare_digest(expected, signature):
        raise CommandAuthError("票据签名不匹配")
    if expires_at <= (time.time() if now is None else now):
        raise CommandAuthError("票据已过期")
