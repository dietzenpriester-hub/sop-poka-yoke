import { test, expect, type Page, type Route } from "@playwright/test";

test.use({
  baseURL: process.env.SOP_TEST_WEB_URL || "http://127.0.0.1:4173",
  channel: process.env.SOP_TEST_BROWSER || "chrome",
});

type RoleName = "admin" | "supervisor" | "quality" | "process" | "operator" | "guest";

interface MockState {
  role: RoleName;
  stations: string[] | null;
  writes: { method: string; url: string; body: string }[];
  occupancy: "idle" | "running" | "awaiting_review";
  overviewFail: boolean;
  hudResult: "MATCH" | "NG" | "REVIEW" | "UNDECIDED";
  delayedStepsFor: number | null;
}

function b64url(value: object): string {
  return Buffer.from(JSON.stringify(value)).toString("base64url");
}

function makeToken(role: RoleName, stations: string[] | null): string {
  const payload: Record<string, unknown> = {
    sub: 1,
    role,
    exp: Math.floor(Date.now() / 1000) + 3600,
  };
  if (stations) payload.stations = stations;
  return `${b64url({ alg: "none", typ: "JWT" })}.${b64url(payload)}.sig`;
}

function json(route: Route, data: unknown, status = 200) {
  return route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(data),
  });
}

const STATIONS = Array.from({ length: 9 }, (_, index) => ({
  id: index + 1,
  name: `工位${index + 1}`,
  line_id: "L1",
  edge_device_id: `ST0${index + 1}`,
  rtsp_url: "rtsp://***",
  description: "",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
}));

const TEMPLATES = Array.from({ length: 55 }, (_, index) => ({
  id: index + 1,
  name: `模板${index + 1}`,
  version: "1.0",
  steps: [{ name: "步骤1" }],
  product_model: "M1",
  description: "",
  release_policy: {
    material_check_required: true,
    required_bom_items: ["A"],
    completion_check_required: true,
  },
  is_active: true,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
}));

const REVIEW_ORDERS = [
  {
    id: 8026,
    sn: "SN-8026",
    station_id: 1,
    station_code: "ST01",
    sop_template_id: 1,
    status: "awaiting_review",
    operator_id: 1,
    extra: null,
    start_time: "2026-01-01T00:00:00Z",
    end_time: null,
    run_id: "RUN-8026",
    template_revision: "r1",
  },
  {
    id: 8024,
    sn: "SN-8024",
    station_id: 1,
    station_code: "ST01",
    sop_template_id: 1,
    status: "awaiting_review",
    operator_id: 1,
    extra: null,
    start_time: "2026-01-01T00:00:00Z",
    end_time: null,
    run_id: "RUN-8024",
    template_revision: "r1",
  },
];

function workflowDoc() {
  return {
    schema_version: "workflow.v1",
    mode: "shadow",
    process: { id: "demo", revision: "r1", steps: [{ id: "s1", name: "取料", capability: "presence" }] },
    station_profiles: [{ station_code: "ST01", source: "cam-1", camera_id: "cam-1", slots: { s1: [0.1, 0.1, 0.3, 0.3] } }],
  };
}

