/** Navigate the public studio UI. Run against a production preview or Vite dev server. */
import { officeStudioUrl } from "./office_studio_url.mjs";
import assert from "node:assert/strict";
import { mkdirSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { join } from "node:path";
const { chromium, expect } = createRequire(
  new URL("../../frontend/package.json", import.meta.url),
)("@playwright/test");
const [url, output] = process.argv.slice(2);
if (!url || !output)
  throw Error(
    "Usage: node scripts/rooms_verify/office_doors_browser.mjs <url> <output>",
  );

const doorNames = { entrance: "현관으로 나가기", greenhouse: "온실 들어가기" };
const staff = [
  { index: 1, shape: "mini", radius: 0.563 },
  { index: 3, shape: "chubby", radius: 0.783 },
];
const deadline = 60000;
mkdirSync(output, { recursive: true });
const browser = await chromium.launch({
  ...(process.env.HEADED ? { headless: false, channel: "chrome" } : {}),
  args: [
    "--disable-background-timer-throttling",
    "--disable-renderer-backgrounding",
  ],
});

async function exercise(person) {
  const context = await browser.newContext({
    viewport: { width: 1350, height: 890 },
    locale: "ko-KR",
    ...(process.env.RECORD_DOORS
      ? { recordVideo: { dir: output, size: { width: 1350, height: 890 } } }
      : {}),
  });
  const page = await context.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  const results = [];
  try {
    await page.goto(officeStudioUrl(url));
    const button = (name) => page.getByRole("button", { name, exact: true });
    await button("몰디 " + (person.index + 1)).click();
    const status = page.locator("[data-door-employee]");
    await expect(status).toHaveAttribute(
      "data-door-employee",
      "studio-" + (person.index + 1),
    );
    // Record each UI update atomically, including short opening/closing transitions.
    await status.evaluate((el) => {
      window.doorSamples = [];
      const record = () => {
        const d = el.dataset;
        window.doorSamples.push({
          t: Math.round(performance.now()),
          x: Number(d.x),
          z: Number(d.z),
          entrance: Number(d.entranceOpen),
          greenhouse: Number(d.greenhouseOpen),
          place: d.place,
        });
      };
      new MutationObserver(record).observe(el, { attributes: true });
      record();
    });
    for (const [door, label] of Object.entries(doorNames)) {
      for (const inbound of [false, true]) {
        const stage = inbound ? "return" : "visit";
        const destination = inbound ? "desk-" + person.index : door;
        const openAttr = "data-" + door + "-open";
        const z = door === "greenhouse" ? 5.5 : 0;
        await expect(status).toHaveAttribute(openAttr, /^0(?:\.0+)?$/, {
          timeout: deadline,
        });
        await page.evaluate(() => window.doorSamples.splice(0));
        await button(inbound ? "책상으로 돌아오기" : label).click();
        const prefix = join(output, person.shape + "-" + door + "-" + stage);
        await page
          .locator("canvas")
          .screenshot({ path: prefix + "-closed.png" });
        await page.waitForFunction(
          ({ door, z }) => {
            const a = window.doorSamples.at(-1);
            return (
              a &&
              a[door] > 0.95 &&
              Math.abs(a.x + 13.75) < 0.6 &&
              Math.abs(a.z - z) < 1
            );
          },
          { door, z },
          { timeout: deadline },
        );
        await page
          .locator("canvas")
          .screenshot({ path: prefix + "-crossing.png" });
        await expect(status).toHaveAttribute("data-place", destination, {
          timeout: deadline,
        });
        await expect(status).toHaveAttribute("data-moving", "false", {
          timeout: deadline,
        });
        await expect(status).toHaveAttribute(openAttr, /^0(?:\.0+)?$/, {
          timeout: deadline,
        });
        await page
          .locator("canvas")
          .screenshot({ path: prefix + "-arrived.png" });
        const samples = await page.evaluate(() => window.doorSamples.slice());
        const inPassage = samples.filter(
          (s) =>
            Math.abs(s.x + 13.75) < person.radius && Math.abs(s.z - z) < 0.9,
        );
        assert.ok(inPassage.length, "Missing samples at " + prefix);
        assert.ok(
          inPassage.every((s) => s[door] >= 0.999),
          "Door moved against an occupant at " + prefix,
        );
        assert.ok(
          samples.some((s) => s[door] > 0 && s[door] < 0.999),
          "Door snapped open at " + prefix,
        );
        const afterThreshold = samples.slice(
          samples.indexOf(inPassage.at(-1)) + 1,
        );
        assert.ok(
          afterThreshold.some((s) => s[door] > 0 && s[door] < 0.999),
          "Door did not retract smoothly at " + prefix,
        );
        assert.ok(
          inbound ? samples.at(-1).x > -13.75 : samples.at(-1).x < -13.75,
        );
        results.push({
          shape: person.shape,
          door,
          stage,
          destination,
          samples: samples.length,
          thresholdSamples: inPassage.length,
          minOpenAtThreshold: Math.min(...inPassage.map((s) => s[door])),
          crossingMs: inPassage[0].t,
          arrivalMs: samples.at(-1).t,
        });
        console.log("Passed", person.shape, door, stage);
      }
    }
    if (person.shape === "chubby") {
      await page.getByText("취수와 업무 복귀 검수", { exact: true }).click();
      await page
        .getByRole("combobox", { name: "직원" })
        .selectOption(String(person.index));
      await button(doorNames.greenhouse).click();
      await button("몰디 2").click();
      await expect(button(doorNames.greenhouse)).toBeDisabled();
      await expect(button(doorNames.entrance)).toBeEnabled();
      await button("몰디 4").click();
      await page.waitForFunction(
        () => {
          const state = document.querySelector("[data-door-employee]")?.dataset;
          return (
            state &&
            Number(state.x) < -13.75 &&
            Number(state.greenhouseOpen) === 1
          );
        },
        null,
        { timeout: deadline },
      );
      await button("시험 업무 배정").click();
      await expect(status).toHaveAttribute("data-place", "desk-3", {
        timeout: deadline,
      });
      await expect(status).toHaveAttribute("data-moving", "false", {
        timeout: deadline,
      });
      await expect(status).toHaveAttribute(
        "data-greenhouse-open",
        /^0(?:\.0+)?$/,
        { timeout: deadline },
      );
      await button("몰디 2").click();
      await expect(button(doorNames.greenhouse)).toBeEnabled();
      console.log(
        "Passed exclusive destination and interruption during greenhouse crossing",
      );
    }
    assert.deepEqual(errors, []);
    return results;
  } catch (error) {
    const status = await page
      .locator("[data-door-employee]")
      .evaluateAll((nodes) => nodes.map((node) => ({ ...node.dataset })));
    throw new Error(
      person.shape + " door check failed: " + JSON.stringify(status),
      { cause: error },
    );
  } finally {
    const video = page.video();
    await context.close();
    if (video) {
      await video.saveAs(join(output, person.shape + "-roundtrips.webm"));
      await video.delete();
    }
  }
}
try {
  const results = [];
  for (const person of staff) results.push(...(await exercise(person)));
  writeFileSync(
    join(output, "browser-roundtrips.json"),
    JSON.stringify(results, null, 2),
  );
} finally {
  await browser.close();
}
