import { readFileSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { arch, cpus, platform, release } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "../..");
const TYPED = "moldylatency@example";
const usage = `usage:
  node scripts/rooms_verify/login_input_latency.mjs run <origin> <out.json>
  node scripts/rooms_verify/login_input_latency.mjs summarize <run.json>...
  node scripts/rooms_verify/login_input_latency.mjs judge <spread> --base <run.json>x3 --candidate <run.json>x3`;

function fail(message) {
  console.error(message);
  process.exit(2);
}

function percentile(values, p) {
  if (!values.length) return null;
  const sorted = [...values].sort((a, b) => a - b);
  return sorted[Math.min(sorted.length - 1, Math.ceil((p / 100) * sorted.length) - 1)];
}

function median(values) {
  const sorted = [...values].sort((a, b) => a - b);
  const middle = sorted.length >> 1;
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
}

function probe() {
  if (window !== window.top) return;
  window.__latency = { longTasks: [], keys: [], ready: null };
  new PerformanceObserver((list) => {
    for (const entry of list.getEntries())
      window.__latency.longTasks.push({ start: entry.startTime, duration: entry.duration });
  }).observe({ type: "longtask", buffered: true });
  new MutationObserver(() => {
    if (window.__latency.ready === null && document.querySelector('[data-renderer="webgl2"]'))
      window.__latency.ready = performance.now();
  }).observe(document, { subtree: true, attributes: true, attributeFilter: ["data-renderer"], childList: true });
  addEventListener(
    "keydown",
    (event) => {
      const start = event.timeStamp;
      requestAnimationFrame(() => {
        const channel = new MessageChannel();
        channel.port1.onmessage = () => window.__latency.keys.push(performance.now() - start);
        channel.port2.postMessage(0);
      });
    },
    true,
  );
}

async function run(origin, out) {
  if (!origin || !out) fail(usage);
  const { chromium } = createRequire(join(root, "frontend/package.json"))("@playwright/test");
  const browser = await chromium.launch({
    channel: "chrome",
    headless: true,
    args: ["--use-angle=metal", "--enable-gpu", "--ignore-gpu-blocklist"],
  });
  const record = {
    at: new Date().toISOString(),
    origin,
    browser: browser.version(),
    device: { platform: platform(), release: release(), arch: arch(), cpu: cpus()[0]?.model ?? null },
    viewport: { width: 1280, height: 800 },
    complete: false,
    errors: [],
  };
  try {
    const page = await browser.newPage({ viewport: record.viewport, deviceScaleFactor: 2 });
    page.on("pageerror", (error) => record.errors.push(error.message));
    await page.addInitScript(probe);
    await page.goto(new URL("/login", origin).href);
    const email = page.locator('input[type="email"]').first();
    await email.waitFor({ timeout: 60_000 });
    await page.waitForFunction(() => window.__latency.ready !== null, null, { timeout: 30_000 });
    record.gpu = await page.evaluate(() => {
      const gl = document.createElement("canvas").getContext("webgl2");
      const info = gl?.getExtension("WEBGL_debug_renderer_info");
      return info ? gl.getParameter(info.UNMASKED_RENDERER_WEBGL) : null;
    });
    record.typed = TYPED.length;
    record.renderer = await page.evaluate(() =>
      document.querySelector(".auth-login-renderer iframe") ? "iframe" : "canvas",
    );
    await page.waitForTimeout(2000);

    const sweepStart = await page.evaluate(() => performance.now());
    await page.mouse.move(40, 400);
    const began = Date.now();
    let moves = 0;
    for (let p = 0; p < 1; p = Math.min(1, (Date.now() - began) / 2000)) {
      await page.mouse.move(40 + (1280 - 80) * p, 400 + 160 * Math.sin(p * Math.PI * 2));
      moves++;
      await page.waitForTimeout(8);
    }
    await page.mouse.move(1240, 400);
    const sweepEnd = await page.evaluate(() => performance.now());
    const longTasks = await page.evaluate(
      ([from, to]) => window.__latency.longTasks.filter((task) => task.start >= from && task.start < to),
      [sweepStart, sweepEnd],
    );
    record.pointer = {
      durationMs: Math.round(sweepEnd - sweepStart),
      moves,
      longTasks: longTasks.length,
      longTaskMs: Math.round(longTasks.reduce((sum, task) => sum + task.duration, 0)),
    };

    await email.click();
    await page.evaluate(() => {
      window.__latency.keys.length = 0;
    });
    await page.keyboard.type(TYPED, { delay: 120 });
    await page.waitForTimeout(500);
    const keys = await page.evaluate(() => window.__latency.keys.slice());
    record.keys = {
      count: keys.length,
      p50Ms: Number(percentile(keys, 50)?.toFixed(1)),
      p95Ms: Number(percentile(keys, 95)?.toFixed(1)),
      samples: keys.map((value) => Number(value.toFixed(1))),
    };
    record.complete = !record.errors.length && keys.length === TYPED.length;
  } catch (error) {
    record.errors.push(error.message);
  } finally {
    await browser.close();
  }
  writeFileSync(out, JSON.stringify(record, null, 1) + "\n");
  console.log(JSON.stringify({ renderer: record.renderer, pointer: record.pointer, keys: record.keys && { count: record.keys.count, p95Ms: record.keys.p95Ms }, errors: record.errors }));
  if (!record.complete) process.exit(1);
}

