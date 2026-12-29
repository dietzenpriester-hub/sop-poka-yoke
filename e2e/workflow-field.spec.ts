import { test, expect } from "@playwright/test";
import { login } from "./helpers";

test.use({
  baseURL: process.env.SOP_TEST_WEB_URL || "http://127.0.0.1:8080",
  channel: process.env.SOP_TEST_BROWSER,
});

test("标定底图、区域和采集源失效", async ({ page }) => {
  await login(page, process.env.SOP_TEST_EDITOR, process.env.SOP_TEST_PASSWORD);
  await page.goto("/workflow");
  const image = await page.evaluate(() => {
    const frame = document.createElement("canvas");
    frame.width = 800;
    frame.height = 600;
    frame.getContext("2d")!.fillRect(0, 0, 800, 600);
    return frame.toDataURL().split(",")[1];
  });
  await page.locator("input[type=file]").setInputFiles({
    name: "frame.png", mimeType: "image/png", buffer: Buffer.from(image, "base64"),
  });
  await expect(page.getByText("800 × 600")).toBeVisible();
  await page.getByPlaceholder("相机编号").fill("test-camera");
  const canvas = page.locator(".workbench canvas");
  await canvas.scrollIntoViewIfNeeded();
  await canvas.hover();
  const box = (await canvas.boundingBox())!;
  await page.mouse.move(box.x + box.width * .12, box.y + box.height * .23);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width * .38, box.y + box.height * .65);
  await page.mouse.up();
  await expect(page.getByRole("button", { name: "完成本站标定" })).toBeEnabled();
  const response = page.waitForResponse("**/workflow/calibrate");
  await page.getByText("完成本站标定").click();
  const record = await (await response).json();
  expect(record.ready).toBe(true);
  expect(Object.values<number[]>(record.calibration_record.slots)[0][1]).toBeCloseTo(.23, 2);
  await expect(page.getByText(/当前标定版本/)).toBeVisible();
  const ready = page.waitForResponse("**/workflow/validate");
  await page.getByText("校验配置").click();
  expect((await (await ready).json()).ready).toBe(true);
  if (process.env.SOP_TEST_CAL_SCREENSHOT)
    await page.screenshot({ path: process.env.SOP_TEST_CAL_SCREENSHOT });
  await page.getByPlaceholder("采集源").fill("changed-source");
  const validate = page.waitForResponse("**/workflow/validate");
  await page.getByText("校验配置").click();
  expect((await (await validate).json()).ready).toBe(false);
  await expect(page.getByText(/当前标定版本/)).toHaveCount(0);
});

test("operator 只读引导、三色提示和断流清除", async ({ page }) => {
  await login(page, process.env.SOP_TEST_OPERATOR || "operator", process.env.SOP_TEST_PASSWORD);
  let result = "REVIEW";
  await page.route("**/workflow/hud/*", route => route.fulfill({ json: {
    result, release_allowed: false, identity: { station_code: "T", work_order_sn: "sample", run_id: "r" },
    operator_hints: [`提示 ${result}`], steps: [{ step_id: "装入物料", state: "ready" }],
  }}));
  await page.goto("/station-hud/T");
  for (const [state, color] of [["REVIEW","rgb(255, 209, 102)"], ["MATCH","rgb(87, 229, 173)"], ["NG","rgb(255, 121, 121)"]]) {
    result = state;
    await expect(page.getByText("旁路观察 · 非生产放行")).toBeVisible();
    await expect(page.getByText(`提示 ${state}`)).toBeVisible();
    await expect(page.locator("aside strong")).toHaveCSS("color",color);
    await expect(page.getByRole("button")).toHaveCount(1);
  }
  await page.getByRole("button", { name: "静音" }).click();
  await expect(page.getByText("开启语音")).toBeVisible();
  if (process.env.SOP_TEST_HUD_SCREENSHOT)
    await page.screenshot({ path: process.env.SOP_TEST_HUD_SCREENSHOT });
  await page.unroute("**/workflow/hud/*");
  await expect(page.getByText("等待本站旁路数据")).toBeVisible();
});
