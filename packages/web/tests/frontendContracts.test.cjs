const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const test = require("node:test");
const ts = require("typescript");

const src = (...parts) => fs.readFileSync(path.join(__dirname, "../src", ...parts), "utf8");

test("路由保留 22 条双引号字面量并补齐历史重定向", () => {
  const router = src("router/index.ts");
  const required = [
    "/login",
    "/",
    "/live",
    "/sop",
    "/workflow",
    "/station-hud/:stationCode",
    "/learning",
    "/alerts",
    "/replay",
    "/report",
    "/stations",
    "/workorders",
    "/material-check",
    "/completion-check",
    "/override-log",
    "/deviations",
    "/users",
    "/lifecycle",
    "/notification",
    "/audit",
    "/network-error",
    "/:pathMatch(.*)*",
  ];
  for (const routePath of required) {
    assert.match(router, new RegExp(`path:\\s*"${routePath.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}"`));
  }
  assert.match(router, /path:\s*"\/dashboard",\s*redirect:\s*"\/"/);
  assert.match(router, /path:\s*"\/workorder",\s*redirect:\s*"\/workorders"/);
  assert.match(router, /path:\s*"\/alert",\s*redirect:\s*"\/alerts"/);
  assert.match(router, /path:\s*"\/user-manage",\s*redirect:\s*"\/users"/);
  assert.match(router, /path:\s*"\/sop-config",\s*redirect:\s*"\/sop"/);
});

test("登录页保留用户名密码输入顺序与 login-btn", () => {
  const login = src("views/Login.vue");
  const first = login.indexOf("<el-input");
  const second = login.indexOf("<el-input", first + 1);
  assert.ok(first >= 0 && second > first);
  assert.match(login, /class="login-btn"/);
  assert.ok(login.indexOf('placeholder="用户名"') < login.indexOf('placeholder="密码"'));
});

test("工位屏全页仅 1 个按钮且三态 RGB 精确", () => {
  const hud = src("views/StationHUD.vue");
  const buttons = hud.match(/<button\b/g) || [];
  assert.equal(buttons.length, 1);
  assert.match(hud, /静音/);
  assert.match(hud, /开启语音/);
  assert.match(hud, /--tone:\s*#ffd166/);
  assert.match(hud, /#57e5ad/);
  assert.match(hud, /#ff7979/);
});

test("sopTemplate 继续导出发布阻断与未知字段契约函数", () => {
  const text = src("utils/sopTemplate.ts");
  for (const name of [
    "normalizeStep",
    "serializeStep",
    "normalizeReleasePolicy",
    "isUnpublishedDraft",
    "isHistoricalOrDisabled",
    "collectPublishBlockers",
    "emptyStep",
  ]) {
    assert.match(text, new RegExp(`export function ${name}\\b`));
  }
});

function handlerContext() {
  const text = src("views/LiveDetection.vue");
  const script = text.match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1];
  const tree = ts.createSourceFile("LiveDetection.ts", script, ts.ScriptTarget.Latest, true);
  const declaration = tree.statements.find((s) => ts.isFunctionDeclaration(s) && s.name?.text === "handleWsMessage");
  assert.ok(declaration, "LiveDetection 必须保留顶层 handleWsMessage");
  const compiled = ts.transpileModule(declaration.getText(tree), {
    compilerOptions: { target: ts.ScriptTarget.ES2020 },
  }).outputText;
  const ctx = { _loadedSopName: "", _displayRunId: "", _retiredRunIds: new Set(), addEvent: () => {} };
  for (const key of ["latestVlm", "sopStatus"]) ctx[key] = { value: null };
  for (const key of ["steps", "yoloObjects"]) ctx[key] = { value: [] };
  for (const key of ["lastUpdateTime", "snapshotSrc"]) ctx[key] = { value: "" };
  ctx.detectionCount = { value: 0 };
  vm.runInNewContext(compiled, ctx);
  return ctx;
}

test("非连续 completed_indices 保留中间未完成缺口", () => {
  const ctx = handlerContext();
  ctx.handleWsMessage({
    type: "sop_status",
    work_order_sn: "SN-GAP",
    run_id: "RUN-GAP",
    total_steps: 3,
    step_names: ["A", "B", "C"],
    sop_name: "SOP",
    current_step_index: 1,
    completed_indices: [0, 2],
  });
  assert.deepEqual(
    Array.from(ctx.steps.value, (step) => step.status),
    ["ok", "active", "ok"],
  );
});

test("角色与导航源码覆盖 5 类真实角色", () => {
  const roles = src("utils/roles.ts");
  for (const role of ["admin", "supervisor", "quality", "process", "operator"]) {
    assert.match(roles, new RegExp(`"${role}"`));
  }
  const nav = src("config/navigation.ts");
  assert.match(nav, /adminOnly:\s*true/);
  assert.match(nav, /visibleNavGroups/);
});
