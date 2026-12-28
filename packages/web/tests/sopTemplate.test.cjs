const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const test = require("node:test");
const ts = require("typescript");

const source = fs.readFileSync(path.join(__dirname, "../src/utils/sopTemplate.ts"), "utf8");
const compiled = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText;
const context = { exports: {}, crypto: require("node:crypto") };
vm.runInNewContext(compiled, context);
const { normalizeStep, serializeStep, normalizeReleasePolicy } = context.exports;
const plain = (value) => JSON.parse(JSON.stringify(value));

test("修改步骤名称保留学习证据和未知扩展字段，排除界面临时字段", () => {
  const original = {
    name: "原名称", ok_criteria: "完全到位", ng_criteria: "未到位",
    visual_fingerprint: { version: "1.1", sequence_descriptors: [[1], [2]] },
    reference_clip: { start_sec: 1, end_sec: 2 },
    reference_frame_url: "reference.jpg", reference_image_path: "frame.jpg",
    future_sensor_evidence: { torque: 1.2 },
  };
  const edited = normalizeStep(original);
  edited.name = "新名称";
  const payload = plain(serializeStep(edited));
  assert.equal(payload.name, "新名称");
  for (const [key, value] of Object.entries(original)) {
    if (key !== "name") assert.deepEqual(payload[key], value);
  }
  for (const key of ["clientKey", "source_roi_text", "target_roi_text"]) {
    assert.equal(key in payload, false);
  }
  assert.equal(original.name, "原名称");
});

test("旧模板策略缺失时保持必检，只有明确关闭才不适用", () => {
  assert.deepEqual(plain(normalizeReleasePolicy()), {
    material_check_required: true, required_bom_items: [], completion_check_required: true,
  });
  assert.deepEqual(plain(normalizeReleasePolicy({
    material_check_required: false, completion_check_required: false,
    required_bom_items: [" A ", "A", "", "B"],
  })), {
    material_check_required: false, required_bom_items: [], completion_check_required: false,
  });
});