function summarize(files) {
  if (files.length !== 3) fail("summarize needs exactly three runs");
  const records = files.map((file) => JSON.parse(readFileSync(file, "utf8")));
  const problems = records.flatMap((record, i) => (record.complete ? [] : [files[i] + " is incomplete"]));
  const browsers = new Set(records.map((record) => record.browser));
  const gpus = new Set(records.map((record) => record.gpu));
  if (browsers.size !== 1 || gpus.size !== 1) problems.push("runs come from different browsers or GPUs");
  if (new Set(records.map((record) => record.at)).size !== records.length) problems.push("the same run was given twice");
  if (new Set(records.map((record) => record.renderer)).size !== 1) problems.push("runs measured different login renderers");
  if (problems.length) fail(problems.join("\n"));
  const spread = (values) => (Math.min(...values) > 0 ? Math.max(...values) / Math.min(...values) - 1 : null);
  const longTasks = records.map((record) => record.pointer.longTasks);
  const p95 = records.map((record) => record.keys.p95Ms);
  console.log(
    JSON.stringify(
      {
        runs: records.length,
        renderer: records[0].renderer,
        browser: records[0].browser,
        gpu: records[0].gpu,
        device: records[0].device,
        longTasks: { values: longTasks, median: median(longTasks), spread: spread(longTasks) },
        keyP95Ms: { values: p95, median: median(p95), spread: spread(p95) },
      },
      null,
      1,
    ),
  );
}

function load(files) {
  if (files.length !== 3) fail("judge needs exactly three runs on each side");
  const records = files.map((file) => JSON.parse(readFileSync(file, "utf8")));
  const problems = records.flatMap((record, i) => (record.complete ? [] : [files[i] + " is incomplete"]));
  if (problems.length) fail(problems.join("\n"));
  return records;
}

function judge(args) {
  const spread = Number(args[0]);
  const split = args.indexOf("--candidate");
  if (!Number.isFinite(spread) || args[1] !== "--base" || split < 0) fail(usage);
  const base = load(args.slice(2, split));
  const candidate = load(args.slice(split + 1));
  const all = [...base, ...candidate];
  if (new Set(all.map((record) => record.browser)).size !== 1 || new Set(all.map((record) => record.gpu)).size !== 1)
    fail("runs come from different browsers or GPUs");
  if (new Set(all.map((record) => record.at)).size !== all.length) fail("the same run was given twice");
  const order = all
    .map((record, i) => ({ at: record.at, side: i < 3 ? "base" : "candidate" }))
    .sort((a, b) => a.at.localeCompare(b.at))
    .map((entry) => entry.side);
  if (order.some((side, i) => i && side === order[i - 1])) fail("runs were not measured alternately");
  const allowance = Math.max(0.05, spread);
  const baseKeys = median(base.map((record) => record.keys.p95Ms));
  const result = {
    longTasks: {
      candidateMedian: median(candidate.map((record) => record.pointer.longTasks)),
      baseMax: Math.max(...base.map((record) => record.pointer.longTasks)),
    },
    keyP95Ms: {
      candidateMedian: median(candidate.map((record) => record.keys.p95Ms)),
      baseMedian: baseKeys,
      limit: Number((baseKeys * (1 + allowance)).toFixed(2)),
      allowance,
    },
  };
  result.longTasks.pass = result.longTasks.candidateMedian <= result.longTasks.baseMax;
  result.keyP95Ms.pass = result.keyP95Ms.candidateMedian <= result.keyP95Ms.limit;
  console.log(JSON.stringify(result, null, 1));
  if (!result.longTasks.pass || !result.keyP95Ms.pass) process.exit(1);
}

const [command, ...rest] = process.argv.slice(2);
if (command === "run") await run(...rest);
else if (command === "summarize") summarize(rest);
else if (command === "judge") judge(rest);
else fail(usage);
