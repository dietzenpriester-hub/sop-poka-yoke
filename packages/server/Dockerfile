# 构建上下文为仓库根目录（见 docker-compose.yml），以便复制 packages/shared
FROM python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

RUN apt-get update && apt-get install -y --no-install-recommends \
    libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

COPY packages/server/pyproject.toml ./
RUN pip install --no-cache-dir -e ".[prod]"

COPY packages/server/src ./src
COPY packages/server/alembic ./alembic
COPY packages/server/alembic.ini ./alembic.ini
# 共享协议包：报警码、MQTT 主题、JSON Schema 的唯一真相源
COPY packages/shared ./shared

EXPOSE 8000
CMD ["uvicorn", "src.main:app", "--host", "0.0.0.0", "--port", "8000"]