async function installMocks(page: Page, state: MockState) {
  await page.route("**/mjpeg/**", (route) => route.fulfill({ status: 204, body: "" }));
  await page.routeWebSocket(/\/api\/ws\//, (ws) => {
    ws.onMessage(() => undefined);
  });

  await page.route("**/api/**", async (route) => {
    const request = route.request();
    const method = request.method();
    const url = new URL(request.url());
    const path = url.pathname.replace(/^\/api/, "");
    const body = request.postData() || "";

    if (method !== "GET" && method !== "HEAD") {
      state.writes.push({ method, url: path + url.search, body });
    }

    if (path === "/auth/login" && method === "POST") {
      const payload = JSON.parse(body || "{}") as { username?: string };
      const username = payload.username || "admin";
      const role = (["admin", "supervisor", "quality", "process", "operator", "guest"].includes(username)
        ? username
        : "admin") as RoleName;
      const stations = username === "empty-scope" ? [] : state.stations;
      const tokenRole = username === "empty-scope" ? "operator" : role;
      return json(route, { access_token: makeToken(tokenRole, stations) });
    }

    if (path === "/dashboard/overview") {
      if (state.overviewFail) return json(route, { detail: "fail" }, 500);
      return json(route, {
        active_orders: 2,
        today_ok: 0,
        today_ng: 0,
        ok_rate: 0,
        unacknowledged_alerts: 1,
        today_alerts: 1,
      });
    }
    if (path === "/dashboard/recent-alerts") {
      return json(route, [
        {
          id: 428,
          alert_type: "STEP_NG",
          severity: "ERROR",
          message: "步骤失败",
          station_code: "ST01",
          acknowledged: "0",
          created_at: "2026-01-01T00:00:00Z",
        },
      ]);
    }
    if (path === "/dashboard/hourly-trend") {
      return json(route, { hours: ["00"], ok: [0], ng: [0] });
    }
    if (path === "/dashboard/fleet-health") {
      return json(route, {
        stations: STATIONS.map((station) => ({
          station_id: station.id,
          station_code: station.edge_device_id,
          name: station.name,
          health: "online",
          interlock_reasons: [],
          quality_interlock: "ok",
          frame_age_seconds: 1,
          sync_queue_depth: 0,
          open_alerts: {},
          shelved_alerts: 0,
          quarantine_count: 0,
          awaiting_review: 0,
        })),
        quarantine_total: 0,
        release_blocked: 0,
      });
    }

    if (path === "/station/" || path === "/station") return json(route, STATIONS);
    if (path.startsWith("/station/") && method === "GET") {
      const id = Number(path.split("/")[2]);
      return json(route, STATIONS.find((item) => item.id === id) || STATIONS[0]);
    }

    if (path === "/sop/" || path === "/sop") {
      const skip = Number(url.searchParams.get("skip") || 0);
      const limit = Number(url.searchParams.get("limit") || 50);
      return json(route, TEMPLATES.slice(skip, skip + limit));
    }
    if (path === "/sop/drafts") return json(route, []);

    if (path === "/workorder/" || path === "/workorder") {
      if (method === "POST") {
        return json(route, { ...REVIEW_ORDERS[0], id: 9001, sn: JSON.parse(body || "{}").sn, status: "running" });
      }
      const status = url.searchParams.get("status");
      const stationId = url.searchParams.get("station_id");
      if (status === "awaiting_review") {
        if (stationId) {
          if (state.occupancy === "awaiting_review") return json(route, { items: [REVIEW_ORDERS[0]], total: 1 });
          return json(route, { items: [], total: 0 });
        }
        return json(route, { items: REVIEW_ORDERS, total: REVIEW_ORDERS.length });
      }
      if (status === "running") {
        if (state.occupancy === "running") {
          return json(route, {
            items: [{ ...REVIEW_ORDERS[0], id: 7001, sn: "SN-RUN", status: "running" }],
            total: 1,
          });
        }
        return json(route, { items: [], total: 0 });
      }
      return json(route, { items: REVIEW_ORDERS, total: REVIEW_ORDERS.length });
    }
    if (/^\/workorder\/\d+$/.test(path) && method === "GET") {
      const id = Number(path.split("/")[2]);
      const found = REVIEW_ORDERS.find((item) => item.id === id) || { ...REVIEW_ORDERS[0], id };
      return json(route, found);
    }
    if (/^\/workorder\/\d+\/steps$/.test(path)) {
      const id = Number(path.split("/")[2]);
      if (state.delayedStepsFor === id) {
        await new Promise((resolve) => setTimeout(resolve, 700));
      }
      return json(route, [
        {
          id: id * 10,
          workorder_id: id,
          step_index: 1,
          step_name: `步骤-${id}`,
          result: "OK",
          confidence: "0.9",
          snapshot_url: "",
          video_url: "",
          detail: null,
          created_at: "2026-01-01T00:00:00Z",
        },
      ]);
    }
    if (/^\/workorder\/\d+\/start$/.test(path) && method === "POST") {
      return json(route, { message: "started", edge_device_id: "ST01" });
    }

    if (path === "/alert/" || path === "/alert") {
      return json(route, {
        items: [
          {
            id: 428,
            workorder_id: 8026,
            station_id: 1,
            step_index: 428,
            alert_type: "STEP_NG",
            severity: "ERROR",
            message: "同号报警",
            video_url: "",
            acknowledged: "0",
            created_at: "2026-01-01T00:00:00Z",
          },
        ],
        total: 1,
      });
    }
    if (path === "/alert/stats") return json(route, { total: 1, unacknowledged: 1, by_severity: { ERROR: 1 } });
    if (path === "/alert/unacknowledged-count") return json(route, { count: 1 });
    if (path === "/alert/codes") return json(route, { items: [] });
    if (path === "/alert/batch-acknowledge") return json(route, { message: "ok", acknowledged_ids: [428] });
    if (path === "/export/alerts" || path === "/export/workorders") {
      return route.fulfill({
        status: 200,
        contentType: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        body: "xlsx",
      });
    }

    if (path === "/replay/clips") {
      const skip = Number(url.searchParams.get("skip") || 0);
      if (skip === 0) {
        return json(route, {
          items: [{ id: "step-428", type: "step", sn: "SN", step_index: 428, step_name: "同号步骤", video_url: "a.mp4", snapshot_url: null, created_at: "2026-01-01T00:00:00Z" }],
          total: 21,
        });
      }
      return json(route, {
        items: [{ id: "alert-428", type: "alert", sn: "SN", alert_type: "STEP_NG", message: "同号报警", video_url: "b.mp4", snapshot_url: null, created_at: "2026-01-01T00:00:00Z" }],
        total: 21,
      });
    }
    if (path === "/replay/clip-url") return json(route, { url: "about:blank" });
    if (path === "/replay/stream-ticket") return json(route, { ticket: "t-1", expires_in: 120 });

    if (path === "/report/summary") {
      return json(route, { ok_rate: 0, total_orders: 0, done_orders: 0, ng_count: 0, ok_count: 0, alert_count: 0, days: 7 });
    }
    if (path === "/report/daily-trend") return json(route, { dates: ["01-01"], ok: [0], ng: [0], skip: [0], override: [0] });
    if (path === "/report/alert-distribution") return json(route, { items: [] });
    if (path === "/report/station-comparison") return json(route, { stations: [], alert_counts: [] });

    if (path === "/material-check/" || path === "/material-check") return json(route, { items: [], total: 0 });
    if (path === "/material-check/stats") return json(route, { total: 0, ok_count: 0, ng_count: 0, warn_count: 0, pass_rate: 0 });
    if (path === "/completion-check/" || path === "/completion-check") return json(route, { items: [], total: 0 });
    if (path === "/completion-check/stats") {
      return json(route, { total: 0, pass_count: 0, fail_count: 0, rework_count: 0, review_count: 0, pass_rate: 0 });
    }
    if (path === "/eyewear-reviews/" || path === "/eyewear-reviews") return json(route, { items: [], total: 0 });
    if (path === "/override-log/" || path === "/override-log") return json(route, { items: [], total: 0 });
    if (path === "/override-log/stats") return json(route, { total: 0, top_operators: [], daily_counts: [] });
    if (path === "/operations/deviations") return json(route, []);
    if (path === "/user/" || path === "/user") {
      return json(route, [
        {
          id: 1,
          username: "proc",
          display_name: "工艺甲",
          role: "process",
          badge_id: "B01",
          station_scope: ["ST01"],
          created_at: "2026-01-01T00:00:00Z",
          updated_at: "2026-01-01T00:00:00Z",
        },
      ]);
    }
    if (path === "/lifecycle/stats") {
      return json(route, {
        total_step_records: 0,
        total_alerts: 0,
        total_material_checks: 0,
        total_completion_checks: 0,
        total_override_logs: 0,
        expired_counts: {},
      });
    }
    if (path === "/lifecycle/policies") return json(route, { policies: [] });
    if (path === "/lifecycle/history") {
      return json(route, [{ id: 1, cleanup_type: "media", records_cleaned: 0, objects_deleted: 0, bytes_freed: 0, status: "completed", error_message: "", started_at: "2026-01-01T00:00:00Z", completed_at: "2026-01-01T00:00:00Z" }]);
    }
    if (path.startsWith("/lifecycle/run")) {
      return json(route, { log_id: 2, status: "completed", records_cleaned: 0, objects_deleted: 0, message: "预览完成" });
    }
    if (path === "/notification/config" && method === "GET") {
      return json(route, { webhook_url: "https://open.feishu.cn/****", enabled: true, min_severity: "WARN" });
    }
    if (path === "/notification/config" && method === "PUT") return json(route, { ok: true });
    if (path === "/notification/test") return json(route, { success: false, error: "机器人拒绝" });
    if (path === "/audit/" || path === "/audit") return json(route, { items: [], total: 0 });
    if (path === "/learning/tasks") return json(route, { items: [], total: 0 });
    if (path === "/eyewear-trials") return json(route, { sources: [], stations: [], trials: [] });
    if (path === "/workflow/demo") return json(route, workflowDoc());
    if (path === "/workflow/presets") return json(route, { assembly: workflowDoc(), packaging: workflowDoc() });
    if (path === "/workflow/drafts") return json(route, []);
    if (path.startsWith("/workflow/hud/")) {
      const code = decodeURIComponent(path.split("/").pop() || "ST01");
      return json(route, {
        release_allowed: false,
        result: state.hudResult,
        identity: { station_code: code, work_order_sn: "SN-HUD", run_id: "RUN-HUD" },
        steps: [{ step_id: "s1", name: "取料", state: "active" }],
        operator_hints: state.hudResult === "REVIEW" ? ["请复核"] : [],
      });
    }
    if (path === "/workflow/validate") return json(route, { ok: true, gaps: [] });

    if (method === "GET") {
      if (path.endsWith("/")) return json(route, []);
      return json(route, {});
    }
    return json(route, { ok: true });
  });
}

