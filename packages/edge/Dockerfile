# 构建上下文为仓库根目录，以便复制 packages/shared：
#   docker build -f packages/edge/Dockerfile -t sop-edge .
FROM nvcr.io/nvidia/l4t-pytorch:r36.2.0-pth2.1-py3

WORKDIR /app
COPY packages/edge/pyproject.toml ./
COPY packages/edge/src ./src
COPY packages/edge/configs ./configs
COPY packages/edge/third_party_licenses ./third_party_licenses
# 共享协议包：报警码、MQTT 主题、JSON Schema 的唯一真相源
COPY packages/shared ./shared
RUN pip install --no-cache-dir -e .

ENV PYTHONPATH=/app
CMD ["python", "-m", "src.main"]
