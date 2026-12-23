// Separate from test:ui. Only --faults exercises the dedicated lab through its UI.
import { chromium, expect } from "@playwright/test";
import { mkdir, writeFile } from "node:fs/promises";
import { performance } from "node:perf_hooks";

const dir = "../../results/dashboard";
await mkdir(dir, { recursive: true });
const url = "http://127.0.0.1:8081";
const exercise = process.argv.includes("--faults");
const browser = await chromium.launch({
  channel: process.env.BROWSER_CHANNEL || "chrome",
});
const page = await browser.newPage({ viewport: { width: 1440, height: 970 } });
page.setDefaultTimeout(10000);
const errors = [];
page.on("pageerror", (e) => errors.push(e.message));
const frames = [];
let last;
page.on("websocket", (ws) => {
  if (!ws.url().endsWith("/api/stream/live")) return;
  ws.on("framereceived", ({ payload }) => {
    last = JSON.parse(payload.toString());
    frames.push(performance.now());
  });
});
const css = (selector) => page.locator(selector);
const wait = (fn, timeout = 45000) =>
  expect.poll(fn, { timeout, intervals: [250, 500] }).toBeTruthy();
const state = () => last?.control?.phase || "idle";
const connected = () => last?.devices && !last.logError && last.logs.length > 0;
const ports = () => Object.values(last.devices).flatMap((d) => d.ports);
const full = () =>
  Object.values(last.devices)
    .flatMap((d) => d.neighbors || [])
    .filter((n) => n.state.startsWith("Full")).length;
const bgp = () =>
  Object.values(last.devices)
    .flatMap((d) => d.bgp || [])
    .filter((p) => p.state === "Established").length;
function healthy() {
  return (
    connected() &&
    Object.keys(last.devices).length === 11 &&
    ports().length === 22 &&
    ports().every((p) => p.operstate === "UP" && p.mtu === 1500) &&
    full() === 12 &&
    bgp() === 2 &&
    Object.values(last.devices).every((d) =>
      Object.values(d.acl || {}).every(
        (a) => a.policy === "ACCEPT" && !a.rules.length,
      ),
    )
  );
}
const screenshot = async (name) =>
  page.screenshot({ path: dir + "/live-" + name + ".png", fullPage: true });
