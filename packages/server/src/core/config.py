"""配置管理"""

from functools import lru_cache
from typing import List

from loguru import logger
from pydantic_settings import BaseSettings, SettingsConfigDict

# 开发占位值。生产环境（SOP_ENV=production）检测到这些值会拒绝启动。
DEFAULT_JWT_SECRET = "sop-pokayoke-secret-key-change-in-production"
DEFAULT_EDGE_SECRET = "sop-edge-internal-secret"
DEFAULT_MINIO_ACCESS_KEY = "minioadmin"
DEFAULT_MINIO_SECRET_KEY = "changeme"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SOP_", env_file=".env", extra="ignore")

    APP_NAME: str = "sop-pokayoke-server"
    DATABASE_URL: str = "postgresql+asyncpg://sop_admin:changeme@localhost:5432/sop_pokayoke"
    CORS_ORIGINS: List[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]

    REDIS_URL: str = "redis://localhost:6379/0"
    MQTT_BROKER_HOST: str = "localhost"
    MQTT_BROKER_PORT: int = 1883
    MQTT_TOPIC_PREFIX: str = "sop"
    MQTT_USERNAME: str = ""
    MQTT_PASSWORD: str = ""
    MQTT_TLS: bool = False
    MQTT_TLS_CA: str = ""

    MINIO_ENDPOINT: str = "localhost:9000"
    MINIO_ACCESS_KEY: str = DEFAULT_MINIO_ACCESS_KEY
    MINIO_SECRET_KEY: str = DEFAULT_MINIO_SECRET_KEY
    MINIO_BUCKET_VIDEOS: str = "sop-videos"
    MINIO_SECURE: bool = False

    JWT_SECRET: str = DEFAULT_JWT_SECRET
    JWT_ALGORITHM: str = "HS256"
    JWT_EXPIRE_HOURS: int = 24
    DEV_MODE: bool = False
    EDGE_SECRET: str = DEFAULT_EDGE_SECRET

    # AI 分析配置
    OLLAMA_URL: str = "http://localhost:11434"
    VLM_MODEL: str = "qwen3-vl:8b-instruct"
    VLM_TIMEOUT: float = 300.0
    VLM_NUM_CTX: int = 4096
    YOLO_MODEL: str = "yolo11n.pt"
    YOLO_DEVICE: str = ""  # 空字符串 = 自动选择 (MPS > CPU)
    MAX_KEYFRAMES: int = 30

    def _insecure_defaults(self) -> list[str]:
        """列出仍在使用开发占位值的配置项。"""
        problems: list[str] = []
        if self.JWT_SECRET == DEFAULT_JWT_SECRET:
            problems.append("SOP_JWT_SECRET 仍为默认占位值")
        if ":changeme@" in self.DATABASE_URL:
            problems.append("SOP_DATABASE_URL 中数据库密码仍为占位值 (changeme)")
        if self.MINIO_ACCESS_KEY == DEFAULT_MINIO_ACCESS_KEY and self.MINIO_SECRET_KEY == DEFAULT_MINIO_SECRET_KEY:
            problems.append("SOP_MINIO_ACCESS_KEY / SOP_MINIO_SECRET_KEY 仍为默认占位值")
        if self.EDGE_SECRET == DEFAULT_EDGE_SECRET:
            problems.append("SOP_EDGE_SECRET 仍为默认占位值")
        return problems

    def validate_secrets(self) -> None:
        """校验密钥配置。

        生产环境（``SOP_ENV=production``）下任一占位密钥都会直接终止启动 ——
        密钥缺失比服务不可用危险得多，不能只靠一行 warning 提醒。
        非生产环境保留占位默认值，便于本地开发免配置起跑。
        """
        import os

        is_production = os.environ.get("SOP_ENV", "").lower() == "production"
        problems = self._insecure_defaults()
        if is_production and self.DEV_MODE:
            problems.append("生产环境启用了 SOP_DEV_MODE，dev-token 可绕过认证")

        if not problems:
            return

        if is_production:
            detail = "；".join(problems)
            logger.error("生产环境密钥配置不合格，拒绝启动: {}", detail)
            raise RuntimeError(
                f"生产环境存在不安全的默认配置，请先设置对应环境变量后再启动：{detail}"
            )

        for problem in problems:
            logger.warning("{}（生产环境将拒绝启动）", problem)

    # 兼容旧调用名
    warn_default_secrets = validate_secrets


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
