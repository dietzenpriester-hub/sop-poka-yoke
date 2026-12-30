const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const test = require("node:test");
const ts = require("typescript");

const source = fs.readFileSync(path.join(__dirname, "../src/utils/workorderSn.ts"), "utf8");
const compiled = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText;
const context = { exports: {} };
vm.runInNewContext(compiled, context);
const { isValidWorkorderSn } = context.exports;

test("合法 SN 保留大小写与前导零，非法字符与超长被拒绝", () => {
  assert.equal(isValidWorkorderSn("A01"), true);
  assert.equal(isValidWorkorderSn("sn_01-OK"), true);
  assert.equal(isValidWorkorderSn("0lead"), true);
  assert.equal(isValidWorkorderSn(""), false);
  assert.equal(isValidWorkorderSn("-bad"), false);
  assert.equal(isValidWorkorderSn("has space"), false);
  assert.equal(isValidWorkorderSn("中文"), false);
  assert.equal(isValidWorkorderSn("a".repeat(65)), false);
});
