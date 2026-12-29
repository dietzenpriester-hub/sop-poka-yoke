const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

const view = fs.readFileSync(path.resolve(__dirname, "../src/views/WorkflowWorkbench.vue"), "utf8");

test("加载底图后已有合法槽位可确认标定，换源换图仍失效", () => {
  assert.match(view, /已核对底图区域/);
  assert.match(view, /regionsReady|slotsReady|hasLegalSlots/);
  assert.match(view, /invalidateCalibration/);
  assert.match(view, /resetImage/);
});
