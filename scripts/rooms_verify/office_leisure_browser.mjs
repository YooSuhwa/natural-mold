/** Drive the studio's public leisure controls with two persisted room employees. */
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";

const { chromium, expect: baseExpect } = createRequire(
  new URL("../../frontend/package.json", import.meta.url),
)("@playwright/test");
const expect = baseExpect.configure({ timeout: 20_000 });
const recipes = [
  "coffee",
  "water",
  "read",
  "window",
  "stretch",
  "nap",
  "fishtank",
  "massage",
  "jukebox",
  "plant",
  "magazine",
  "sofaChat",
  "arcade",
  "pingpong",
  "visit",
  "pantryChat",
];
const paired = new Set([
  "sofaChat",
  "arcade",
  "pingpong",
  "visit",
  "pantryChat",
]);
const stages = {
  coffee: ["brewing", "sipping"],
  water: ["filling", "drinking"],
  read: ["collecting", "reading"],
  window: ["watching"],
  stretch: ["stretching"],
  nap: ["sleeping"],
  fishtank: ["watching"],
  massage: ["reclining"],
  jukebox: ["operating"],
  plant: ["lifting", "filling", "watering"],
  magazine: ["reading"],
  sofaChat: ["playing"],
  arcade: ["playing"],
  pingpong: ["playing"],
  visit: ["playing"],
  pantryChat: ["playing"],
};
const [fixturePath, directory, mode, selected = "all", device = "desktop"] =
  process.argv.slice(2);
