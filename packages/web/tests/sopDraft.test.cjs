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
const {
  isUnpublishedDraft,
  isHistoricalOrDisabled,
  collectPublishBlockers,
  serializeStep,
  normalizeStep,
} = context.exports;
const plain = (value) => JSON.parse(JSON.stringify(value));

test("试点编辑保留冻结清单与成品图，拒绝可选步骤，历史模板不补试点字段", () => {
  const original = {
    material_check_required: true, required_bom_items: ["cup"], completion_check_required: true,
    pilot: { mode: "strict_shadow", reference_b64: "image", items: ["在位"] },
  };
  const saved = context.exports.normalizeReleasePolicy(original);
  assert.deepEqual(plain(saved), original);
  saved.pilot.items.push("治具空");
  assert.equal(original.pilot.items.length, 1);
  assert.equal("pilot" in context.exports.normalizeReleasePolicy(), false);
  assert.equal(collectPublishBlockers({
    release_policy: saved, steps: [{ name: "甲" }, { name: "乙" }, { name: "丙", is_optional: true }],
  }).length, 1);
});

test("草稿与停用或历史版本按版本号和启用状态区分", () => {
  assert.equal(isUnpublishedDraft({ version: "draft", is_active: false }), true);
  assert.equal(isUnpublishedDraft({ version: "draft-r2", is_active: false }), true);
  assert.equal(isUnpublishedDraft({ version: "draft", is_active: true }), false);
  assert.equal(isUnpublishedDraft({ version: "draft-pub", is_active: false }), false);
  assert.equal(isHistoricalOrDisabled({ version: "1.0", is_active: false }), true);
  assert.equal(isHistoricalOrDisabled({ version: "draft-old", is_active: false }), true);
  assert.equal(isHistoricalOrDisabled({ version: "draft", is_active: false }), false);
});

test("启用前拦截缺失策略、空 BOM、全可选步骤和未复核步骤", () => {
  assert.deepEqual(plain(collectPublishBlockers({
    steps: [{ name: "检查" }],
    release_policy: null,
  })), ["启用前必须明确物料核对与完工检查是否适用"]);

  assert.deepEqual(plain(collectPublishBlockers({
    steps: [{ name: "检查", is_optional: false }],
    release_policy: {
      material_check_required: true,
      required_bom_items: [],
      completion_check_required: true,
    },
  })), ["物料检查适用时必须配置必查 BOM 项目"]);

  assert.deepEqual(plain(collectPublishBlockers({
    steps: [{ name: "可跳过", is_optional: true }],
    release_policy: {
      material_check_required: false,
      required_bom_items: [],
      completion_check_required: true,
    },
  })), ["SOP 至少需要一个必做步骤"]);

  assert.deepEqual(plain(collectPublishBlockers({
    steps: [{ name: "待复核", review_status: "pending" }],
    release_policy: {
      material_check_required: true,
      required_bom_items: ["BOM-001"],
      completion_check_required: true,
    },
  })), ["存在未完成人工复核的步骤，不能绕过学习复核直接启用"]);
});

test("草稿启用序列化仍保留视觉指纹和扩展字段", () => {
  const original = {
    name: "插接",
    visual_fingerprint: { version: "1.1", sequence_descriptors: [[1], [2]] },
    reference_clip: { start_sec: 1, end_sec: 2 },
    future_evidence: { extractor: "future-v2" },
  };
  const payload = plain(serializeStep(normalizeStep(original)));
  assert.deepEqual(payload.visual_fingerprint, original.visual_fingerprint);
  assert.deepEqual(payload.reference_clip, original.reference_clip);
  assert.deepEqual(payload.future_evidence, original.future_evidence);
});
