const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

test("端到端导航路径都存在于前端路由", () => {
  const router = fs.readFileSync(path.resolve(__dirname, "../src/router/index.ts"), "utf8");
  const navigation = fs.readFileSync(path.resolve(__dirname, "../../../e2e/navigation.spec.ts"), "utf8");
  const routerPaths = [...router.matchAll(/path:\s*"([^"]+)"/g)].map((match) => match[1]);
  const e2ePaths = [...navigation.matchAll(/path:\s*"([^"]+)"/g)].map((match) => match[1]);
  const missing = e2ePaths.filter((item) => !routerPaths.includes(item));
  assert.deepEqual(missing, []);
});
