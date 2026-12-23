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
  const config = await page.evaluate(async () =>
    (await fetch("/api/config")).json(),
  );
  if (config.datasets.v4.length) {
    await expect(page.getByLabel("Dataset", { exact: true })).toHaveValue("v4");
    await css("nav button").nth(2).click();
    await expect(button("Chạy A2")).toBeEnabled({
      enabled: config.a2.configured,
    });
    await expect(css(".investigation")).toBeVisible();
    if (await button("Phát lại A2").count()) {
      await button("Phát lại A2").click();
      await button("Tạm dừng").click();
      await select("Tốc độ phát", "4");
      await button("Tiếp tục").click();
      await expect(css(".call").first()).toBeVisible();
      await expect(css(".unit.checking").first()).toBeVisible();
      await page.getByTitle("Xem ngay kết quả").click();
      await expect(css(".run-badge")).toContainText("Phát lại #1");
      await expect(css(".unit.cause")).toHaveCount(1);
      await css(".call").filter({ hasText: "traceroute" }).first().click();
      await expect(css(".wire.traced").first()).toBeVisible();
      await css(".step-info summary").click();
      await expect(css(".step-info .evidence").first()).toBeVisible();
      await css(".step-info summary").click();
      await css(".diag-body > section:nth-child(2) .evidence button")
        .first()
        .click();
      await expect(css(".evidence pre").first()).toBeVisible();
      await button("So sánh 3 hệ thống").click();
      await expect(css(".compare tbody tr")).toHaveCount(3);
      await expect(css(".compare thead th").last()).toHaveText("Token");
      await expect(css(".meter")).toContainText("Token đầu vào");
      await expect(css("body")).not.toContainText(
        /VietAPI|Đơn giá|Ước tính|mỗi triệu token/i,
      );
      await capture("a2-playback");
      await button("H0").click();
      await expect(css(".run-badge")).toContainText("H0");
      await button("A2").click();
      await select("Lượt đã lưu", "2");
      await button("So sánh 3 hệ thống").click();
      await expect(css(".run-badge")).toContainText("Phát lại #2");
      await button("Phát lại A2").click();
      await expect(css(".call").first()).toBeVisible();
      await select("Mức nhiễu", "N0");
      await expect(button("Phát lại A2")).toBeEnabled();
      await expect(css(".call")).toHaveCount(0);
      await expect(css(".compare")).toHaveCount(0);
      await select("Lượt đã lưu", "3");
      await button("Phát lại A2").click();
      await page.getByTitle("Xem ngay kết quả").click();
      await expect(css(".run-badge")).toContainText("Phát lại #3");
      await page.setViewportSize({ width: 390, height: 844 });
      await capture("a2-mobile");
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth),
      ).toBeLessThanOrEqual(390);
      await page.setViewportSize({ width: 1440, height: 960 });
    }
    await css("nav button").first().click();
  }
  if (config.datasets.v3.length) {
    await select("Dataset", "v3");
    await select("Incident", "inc_0013");
  }
  await select("Mức nhiễu", "N2");
  await expect(css(".count")).toHaveText(/5.000/);
  await capture("replay");
  await css(".wire-label").first().click();
  await expect(css(".end")).toHaveCount(2);
  for (const end of await css(".end").all()) {
    await expect(end).toContainText("Lỗi RX / TX");
    await expect(end).toContainText("Gói bị loại RX / TX");
    await expect(end).not.toContainText("Gói RX / TX");
  }
  await css(".end button").first().click();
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
    "PASS: simulation, topology, fault, restore, replay, logs, H0/E2, A2 controls, dark, locked live, mobile",
  );
} catch (err) {
  await capture("failure");
  throw err;
} finally {
  await browser.close();
}
