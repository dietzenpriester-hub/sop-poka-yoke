const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

test("工作台保存修订走更新接口，并区分合成演示与外部事件", () => {
  const view = fs.readFileSync(path.resolve(__dirname, "../src/views/WorkflowWorkbench.vue"), "utf8");
  const api = fs.readFileSync(path.resolve(__dirname, "../src/api/workflow.ts"), "utf8");
  assert.match(api, /updateDraft/);
  assert.match(api, /restoreDraft/);
  assert.match(view, /workflowApi.updateDraft/);
  assert.match(view, /合成演示/);
  assert.match(view, /外部观察事件/);
  assert.match(view, /needs_recalibration/);
  assert.match(view, /clearTransient/);
  assert.match(view, /syncStationSelection/);
});
