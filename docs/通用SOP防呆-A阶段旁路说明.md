# 通用 SOP 防呆｜A 阶段旁路说明

2026-12-28 · 本地工作区 · 基点 `d8eefd0` 加开工前未提交改动

本阶段交付通用规则内核、`workflow.v1` 协议和双工位离线演示。新引擎默认旁路观察，`release_allowed=false`。未连接生产相机、PLC、MES，未改生产参数，未部署。

## 已复现的旧路径问题

- 服务端 `SOPStepSchema` 会保留 `step_id`、`depends_on`、`slot_id`、`required_qty`。
- 边缘旧状态机按 `StepDefinition` 白名单加载，上述字段被静默丢弃。
- 旧物料窗口只核对类别是否在场：必查 `A` 时，连续 15 次输入 `[A]`、`[A,B]`、`[A,A]` 都返回 OK。

旧模板继续走原路径。新模板不得降级到旧状态机。

## 运行入口

在仓库根目录执行：

```zsh
packages/edge/.venv/bin/python -B scripts/replay_workflow.py --all-demo
packages/edge/.venv/bin/python -B -m pytest -p no:cacheprovider -q packages/shared/tests/test_workflow_schema.py packages/shared/tests/test_workflow_replay.py
```

样例配置见 `eval/workflow_demo.v1.json`。两个工位共用 `demo_pack`，只交换 S1/S2 左右区域。合成轨迹由观察事件生成，不直接写入步骤结论。报告标明 `simulated_detector=true`。

## 换工位需要改什么

| 内容 | DEMO-A | DEMO-B |
| --- | --- | --- |
| 工艺 | 同一 `demo_pack` / `demo-1` | 同一工艺 |
| S1 | 画面左侧 | 画面右侧 |
| S2 | 画面右侧 | 画面左侧 |
| 程序 | 同一内核 | 同一内核 |

把 A 站左右轨迹原样重放到 B 站会因物料与槽位错配得到 NG；按 B 站 A 右 B 左重做得到 MATCH。

## 边界

- 合成数据和模拟检测器不能证明现场误放率。
- 生产工单创建和旧状态机启动会拒绝 `workflow.v1`。
- 旧 15 次物料窗口继续服务旧模板。
- 真实相机识别、现场盲测和设备挡停仍未验证。
