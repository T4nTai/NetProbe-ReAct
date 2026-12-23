// Explicit opt-in only. One real dev v4 diagnosis, with no automatic retry.
import { chromium, expect } from "@playwright/test";
import { mkdir } from "node:fs/promises";
if (!process.argv.includes("--live"))
  throw Error("Pass --live to use paid VietAPI");
const url = new URL(process.env.BASE_URL || "http://127.0.0.1:8080/");
if (!["127.0.0.1", "localhost"].includes(url.hostname))
  throw Error("Local dashboard required");
const folder = "../../results/dashboard";
await mkdir(folder, { recursive: true });
const browser = await chromium.launch({
  channel: process.env.BROWSER_CHANNEL || "chrome",
  headless: true,
});
try {
  const page = await browser.newPage({
    viewport: { width: 1440, height: 960 },
  });
  const events = [],
    errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("websocket", (ws) => {
    if (!ws.url().includes("/api/investigate/")) return;
    ws.on("framereceived", ({ payload }) =>
      events.push(JSON.parse(payload.toString())),
    );
  });
  await page.goto(url.href);
  await page.getByLabel("Nguồn dữ liệu").selectOption("replay");
  await expect(page.getByLabel("Dataset", { exact: true })).toHaveValue("v4");
  await page.locator("nav button").nth(2).click();
  const button = page.getByRole("button", { name: "Chạy A2", exact: true });
  await expect(button).toBeEnabled();
  await button.click();
  await expect
    .poll(() => events.some((e) => ["call", "error"].includes(e.type)), {
      timeout: 180000,
    })
    .toBe(true);
  if (events.at(-1).type === "error") throw Error(events.at(-1).message);
  await page.screenshot({ path: folder + "/a2-stream.png", fullPage: true });
  await expect
    .poll(() => events.some((e) => ["done", "error"].includes(e.type)), {
      timeout: 360000,
    })
    .toBe(true);
  const end = events.at(-1);
  if (end.type === "error") throw Error(end.message);
  const result = end.result,
    metrics = result.record.runtime_metrics;
  expect(result.source).toBe("api");
  expect(events.filter((e) => e.type === "call").map((e) => e.call)).toEqual(
    result.calls,
  );
  expect(events.filter((e) => e.type === "usage").length).toEqual(
    result.llmCalls,
  );
  expect(metrics.tool_calls).toBeLessThanOrEqual(15);
  await expect(page.locator(".diag-body h4").first()).toContainText("Chạy mới");
  await page.getByRole("button", { name: "So sánh 3 hệ thống" }).click();
  await expect(page.locator(".compare tbody tr")).toHaveCount(3);
  await expect(page.locator(".compare tbody tr").last()).toContainText(
    "Chạy mới",
  );
  await expect(page.locator("body")).not.toContainText(
    /VietAPI|Đơn giá|Ước tính/i,
  );
  await page.waitForTimeout(300);
  await page.screenshot({ path: folder + "/a2-vietapi.png", fullPage: true });
  expect(events.filter((e) => e.type === "done")).toHaveLength(1);
  expect(errors).toEqual([]);
  console.log(
    JSON.stringify({
      incident: result.record.incident_id,
      noise: result.record.noise_level,
      model: result.model,
      status: result.record.prediction.status,
      fault: result.record.prediction.fault_type,
      node: result.record.prediction.candidates[0]?.node,
      tools: metrics.tool_calls,
      responses: result.llmCalls,
      input: metrics.prompt_tokens,
      output: metrics.completion_tokens,
      seconds: metrics.latency_sec,
    }),
  );
} finally {
  await browser.close();
}