const report = [];
const filename = dir + (exercise ? "/live-faults.json" : "/live-read.json");
const save = () => writeFile(filename, JSON.stringify(report, null, 2));
let pending = false;
try {
  await page.goto(url);
  const config = await (await page.request.get(url + "/api/config")).json();
  expect(config.live).toBe(true);
  expect(config.control).toBe(exercise);
  expect(config.faults).toHaveLength(8);
  await page.getByLabel("Nguồn dữ liệu").selectOption("live");
  await wait(healthy);
  await expect(css(".unit.up")).toHaveCount(11);
  await expect(css(".wire.up")).toHaveCount(11);
  await expect(css(".established")).toHaveText("Established");
  await expect(css(".logline")).toHaveCount(4);
  const firstFrame = frames.length;
  await wait(() => frames.length > firstFrame);
  // FRR startup messages must not acquire new timestamps on each refresh.
  for (const entry of last.logs)
    expect(entry.message).not.toMatch(/^\d{4}\/\d{2}\/\d{2}\s+\d{2}:/);
  await screenshot(exercise ? "before" : "topology");
  const initial = {
    ports: ports().length,
    ospfPairs: full() / 2,
    bgpPeers: bgp(),
    logs: last.logs.length,
    refreshMs: Math.round(frames[1] - frames[0]),
    controls: config.control,
  };
  console.log(initial);
  report.push(initial);
  await save();
  if (!config.control) {
    const r = await page.request.post(url + "/api/control/restore", {
      headers: { Origin: url, "X-NetProbe": "confirm" },
    });
    expect(r.status()).toBe(403);
  }
  if (exercise) {
    page.on("dialog", (dialog) =>
      dialog.type() === "confirm" && dialog.message().includes("bấm Khôi phục")
        ? dialog.accept()
        : dialog.dismiss(),
    );
    const port = (node, p) =>
      last.devices[node].ports.find((i) => i.ifname === p);
    const rules = (n, chain) => last.devices[n].acl[chain].rules;
    const effects = {
      link_down_local: () =>
        port("r4", "eth3").operstate === "DOWN" &&
        port("h2", "eth1").operstate === "DOWN",
      link_down_remote: () =>
        port("sw1", "eth2").operstate === "DOWN" && full() === 8,
      ospf_cost_misconfig: () => port("r1", "eth2").ospf.cost === 200,
      ospf_mtu_mismatch: () => port("r4", "eth1").mtu === 1400 && full() < 12,
      ospf_timer_mismatch: () =>
        port("r5", "eth2").ospf.hello_interval_ms === 5000 &&
        port("r5", "eth2").ospf.dead_interval_ms === 20000 &&
        full() < 12,
      bgp_neighbor_misconfig: () =>
        bgp() === 0 && last.devices.r1.bgp.some((p) => p.remote_as === 65200),
      bgp_tcp_blocked: () =>
        rules("isp", "INPUT").filter(
          (r) => r.target === "DROP" && r.extra.includes("179"),
        ).length === 2 && bgp() === 0,
      acl_block_traffic: () =>
        rules("r1", "FORWARD").some(
          (r) =>
            r.target === "DROP" &&
            r.source.startsWith("10.1.2.") &&
            r.destination.startsWith("10.1.4."),
        ),
    };
    const startAt = Number(process.env.LIVE_START_AT || 0);
    expect(
      Number.isInteger(startAt) &&
        startAt >= 0 &&
        startAt < config.faults.length,
    ).toBe(true);
    for (const [i, s] of config.faults.entries()) {
      if (i < startAt) continue;
      expect(healthy()).toBe(true);
      expect(["idle", "done"]).toContain(state());
      console.log("START", i, s.id);
      const begin = performance.now();
      await page.getByRole("button", { name: "Gieo lỗi", exact: true }).click();
      await css(".option").nth(i).click();
      pending = true;
      await page
        .getByRole("button", { name: "Xác nhận gieo lỗi", exact: true })
        .click();
      await wait(
        () =>
          last.control?.fault === s.id &&
          ["active", "rejected", "failed"].includes(state()),
      );
      expect(state()).toBe("active");
      await wait(() => state() !== "active" || effects[s.id](), 59000);
      expect(effects[s.id]()).toBeTruthy();
      const observed = {
        fault: s.id,
        fullSides: full(),
        bgpPeers: bgp(),
        down: ports().filter((p) => p.operstate === "DOWN").length,
        observedMs: Math.round(performance.now() - begin),
      };
      await expect(css(".notice").first()).toBeVisible();
      await screenshot(s.id);
      console.log("OBSERVED", JSON.stringify(observed));
      if (s.id === "acl_block_traffic") {
        // A new tab must still show the active fault beyond the old 60s deadline.
        const observedAt = performance.now();
        await page.reload();
        await expect(page.getByLabel("Nguồn dữ liệu")).toHaveValue("live");
        await wait(() => frames.at(-1) > observedAt + 61000, 80000);
        expect(state()).toBe("active");
        expect(effects[s.id]()).toBeTruthy();
      }
      await page
        .getByRole("button", { name: "Khôi phục", exact: true })
        .click();
      await wait(
        () => ["done", "failed", "rejected"].includes(state()),
        155000,
      );
      expect(state()).toBe("done");
      pending = false;
      await wait(healthy);
      await expect(css(".unit.up")).toHaveCount(11);
      const recovered = {
        ...observed,
        recovery: "manual",
        totalMs: Math.round(performance.now() - begin),
      };
      report.push(recovered);
      await save();
      console.log("RESTORED", s.id, recovered.totalMs);
    }
    await screenshot("restored");
  }
  expect(errors).toEqual([]);
} catch (e) {
  console.error("FAIL", state(), last?.control, last?.error);
  if (pending)
    await page.request
      .post(url + "/api/control/restore", {
        headers: { Origin: url, "X-NetProbe": "confirm" },
      })
      .catch(() => {});
  await screenshot("error");
  throw e;
} finally {
  await browser.close();
}