assert.ok(
  fixturePath && directory && ["complete", "busy", "resync"].includes(mode),
  "Usage: office_leisure_browser.mjs <ready.json> <output> <complete|busy|resync> [all|comma-separated recipes] [desktop|touch]",
);
assert.ok(["desktop", "touch"].includes(device));
const keys = selected === "all" ? recipes : selected.split(",");
assert.ok(keys.length && keys.every((key) => recipes.includes(key)));
const fixture = JSON.parse(readFileSync(fixturePath));
const prefix = join(
  directory,
  device + "-" + mode + "-" + selected.replaceAll(",", "-"),
);
mkdirSync(prefix, { recursive: true });
const browser = await chromium.launch(
  process.platform === "darwin"
    ? { channel: "chromium", args: ["--use-gl=angle", "--use-angle=metal"] }
    : {},
);
let page;
try {
  const context = await browser.newContext({
    baseURL: process.env.OFFICE_APP_URL || fixture.app_url,
    storageState: join(dirname(fixturePath), "manager.state.json"),
    locale: "ko-KR",
    viewport:
      device === "touch"
        ? { width: 390, height: 844 }
        : { width: 1440, height: 900 },
    hasTouch: device === "touch",
    isMobile: device === "touch",
  });
  page = await context.newPage();
  // Preserve the loaded app version during long journeys on a Vite dev gateway.
  await page.routeWebSocket(
    (url) => url.pathname.startsWith("/office/"),
    () => {},
  );
  const errors = [],
    writes = [],
    appearances = new Map();
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("request", (req) => {
    const path = new URL(req.url()).pathname;
    if (!path.startsWith("/api/")) return;
    if (
      !["GET", "HEAD", "OPTIONS"].includes(req.method()) &&
      path !== "/api/auth/refresh"
    )
      writes.push({ method: req.method(), path });
    else if (
      /\/(?:llm|completions|usage|conversations|agent-runs)(?:\/|$)/.test(path)
    )
      writes.push({ method: req.method(), path });
  });
  page.on("response", async (res) => {
    if (res.ok() && new URL(res.url()).pathname.endsWith("/appearance")) {
      const saved = await res.json();
      if (saved.appearance) appearances.set(saved.agent_id, saved);
    }
  });
  const actors = fixture.agent_ids.slice(0, 2);
  const roomPath = "/api/rooms/" + fixture.room_id;
  const authors = await context.request.get(roomPath + "/authors");
  assert.equal(
    authors.status(),
    200,
    "Manager fixture session must access the room",
  );
  const people = (await authors.json()).participants;
  const names = actors.map(
    (id) => people.find((person) => person.id === id).displayName,
  );
  const entry = await page.goto("/office/studio?studioRoom=" + fixture.room_id, {
    waitUntil: "domcontentloaded",
  });
  for (const id of actors)
    await expect.poll(() => appearances.has(id)).toBe(true);
  const build = {
    origin: new URL(page.url()).origin,
    entryScript: await page
      .locator('script[src*="/assets/index-"]')
      .getAttribute("src", { timeout: 800 })
      .catch(() => null),
    entrySHA256: createHash("sha256")
      .update(await entry.body())
      .digest("hex"),
    chromium: browser.version(),
  };
  if (process.env.OFFICE_APP_URL)
    assert.ok(
      build.entryScript,
      "A frozen production build is required for acceptance",
    );
  const before = actors.map((id) => appearances.get(id));
  assert.deepEqual(
    before.map((r) => [r.appearance.shape, r.appearance.hand]),
    [
      ["mini", "book"],
      ["chubby", "pencil"],
    ],
    "Run the phase 4 wardrobe fixture first",
  );
  const panel = page.locator("[data-leisure-panel]");
  const act = (loc) => (device === "touch" ? loc.tap() : loc.click());
  await act(panel.locator("summary"));
  const output = panel.locator("[data-leisure-state]");
  const snapshot = async () =>
    JSON.parse(await output.getAttribute("data-leisure-state"));
  await output.evaluate((el) => {
    window.leisureJourneySteps = {};
    new MutationObserver(() => {
      for (const run of JSON.parse(el.dataset.leisureState).runs) {
        if (run.phase !== "using") continue;
        const used = (window.leisureJourneySteps[run.id] ??= []);
        if (used.at(-1) !== run.step) used.push(run.step);
      }
    }).observe(el, {
      attributes: true,
      attributeFilter: ["data-leisure-state"],
    });
  });
  const employee = panel.locator("[data-leisure-employee]");
  const partner = panel.locator("[data-leisure-partner]");
  const recipe = panel.locator("[data-leisure-recipe]");
  const start = panel.locator("[data-leisure-start]");
  const slots = [];
  for (const name of names) {
    const option = employee.getByRole("option", { name, exact: true });
    await expect(option).toHaveCount(1);
    slots.push(Number(await option.getAttribute("value")));
  }
  const choices = await recipe
    .locator("option")
    .evaluateAll((opts) => opts.map((o) => o.value));
  assert.deepEqual(choices.sort(), [...recipes].sort());
  const automatic = panel.locator("[data-leisure-auto]");
  if (await automatic.isChecked()) await act(automatic);
  const selectEmployee = (i) => employee.selectOption(String(i));
  const work = async (i, status) => {
    await selectEmployee(i);
    await act(panel.locator('[data-leisure-work="' + status + '"]'));
  };
  const resync = async () => {
    await Promise.all([
      page.waitForResponse(
        (res) =>
          new URL(res.url()).pathname === roomPath + "/participants" &&
          res.status() === 200,
      ),
      act(panel.locator("[data-leisure-resync]")),
    ]);
    await expect(panel.locator('[data-leisure-work="idle"]')).toBeEnabled();
  };
  const waitState = async (test, label) => {
    let last;
    await expect
      .poll(
        async () => {
          last = await snapshot();
          return test(last);
        },
        { timeout: 95_000, message: label, intervals: [100, 150, 250] },
      )
      .toBe(true);
    return last;
  };
  const returns = (state, i) =>
    state.members[i].occupied === "desk-" + i &&
    state.members[i].target === "desk-" + i &&
    state.members[i].phase === "using";
  const cases = [];
  function writeReport(complete) {
    writeFileSync(
      join(prefix, "result.json"),
      JSON.stringify(
        {
          complete,
          build,
          device,
          mode,
          requested: keys,
          employees: before.map((r, i) => ({
            slot: slots[i],
            version: r.version,
            shape: r.appearance.shape,
            hand: r.appearance.hand,
          })),
          cases,
          forbiddenRequests: writes,
          pageErrors: errors,
        },
        null,
        2,
      ),
    );
  }
  for (const [i, index] of slots.entries())
    await waitState(
      (state) =>
        Object.entries(before[i].appearance).every(
          ([key, value]) => state.members[index]?.appearance?.[key] === value,
        ),
      "Render the persisted seven-slot wardrobe for " + names[i],
    );
  for (const key of keys) {
    const index = recipes.indexOf(key) % 2;
    const actor = slots[index],
      other = slots[1 - index];
    const members = paired.has(key) ? [actor, other] : [actor];
    const started = Date.now();
    await selectEmployee(actor);
    await recipe.selectOption(key);
    if (paired.has(key)) await partner.selectOption(String(other));
    await work(actor, "unknown");
    await expect(start).toBeDisabled();
    if (paired.has(key)) await work(other, "idle");
    await work(actor, "idle");
    await expect(start).toBeEnabled();
    const resting = await snapshot();
    await act(start);
    const active = await waitState(
      (s) =>
        s.runs.some(
          (r) =>
            r.key === key &&
            r.phase === "using" &&
            members.every((n) => r.actors.includes(n)),
        ),
      key + " reached its reserved place",
    );
    const run = active.runs.find((r) => r.key === key);
    assert.deepEqual([...run.actors].sort(), [...members].sort());
    assert.equal(
      new Set(active.claims.map((c) => c.place)).size,
      active.claims.length,
    );
    if (key === "pingpong" || key === "pantryChat") {
      const prop = key === "pingpong" ? "heldPaddles" : "heldCups";
      await waitState(
        (s) =>
          s.props.pair[prop] === 2 &&
          members.every((n) => !s.members[n].handVisible),
        "Both employees hold the activity props",
      );
    }
    if (mode === "busy" && stages[key].length > 1)
      await waitState(
        (s) =>
          s.runs.some(
            (r) =>
              r.id === run.id &&
              r.phase === "using" &&
              r.step === stages[key].at(-1),
          ),
        key + " began the second part of its journey",
      );
    if (["coffee", "read", "plant", "pingpong", "arcade"].includes(key)) {
      await act(page.getByRole("button", { name: names[index], exact: true }));
      const poseAt = key === "pingpong" ? 0.09 : 0.43;
      await waitState(
        (s) =>
          s.runs.some(
            (r) =>
              r.id === run.id && r.phase === "using" && r.progress >= poseAt,
          ),
        "Show the action after the equipment has reached the employee's hand",
      );
      await page.evaluate(() => scrollTo(0, 0));
      await page.screenshot({ path: join(prefix, key + ".png") });
    }
    if (mode === "resync" && !cases.length) {
      const pattern = "**" + roomPath + "/participants";
      const gate = Promise.withResolvers();
      let requested = false;
      await page.route(pattern, async (route) => {
        requested = true;
        await gate.promise;
        await route.continue().catch(() => {});
      });
      try {
        await act(panel.locator("[data-leisure-resync]"));
        await expect.poll(() => requested).toBe(true);
        await expect(
          panel.locator('[data-leisure-work="idle"]'),
        ).toBeDisabled();
        await waitState(
          (s) =>
            !s.runs.length &&
            !s.claims.length &&
            s.work.every((w) => w === "unknown"),
          "Pause all work while the real roster is reloading",
        );
      } finally {
        gate.resolve();
        await page.unroute(pattern);
      }
      await expect(panel.locator('[data-leisure-work="idle"]')).toBeEnabled();
    } else if (mode === "resync") {
      await resync();
    }
    if (mode === "busy") await work(paired.has(key) ? other : actor, "busy");
    const released = await waitState(
      (s) => !s.runs.some((r) => r.id === run.id),
      key + " released its session",
    );
    const usedSteps = await page.evaluate(
      (id) => window.leisureJourneySteps[id],
      run.id,
    );
    if (mode === "complete")
      assert.deepEqual(
        usedSteps,
        stages[key],
        key + " completed every stage in order",
      );
    if (mode === "resync")
      assert.ok(released.work.every((w) => w === "unknown"));
    if (mode === "busy")
      assert.equal(released.work[paired.has(key) ? other : actor], "busy");
    const returned = await waitState(
      (s) => members.every((n) => returns(s, n)),
      key + " returned every participant to their own desk",
    );
    for (const [i, slot] of slots.entries()) {
      assert.deepEqual(returned.members[slot].appearance, before[i].appearance);
      assert.equal(returned.members[slot].handVisible, true);
    }
    assert.equal(returned.runs.length, 0);
    assert.deepEqual(
      returned.claims,
      resting.claims,
      "Release all reservations for " + key,
    );
    if (returned.props.solo) assert.deepEqual(returned.props.solo.active, []);
    if (returned.props.water) {
      assert.equal(returned.props.water.cup, false);
      assert.equal(returned.props.water.stream, false);
    }
    if (returned.props.pair) {
      assert.equal(returned.props.pair.playingBall, false);
      assert.equal(returned.props.pair.heldPaddles, 0);
      assert.equal(returned.props.pair.heldCups, 0);
      assert.equal(returned.props.pair.visibleBooks, 0);
    }
    if (mode === "busy") {
      if (paired.has(key)) await work(actor, "idle");
      await work(other, "idle");
      if (paired.has(key)) await partner.selectOption(String(actor));
      await act(start);
      await waitState(
        (s) =>
          s.runs.some(
            (r) => r.key === key && r.id !== run.id && r.actors[0] === other,
          ),
        "The other employee can acquire the same facility next",
      );
      await resync();
      await waitState(
        (s) =>
          !s.runs.length &&
          !s.claims.length &&
          slots.every((slot) => returns(s, slot)),
        "Release the next owner's reservation",
      );
    }
    assert.deepEqual(writes, []);
    assert.deepEqual(errors, []);
    const width = device === "touch" ? 390 : 1440;
    assert.deepEqual(
      await page.evaluate(() => [
        window.innerWidth,
        document.documentElement.scrollWidth,
      ]),
      [width, width],
      "Keep the viewport and document at the requested device width",
    );
    cases.push({
      key,
      slots: members,
      steps: usedSteps,
      elapsedMs: Date.now() - started,
      usedProps: active.props,
      releasedProps: returned.props,
    });
    writeReport(false);
    console.log("Passed", mode, key, cases.at(-1).elapsedMs + "ms");
  }
  for (const [i, id] of actors.entries()) {
    const res = await context.request.get(
      roomPath + "/agents/" + id + "/appearance",
    );
    assert.equal(res.status(), 200);
    const after = await res.json();
    assert.equal(after.version, before[i].version);
    assert.deepEqual(after.appearance, before[i].appearance);
  }
  const finalEntry = await context.request.get("/office/studio");
  assert.equal(
    createHash("sha256")
      .update(await finalEntry.body())
      .digest("hex"),
    build.entrySHA256,
    "The office bundle changed during the run",
  );
  writeReport(true);
  await context.close();
} catch (error) {
  if (page && !page.isClosed()) {
    await page
      .screenshot({ path: join(prefix, "failure.png"), timeout: 5000 })
      .catch(() => {});
    const state = await page
      .locator("[data-leisure-state]")
      .getAttribute("data-leisure-state", { timeout: 1000 })
      .catch(() => null);
    if (state) writeFileSync(join(prefix, "failure-state.json"), state);
  }
  throw error;
} finally {
  await browser.close();
}
