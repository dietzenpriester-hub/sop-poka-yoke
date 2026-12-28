# 通用 SOP 防呆系统第三轮整改报告（阶段一 R23–R36）

**交给 Codex 复审**　项目 `sop-poka-yoke`　·　分支 `cursor/generic-workflow-shadow`  
**整改基线**　`d51c7bc` 加第二轮尚未提交的工作区变更　·　**范围**　阶段一 R23–R36　·　**运行方式**　旁路，`release_allowed=false`  
**日期**　2026-12-28

本报告对应 [第三轮整改任务书与开发计划](通用SOP防呆系统第三轮整改任务书与开发计划-Cursor.md)。14 项已按“先复现、再修复、补独立自动化测试、保留正常对照”完成。阶段二真实视觉接入、阶段三免开发建站未开始。未部署、未改生产库、未连接现场设备、未发送控制指令、未创建生产工单、未写 MES 发件箱。

---

## 1. 结论

第三轮关键误判已用同一反例复验：同跟踪号换件不能 MATCH，重复帧和隔帧不能累计稳定在位，同一时刻先后不再受设备名影响，读码角色冲突和缺业务回执不能通过，锁付错序为 NG 且证据对应实际孔位，缺工具周期或回执号为 REVIEW，结束后失败回执不改写原判定，复核比较身份/尝试/实例/规则版本，外部输入不完整返回错误，复制站与原站隔离，仅改布尔标志不能就绪。所有入口继续禁止放行。

| 编号 | 修复前 | 修复后及正常对照 | 判定 |
|---|---|---|---|
| R23 同跟踪号换件 | X→X→Y 仍 MATCH | X→X→X MATCH；X→X→Y NG `subject_mismatch` | 通过 |
| R24 重复/隔帧累计 | triple、interrupted 均 MATCH | 两者均 NG；连续三帧对照 MATCH | 通过 |
| R25 同时刻受设备名影响 | a-scanner REVIEW，z-scanner MATCH | 两名均为 REVIEW `sequence_ambiguous`；正常扫码 MATCH | 通过 |
| R26 读码/绑定缺证 | two-products、conflict、no-id 均 MATCH | REVIEW / NG / REVIEW；正常 MATCH | 通过 |
| R27 锁付错序 | H2→H1→H3 MATCH，H2 证据指向 H3 | NG `sequence_violation`；证据孔位 `[('H1','H1'),('H3','H3')]` | 通过 |
| R28 缺回执号/周期 | MATCH | REVIEW `receipt_missing`；正常锁付 MATCH | 通过 |
| R29 结束后改写 | 原 MATCH 被改成 REVIEW | 保持 MATCH，单列 `post_end` | 通过 |
| R30 复核漏字段 | 无身份/改 attempt/改 instance 仍 `matched=true` | 三者均为 false，并给出差异路径 | 通过 |
| R31 外部输入回退演示 | events-only、identity-only 均为 synthetic_demo MATCH | HTTP 422 / CLI 退出码 2 | 通过 |
| R32 终检遮挡 | NG，含 missing | REVIEW `occluded`；可见缺料对照仍 NG | 通过 |
| R33 正常重传误报缺序 | REVIEW | 重传 MATCH；真正缺孔仍 REVIEW | 通过 |
| R34 并发覆盖 | 两会话都写成 r2，历史只剩初版 | 仅一方成功，冲突方 409，成功版本保留 | 通过 |
| R35 复制站拖垮原站 | 原站编译失败 | 原站可编译回放 MATCH，复制站单独未就绪 | 通过 |
| R36 布尔标志冒充标定 | 无标定记录仍 ready=true | ready=false；同站有效标定对照可通过软件校验 | 通过 |

软件回归、合成演示和隔离工作台操作已跑。PostgreSQL 并发、历史录像、独立现场盲测、实物设备和业务验收均未做。

---

## 2. 变更基线、文件与兼容策略

- 分支仍为 `cursor/generic-workflow-shadow`，HEAD 仍是 `d51c7bc`。本次整改未提交。
- 开工前未提交内容已保留：第二轮共享/服务端/前端改动、`identity.py`、第二轮测试、`packages/web/tsconfig.tsbuildinfo`、`.learnings/`、审查计划与第二轮报告。只检出 `d51c7bc` 无法还原本轮基线。
- 通用内核按产品身份、帧、时序、回执和标定证据判定。`DEMO-A` / `FIX-1` / `CELL-9` 只出现在样例配置和测试里，判定代码不按站号、料号或视频文件名分支。
- 本轮继续离线旁路。报告强制 `release_allowed=false`。workflow.v1 仍不能创建生产工单。

**本轮新增**