async function loginAs(page: Page, state: MockState, username: string) {
  state.role = (username === "empty-scope" ? "operator" : username) as RoleName;
  await page.goto("/login");
  await page.locator(".el-input input").first().fill(username);
  await page.locator(".el-input input").nth(1).fill("pass");
  await page.locator("button.login-btn").click();
  await page.waitForURL((url) => !url.pathname.includes("/login"));
}

function writesAfterLogin(state: MockState) {
  return state.writes.filter((item) => item.url !== "/auth/login");
}

test.describe("前端体系化重构隔离验收", () => {
  test("未登录访问受保护页进入登录，历史路径重定向到真实页面", async ({ page }) => {
    const state: MockState = {
      role: "admin",
      stations: null,
      writes: [],
      occupancy: "idle",
      overviewFail: false,
      hudResult: "REVIEW",
      delayedStepsFor: null,
    };
    await installMocks(page, state);
    await page.goto("/");
    await page.waitForURL((url) => url.pathname.includes("/login"));

    await loginAs(page, state, "admin");
    await expect(page.locator(".role-capsule")).toHaveText("管理员");

    await page.goto("/dashboard");
    await page.waitForURL((url) => url.pathname === "/");
    await expect(page.getByRole("heading", { name: "工作首页" })).toBeVisible();

    await page.goto("/workorder");
    await page.waitForURL((url) => url.pathname === "/workorders");
    await expect(page.getByRole("heading", { name: "工单管理" })).toBeVisible();

    await page.goto("/alert");
    await page.waitForURL((url) => url.pathname === "/alerts");
    await expect(page.getByRole("heading", { name: "报警管理" })).toBeVisible();

    await page.goto("/user-manage");
    await page.waitForURL((url) => url.pathname === "/users");
    await expect(page.getByRole("heading", { name: "用户管理" })).toBeVisible();

    await page.goto("/sop-config");
    await page.waitForURL((url) => url.pathname === "/sop");
    await expect(page.getByRole("heading", { name: "SOP 模板管理" })).toBeVisible();
  });

  test("五种角色顶栏显示真实名称，操作员看不到系统管理且越权回首页", async ({ page }) => {
    const cases: { user: RoleName; label: string }[] = [
      { user: "admin", label: "管理员" },
      { user: "supervisor", label: "主管" },
      { user: "quality", label: "质量工程师" },
      { user: "process", label: "工艺工程师" },
      { user: "operator", label: "操作员" },
    ];
    const state: MockState = {
      role: "admin",
      stations: null,
      writes: [],
      occupancy: "idle",
      overviewFail: false,
      hudResult: "REVIEW",
      delayedStepsFor: null,
    };
    await installMocks(page, state);
    for (const item of cases) {
      await loginAs(page, state, item.user);
      await expect(page.locator(".role-capsule")).toHaveText(item.label);
      if (item.user === "operator") {
        await expect(page.getByText("系统管理")).toHaveCount(0);
        await page.goto("/users");
        await page.waitForURL((url) => url.pathname === "/");
      }
      await page.getByRole("button", { name: "退出" }).click();
      await expect(page).toHaveURL(/\/login/);
    }
  });

  test("未知角色按只读访客显示，空工位范围可登录", async ({ page }) => {
    const guest: MockState = {
      role: "guest",
      stations: null,
      writes: [],
      occupancy: "idle",
      overviewFail: false,
      hudResult: "REVIEW",
      delayedStepsFor: null,
    };
    await installMocks(page, guest);
    await loginAs(page, guest, "guest");
    await expect(page.locator(".role-capsule")).toHaveText("只读访客");

    await page.getByRole("button", { name: "退出" }).click();
    guest.stations = [];
    await loginAs(page, guest, "empty-scope");
    await expect(page.locator(".role-capsule")).toHaveText("操作员");
    await expect(page.locator(".header-scope")).toHaveText("授权工位范围");
  });

  test("命令面板与告警速览可用，质量岗首页可打开待复核摘要", async ({ page }) => {
    const state: MockState = {
      role: "quality",
      stations: null,
      writes: [],
      occupancy: "idle",
      overviewFail: false,
      hudResult: "REVIEW",
      delayedStepsFor: 8026,
    };
    await installMocks(page, state);
    await loginAs(page, state, "quality");
    await expect(page.getByRole("heading", { name: "待复核工单" })).toBeVisible();
    await expect(page.getByText("暂无样本")).toBeVisible();

    await page.keyboard.press("Meta+K");
    await expect(page.getByRole("dialog", { name: "全局快速跳转" })).toBeVisible();
    await page.getByLabel("搜索模块、路径或工位编码").fill("报警管理");
    await page.keyboard.press("Enter");
    await expect(page.getByRole("heading", { name: "报警管理" })).toBeVisible();

    await page.getByRole("button", { name: "打开告警速览，全部未确认（含搁置）" }).click();
    await expect(page.getByRole("dialog", { name: "告警速览" })).toBeVisible();
    await page.getByRole("button", { name: "关闭告警速览" }).click();

    await page.goto("/");
    await page.getByRole("button", { name: /#8026/ }).click();
    await page.getByRole("button", { name: /#8024/ }).click();
    await expect(page.getByText("步骤-8024")).toBeVisible();
    await expect(page.getByText("步骤-8026")).toHaveCount(0);
    await page.getByRole("button", { name: "查看工单记录" }).click();
    await page.waitForURL((url) => url.pathname === "/workorders");
    expect(page.url()).not.toContain("SN-8024");
    await page.getByRole("button", { name: "返回工作首页" }).click();
    await page.waitForURL((url) => url.pathname === "/");
  });

  test("统计失败显示未获取且不填假 0%，第 9 站标为定时更新", async ({ page }) => {
    const state: MockState = {
      role: "admin",
      stations: null,
      writes: [],
      occupancy: "idle",
      overviewFail: true,
      hudResult: "REVIEW",
      delayedStepsFor: null,
    };
    await installMocks(page, state);
    await loginAs(page, state, "admin");
    await expect(page.getByText("汇总统计获取失败")).toBeVisible();
    await expect(page.getByText("未获取").first()).toBeVisible();
    await expect(page.getByText("工位9")).toBeVisible();
    const ninth = page.locator("tr", { hasText: "工位9" });
    await expect(ninth.getByText("定时更新")).toBeVisible();
  });

  test("作业检测首次不盲选工位，进入监看与扫码回车均不产生写请求", async ({ page }) => {
    const state: MockState = {
      role: "operator",
      stations: null,
      writes: [],
      occupancy: "running",
      overviewFail: false,
      hudResult: "REVIEW",
      delayedStepsFor: null,
    };
    await installMocks(page, state);
    await loginAs(page, state, "operator");
    await page.goto("/live");
    await expect(page.getByText("首次进入不会自动选择列表第一项")).toBeVisible();
    await expect(page.getByText("待确认工位：尚未选择")).toBeVisible();
    await page.getByRole("button", { name: "选择 工位1 (ST01)" }).click();
    await page.getByRole("button", { name: "确认本站" }).click();
    await expect(page.getByText("本站存在进行中工单")).toBeVisible();
    const before = writesAfterLogin(state).length;
    await page.getByRole("button", { name: "进入监看" }).click();
    await expect(page.getByText("开始只读监看工位 ST01，未下发启动指令")).toBeVisible();
    await page.getByRole("button", { name: "停止查看" }).click();
    expect(writesAfterLogin(state).length).toBe(before);
    expect(writesAfterLogin(state).some((item) => item.url.includes("/start"))).toBeFalsy();
  });

  test("空闲建单：扫码回车不提交，确认后只创建一次且不 start", async ({ page }) => {
    const state: MockState = {
      role: "operator",
      stations: null,
      writes: [],
      occupancy: "idle",
      overviewFail: false,
      hudResult: "REVIEW",
      delayedStepsFor: null,
    };
    await installMocks(page, state);
    await loginAs(page, state, "operator");
    await page.goto("/live");
    await page.getByRole("button", { name: "选择 工位1 (ST01)" }).click();
    await page.getByRole("button", { name: "确认本站" }).click();
    await expect(page.getByText("本站暂无进行中或待复核工单").first()).toBeVisible();
    await page.getByRole("button", { name: "新建工单" }).click();
    await page.locator(".sn-input").fill("SN-NEW-01");
    await page.locator(".sn-input").press("Enter");
    await expect(page.getByText("确认创建工单")).toHaveCount(0);
    await page.locator("select").selectOption("51");
    await page.getByRole("button", { name: "下一步核对" }).click();
    expect(writesAfterLogin(state).filter((item) => item.method === "POST" && item.url.startsWith("/workorder")).length).toBe(0);
    await page.getByRole("button", { name: "确认创建工单" }).click();
    await page.getByRole("button", { name: "确认执行" }).click();
    await expect.poll(() => writesAfterLogin(state).filter((item) => item.method === "POST" && item.url === "/workorder/").length).toBe(1);
    expect(writesAfterLogin(state).filter((item) => item.url.includes("/start")).length).toBe(0);
  });

  test("待复核占用明确提示暂不能换单", async ({ page }) => {
    const state: MockState = {
      role: "operator",
      stations: null,
      writes: [],
      occupancy: "awaiting_review",
      overviewFail: false,
      hudResult: "REVIEW",
      delayedStepsFor: null,
    };
    await installMocks(page, state);
    await loginAs(page, state, "operator");
    await page.goto("/live");
    await page.getByRole("button", { name: "选择 工位1 (ST01)" }).click();
    await page.getByRole("button", { name: "确认本站" }).click();
    await expect(page.getByText("上一单待复核，暂不能换单").first()).toBeVisible();
  });

  test("工位屏仅一个按钮，MATCH/NG/REVIEW 颜色可区分", async ({ page }) => {
    const state: MockState = {
      role: "admin",
      stations: null,
      writes: [],
      occupancy: "idle",
      overviewFail: false,
      hudResult: "MATCH",
      delayedStepsFor: null,
    };
    await installMocks(page, state);
    await loginAs(page, state, "admin");
    await page.goto("/station-hud/ST01");
    await expect(page.locator("button")).toHaveCount(1);
    await expect(page.locator("aside strong")).toHaveText("MATCH");
    await expect(page.locator("aside strong")).toHaveCSS("color", "rgb(87, 229, 173)");

    state.hudResult = "NG";
    await expect(page.locator("aside strong")).toHaveText("NG", { timeout: 4000 });
    await expect(page.locator("aside strong")).toHaveCSS("color", "rgb(255, 121, 121)");

    state.hudResult = "REVIEW";
    await expect(page.locator("aside strong")).toHaveText("REVIEW", { timeout: 4000 });
    await expect(page.locator("aside strong")).toHaveCSS("color", "rgb(255, 209, 102)");
  });

  test("报警查看不确认，回放跨页精确匹配 alert-428，导出提示未生效筛选", async ({ page }) => {
    const state: MockState = {
      role: "quality",
      stations: null,
      writes: [],
      occupancy: "idle",
      overviewFail: false,
      hudResult: "REVIEW",
      delayedStepsFor: null,
    };
    await installMocks(page, state);
    await loginAs(page, state, "quality");
    await page.goto("/alerts");
    await page.getByText("同号报警").click();
    await expect(page.getByText("查看详情不会触发确认")).toBeVisible();
    expect(writesAfterLogin(state).filter((item) => item.url.includes("acknowledge")).length).toBe(0);

    await page.locator(".el-form-item", { hasText: "状态" }).locator(".el-select").click();
    await page.getByRole("option", { name: "未确认" }).click();
    await page.getByRole("button", { name: "导出 Excel" }).click();
    await expect(page.getByText("确认状态筛选不会进入导出结果")).toBeVisible();

    await page.goto("/replay?alert=428");
    await expect(page.getByText("本页未找到对应报警录像")).toBeVisible();
    await page.getByRole("button", { name: "继续查询下一页" }).click();
    await expect(page.getByText("报警 STEP_NG").first()).toBeVisible();
    await expect(page.getByText("步骤 428")).toHaveCount(0);
  });

  test("生命周期取消正式清理不发 dry_run=false，通知 success=false 报失败", async ({ page }) => {
    const state: MockState = {
      role: "admin",
      stations: null,
      writes: [],
      occupancy: "idle",
      overviewFail: false,
      hudResult: "REVIEW",
      delayedStepsFor: null,
    };
    await installMocks(page, state);
    await loginAs(page, state, "admin");
    await page.goto("/lifecycle");
    await expect(page.getByText("未标明模式，不能视为已物理删除")).toBeVisible();
    await page.getByRole("button", { name: "执行清理" }).click();
    await expect(page.getByRole("dialog", { name: "执行正式清理" })).toBeVisible();
    await page.getByRole("button", { name: "取消" }).click();
    expect(state.writes.filter((item) => item.url.includes("dry_run=false")).length).toBe(0);

    await page.goto("/notification");
    await page.getByRole("button", { name: "保存配置" }).click();
    const save = state.writes.find((item) => item.method === "PUT" && item.url === "/notification/config");
    expect(save?.body || "").not.toContain("****");
    await page.getByRole("button", { name: "发送测试消息" }).click();
    await expect(page.getByText("机器人拒绝")).toBeVisible();
  });

  test("网络错误页重连只回首页且 0 次写请求，125% 缩放无横向溢出", async ({ page }) => {
    const state: MockState = {
      role: "admin",
      stations: null,
      writes: [],
      occupancy: "idle",
      overviewFail: false,
      hudResult: "REVIEW",
      delayedStepsFor: null,
    };
    await installMocks(page, state);
    await loginAs(page, state, "admin");
    const before = writesAfterLogin(state).length;
    await page.goto("/network-error");
    await page.getByRole("button", { name: "重新连接" }).click();
    await page.waitForURL((url) => url.pathname === "/");
    expect(writesAfterLogin(state).length).toBe(before);

    await page.setViewportSize({ width: 1280, height: 800 });
    await page.evaluate(() => {
      document.body.style.zoom = "1.25";
    });
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth + 2);
    expect(overflow).toBeFalsy();
  });
});
