"""报警代码定义"""

from enum import StrEnum


class AlertCode(StrEnum):
    STEP_SEQUENCE_ERROR = "E001"
    STEP_TIMEOUT = "E002"
    MATERIAL_MISMATCH = "E003"
    COMPLETION_FAIL = "E004"
    STEP_NG = "E005"
    STEP_SKIP = "W001"
    LOW_CONFIDENCE = "W002"
    OVERRIDE_APPLIED = "I001"
    WORKORDER_COMPLETE = "I002"
    # 节拍提示：仅告知作业慢于建议时长，不停线，故归入 INFO 段
    STEP_CYCLE_WARN = "I003"
    SYSTEM_OFFLINE = "C001"
    GPU_OVERHEAT = "C002"
    CAPTURE_INTERLOCK = "C003"
    QUALITY_HOLD = "C004"

    @property
    def description(self) -> str:
        return _DESCRIPTIONS[self]

    @property
    def default_severity(self) -> str:
        prefix = self.value[0]
        return {"E": "ERROR", "W": "WARN", "I": "INFO", "C": "CRITICAL"}.get(
            prefix, "UNKNOWN"
        )


_DESCRIPTIONS: dict[AlertCode, str] = {
    AlertCode.STEP_SEQUENCE_ERROR: "步骤顺序错误",
    AlertCode.STEP_TIMEOUT: "步骤超时未完成",
    AlertCode.MATERIAL_MISMATCH: "物料不匹配",
    AlertCode.COMPLETION_FAIL: "完工检验不通过",
    AlertCode.STEP_NG: "步骤执行不合格",
    AlertCode.STEP_SKIP: "步骤跳步警告",
    AlertCode.LOW_CONFIDENCE: "识别置信度过低",
    AlertCode.OVERRIDE_APPLIED: "人工强制放行",
    AlertCode.WORKORDER_COMPLETE: "工单完成",
    AlertCode.STEP_CYCLE_WARN: "步骤节拍超过建议时长",
    AlertCode.SYSTEM_OFFLINE: "系统离线",
    AlertCode.GPU_OVERHEAT: "GPU 温度过高",
    AlertCode.CAPTURE_INTERLOCK: "采集或模型闭锁，停止自动放行",
    AlertCode.QUALITY_HOLD: "质量保持，未收到执行回执",
}

# 向后兼容
ALERT_DESCRIPTIONS = _DESCRIPTIONS

UNKNOWN_ALERT_CODE = "UNKNOWN"

# 历史遗留写法 → 规范代码。边缘端早期直接发送枚举名，数据库中已有这类存量数据。
_LEGACY_ALIASES: dict[str, AlertCode] = {
    name: member for name, member in AlertCode.__members__.items()
}


def normalize_alert_code(raw: object) -> str:
    """把任意来源的报警代码归一化为规范值。

    同时接受规范代码（``E002``）与历史枚举名（``STEP_TIMEOUT``）；
    无法识别时返回 ``UNKNOWN``，由调用方决定是否告警，避免脏数据直接入库。
    """
    if raw is None:
        return UNKNOWN_ALERT_CODE
    text = str(raw).strip()
    if not text:
        return UNKNOWN_ALERT_CODE
    upper = text.upper()
    try:
        return AlertCode(upper).value
    except ValueError:
        pass
    alias = _LEGACY_ALIASES.get(upper)
    return alias.value if alias is not None else UNKNOWN_ALERT_CODE


def describe_alert_code(code: object) -> str:
    """返回报警代码的中文描述，未知代码回退为原值字符串。"""
    normalized = normalize_alert_code(code)
    if normalized == UNKNOWN_ALERT_CODE:
        return "未知报警类型"
    return AlertCode(normalized).description


def alert_code_catalog() -> list[dict[str, str]]:
    """报警代码全量目录，供服务端下发给前端渲染筛选项。"""
    return [
        {
            "code": member.value,
            "name": member.name,
            "description": member.description,
            "severity": member.default_severity,
        }
        for member in AlertCode
    ]