- `packages/shared/tests/test_workflow_round3.py`
- `packages/server/tests/test_workflow_round3.py`
- `packages/edge/tests/test_workflow_round3.py`
- `packages/web/tests/workflowWorkbench.round3.test.cjs`
- `docs/通用SOP防呆系统第三轮整改报告-Cursor.md`

**本轮修改（叠在第二轮未提交差异之上）**

- 共享：`engine.py`、`events.py`、`devices.py`、`schema.py`、`teach.py`、`demo.py`、两份 JSON Schema
- 边缘：`workflow_observer.py`（只保留可信 `product_id`，不从 `track_id` 推断产品 SN）
- 服务端：`workflow.py`、`workflow_service.py`；既有草稿修订测试改为带 `expected_revision`
- 前端：`workflow.ts`、`WorkflowWorkbench.vue`
- 入口：`scripts/replay_workflow.py` 增加 `--mode`，外部输入不完整退出码 2
- 既有测试正常对照：`test_workflow_devices.py`、`test_workflow_engine_rules.py`、`test_workflow_replay.py`

**未改**

- 旧 SOP 模板启用、眼镜专项 `eyewear_ai112`、治具 `strict_shadow`、生产工单创建拦截、MQTT 控制签名、PLC 放行链路。
- 阶段二真实录像解码、阶段三免开发建站。

**兼容**

- 旧事件若缺产品身份、回执号、工具周期或版本，给出 REVIEW / NG，不升为 MATCH。
- 合成样例在生成时写入完整测试身份、版本、回执号和工具周期。
- 草稿未就绪仍可保存，但不能标就绪。复制站在重新绑定采集源和同站标定前保持缺口。
- 第二轮已通过路径保留回归：三入口旧版本拒绝、双码顺序、分阶段检查点、两站镜像布局、正常治具流程。

---

## 3. 分项证据

下列“修复前”来自本轮开工时按任务书第 7 节脚本跑出的输出。“修复后”来自当前工作区同一输入。R23–R29、R32、R33 另在直接回放、编译回放、多工位运行和服务端回放四个入口交叉核对，业务结果一致，且 `release_allowed=false`。CLI 对完整外部输入回放 MATCH，对不完整输入退出码 2。

### R23 产品身份与跟踪号分离

修复前：

```text
R23 swap=False MATCH
['X', 'X', 'X']
R23 swap=True MATCH
['X', 'X', 'Y']
```

修复后：

```text
R23 swap=False MATCH []
['X', 'X', 'X']
R23 swap=True NG ['subject_mismatch', ...]
['X', 'X']
```

- 异常：同一 `track_id=42`，前两步产品 X，下料变为 Y。本件 NG，`unload` 未通过，冲突保留前后产品号。
- 正常：X→X→X MATCH。换跟踪号且无独立同件证明为 REVIEW。左右同料号独立附件仍可 MATCH。
- 边缘观察转换保留可信 `product_id`，缺省不把跟踪号写成产品 SN。
- 测试：`test_r23_same_track_product_swap_is_ng_and_same_product_matches`、`test_r23_new_track_without_continuity_proof_is_review`、`test_r23_independent_same_part_attachments_still_match`、`test_observer_keeps_trusted_product_id_and_ignores_track_as_product`

### R24 稳定帧按独立有效帧计数

修复前：`R24 triple MATCH`，`R24 interrupted MATCH`。  
修复后：`R24 triple NG`，`R24 interrupted NG`；包装正常对照 MATCH。

- 单帧重复三条、只在第 15/17/19 帧出现，都不能完成 `load_b`。
- 连续三帧有效观察可完成。同一证据换事件 ID 重发不重复计数。两个独立实例同时在位仍可分别确认。
- 测试：`test_r24_duplicate_or_interrupted_frames_cannot_satisfy_stable_presence`、`test_r24_resent_evidence_and_two_instances_do_not_double_count`

### R25 同一时刻先后不依赖设备名

修复前：`tie a-scanner REVIEW`，`tie z-scanner MATCH`。  
修复后：两者均为 REVIEW `sequence_ambiguous`。正常 `scan-1` MATCH。明确错序仍为 NG。

- 测试：`test_r25_same_timestamp_scan_and_checkpoint_is_review_regardless_of_device_name`、`test_r25_explicit_wrong_order_is_ng_and_parallel_scans_match`

### R26 读码角色与绑定回执

修复前：`two-products`、`conflict`、`no-id` 均为 MATCH。  
修复后：

```text
two-products scan-1 REVIEW ['scan_role_mismatch', 'receipt_early']
conflict scan-1 NG ['receipt_conflict']
no-id scan-1 REVIEW ['receipt_missing']
normal scan-1 MATCH []
```

- 绑定必须有业务流水号，别名字段冲突立即 NG。缺唯一回执不得 MATCH。
- 测试：`test_r26_role_conflict_receipt_and_missing_binding_cannot_match`、`test_r26_camera_expected_only_in_code_specs_and_single_code_path`

