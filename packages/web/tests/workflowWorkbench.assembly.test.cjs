const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

const view = fs.readFileSync(path.resolve(__dirname, "../src/views/WorkflowWorkbench.vue"), "utf8");
const api = fs.readFileSync(path.resolve(__dirname, "../src/api/workflow.ts"), "utf8");

test("工作台支持组装包装预设、载体层级与新能力表单", () => {
  assert.match(view, /通用精密组装骨架/);
  assert.match(view, /多层多SKU包装骨架/);
  assert.match(view, /carrier/);
  assert.match(view, /ArUco 基准码跟随|包装盒外框跟随|固定治具/);
  assert.match(view, /layers/);
  assert.match(view, /variant_schema/);
  assert.match(view, /state_change/);
  assert.match(view, /ocr_verify/);
  assert.match(view, /weigh/);
  assert.match(view, /\$param/);
  assert.match(view, /invalidateCalibration/);
  assert.match(view, /formatParam/);
  assert.match(api, /variant_params|presets/);
});

test("UF-07 固定治具清理 carrier，料号从 variant_schema 下拉绑定", () => {
  assert.match(view, /delete station\.carrier/);
  assert.match(view, /carrierBoxMode(?:\.value)? = false/);
  assert.doesNotMatch(view, /\$param: 'adapter_pn'/);
  assert.match(view, /variant_schema/);
  assert.match(view, /variantParamNames|Object\.keys\(.*variant_schema/);
  assert.match(view, /el-select[\s\S]*\$param/);
});
