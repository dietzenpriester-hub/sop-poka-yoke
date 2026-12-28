import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import test from "node:test";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const router = readFileSync(resolve(root, "packages/web/src/router/index.ts"), "utf8");
const navigation = readFileSync(resolve(root, "e2e/navigation.spec.ts"), "utf8");

const routerPaths = [...router.matchAll(/path:\s*"([^"]+)"/g)].map((match) => match[1]);
const e2ePaths = [...navigation.matchAll(/path:\s*"([^"]+)"/g)].map((match) => match[1]);

test("端到端导航路径都存在于前端路由", () => {
  const missing = e2ePaths.filter((path) => !routerPaths.includes(path));
  assert.deepEqual(missing, []);
});