### R27 锁付顺序与证据孔位

修复前：`tool reversed MATCH`，步骤孔位与事件孔位 `[('H1','H1'),('H2','H3'),('H3','H3')]`。  
修复后：`tool reversed NG ['sequence_violation', ...]`，证据孔位 `[('H1','H1'),('H3','H3')]`。正常 H1→H2→H3 MATCH。网络乱序按采集时间，不按到达顺序。

- 测试：`test_r27_proven_early_fasten_is_ng_and_evidence_matches_hole`、`test_r27_network_reorder_uses_capture_time_not_arrival`

### R28 锁付回执不得借用事件编号

修复前：`tool missing MATCH`。  
修复后：`tool missing REVIEW ['receipt_missing', ...]`。正常带 `receipt_id` 与 `tool_cycle` 的锁付 MATCH。错程序为 NG。

- 测试：`test_r28_missing_cycle_or_receipt_is_review_wrong_program_is_ng`

### R29 结束后冻结原判定

修复前：结束后追加失败绑定，原 MATCH 变成 REVIEW。  
修复后：`late scan-1 MATCH`，`frozen True`，并记录 `post_end`。迟到成功不能把原 NG 改成 MATCH。

- 测试：`test_r29_post_end_failure_keeps_original_match_and_records_risk`、`test_r29_late_success_cannot_clear_original_ng`

### R30 独立复核比较身份与证据

修复前：`no-identity`、`attempt`、`instance` 均为 `matched=true`。  
修复后：

```text
R30 control True []
R30 no-identity False ['identity', 'identity.run_id', ...]
R30 attempt False ['identity.attempt_id']
R30 instance False ['steps.load_a.evidence.instance_id']
R30 event False ['steps.load_a.evidence.instance_id']
```

- 测试：`test_r30_review_requires_identity_attempt_instance_and_rule_version`、`test_r30_server_review_uses_replayed_snapshot_and_flags_identity_gaps`

### R31 外部输入不得回退合成演示

修复前：`events-only`、`identity-only` 均为 `synthetic_demo MATCH`。  
修复后：

```text
R31 demo synthetic_demo MATCH
R31 events-only HTTPException 422 外部输入不完整: identity 必须是非空对象
R31 identity-only HTTPException 422 外部输入不完整: events 必须是数组
```

- CLI：`--mode imported_events` 且 `{"events":[]}` 退出码 2；完整 identity+events 回放 MATCH，`release_allowed=False`。
- 隔离工作台：切换“外部观察事件”后旧 MATCH 消失；粘贴 `{"events":[]}` 提示“外部输入不完整：缺少身份或事件”，页面不再显示旁路 MATCH。
- 测试：`test_r31_incomplete_external_import_is_rejected`、`test_r31_legacy_partial_payload_without_mode_is_not_treated_as_demo`

### R32 遮挡与可见缺料分开

修复前：`R32 occluded NG`。  
修复后：`R32 occluded REVIEW ['occluded', ...]`。物料可见但缺失仍为 NG。

- 测试：`test_r32_occluded_final_check_is_review_visible_missing_is_ng`

### R33 同一回执重传只计一次

修复前：`tool retry REVIEW`。  
修复后：`tool retry MATCH`。真正缺孔或同一回执结果冲突仍不得 MATCH。

- 测试：`test_r33_same_receipt_retry_counts_once_and_true_gap_still_reviews`

### R34 草稿乐观修订

修复前：两个会话都写成 `draft-r2`，历史只剩 `demo-1`。  
修复后：

```text
R34 draft-r2 alpha
R34 conflict beta DraftConflictError draft-r2
R34 当前 draft-r2 alpha
R34 历史 ['demo-1']
```

- HTTP 冲突返回 409，并带当前修订号。恢复历史必须带当前 `expected_revision`。
- 隔离工作台：先保存 `draft-r1`，另一请求写成 `draft-r2` 后，页面再保存提示“保存冲突，服务器当前修订 draft-r2。未保存内容已保留”。重新打开草稿后，按当前修订把 `draft-r1` 恢复为 `draft-r3`，历史保留 `draft-r1`、`draft-r2`。
- 测试：`test_r34_concurrent_draft_update_keeps_one_winner`、`test_r34_conflict_http_returns_409_and_restore_needs_current_revision`
- 上述并发在内存 SQLite 和隔离临时 SQLite 上验证。PostgreSQL 行级并发未跑。

### R35 复制站不阻断原站

修复前：`R35 original blocked ['station_profiles[2].source', 'station_profiles[2].needs_recalibration']`。  
修复后：`R35 original ready`。原站 DEMO-A 在复制后仍可编译回放 MATCH。复制站缺采集源和标定，单独未就绪。

