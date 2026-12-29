# 通用 SOP 防呆系统第四轮优化报告

2026-12-29 · `cursor/generic-workflow-shadow` · 修改起点 `8cbf30f` · 提交 Codex 复审的工作区版本

## 1. 本轮结论

真实本地视频已通过解码、YOLOX 检测、ByteTrackLite、槽位质量检查、观察事件、StationRuntime、逐件报告和标注包导出。**实片结果是 REVIEW，不是 MATCH。** 这次只有通用模型、测试身份和样例区域，未提供工位料号表、现场标定、同步时钟或同件设备记录。103 条带跟踪号的观察全部是 `identity=unknown`，不能证明物料合格，也不是 103 件产品。

使用合成帧、模拟设备、临时 SQLite 和隔离浏览器验证正反例。工作流只输出 `release_allowed=false`。未接生产 PLC/MES，未创建生产工单、写入 MES 发件箱、下发控制指令或部署。未改原状态机、眼镜专项、治具 strict_shadow、生产联锁和已有测试。开工时的 `packages/web/tsconfig.tsbuildinfo`、`.learnings/`、第二轮文档和第三轮任务书保留；构建前后增量文件 Git 摘要均为 `ea91693344abf966f25dc024c5a2d4b5f5fd3a0b`。

## 2. 实片复现

从仓库根目录运行。原片和模型是本机已有文件，不随代码分发。以下是实际路径；重跑须更换临时文件和输出目录，不覆盖原证据。

```zsh
packages/edge/.venv/bin/python -B scripts/prepare_shadow_check.py \
  --config eval/workflow_demo.v1.json --station DEMO-A \
  --video data/clips/REC_20260817_160537.mp4 \
  --model models/yolo/yolox_tiny.onnx --output /tmp/r4-check.json

packages/edge/.venv/bin/python -B scripts/run_workflow_video.py \
  --config /tmp/r4-check.json --station DEMO-A \
  --video data/clips/REC_20260817_160537.mp4 --output /tmp/r4-verified

packages/edge/.venv/bin/python -B scripts/export_training_pack.py \
  --report /tmp/r4-verified/report.json \
  --video data/clips/REC_20260817_160537.mp4 --output /tmp/r4-pack-verified
```

`prepare_shadow_check.py` 是链路自检工具，沿用样例 ROI，读取首帧尺寸和摘要，使用 `OFFLINE-TEST`、`sample-geometry-only` 和测试检查点，不提供真实工单或动作真值。摘要由本地文件算出，仅用于重放一致性，不证明模型已获工艺批准。

- 原片 1920×1080，25 fps；视频 SHA256 `9a9d40cc180c394cb0937763cf27d0f8f8270db8c86988dc393defe79a292a42`，本次以此作为 `recording_id`。模型 SHA256 `427cc366d34e27ff7a03e2899b5e3671425c262ea2291f88bb942bc1cc70b0f7`，模型输入 416×416。
- `decoded_frames=375`，每 10 帧采一帧并保留尾帧，共 39 个观察事件；原始编号从 0 开始，尾帧 `frame_index=374`、`captured_at=14.96` 秒，`dropped_frames=0`。这是按解码和时间戳估算的结果，不是采集端无丢帧证明。
- `report.json`：`result=REVIEW`，`release_allowed=false`，原因含 `continuity`、`positive_blocked`、`occluded`、`visual_or_device_gap`。时钟未确认的观察逐条关联到原帧，导出 39 张原帧、78 张 ROI。核对原片、报告、导出清单 SHA256 相同，录制编号相同，人工确认标志为 false。
- 已有 `/tmp/r4-verified` 再运行退出 2；直接使用未配运行身份的 `eval/workflow_demo.v1.json`，缺 `.shadow.json` 退出 2。正常执行退出 0 只说明产生旁路输出。

## 3. 分项实现与验证

以下路径以仓库根目录或所列包为基准。专项计数已包含在第 4 节相应全量中，浏览器测试例外。

