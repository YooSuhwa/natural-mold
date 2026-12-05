/** Verify the exterior rain using real rendered panes, including reduced motion and touch. */
import { officeStudioUrl } from "./office_studio_url.mjs";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdirSync } from "node:fs";
import { createRequire } from "node:module";
import { join } from "node:path";

const { chromium } = createRequire(
  new URL("../../frontend/package.json", import.meta.url),
)("@playwright/test");
const [url, directory] = process.argv.slice(2);
if (!url || !directory)
  throw Error("Usage: office_weather.mjs <office-url> <output-directory>");
mkdirSync(directory, { recursive: true });
const browser = await chromium.launch(
  process.env.HEADED ? { channel: "chrome", headless: false } : {},
);
try {
  const page = await browser.newPage({
    viewport: { width: 1440, height: 900 },
    deviceScaleFactor: 2,
    locale: "ko-KR",
  });
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("console", (e) => {
    if (e.type() === "error" && /shader|WebGL|program/i.test(e.text()))
      errors.push(e.text());
  });
  await page.goto(officeStudioUrl(url));
  const weather = page.getByRole("group", { name: "창밖 날씨" });
  const sky = page.getByRole("group", { name: "시간대별 조명" });
  const button = (group, name) =>
    group.getByRole("button", { name, exact: true });
  const selected = async (group, label) =>
    assert.equal(
      await button(group, label).getAttribute("aria-pressed"),
      "true",
    );
  await button(weather, "비").waitFor();
  await selected(weather, "맑음");
  await selected(sky, "점심");
  const detail = { x: 901, y: 192, width: 204, height: 112 };
  // Crop only the glass in the default camera; the nearby wall clock has its own motion.
  const glass = { x: 970, y: 225, width: 58, height: 26 };
  const signature = async () =>
    createHash("sha256")
      .update(await page.screenshot({ clip: glass }))
      .digest("hex");
  const settle = () =>
    page.evaluate(
      () =>
        new Promise((r) =>
          requestAnimationFrame(() => requestAnimationFrame(r)),
        ),
    );
  await settle();
  const clear = await signature();
  await page.screenshot({
    path: join(directory, "clear-window.png"),
    clip: detail,
  });
  await button(weather, "비").click();
  await settle();
  await selected(sky, "점심");
  await selected(weather, "비");
  const wet = await signature();
  assert.notEqual(wet, clear);
  await page.waitForTimeout(220);
  assert.notEqual(await signature(), wet, "Rain must move on the window.");
  await page.emulateMedia({ reducedMotion: "reduce" });
  await settle();
  const still = await signature();
  await page.waitForTimeout(220);
  assert.equal(
    await signature(),
    still,
    "Reduced motion must leave rain visible and still.",
  );
  const times = [
    ["아침", "morning"],
    ["점심", "noon"],
    ["저녁", "evening"],
    ["야간 조명", "night"],
  ];
  const skies = new Set();
  for (const [label, key] of times) {
    await button(sky, label).click();
    await page.mouse.move(5, 5);
    await settle();
    await selected(weather, "비");
    await selected(sky, label);
    skies.add(await signature());
    await page.screenshot({
      path: join(directory, "rain-window-" + key + ".png"),
      clip: detail,
    });
    if (key === "noon")
      await page.screenshot({
        path: join(directory, "rain-overview.png"),
        scale: "css",
      });
  }
  assert.equal(skies.size, 4);
  await button(weather, "맑음").click();
  await selected(sky, "야간 조명");
  await button(sky, "점심").click();
  await settle();
  assert.equal(
    await signature(),
    clear,
    "Clearing the weather must restore the original view.",
  );
  const touch = await browser.newPage({
    viewport: { width: 390, height: 844 },
    isMobile: true,
    hasTouch: true,
    locale: "ko-KR",
  });
  await touch.goto(officeStudioUrl(url));
  const phoneWeather = touch.getByRole("group", { name: "창밖 날씨" });
  await button(phoneWeather, "비").tap();
  await selected(phoneWeather, "비");
  assert.equal(
    await touch.evaluate(() => document.documentElement.scrollWidth),
    390,
  );
  await touch.screenshot({ path: join(directory, "rain-touch.png") });
  assert.deepEqual(errors, []);
  console.log(
    "Passed four rainy dayparts, pane motion, reduced motion, clear restore and 390px touch.",
  );
} finally {
  await browser.close();
}
