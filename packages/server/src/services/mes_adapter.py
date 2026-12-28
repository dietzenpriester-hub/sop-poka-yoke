"""MES 处置回写。未配置地址时不假装发送成功。"""

from __future__ import annotations

from typing import Protocol

import httpx
from loguru import logger


class MesNotConfigured(RuntimeError):
    """现场协议地址未配置，出站记录保持待发送。"""


class MesTransport(Protocol):
    async def post_json(self, url: str, payload: dict) -> int: ...


class HttpxMesTransport:
    async def post_json(self, url: str, payload: dict) -> int:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(url, json=payload)
            response.raise_for_status()
            return response.status_code


class MESAdapter:
    def __init__(self, api_url: str = "", transport: MesTransport | None = None) -> None:
        self.api_url = api_url.strip()
        self.transport = transport or HttpxMesTransport()

    async def push_workorder_result(self, sn: str, status: str, data: dict) -> bool:
        if not self.api_url:
            raise MesNotConfigured("MES 未配置")
        body = {"sn": sn, "status": status, **data}
        code = await self.transport.post_json(self.api_url, body)
        if type(code) is not int or not 200 <= code < 300:
            raise RuntimeError("MES 未接受处置消息")
        logger.info("已推送 MES: sn={} status={} http={}", sn, status, code)
        return True
