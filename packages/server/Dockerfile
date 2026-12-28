# 构建上下文为仓库根目录（见 docker-compose.yml），以便复制 packages/shared
FROM python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

RUN apt-get update && apt-get install -y --no-install-recommends \
    libgl1 libglib2.0-0 ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# 先按锁文件装依赖：pyproject 只有版本下限，直接 pip install 会让每次构建解析出不同版本，
# 测试环境与生产镜像随之漂移。--require-hashes 同时提供供应链完整性校验。
COPY packages/server/pyproject.toml packages/server/requirements.lock ./
RUN pip install --no-cache-dir --require-hashes -r requirements.lock \
    && pip install --no-cache-dir --no-deps -e .

COPY packages/server/src ./src
COPY packages/server/alembic ./alembic
COPY packages/server/alembic.ini ./alembic.ini
# 共享协议包：报警码、MQTT 主题、JSON Schema 的唯一真相源
COPY packages/shared ./shared
# 工位验证与离线脚本复用同一套纯视觉/核对模块，不引入设备驱动。
COPY packages/edge/src/engine/eyewear_*.py packages/edge/src/engine/run_admission.py ./edge/src/engine/
COPY eval/eyewear_9821.json ./eyewear_9821.json

EXPOSE 8000
# --proxy-headers + --forwarded-allow-ips：请求链路为「客户端 → 宿主 Nginx → web 容器 → server」，
# 不解析受信任的 X-Forwarded-For 时所有外部用户都会显示为同一个 web 容器 IP，
# 登录限流会退化成「任意人失败 10 次即锁住全站」，X-Forwarded-Proto 也无法正确识别 HTTPS。
# SOP_FORWARDED_ALLOW_IPS 应设为 web 容器/反代的实际地址，不要用 "*"。
ENV SOP_FORWARDED_ALLOW_IPS=127.0.0.1
CMD ["sh", "-c", "uvicorn src.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips \"$SOP_FORWARDED_ALLOW_IPS\""]