### T1 模型与槽位识别

修改 `packages/edge/src/engine/model_identity.py`、`src/inference/yolox_onnx.py`、`src/inference/yolo_detector.py`；新增 `src/inference/slot_classifier.py`、`tests/test_station_perception.py`。

配置固定 `path`、`model_sha256`、`model_version`、`labels`、`labels_sha256`，可设置 `identity_threshold`。标签 JSON 使用有序 `class_names` 和按类别名称索引的 `class_to_part_no`；存在标签版本时必须一致。仅显式 `legacy_coco=true` 可在新运行器中省略标签，它不提供工业料号。旧检测器调用保留兼容。槽位模型按 `slot_models[槽位]` 配置，`backend=onnx` 接收 `path/sha256/labels/model_version/threshold`，输入静态 NCHW RGB，输出类别概率；`embedding` 接收 `references`（料号或 `empty` 到标准裁剪图路径），复用 `ActionEmbeddingComparator`。没有参考时只做质量检查，不借用 BOM 断言已装。

实测 3 passed：`test_label_whitelist_and_digest` 白名单命中 P，非映射类、低分均 unknown，分别改模型或标签摘要均拒绝；`test_roi_match_mismatch_and_quality` 正常 present、异料 wrong_part、低相似度 unknown、过暗/显式遮挡 occluded、越界拒绝；`test_slot_onnx_gate` 模拟推理高分识别 P，低分 unknown。实片使用真实通用 ONNX，定制模型接口测试使用受控输出，未测工业模型精度。

### T2 单件视频与实时旁路

新增 `packages/edge/src/engine/workflow_runner.py`、`shadow_worker.py`、`scripts/run_workflow_video.py`、`scripts/prepare_shadow_check.py` 和 `packages/edge/tests/test_shadow_pipeline.py`；修改 `packages/edge/src/engine/workflow_observer.py`、`src/main.py`、`packages/shared/workflow/engine.py`、`events.py`、`identity.py`、`packages/shared/schemas/workflow_event.v1.schema.json`。

一个运行器绑定一次运行。`--config` 可用原 `workflow.v1` 和同名 `.shadow.json` 侧文件，也可在文档外层附 `shadow`（编译前分离）。侧文件包含 `identity`、`recording_id`、`detector`、`slot_models`、`stride`、`checkpoints`（原帧号字符串到检查点 ID）、可选 `time_origin` 及有实际依据的 `clock_sync`。身份必须含 `run_id/attempt_id/workorder_id/work_order_sn/station_code/template_revision`，版本取 `compile_station` 的 `config_revision`。检查点来自显式输入，不把视频结束自动解释为完工。设备时间须在同一时间轴，保留原采集时间和最近采样帧时间；决策级原因另列 `decision_frame_index`。原有报告 `schema_version=workflow.v1`，附 `report_schema=workflow_report.v1`。

实时入口默认关闭。仅在隔离环境显式提供 `SOP_WORKFLOW_SHADOW_CONFIG`、`SOP_WORKFLOW_SHADOW_STATION`；匹配当前工位、运行、工单和 SN 后才接收。原链轨迹只作交叉核对，旁路在独立线程对副本推理；队列 6 项，按帧号记录间断。身份切换、线程异常或达到 `max_samples`（默认 1200）停止本件。实时可选 `source_fps`，无原片不生成虚假视频摘要。实时 HUD 输出为最新摘要，不是持久化录像。单件重新绑定和长时间资源占用需现场验证。

实测 `test_video_frames_and_trace`：正常轨迹从槽外进入，连续三帧后第 3 帧有步骤证据，第 5 帧检查 MATCH；换件第 4 帧 `subject_mismatch` NG；丢帧、暗帧、低分、无同步均 REVIEW。`test_video_same_track_change` 固定同轨迹同件 MATCH、换件 NG。`test_shadow_failure_isolated` 注入推理失败，仅观察线程退出；`test_live_one_run_hud_and_foreign` 异运行不入队、同件可生成预览且不放行；`test_cli_invalid_and_existing_output` 缺标定和目录冲突返回 2。实片见第 2 节。

