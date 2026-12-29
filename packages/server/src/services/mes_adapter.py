"""MES 处置回写。未配置地址时不假装发送成功。"""

from __future__ import annotations

from typing import Protocol

import httpx
from loguru import logger


class MesNotConfigured(RuntimeError):
    """现场协议地址未配置，出站记录保持待发送。"""


class MesTransport(Protocol):
    async def post_json(self, url: str, payload: dict) -> int: ...
    async def get_json(self, url: str, params: dict) -> dict: ...


class HttpxMesTransport:
    async def get_json(self, url: str, params: dict) -> dict:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.get(url, params=params)
            response.raise_for_status()
            return response.json()

    async def post_json(self, url: str, payload: dict) -> int:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(url, json=payload)
            response.raise_for_status()
            return response.status_code


class MESAdapter:
    def __init__(self, api_url: str = "", transport: MesTransport | None = None) -> None:
        self.api_url = api_url.strip()
        self.transport = transport or HttpxMesTransport()

    async def _query(self, endpoint: str, params: dict) -> dict:
        if not self.api_url:
            raise MesNotConfigured("MES 未配置")
        if not all(isinstance(x, str) and x.strip() for x in params.values()):
            raise ValueError("MES 查询身份缺失")
        try:
            data = await self.transport.get_json(f"{self.api_url.rstrip('/')}/{endpoint}", params)
        except (httpx.HTTPError, TimeoutError, ValueError) as exc:
            raise RuntimeError("MES 查询不可用") from exc
        if not isinstance(data, dict) or any(data.get(k) != v for k, v in params.items()):
            raise ValueError("MES 响应身份不匹配")
        return data

    async def fetch_workorder_expectations(self, sn: str, station_code: str) -> dict:
        data = await self._query("expectations", dict(sn=sn, station_code=station_code))
        bom, codes = data.get("bom"), data.get("expected_codes")
        if (
            not isinstance(bom, list)
            or not bom
            or not all(
                isinstance(x, dict)
                and isinstance(x.get("part_no"), str)
                and x["part_no"].strip()
                and type(x.get("qty")) is int
                and x["qty"] > 0
                for x in bom
            )
            or not isinstance(codes, dict)
            or not codes
            or not all(isinstance(v, str) and v.strip() for v in codes.values())
        ):
            raise ValueError("MES 预期 BOM 或条码无效")
        return data

    async def fetch_binding_receipt(self, run_id: str, work_order_sn: str) -> dict:
        data = await self._query("binding-receipt", dict(run_id=run_id, work_order_sn=work_order_sn))
        if (
            not isinstance(data.get("binding_id"), str)
            or not data["binding_id"].strip()
            or data.get("result") not in ("SUCCESS", "FAILED")
            or data.get("product") != work_order_sn
        ):
            raise ValueError("MES 绑定回执无效")
        return data

    async def push_workorder_result(self, sn: str, status: str, data: dict) -> bool:
        if not self.api_url:
            raise MesNotConfigured("MES 未配置")
        body = {"sn": sn, "status": status, **data}
        code = await self.transport.post_json(self.api_url, body)
        if type(code) is not int or not 200 <= code < 300:
            raise RuntimeError("MES 未接受处置消息")
        logger.info("已推送 MES: sn={} status={} http={}", sn, status, code)
        return True
