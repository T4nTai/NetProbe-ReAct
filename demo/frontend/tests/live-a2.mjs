// Dedicated lab only. Requires explicit opt-ins for faults and for a real provider.
import { chromium, expect } from "@playwright/test";
import { mkdir, writeFile } from "node:fs/promises";

if (!process.argv.includes("--faults"))
  throw Error("Dedicated lab requires --faults");
const paid = process.argv.includes("--paid");
const url = "http://127.0.0.1:8081";
const dir = "../../results/dashboard";
await mkdir(dir, { recursive: true });
const browser = await chromium.launch({
  channel: process.env.BROWSER_CHANNEL || "chrome",
});
const page = await browser.newPage({ viewport: { width: 1440, height: 980 } });
const events = [],
  errors = [],
  report = [];
let last,
  pending = false;
page.on("pageerror", (e) => errors.push(e.message));
page.on("dialog", (d) =>
  d.type() === "confirm" && d.message().includes("bấm Khôi phục")
    ? d.accept()
    : d.dismiss(),
);
page.on("websocket", (socket) => {
  if (socket.url().endsWith("/api/stream/live"))
    socket.on(
      "framereceived",
      ({ payload }) => (last = JSON.parse(payload.toString())),
    );
  if (socket.url().includes("/api/live-a2/"))
    socket.on("framereceived", ({ payload }) =>
      events.push(JSON.parse(payload.toString())),
    );
});
const wait = (fn, timeout = 45000) =>
  expect.poll(fn, { timeout, intervals: [250, 500] }).toBeTruthy();
const state = () => last?.control?.phase;
const button = (name) => page.getByRole("button", { name, exact: true });
const tab = (i) => page.locator("nav button").nth(i).click();
const name = (mode) => (mode === "snapshot" ? "Live Snapshot" : "Live Direct");
const terminal = () => events.find((e) => ["done", "error"].includes(e.type));
async function start(mode) {
  events.length = 0;
  await tab(2);
  await button(name(mode)).click();
  await wait(
    () => terminal() || events.some((e) => e.type === "captured"),
    65000,
  );
  if (terminal()?.type === "error") throw Error(terminal().message);
  const capture = events.find((e) => e.type === "captured");
  expect(capture.mode).toBe(mode);
  expect(Object.keys(capture.frame.devices)).toHaveLength(11);
  expect(capture.frame.control).toBeUndefined();
  await expect(button("Xem vị trí")).toHaveCount(0);
  return capture.frame;
}
async function finish(mode) {
  await wait(terminal, paid ? 480000 : 95000);
  const end = terminal();
  if (end.type === "error") throw Error(end.message);
  const { record, calls, model, llmCalls, source } = end.result;
  expect(source).toBe(mode);
  expect(events.filter((e) => e.type === "call").map((e) => e.call)).toEqual(
    calls,
  );
  expect(calls.length).toBeLessThanOrEqual(15);
  expect(calls.length).toBeGreaterThan(0);
  if (!paid) {
    expect(calls).toHaveLength(10);
    expect(calls.every((c) => c.ok)).toBe(true);
  }
  await expect(page.locator(".diag-body")).toContainText(name(mode));
  await expect(page.locator(".steps .call")).toHaveCount(calls.length);
  await page.screenshot({
    path: dir + (paid ? "/a2-live-" : "/preview-live-") + mode + ".png",
    fullPage: true,
  });
  const index = calls.findIndex((c) => c.evidence_ids.length > 0);
  expect(index).toBeGreaterThanOrEqual(0);
  await page.locator(".steps .call").nth(index).click();
  await page.locator(".step-info summary").click();
  await page.locator(".step-info .evidence button").first().click();
  await expect(page.locator(".step-info .evidence pre").first()).toBeAttached();
  const item = {
    mode,
    model,
    llmCalls,
    tools: calls.length,
    tokens: record.runtime_metrics.total_tokens,
    status: record.prediction.status,
    fault: record.prediction.fault_type,
    node: record.prediction.candidates[0]?.node,
  };
  report.push(item);
  console.log(item);
}
async function restore() {
  await page.locator(".danger").click();
  await wait(() => ["done", "failed"].includes(state()), 135000);
  expect(state()).toBe("done");
  pending = false;
}
try {
  await page.goto(url);
  const config = await (await page.request.get(url + "/api/config")).json();
  expect(config.control && config.live && config.a2.configured).toBe(true);
  expect(config.a2.model === "offline-test").toBe(!paid);
  await page.getByLabel("Nguồn dữ liệu").selectOption("live");
  await wait(() => ["idle", "done"].includes(state()));
  async function inject(id) {
    await tab(0);
    await button("Gieo lỗi").click();
    await page
      .locator(".option")
      .nth(config.faults.findIndex((f) => f.id === id))
      .click();
    pending = true;
    await button("Xác nhận gieo lỗi").click();
    await wait(() => state() === "active" && last.control.fault === id);
  }
  await start("direct");
  await finish("direct");
  await inject("acl_block_traffic");
  await wait(() =>
    last.devices.r1.acl.FORWARD.rules.some((r) => r.target === "DROP"),
  );
  const frozen = await start("snapshot");
  expect(
    frozen.devices.r1.acl.FORWARD.rules.some((r) => r.target === "DROP"),
  ).toBe(true);
  expect(frozen.devices.h1.probes.h2.ping.loss_pct).toBe(100);
  await restore();
  expect(last.devices.r1.acl.FORWARD.rules).toHaveLength(0);
  await finish("snapshot");
  await expect(page.locator(".alertbox")).toContainText("Ảnh chụp");
  await inject("ospf_cost_misconfig");
  await wait(() => last.devices.r1.ports.some((p) => p.ospf?.cost === 200));
  await start("direct");
  await restore();
  await wait(terminal, 360000);
  expect(terminal().type).toBe("error");
  expect(terminal().message).toContain("Lab đã thay đổi");
  await expect(page.locator(".diag-body")).toHaveCount(0);
  report.push({ interrupted: "direct", restored: true });
  expect(errors).toEqual([]);
  console.log("RESTORED, stale Direct rejected");
  await writeFile(
    dir + (paid ? "/live-a2-paid.json" : "/live-a2-preview.json"),
    JSON.stringify(report, null, 2),
  );
} catch (e) {
  if (pending)
    await page.request
      .post(url + "/api/control/restore", {
        headers: { Origin: url, "X-NetProbe": "confirm" },
      })
      .catch(() => {});
  await page.screenshot({ path: dir + "/live-a2-error.png", fullPage: true });
  throw e;
} finally {
  await browser.close();
}