### T3 设备与 MES

修改 `packages/edge/src/hardware/scanner.py`、`packages/server/src/services/mes_adapter.py`，新增 `packages/edge/src/hardware/device_adapters.py`、`packages/server/tests/test_workflow_field.py`，共用 T2 的引擎、事件协议与测试文件。

扫码保留 `on_scan`，串口样本经 `on_sample` 和 `ScannerEventAdapter` 转成 scan。旁路扫码分别配置 `scanner_source`、`scanner_trusted` 和 `scanner_clock_sync`。文件输入 `--device-events` 为 JSON 数组，每条含 `kind/source_id/captured_at` 及实际设备字段；适配器也能逐行读 JSONL。电批 `fasten` 归一为引擎已有 `device_result`，`tcp_lines` 只读调用方已建立的连接，支持字段名映射。传输事件 ID 与业务回执分开，未提供 `clock_sync=true` 不按已同步处理。`sensor` 仅作称重或 IO 辅证，不替代步骤。MES 查询为可注入 GET `expectations`、`binding-receipt`，校验请求身份、预期 BOM/条码或绑定字段，未改原 POST，不自动连接 MES。

`test_serial_reconnect_partial_and_double_scan` 模拟断线、半包、乱码，得到 product/camera 两条序号 1、2，验证称重缺单位拒绝；`test_local_fastener_stream_mapping` 本地 socket 对验证字段透传和截断行拒绝。`test_fastener_lines_and_engine` 正常、多次重传、乱序到达均 MATCH，错程序 NG，缺周期/回执/同步均 REVIEW。首次联测发现缺前孔证据会派生错序 NG，已区分“证据不足”和“已证实提前操作”。T2、T3 共用的边缘专项共 19 passed。`test_mes_queries_match_and_fail_closed` 模拟正常查询和未配置、超时、缺码、缺绑定号，异常均拒绝，POST 未调用。未测试实体串口、电批、电子秤、光电传感器和真实 MES；未实现完整厂商 OpenProtocol 或 Modbus 驱动。

### T4 底图与标定

修改 `packages/server/src/api/workflow.py`、`src/services/workflow_service.py`、`packages/shared/workflow/schema.py`、`packages/shared/schemas/workflow.v1.schema.json`、`packages/web/src/api/workflow.ts`、`src/views/WorkflowWorkbench.vue`；新增 `e2e/workflow-field.spec.ts`，共用服务端专项。

`calibration-image` 和 `calibrate` 接收 PNG/JPEG 或 MP4 首帧，限制 32 MiB、解码后 1200 万像素。底图摘要指向规范化 PNG。服务端重新解码核对摘要，记录用户、UTC 时间、工位、源、相机、尺寸、几何摘要和版本。返回 `calibration_record` 写入工作台当前文档 `station.calibration`；需点击保存修订才持久化，不自动启用。切站清除底图，换图、换源、换相机或编辑区域使原标定失效。禁止区作为标定几何保存，不改变生产联锁。

`test_image_calibration_and_source_change` 上传、生成、校验 true；换源 false，错误摘要、无效格式、超限拒绝。浏览器 `标定底图、区域和采集源失效` 通过：800×600 测试图框选，回读归一化纵坐标 0.23，生成后 API `ready=true`，切换采集源后 `ready=false`。首次自动化绘制遇到加载遮罩，改为等待画布可交互再拖拽。真实图像的物理位置、角度、遮挡和区域有效性仍需工艺核验。

### T5 只读作业引导

新增 `packages/web/src/views/StationHUD.vue`，修改 `packages/web/src/router/index.ts`、`src/App.vue`，共用 T2 的 `shadow_worker.py`、T4 的前后端 API、服务和测试。

