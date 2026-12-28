# 生产 MQTT 与试点环境检查清单

试点环境不要使用允许匿名连接的开发版 Broker。切换前逐项确认：

1. `.env` 设置 `MOSQUITTO_CONF=./deploy/mosquitto.prod.conf`，不要依赖 Compose 的开发配置默认值。
2. 生产 Broker 保持 `allow_anonymous false`，并使用密码文件、ACL 和 8883 TLS。ACL 至少包含步骤业务 ACK、物料检查和完工检查主题，模板见 `deploy/mosquitto.acl.example`。
3. 设置独立的 `SOP_EDGE_SECRET`、`SOP_JWT_SECRET`、`SOP_MINIO_ACCESS_KEY`、`SOP_MINIO_SECRET_KEY`，不要使用仓库里的占位值。
4. 边缘端设置 `SOP_MQTT_TLS=1` 和 `SOP_MQTT_TLS_CA`。服务端设置 `SOP_ENV=production`。
5. 需要登录限流跨进程生效时设置 `SOP_LOGIN_RATE_LIMIT_BACKEND=redis`。
6. 扫码启工、相机标定和 PLC 质量回执分别由 `SOP_REQUIRE_SCAN`、`SOP_REQUIRE_CALIBRATION`、`SOP_PLC_REQUIRED` 打开。未接通 PLC 时不要把它当成质量允许。
7. 参考对齐只有在 `scripts/eval_release_baseline.py` 给出 `passed: true` 后，才把结果文件路径配到 `SOP_EVAL_BASELINE_PATH`。否则 active 会留在 shadow。
8. Prometheus 除了服务端 `/metrics`，还要抓取 `/metrics/edge`，确认帧龄、补传深度和闭锁能看到。

对应环境变量：

```bash
MOSQUITTO_CONF=./deploy/mosquitto.prod.conf
SOP_ENV=production
SOP_EDGE_SECRET=
SOP_JWT_SECRET=
SOP_MINIO_ACCESS_KEY=
SOP_MINIO_SECRET_KEY=
SOP_MQTT_TLS=1
SOP_MQTT_TLS_CA=
SOP_MES_API_URL=
SOP_LOGIN_RATE_LIMIT_BACKEND=redis
SOP_REQUIRE_SCAN=1
SOP_REQUIRE_CALIBRATION=0
SOP_PLC_REQUIRED=0
SOP_PLC_HOST=
SOP_EVAL_BASELINE_PATH=
SOP_METRICS_ENABLE=1
SOP_METRICS_HOST=127.0.0.1
SOP_METRICS_PORT=9108
```
