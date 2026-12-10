import assert from "node:assert/strict";
import { readFileSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { browserSession } from "./timeline_browser_session.mjs";
const require = createRequire(
  new URL("../../frontend/package.json", import.meta.url),
);
const { chromium, expect } = require("@playwright/test");
const state = JSON.parse(readFileSync(process.argv[2]));
const browser = await chromium.launch();
try {
  const session = await browserSession(
    browser,
    state,
    state.requester,
    state.api_url,
    { width: 1280, height: 900 },
  );
  const page = session.page;
  await page.goto("/projects");
  const target = page
    .locator(
      '[data-sidebar] a[data-room-link][href="/projects/' + state.room + '"]',
    )
    .first();
  await expect(target.getByText("응답 필요", { exact: true })).toBeVisible();
  const index = () =>
    target.evaluate((el) =>
      Array.from(
        el.closest("ul").querySelectorAll("a[data-room-link]"),
      ).indexOf(el),
    );
  assert.equal(await index(), 8);
  await target.click();
  await expect(page).toHaveURL((u) => u.pathname === "/projects/" + state.room);
  await expect(target.getByText("응답 필요", { exact: true })).toBeVisible();
  assert.equal(await index(), 8);
  assert.equal(session.browserErrors.length, 0);
  writeFileSync(
    state.evidence,
    JSON.stringify({ old_room_slot: 9, open_room_slot: 9 }) + "\n",
  );
} finally {
  await browser.close();
}
