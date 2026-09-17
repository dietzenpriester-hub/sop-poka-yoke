from datetime import datetime

from pydantic import BaseModel, Field, field_serializer

from src.core.protocol import redact_url_credentials


class StationCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    line_id: str = ""
    edge_device_id: str = ""
    rtsp_url: str = ""
    description: str = ""


class StationUpdate(BaseModel):
    name: str | None = None
    line_id: str | None = None
    edge_device_id: str | None = None
    rtsp_url: str | None = None
    description: str | None = None


class StationResponse(BaseModel):
    id: int
    name: str
    line_id: str
    edge_device_id: str
    rtsp_url: str
    description: str
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}

    @field_serializer("rtsp_url")
    def _mask_rtsp_credentials(self, value: str) -> str:
        """响应中一律去掉 RTSP userinfo。

        工位列表与详情对所有登录用户开放，而 RTSP URL 常带摄像头账号密码。
        管理员改地址时直接填新值即可，无需先看到旧凭据。
        """
        return redact_url_credentials(value)