`/station-hud/:stationCode` 独立全屏，认证后读取本站状态。边缘与服务端通过显式配置的 `SOP_WORKFLOW_HUD_DIR` 共享最新 JSON；需可用的同机目录或共享卷，服务端只读，按工位权限过滤。未配置、失联、超过 5 秒或放行字段异常时不显示旧绿灯。页面每秒查询，固定“旁路观察 · 非生产放行”，按结果显示提示，可静音，语音按运行和异常内容去重。

`test_operator_hud_fresh_stale_and_readonly` 新鲜 MATCH、过期 REVIEW，operator 无标定权限（403）。浏览器 `operator 只读引导、三色提示和断流清除` 使用隔离 operator 登录，模拟三种状态核对颜色、提示和唯一静音按钮，撤销模拟后清除旧结果。未验证车间噪声、扬声器、浏览器语音策略和现场跨机延时。

### T6 人工标注包

新增 `scripts/export_training_pack.py`、`packages/edge/tests/test_training_pack.py`。默认选 `NG REVIEW`，`--results MATCH --match-every N` 对所选单件的关键帧按间隔抽取。验证原片 SHA256，按原片帧号解码到 `images/`，保存 `roi/`、`labels/` 空模板、`manifest.json` 和 `blind_manifest_draft.json`。`test_training_pack_pixels_source_and_guard` 1 passed：裁剪图逐像素相等、同源编号不变、错片和已有目录拒绝、MATCH 抽样有效。两份清单均为 `draft`、`human_confirmed=false`、`ground_truth_source=pending_human_review`，分类标签为空。需人工标注、确认原始录制分组并隔离训练/调参/盲测；空标签不能直接当负样本。

## 4. 全量回归与遗留

从仓库根目录使用项目环境执行，服务端测试按 `tests/conftest.py` 使用内存 SQLite，浏览器使用另建临时 SQLite、关闭生产生命周期的本地服务。

```zsh
(cd packages && edge/.venv/bin/python -B -m pytest -p no:cacheprovider -q shared/tests/)
(cd packages/edge && .venv/bin/ruff check --no-cache src/ && .venv/bin/python -B -m pytest -p no:cacheprovider -q tests/)
(cd packages/server && .venv/bin/ruff check --no-cache src/ && .venv/bin/python -B -m pytest -p no:cacheprovider -q tests/)
(cd packages/web && pnpm exec vue-tsc --noEmit --incremental false && pnpm test)
python3 /tmp/sop-r4-web-build.py
git diff --check
```

- 共享 113 passed；边缘 Ruff 通过、411 passed；服务端 Ruff 通过、246 passed；Web 类型检查通过、13 passed。四套共 **783 passed，0 failed，0 skipped**。首次边缘全量 405 通过、6 个主循环联锁用例因模拟环境不提供 `os.getenv` 失败。改回项目的 `os.environ.get` 后整套复跑通过，未调整既有测试。
- 构建辅助脚本把 `packages/web` 复制至临时目录（排除 `node_modules`、`dist`、`*.tsbuildinfo`），链接本地依赖后执行 `pnpm build`，成功，2356 modules transformed，保留 >500 kB 分块告警。该临时脚本不是项目依赖；干净检出可直接在 `packages/web` 执行 `pnpm build`。
- 另跑 `pnpm exec playwright test workflow-field.spec.ts --reporter=list --retries=0`，隔离 Chrome 两项通过，0 跳过，未计入 783。使用 `SOP_TEST_WEB_URL`、`SOP_TEST_BROWSER=chrome`、`SOP_TEST_EDITOR`、`SOP_TEST_OPERATOR`、`SOP_TEST_PASSWORD` 指向临时验证环境。未跑其他历史 E2E。`git diff --check` 通过。
- 单个本地片段只验证传输和取证。没有经人工确认的独立现场样本，不计算误放率、误拦率或节拍达标率。仍需真实定制模型、工位图和标准件、同步设备事件、可信工单预期以及现场资源。关闭旁路环境变量即可停用新增实时观察；不切换生产控制权。

