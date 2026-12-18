import { chromium, expect } from "@playwright/test";
import { mkdir } from "node:fs/promises";
const folder = "../../results/dashboard";
await mkdir(folder, { recursive: true });
const browser = await chromium.launch({
  channel: process.env.BROWSER_CHANNEL || "chrome",
  headless: true,
});
const page = await browser.newPage({ viewport: { width: 1440, height: 960 } });
page.setDefaultTimeout(6000);
const errors = [];
page.on("pageerror", (e) => {
  errors.push(e.message);
  console.error(e.message);
});
page.on("console", (msg) => {
  if (msg.type() === "error") console.error(msg.text());
});
const css = (s) => page.locator(s);
const button = (name) => page.getByRole("button", { name, exact: true });
const select = (name, value) =>
  page.getByLabel(name, { exact: true }).selectOption(value);
async function capture(name) {
  await page.evaluate(() => document.fonts.ready);
  await page.waitForTimeout(550);
  await page.screenshot({ path: folder + "/" + name + ".png", fullPage: true });
}
try {
  await page.goto(process.env.BASE_URL || "http://127.0.0.1:8080/");
  await expect(css(".unit")).toHaveCount(11);
  await expect(css(".wire")).toHaveCount(11);
  await capture("topology");
  const deviation = await css(".react-flow__edge-path").evaluateAll((paths) =>
    Math.max(
      ...paths.map((path) => {
        const source = path.getPointAtLength(0),
          target = path.getPointAtLength(path.getTotalLength());
        const dx = Math.abs(source.x - target.x),
          dy = Math.abs(source.y - target.y);
        return dx < 80 || dy < 80 ? Math.min(dx, dy) : 0;
      }),
    ),
  );
  expect(deviation).toBeLessThan(2);
  await button("Hiển thị").click();
  await button("Tên cổng").click();
  await expect(css(".wire-label")).toHaveCount(22);
  await button("Hiển thị").click();
  await button("Địa chỉ mạng").click();
  await css(".wire-label").first().click();
  await expect(css(".end")).toHaveCount(2);
  await css('.react-flow__node[data-id="r4"]').click();
  await expect(css(".device-title h2")).toHaveText("R4");
  await css(".port").first().click();
  await expect(css(".end")).toHaveCount(2);
  await button("Mô phỏng lỗi").click();
  await expect(css(".option")).toHaveCount(8);
  await button("Bắt đầu mô phỏng").click();
  await expect(css(".wire.down")).toHaveCount(1);
  await capture("fault");
  await css(".danger").click();
  await expect(css(".wire.down")).toHaveCount(0);
  await expect(css(".logline").first()).toContainText("Đã khôi phục");
  await select("Nguồn dữ liệu", "replay");
  await select("Incident", "inc_0013");
  await select("Mức nhiễu", "N2");
  await expect(css(".count")).toHaveText(/5.000/);
  await capture("replay");
  await select("Thiết bị", "h2");
  await button("Ping & Traceroute").click();
  await expect(css("details")).toHaveCount(6);
  await button("Xem tất cả").click();
  await select("Lọc thiết bị", "r1");
  await expect(css(".logline strong").first()).toHaveText("R1");
  await select("Tiến trình", "ospfd");
  await expect(css(".logline code").first()).toHaveText("ospfd");
  await css(".search input").fill("impossible-search-xyz");
  await expect(css(".empty")).toBeVisible();
  await button("Đặt lại").click();
  await expect(css(".logline")).toHaveCount(40);
  await css("nav button").nth(2).click();
  for (const s of ["H0", "E2"]) {
    await button("Chạy " + s).click();
    await expect(css(".diag-body h4").first()).toContainText(s + " ·");
    const count = await css(".call").count();
    expect(count).toBeGreaterThan(0);
    expect(count).toBeLessThanOrEqual(15);
  }
  await capture("diagnosis");
  await css(".candidate").first().click();
  await expect(css(".unit.active")).toHaveCount(1);
  await page.getByTitle("Đổi giao diện sáng tối").click();
  await capture("dark");
  await select("Nguồn dữ liệu", "live");
  await expect(css(".offline")).toContainText("Live đang khóa");
  await expect(css(".unit")).toHaveCount(0);
  await button("Mở mô phỏng").click();
  await page.getByTitle("Đổi giao diện sáng tối").click();
  await expect(css(".unit")).toHaveCount(11);
  await page.setViewportSize({ width: 390, height: 844 });
  await capture("mobile");
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth),
  ).toBeLessThanOrEqual(390);
  expect(errors).toEqual([]);
  console.log(
    "PASS: simulation, topology, fault, restore, replay, logs, H0/E2, dark, locked live, mobile",
  );
} catch (err) {
  await capture("failure");
  throw err;
} finally {
  await browser.close();
}
