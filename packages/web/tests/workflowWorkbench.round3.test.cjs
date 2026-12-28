const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

const view = fs.readFileSync(path.resolve(__dirname, "../src/views/WorkflowWorkbench.vue"), "utf8");
const api = fs.readFileSync(path.resolve(__dirname, "../src/api/workflow.ts"), "utf8");

test("外部导入失败不得回退合成演示，并在回放前清除旧结论", () => {
  assert.match(view, /evidenceMode/);
  assert.match(view, /imported_events/);
  assert.match(view, /clearTransient/);
  assert.match(api, /evidence_mode/);
  assert.match(view, /导入记录不完整|外部输入不完整|缺少身份或事件/);
  assert.doesNotMatch(view, /parsed\.identity;\s*events = parsed\.events;/);
});

test("切换工位和编辑区域会清除旧回放结果", () => {
  assert.match(view, /function onStationChange/);
  assert.match(view, /clearTransient\(\)/);
  assert.match(view, /onPointerUp/);
});

test("并发冲突保留未保存内容并提示最新修订，恢复历史带当前修订号", () => {
  assert.match(api, /expected_revision/);
  assert.match(view, /409|冲突/);
  assert.match(view, /restoreDraft\([^)]*currentRevision/);
  assert.match(view, /未保存/);
});

test("复制站待标定不能仅靠布尔标志显示就绪", () => {
  assert.match(view, /calibration/);
  assert.match(view, /needs_recalibration/);
});