## 5. 返修复验记录（R4-1 ~ R4-6）

复审对抗反例先写成失败测试，再改实现。既有测试未删改。旁路结论继续固定 `release_allowed=false`。

### 复现与修复

- **R4-1** 未配 `slot_models` 时，`classifier_from` 不再构造空参考匹配器。`QualityOnlySlotClassifier` 只做画质/遮挡门控，合格时输出 `no_model`，观察器不覆写检测器 `visible`。已配置分类器且真判 `unknown`/`occluded`/`empty` 时仍按原规则阻断。`test_custom_detector_without_slot_models_matches_and_quality_still_reviews`：定制检测器正常件 `MATCH`，暗帧 `REVIEW`。
- **R4-2** 槽位合法料号改为工艺 `materials` 的 `allowed_slots` 与 `substitutes` 集合，不再用单值 `expected` 覆盖。分类器可接收合法集合；最终 `slot_mismatch` 由引擎裁决。共享用例覆盖共用槽位先 A 后 B、替代料 `A_ALT` 为 `MATCH`，未批准 `BAD_PART` 为 `NG slot_mismatch`。边缘 `test_shared_slot_substitute_and_unapproved_part` 同步通过。
- **R4-3** 实时旁路改为 `ShadowSessionManager` 按工单身份重建单件 runner。HUD 按首帧、节拍和收尾生成，避免每帧全量重放。队列满只累计丢帧并 `REVIEW`，不永久停掉后续工单。`test_shadow_session_two_runs_and_isolated_failure`：连续两件不同 `run_id` 互不串数据，单件异常后下一件仍能启动。
- **R4-4** 引擎读取 `station.forbidden_zones`。已确认目标进入禁止区默认 `NG`，可用 `forbidden_zone_policy=REVIEW` 改为待复核，记录 `zone_id`、`frame_index`，提示含“禁止区”。正常路径不进入禁止区仍 `MATCH`。
- **R4-5** 称重拒绝 `NaN`/`Inf` 和空白单位。`ONNXSlotClassifier` 按 NCHW 读取动态 batch，支持 `apply_softmax`；非概率输出记警告并回 `unknown`。
- **R4-6** `blind_manifest_draft.json` 改为 `reference_blind.v1` 草稿骨架，保留 `manifest_role=draft`、`human_confirmed=false`、`ground_truth_source=pending_human_review`。`eval_reference_blind.py --check` 识别为待人工补全草稿。工作台加载底图且已有合法槽位时，勾选“已核对底图区域”即可提交标定；换图/换源/换相机仍使旧标定失效。

### 回归证据

```zsh
(cd packages && edge/.venv/bin/python -B -m pytest -p no:cacheprovider -q shared/tests/)
(cd packages/edge && .venv/bin/ruff check --no-cache src/ && .venv/bin/python -B -m pytest -p no:cacheprovider -q tests/)
(cd packages/server && .venv/bin/ruff check --no-cache src/ && .venv/bin/python -B -m pytest -p no:cacheprovider -q tests/)
(cd packages/web && pnpm exec vue-tsc --noEmit --incremental false && pnpm test)
python3 /tmp/sop-r4-web-build.py
git diff --check
```

- 共享 115 passed；边缘 Ruff 通过、417 passed；服务端 Ruff 通过、246 passed；Web 类型检查通过、14 passed。四套共 **792 passed，0 failed，0 skipped**。
- 隔离前端构建成功，2356 modules transformed，仍有 >500 kB 分块告警。`git diff --check` 通过。
- 隔离 Chrome 复跑 `workflow-field.spec.ts` 两项通过。另用同一隔离环境验证：加载底图后未勾选不能标定，勾选“已核对底图区域”后标定成功，换采集源后旧标定消失。
- 未连接真实 PLC/MES，未下发工单或放行。草稿清单仍待人工补全，不能当作现场盲测结论。