- 隔离工作台：复制后页面提示须重新标定；校验列出采集源、待标定和标定记录缺口。切回原站 DEMO-A 回放仍为 MATCH，放行否。
- 测试：`test_r35_copy_station_does_not_block_original_compile_or_replay`、`test_r35_r36_validate_export_and_copy_keep_original_ready`

### R36 标定必须有同站证据

修复前：新增采集源并把 `needs_recalibration=false` 后 `ready True`。  
修复后：`R36 ready False`。复用他站标定记录仍不就绪。同站、同采集源、同相机、区域一致的标定记录可通过软件校验；再切换采集源后重新失效。

- 测试：`test_r36_boolean_flag_cannot_ready_copied_vision_station`

---

## 4. 回归命令与计数

本轮在当前工作区重新执行。服务端测试使用 `packages/server/tests/conftest.py` 的内存 SQLite，未连接生产库。

| 命令 | 结果 |
|---|---|
| `packages` 下 `pytest shared/tests/` | 113 passed |
| `packages/shared/tests/test_workflow_round3.py` | 19 passed |
| `packages/edge` 下 `ruff check src/` 与 `pytest tests/` | 通过，388 passed |
| `packages/edge/tests/test_workflow_round3.py` | 1 passed |
| `packages/server` 下 `ruff check src/` 与 `pytest tests/` | 通过，243 passed |
| `packages/server/tests/test_workflow_round3.py` | 6 passed |
| `packages/web` 下 `vue-tsc --noEmit`、`pnpm test`、`pnpm build` | 类型检查通过，13 passed，构建成功 |
| CLI demo / fixture | DEMO-A、DEMO-B、FIX-1 均为 MATCH，`release_allowed=False` |
| CLI 不完整外部输入 / 缺失配置 | 退出码 2 |
| `git diff --check` | 通过 |

相对第二轮报告：共享 94 → 113，边缘 387 → 388，服务端 237 → 243，Web 9 → 13。新增主要来自第三轮专项测试。专项与全量分开计数，没有把同一用例加两次。

构建仍提示部分 chunk 超过 500 kB，与本次工作台改动无直接关系。`pnpm build` 更新了本地 `dist/`，该目录未纳入本次交付清单。

前端自动化测试仍是源码契约检查。任务书要求的外部导入失败、切换工位、编辑区域、并发冲突和恢复历史，已在隔离页面 `127.0.0.1:15176` 实际操作核对：DEMO-A/B 合成回放 MATCH 且放行否；切换工位和拖动画布区域后旧结果清除；复制站显示待标定且不能就绪。

---

## 5. 双工位、版本与无生产副作用

- DEMO-A 与 DEMO-B 使用同一工艺、对调槽位布局。各自合成回放 MATCH。
- 工作台页头写明只做旁路配置与回放。回放卡片显示“放行 否”，来源为合成演示或外部观察事件。
- 未创建生产工单，未写正式检验、放行、MES 发件箱或 PLC。
- 页面验证使用临时 SQLite 与本地账号，未连接现场库。

---

## 6. 验证分层与未完成项

| 层级 | 状态 |
|---|---|
| 软件回归 | 已跑共享、边缘、服务端、前端类型检查、单测和构建 |
| 合成演示 | CLI、四入口交叉回放与工作台对 DEMO-A/B、FIX-1 正常件 MATCH，旁路不放行 |
| 隔离页面操作 | 已核对照导入失败、切站、改区域、复制站、冲突保存和恢复历史 |
| PostgreSQL 并发 | 未跑。本机 Docker 与 `psql` 不可用 |
| 历史录像 | 未跑 |
| 独立现场盲测 | 未跑 |
| 实物设备 | 未连接 |
| 业务验收 | 未做 |

仍需工艺确认、样本、设备或授权的事项：

- 阶段二 V01–V05：真实视频解码、跟踪、证据转换，以及与眼镜专项并排输出
- 阶段三：工艺人员独立建站、示范视频导入、真实画面标定
- 现场误放 / 误拦率、节拍和时延门槛
- 真实相机下的同件关联、短遮挡恢复
- 锁付扭矩、角度阈值，须由工艺给出，本次未填默认值
- 生产放行、控制权切换、部署
- PostgreSQL 上的并发修订与迁移回退

回退方式：本轮改动均未提交，可用工作区还原回到第二轮未提交状态；不要只回退到 `d51c7bc`，否则会丢掉第二轮差异。配置升级后，缺回执号、工具周期或标定记录的旧草稿会显示缺口，不能标就绪。

请 Codex 按 R23–R36 复审：同一反例是否仍失败，正常对照是否仍可通过，跨入口是否一致，以及旁路是否始终 `release_allowed=false`。
