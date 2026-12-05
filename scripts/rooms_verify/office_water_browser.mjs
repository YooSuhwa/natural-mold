import { officeStudioUrl } from "./office_studio_url.mjs";
import { createRequire } from "node:module";
import fs from "node:fs";
const { chromium, expect } = createRequire(
  new URL("../../frontend/package.json", import.meta.url),
)("@playwright/test");
const [url, dir] = process.argv.slice(2);
if (!url || !dir)
  throw Error(
    "Usage: node scripts/rooms_verify/office_water_browser.mjs <office-url> <output>",
  );
fs.mkdirSync(dir, { recursive: true });
(async () => {
  const browser = await chromium.launch({
    headless: !process.env.HEADED,
    channel: process.env.HEADED ? "chrome" : undefined,
  });
  try {
    const page = await browser.newPage({
      viewport: { width: 1300, height: 850 },
      locale: "ko-KR",
    });
    const errors = [];
    page.on("pageerror", (e) => errors.push(String(e)));
    for (const phase of ["approaching", "filling", "drinking"]) {
      await page.goto(officeStudioUrl(url));
      const click = (text) =>
        page.getByRole("button", { name: text, exact: true }).click();
      await page.getByText("이동 검수", { exact: true }).click();
      await click("이동 경로와 자리 표시");
      await page.getByText("취수와 업무 복귀 검수", { exact: true }).click();
      const who = page.getByRole("combobox"),
        state = page.locator("output[data-work]");
      await expect(
        page.getByRole("button", { name: "물 마시기", exact: true }),
      ).toBeDisabled();
      await click("업무 없음 확인");
      await click("물 마시기");
      await who.selectOption("1");
      await click("업무 없음 확인");
      await click("물 마시기");
      await who.selectOption("0");
      await expect(state).toHaveAttribute("data-phase", phase, {
        timeout: 85000,
      });
      if (phase !== "approaching") {
        await expect(state).toHaveAttribute("data-cup", "true");
        await expect(state).toHaveAttribute(
          "data-stream",
          String(phase === "filling"),
        );
        await click("정수기 정면");
        await page.screenshot({ path: dir + "/" + phase + "-front.png" });
        await click("정수기 측면");
        await page.screenshot({ path: dir + "/" + phase + ".png" });
      }
      await click("시험 업무 배정");
      await expect(state).toHaveAttribute("data-work", "busy");
      await expect(state).toHaveAttribute("data-owner", "1");
      await expect(state).toHaveAttribute("data-cup", "false");
      await expect(state).toHaveAttribute("data-stream", "false");
      await expect(state).toHaveAttribute("data-phase", "filling", {
        timeout: 85000,
      });
      await expect(
        page.locator(
          'li[data-place="desk-0"][data-target="desk-0"][data-phase="using"]',
        ),
      ).toBeVisible({ timeout: 85000 });
      await expect(
        page.locator(
          'li[data-place="desk-1"][data-target="desk-1"][data-phase="using"]',
        ),
      ).toBeVisible({ timeout: 85000 });
      await expect(state).toHaveAttribute("data-owner", "");
      await expect(state).toHaveAttribute("data-cup", "false");
      await expect(state).toHaveAttribute("data-stream", "false");
      console.log("PASSED", phase);
    }
    if (errors.length) throw Error(errors.join("\n"));
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
