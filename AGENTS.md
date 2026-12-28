# SOP 防呆项目约定

## 开始工作

从仓库根目录确认任务涉及的包和已有改动。保留未提交内容，区分本次修改与原有差异。按需读 `CLAUDE.md` 的架构概览和下列模块资料。若文档与代码不一致，核对当前实现、测试与需求，说明差异。文档里的性能数字不能直接当作验收阈值。

| 涉及范围 | 优先核对的资料 |
| --- | --- |
| `packages/edge/` 视频采集、推理、状态机、设备控制 | `.cursor/rules/python-backend.mdc`，推理模块另看 `.cursor/rules/ai-inference.mdc` |
| `packages/server/` API、数据与集成 | `.cursor/rules/python-backend.mdc` |
| `packages/web/` 管理端 | `.cursor/rules/vue-frontend.mdc` |
| `packages/shared/` 共享协议 | 同时核对协议定义、发送方、接收方和兼容性测试 |
| Docker 与 `deploy/` | `.cursor/rules/docker-deploy.mdc`，区分本地开发与生产配置 |

## 变更与验证

- 先写清预期行为、异常路径和验收证据。修改缺陷时尽量先复现，再针对受影响范围运行回归。只读或方案任务遵守当次范围。
- 保留边缘端离线自治。涉及 PLC、MQTT、ACK、断连恢复或放行逻辑时，核对超时、重复、乱序、重启和异常保持等相关场景。避免将未知状态解释为通过。保持现有鉴权和联锁。
- 默认采用隔离环境、模拟输入或离线回放。真实设备操作、下发控制指令、修改线上参数和部署须获得相应范围的明确确认。
- 以 `.github/workflows/ci.yml` 和各包当前依赖为准。在对应包目录使用项目环境，先跑相关测试，再按影响扩展。服务端先确认连接的是隔离测试库。

| 工作目录 | 常用验证入口 |
| --- | --- |
| `packages/` | `pytest shared/tests/ -q` |
| `packages/edge/`、`packages/server/` | `ruff check src/` 和 `pytest tests/ -q` |
| `packages/web/` | `pnpm exec vue-tsc --noEmit`、`pnpm test`，涉及构建时运行 `pnpm build` |

## 识别与盲测

涉及参考对齐或现场盲测时，先读 `docs/独立现场盲测采集与复现说明-2026-11-20.md`、`scripts/eval_reference_blind.py` 和 `packages/edge/tests/test_reference_blind_eval.py`。按当前版本核对参考与盲测的原始录制分组、样本独立性、时间轴、SOP 版本和人工真值。历史报警不能直接当真值。

记录样本来源、分母、失败和未覆盖场景。区分清单检查、模拟测试、历史回放、独立现场盲测和实际设备验证。示例清单或离线结果不能证明现场误放率。候选算法保持旁路观察，切换控制链路和生产放行分别确认。
