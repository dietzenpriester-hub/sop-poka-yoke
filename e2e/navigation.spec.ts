import { test, expect } from "@playwright/test";
import { login } from "./helpers";

const PAGES = [
  { path: "/", title: "实时监控" },
  { path: "/workorders", title: "工单管理" },
  { path: "/stations", title: "工位管理" },
  { path: "/alerts", title: "报警管理" },
  { path: "/sop", title: "SOP 配置" },
  { path: "/learning", title: "标准学习" },
  { path: "/material-check", title: "物料校验" },
  { path: "/completion-check", title: "完工检验" },
  { path: "/deviations", title: "特批放行" },
  { path: "/report", title: "统计报表" },
  { path: "/replay", title: "视频回放" },
  { path: "/lifecycle", title: "数据管理" },
  { path: "/users", title: "用户管理" },
];

test.describe("页面导航", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  for (const { path, title } of PAGES) {
    test(`${title} 页面 (${path}) 可正常加载`, async ({ page }) => {
      await page.goto(path);
      await page.waitForLoadState("networkidle");
      const pathname = new URL(page.url()).pathname;
      expect(pathname === path || pathname.endsWith(path)).toBeTruthy();
      const body = await page.textContent("body");
      expect(body).not.toContain("Internal Server Error");
    });
  }

  test("连续切换 6 个页面无 JS 错误", async ({ page }) => {
    const errors: string[] = [];
    page.on("pageerror", (err) => errors.push(err.message));

    for (const { path } of PAGES.slice(0, 6)) {
      await page.goto(path);
      await page.waitForLoadState("networkidle");
      await page.waitForTimeout(300);
    }

    expect(errors).toHaveLength(0);
  });
});
