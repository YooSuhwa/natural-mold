/** Measure the real six-employee scene using the observer hook shipped with Three.js. */
import assert from "node:assert/strict";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { join } from "node:path";
import { createRequire } from "node:module";
import { setTimeout as delay } from "node:timers/promises";

const { chromium, expect } = createRequire(new URL("../../frontend/package.json", import.meta.url))(
  "@playwright/test",
);
const [fixtureDir, baseURL, out, device, control] = process.argv.slice(2);
if (!fixtureDir || !baseURL || !out || !["desktop", "touch"].includes(device))
  throw Error(
    "Usage: node office_leisure_perf.mjs <fixture-directory> <origin> <output> desktop|touch [baseline]",
  );
const baseline = control === "baseline";
const duration = baseline ? 30_000 : 300_000;
const fixture = JSON.parse(await readFile(join(fixtureDir, "ready.json")));
const touch = device === "touch";
const viewport = touch ? { width: 390, height: 844 } : { width: 1440, height: 900 };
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
const output = join(out, (baseline ? "baseline-" : "") + device + ".json");
await mkdir(out, { recursive: true });
// Chrome launched by Playwright keeps focus emulation enabled even on an inactive tab.
// Attach without overrides to exercise native visibilitychange events on a fresh profile.
const profile = await mkdtemp(join(os.tmpdir(), "moldy-office-perf-"));
const binary =
  process.env.CHROME_BIN ??
  (process.platform === "darwin"
    ? "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    : chromium.executablePath());
const chrome = spawn(
  binary,
  [
    "--remote-debugging-port=0",
    "--remote-debugging-address=127.0.0.1",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-backgrounding-occluded-windows",
    "--user-data-dir=" + profile,
    "about:blank",
  ],
  { stdio: "ignore" },
);
const stopped = once(chrome, "exit");
async function attach() {
  for (let i = 0; i < 100; i++) {
    if (chrome.exitCode !== null)
      throw Error("Chrome terminated before opening its local debug port");
    const portFile = await readFile(join(profile, "DevToolsActivePort"), "utf8").catch(() => "");
    if (portFile)
      return chromium.connectOverCDP("http://127.0.0.1:" + portFile.split("\n")[0], {
        noDefaults: true,
      });
    await delay(100);
  }
  throw Error("Chrome did not open a local debugging port");
}
const browser = await attach();
const report = {
  device,
  touch,
  viewport,
  origin: baseURL,
  browser: browser.version(),
  cpu: os.cpus()[0].model,
  ramGiB: Math.round(os.totalmem() / 2 ** 30),
  durationMs: duration,
  appearances: {},
  windows: [],
  scenarios: [],
  errors: [],
  unexpectedWrites: [],
  start: new Date().toISOString(),
};

// Count frames actually drawn by Three. Browser animation callbacks alone may outlive the scene.
function installProbe() {
  const hook = new EventTarget();
  window.__THREE_DEVTOOLS__ = hook;
  let renderer, scene, previous, lastRendered, begun;
  let measuring = false;
  const intervals = [],
    visibilityChanges = [];
  let geomMin = Infinity,
    geomMax = 0,
    texMin = Infinity,
    texMax = 0,
    liveSamples = 0;
  const frameWidths = new Set();
  hook.addEventListener("observe", ({ detail }) => {
    if (detail.isWebGLRenderer && detail.domElement.matches("section canvas")) renderer = detail;
    if (detail.isScene) scene = detail;
  });
  const frame = (ms) => {
    if (measuring && !document.hidden && renderer && renderer.info.render.frame !== lastRendered) {
      if (previous !== undefined) intervals.push(ms - previous);
      previous = ms;
      lastRendered = renderer.info.render.frame;
      const mem = renderer.info.memory;
      geomMin = Math.min(geomMin, mem.geometries);
      geomMax = Math.max(geomMax, mem.geometries);
      texMin = Math.min(texMin, mem.textures);
      texMax = Math.max(texMax, mem.textures);
      frameWidths.add(renderer.domElement.width);
      liveSamples++;
    }
    requestAnimationFrame(frame);
  };
  requestAnimationFrame(frame);
  document.addEventListener("visibilitychange", () => {
    if (measuring)
      visibilityChanges.push({
        atMs: performance.now() - begun,
        state: document.visibilityState,
      });
    previous = undefined;
  });
  function snapshot() {
    const canvas = renderer.domElement;
    const actors = [];
    scene.traverse((obj) => {
      if (obj.userData.employeeId)
        actors.push({
          id: obj.userData.employeeId,
          scale: obj.scale.toArray(),
        });
    });
    const gl = renderer.getContext(),
      gpuInfo = gl.getExtension("WEBGL_debug_renderer_info");
    return {
      actors,
      frames: renderer.info.render.frame,
      draws: renderer.info.render.calls,
      ...renderer.info.memory,
      pixels: [canvas.width, canvas.height],
      contextLost: gl.isContextLost(),
      gpu: gl.getParameter(gpuInfo ? gpuInfo.UNMASKED_RENDERER_WEBGL : gl.RENDERER),
      visibility: document.visibilityState,
    };
  }
  window.officePerf = {
    ready: () => !!renderer && !!scene && renderer.info.render.frame > 6,
    snapshot,
    start() {
      measuring = true;
      previous = undefined;
      begun = performance.now();
    },
    finish() {
      measuring = false;
      const sum = intervals.reduce((a, b) => a + b, 0);
      const sorted = [...intervals].sort((a, b) => a - b);
      const quantile = (n) => sorted[Math.ceil(sorted.length * n) - 1];
      return {
        elapsedMs: performance.now() - begun,
        renderedFrames: intervals.length,
        fps: (intervals.length * 1000) / sum,
        p50Ms: quantile(0.5),
        p95Ms: quantile(0.95),
        p99Ms: quantile(0.99),
        maxMs: sorted.at(-1),
        over50Ms: intervals.filter((n) => n > 50).length,
        visibilityChanges,
        frameWidths: [...frameWidths],
        geomMin,
        geomMax,
        texMin,
        texMax,
        liveSamples,
      };
    },
  };
}

const context = browser.contexts()[0];
const storage = JSON.parse(await readFile(join(fixtureDir, "manager.state.json")));
await context.addCookies(storage.cookies);
await context.addInitScript(installProbe);
const raw = await browser.newBrowserCDPSession();
const sessions = new WeakMap();
const savedPerPage = new WeakMap();
const roomUrl = new URL("/office/studio?studioRoom=" + fixture.room_id, baseURL).href;
async function metricsOverride(session) {
  await session.send("Emulation.setDeviceMetricsOverride", {
    ...viewport,
    deviceScaleFactor: 1,
    mobile: touch,
    screenWidth: viewport.width,
    screenHeight: viewport.height,
  });
  await session.send("Emulation.setTouchEmulationEnabled", {
    enabled: touch,
    maxTouchPoints: touch ? 5 : 1,
  });
}
async function configure(page) {
  const session = await context.newCDPSession(page);
  sessions.set(page, session);
  await metricsOverride(session);
  await session.send("Performance.enable");
  return session;
}
async function click(loc) {
  if (!touch) return loc.click();
  await expect(loc).toBeEnabled();
  await loc.scrollIntoViewIfNeeded();
  const box = await loc.boundingBox();
  assert.ok(box);
  const session = sessions.get(loc.page());
  await session.send("Input.dispatchTouchEvent", {
    type: "touchStart",
    touchPoints: [{ x: box.x + box.width / 2, y: box.y + box.height / 2, id: 1 }],
  });
  await session.send("Input.dispatchTouchEvent", {
    type: "touchEnd",
    touchPoints: [],
  });
}
function track(page) {
  const received = new Set();
  savedPerPage.set(page, received);
  page.on("pageerror", (e) => report.errors.push(e.message));
  page.on("console", (msg) => {
    if (msg.type() === "error" && /WebGL|shader|GPU/i.test(msg.text()))
      report.errors.push(msg.text());
  });
  page.on("request", (req) => {
    const p = new URL(req.url()).pathname;
    if (
      p.startsWith("/api/") &&
      !["OPTIONS", "GET", "HEAD"].includes(req.method()) &&
      !/\/auth\/(refresh|session)/.test(p)
    )
      report.unexpectedWrites.push({ method: req.method(), path: p });
  });
  page.on("response", async (res) => {
    const path = new URL(res.url()).pathname;
    if (res.status() !== 200 || !path.endsWith("/appearance")) return;
    try {
      const data = await res.json();
      if (data.appearance) received.add(data.agent_id);
      if (data.appearance)
        report.appearances[data.agent_id] = {
          version: data.version,
          shape: data.appearance.shape,
          hand: data.appearance.hand,
          tint: data.appearance.tint,
        };
    } catch {
      /* Navigation may dispose the previous response body. */
    }
  });
}
async function enter(page) {
  await page.goto(roomUrl, { waitUntil: "domcontentloaded" });
  await page.waitForFunction(() => window.officePerf.ready(), undefined, {
    timeout: 45_000,
  });
  await expect(page.getByRole("button", { name: "전체 보기", exact: true })).toBeEnabled();
  assert.equal((await page.evaluate(() => window.officePerf.snapshot())).actors.length, 6);
  const deadline = Date.now() + 20_000;
  while (savedPerPage.get(page).size < 2 && Date.now() < deadline) await delay(150);
  assert.ok(savedPerPage.get(page).size >= 2, "Two saved looks must be delivered by the real API");
  await delay(1000);
}
async function sample(page, cdp) {
  const metrics = await cdp.send("Performance.getMetrics");
  const { JSHeapUsedSize, Nodes } = Object.fromEntries(
    metrics.metrics.map(({ name, value }) => [name, value]),
  );
  return {
    time: Date.now(),
    hostLoad1Min: os.loadavg()[0],
    jsHeapMiB: JSHeapUsedSize / 2 ** 20,
    nodes: Nodes,
    ...(await page.evaluate(() => window.officePerf.snapshot())),
  };
}
async function plotPeriod(page, step) {
  const names = ["아침", "점심", "저녁", "야간 조명"];
  const label = names[step % names.length];
  const button = page.getByRole("button", { name: label, exact: true });
  await click(button);
  await expect(button).toHaveAttribute("aria-pressed", "true");
  return label;
}
async function prepareLeisure(page) {
  const panel = page.locator("[data-leisure-panel]");
  await click(panel.locator("summary"));
  const auto = panel.locator("[data-leisure-auto]");
  if (await auto.isChecked()) await click(auto);
  const state = JSON.parse(
    await panel.locator("output[data-leisure-state]").getAttribute("data-leisure-state"),
  );
  report.slots = Object.entries(report.appearances).map(([agent, saved]) => {
    const index = state.members.findIndex(
      ({ appearance }) =>
        appearance.shape === saved.shape &&
        appearance.hand === saved.hand &&
        appearance.tint === saved.tint,
    );
    assert.ok(index >= 0, "Saved wardrobe is missing from the actual cast");
    return { agent, index };
  });
  report.slots.sort((a, b) => a.index - b.index);
  assert.equal(new Set(report.slots.map((s) => s.index)).size, 2);
  return panel;
}
async function startRecipe(panel, recipe, index) {
  const staff = panel.locator("select[data-leisure-employee]");
  const actor = String(report.slots[index % 2].index),
    partner = String(report.slots[(index + 1) % 2].index);
  for (const slot of [partner, actor]) {
    await staff.selectOption(slot);
    await click(panel.locator('[data-leisure-work="busy"]'));
    await click(panel.locator('[data-leisure-work="idle"]'));
  }
  await panel.locator("select[data-leisure-recipe]").selectOption(recipe);
  const mate = panel.locator("select[data-leisure-partner]");
  if ((await mate.isVisible()) && (await mate.isEnabled())) await mate.selectOption(partner);
  const start = panel.locator("button[data-leisure-start]");
  await expect(start).toBeEnabled({ timeout: 25_000 });
  const state = panel.locator("output[data-leisure-state]");
  const running = async () => {
    const value = JSON.parse(await state.getAttribute("data-leisure-state"));
    return value.runs.some((run) => run.key === recipe && run.actors.includes(Number(actor)));
  };
  // A previous user may still be walking back to their desk after releasing a pair activity.
  await expect
    .poll(
      async () => {
        if (await running()) return true;
        if (await start.isEnabled()) await click(start);
        return running();
      },
      { timeout: 45_000, intervals: [250, 500, 1000] },
    )
    .toBe(true);
  return { recipe, actor, partner };
}
async function hideAndReturn(page, panel) {
  const activeState = async () => {
    if (!panel) return null;
    const state = JSON.parse(
      await panel.locator("output[data-leisure-state]").getAttribute("data-leisure-state"),
    );
    return state.runs.find((r) => r.key === "stretch") ?? null;
  };
  if (panel) {
    await startRecipe(panel, "stretch", 0);
    await expect.poll(async () => (await activeState())?.phase).toBe("using");
  }
  const { targetId } = await raw.send("Target.createTarget", {
    url: "about:blank",
    newWindow: false,
    background: false,
  });
  await expect.poll(() => page.evaluate(() => document.hidden), { timeout: 8_000 }).toBe(true);
  // Chrome coalesces the React status poll to one second in a background tab.
  // Read the first reflected hidden-frame state before comparing a later poll.
  await delay(1600);
  const suspended = await activeState();
  const a = await page.evaluate(() => window.officePerf.snapshot().frames);
  await delay(1800);
  const b = await page.evaluate(() => window.officePerf.snapshot().frames);
  assert.equal(a, b, "The hidden office kept rendering");
  if (panel) {
    assert.ok(suspended, "No active break was sampled while hidden");
    assert.deepEqual(await activeState(), suspended, "The hidden action advanced");
  }
  await raw.send("Target.closeTarget", { targetId });
  await page.waitForFunction(
    (old) => !document.hidden && window.officePerf.snapshot().frames > old + 3,
    b,
  );
  const c = await page.evaluate(() => window.officePerf.snapshot().frames);
  return {
    framesAtHide: a,
    after1800ms: b,
    afterForeground: c,
    suspended,
    afterReturn: await activeState(),
  };
}
try {
  const page = context.pages()[0];
  track(page);
  const cdp = await configure(page);
  await enter(page);
  await cdp.send("HeapProfiler.collectGarbage");
  report.initial = await sample(page, cdp);
  report.bundle = await page.evaluate(() =>
    performance
      .getEntriesByType("resource")
      .map((resource) => new URL(resource.name).pathname)
      .filter((path) => path.startsWith("/office/assets/") && path.endsWith(".js"))
      .sort(),
  );
  const panel = baseline ? null : await prepareLeisure(page);
  report.visibility = await hideAndReturn(page, panel);
  await metricsOverride(cdp);
  await page.waitForFunction(
    (width) => window.officePerf.snapshot().pixels[0] === width,
    viewport.width,
  );
  const capture = async (suffix) => {
    const { data } = await cdp.send("Page.captureScreenshot", { format: "png", fromSurface: true });
    await writeFile(
      join(out, (baseline ? "baseline-" : "") + device + "-" + suffix + ".png"),
      Buffer.from(data, "base64"),
    );
  };
  await capture("start");
  assert.equal((await page.evaluate(() => window.officePerf.snapshot())).pixels[0], viewport.width);
  await page.evaluate(() => window.officePerf.start());
  const start = Date.now();
  for (let i = 0; i < (baseline ? 4 : recipes.length); i++) {
    const due = start + (duration * i) / (baseline ? 4 : recipes.length);
    await delay(Math.max(0, due - Date.now()));
    const light = await plotPeriod(page, i);
    if (panel && !(await panel.evaluate((el) => el.open))) await click(panel.locator("summary"));
    const change = baseline ? {} : await startRecipe(panel, recipes[i], i);
    if (panel) {
      await click(panel.locator("summary"));
      await click(page.getByRole("button", { name: "전체 보기", exact: true }));
      await page.evaluate(
        () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))),
      );
    }
    report.scenarios.push({ atMs: Date.now() - start, light, ...change });
    report.windows.push(await sample(page, cdp));
    await writeFile(output, JSON.stringify(report, null, 2));
  }
  await delay(Math.max(0, start + duration - Date.now()));
  report.measurement = await page.evaluate(() => window.officePerf.finish());
  await capture("end");
  assert.deepEqual(
    report.measurement.frameWidths,
    [viewport.width],
    "Renderer viewport changed during the sample",
  );
  assert.ok(
    report.measurement.renderedFrames > 0 && report.measurement.elapsedMs >= duration - 150,
  );
  assert.deepEqual(
    report.measurement.visibilityChanges,
    [],
    "Unexpected backgrounding during the foreground sample",
  );
  assert.ok(
    report.windows.every((m) => !m.contextLost && m.actors.length === 6 && m.geometries > 0),
  );
  await cdp.send("HeapProfiler.collectGarbage");
  report.afterGarbageCollection = await sample(page, cdp);
  // Closing a real page destroys its target. Re-entry must start one healthy, fresh renderer.
  const tabSession = await browser.newBrowserCDPSession();
  const { targetInfo } = await cdp.send("Target.getTargetInfo");
  const targetId = targetInfo.targetId;
  const [next] = await Promise.all([
    context.waitForEvent("page"),
    raw.send("Target.createTarget", { url: "about:blank", background: false }),
  ]);
  await page.close();
  await expect
    .poll(async () =>
      (await tabSession.send("Target.getTargets")).targetInfos.some((t) => t.targetId === targetId),
    )
    .toBe(false);
  track(next);
  const freshSession = await configure(next);
  await enter(next);
  await freshSession.send("HeapProfiler.collectGarbage");
  report.reopened = await sample(next, freshSession);
  assert.deepEqual(report.reopened.actors, report.initial.actors);
  assert.equal(report.reopened.geometries, report.initial.geometries);
  assert.equal(report.reopened.textures, report.initial.textures);
  report.tabDestroyed = true;
  assert.deepEqual(report.errors, []);
  assert.deepEqual(report.unexpectedWrites, []);
  report.accepted = true;
} catch (e) {
  report.failure = String(e);
  throw e;
} finally {
  report.end = new Date().toISOString();
  await writeFile(output, JSON.stringify(report, null, 2));
  console.log(
    JSON.stringify({
      device,
      measurement: report.measurement,
      accepted: !!report.accepted,
      failure: report.failure,
    }),
  );
  await browser.close();
  chrome.kill();
  await stopped;
  await rm(profile, { recursive: true, force: true });
}
