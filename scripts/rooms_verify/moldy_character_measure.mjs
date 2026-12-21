import { readFileSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "../..");
const usage = `usage:
  node scripts/rooms_verify/moldy_character_measure.mjs run <office-dev-url> <out.json> [gpu|sw]
  node scripts/rooms_verify/moldy_character_measure.mjs summarize <manifest.json|-> <run.json>...
  node scripts/rooms_verify/moldy_character_measure.mjs judge <manifest.json> --base <run.json>... --candidate <run.json>...`;
const [command, ...args] = process.argv.slice(2);

function fail(message) {
  console.error(message);
  process.exit(2);
}

async function run(base, out, mode = "gpu") {
  if (!base || !out || !["gpu", "sw"].includes(mode)) fail(usage);
  const { chromium } = createRequire(join(root, "frontend/package.json"))("@playwright/test");
  const flags = mode === "sw"
    ? ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"]
    : ["--use-angle=metal", "--enable-gpu", "--ignore-gpu-blocklist"];
  const browser = await chromium.launch(
    mode === "gpu" ? { channel: "chrome", headless: true, args: flags } : { args: flags },
  );
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 720 }, deviceScaleFactor: 1 });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    let status = null;
    let results = [];
    try {
      ({ status, results } = await measurePage(page));
    } catch (error) {
      errors.push(error.message);
    }
    const complete = !errors.length && DONE.includes(status?.trim()) &&
      CONFIGURATIONS.every((name) => results.some((result) => result.mode === name));
    const record = { at: new Date().toISOString(), base, mode, browser: browser.version(), complete, status, errors, results };
    writeFileSync(out, JSON.stringify(record, null, 1) + "\n");
    for (const result of results)
      console.log(
        result.mode, result.fps, result.p95Ms, JSON.stringify(result.cpuRenderMs),
        JSON.stringify(result.gpuRenderMs), result.gpuSampleRatio, result.pixels.join("x"), result.gpu,
      );
    if (!complete) {
      console.error(`incomplete measurement: ${status ?? errors.join("; ")}`);
      process.exit(1);
    }
  } finally {
    await browser.close();
  }

  async function measurePage(page) {
    await page.goto(new URL("/office/studio?measure", base).href);
    const statusBox = page.locator("article.measurement [role=status]");
    await page.waitForFunction(
      (done) => {
        const box = document.querySelector("article.measurement [role=status]");
        return Boolean(box && (done.includes(box.textContent.trim()) || box.closest("article").querySelector(".measure-stage")?.hidden));
      },
      DONE,
      { timeout: 120_000 },
    );
    const status = await statusBox.textContent();
    const report = page.locator("article.measurement pre");
    return { status, results: (await report.count()) ? JSON.parse(await report.textContent()) : [] };
  }
}

const CONFIGURATIONS = ["mesh", "props"];
const CANDIDATE_CONFIGURATIONS = [...CONFIGURATIONS, "props-office", "young", "habits"];
const DONE = ["측정이 끝났습니다.", "Measurements complete."];
const WINDOW = { pixels: "1256x468", staffCount: 6 };
const read = (file) => JSON.parse(readFileSync(file, "utf8"));

function validate(records, count, label, modes = CONFIGURATIONS) {
  const problems = [];
  if (records.length !== count) problems.push(`${label}: expected ${count} runs, got ${records.length}`);
  if (new Set(records.map((record) => record.at)).size !== records.length) problems.push(`${label}: the same run was given twice`);
  for (const [index, record] of records.entries()) {
    const name = `${label} run ${index + 1}`;
    if (record.mode !== "gpu") problems.push(`${name}: measured with ${record.mode}, not gpu`);
    if (record.complete !== true || !DONE.includes(record.status?.trim()) || record.errors?.length)
      problems.push(`${name}: incomplete measurement, measure again`);
    for (const entry of record.results)
      if (!modes.includes(entry.mode) && !(label !== "candidate" && entry.mode === "portrait"))
        problems.push(`${name}: unexpected configuration ${entry.mode}`);
    for (const configuration of modes) {
      const matches = record.results.filter((entry) => entry.mode === configuration);
      if (matches.length > 1) problems.push(`${name}: ${configuration} duplicated`);
      const [result] = matches;
      if (!result) {
        problems.push(`${name}: ${configuration} missing`);
        continue;
      }
      if (result.pixels.join("x") !== WINDOW.pixels) problems.push(`${name}: ${configuration} canvas ${result.pixels.join("x")}`);
      if (result.staffCount !== WINDOW.staffCount) problems.push(`${name}: ${configuration} staff ${result.staffCount}`);
      if (![result.fps, result.cpuRenderMs?.p95, result.gpuRenderMs?.p95].every((v) => Number.isFinite(v) && v > 0))
        problems.push(`${name}: ${configuration} has invalid timing data`);
      if (result.gpuTimerSupported !== true || !(result.gpuSampleRatio >= 0.9 && result.gpuSampleRatio <= 1) || result.gpuRenderMs?.p95 == null) problems.push(`${name}: ${configuration} has no GPU render time, measure again on a supported device`);
    }
  }
  return problems;
}

function environment(record) {
  return { browser: record.browser, gpu: record.results[0]?.gpu };
}

function sameEnvironment(records) {
  const first = JSON.stringify(environment(records[0]));
  const devices = records.flatMap((record) => record.results.map((result) => result.gpu));
  return records.every((record) => JSON.stringify(environment(record)) === first) &&
    devices.every((device) => device === devices[0]);
}

function alternated(base, candidate) {
  const order = [...base.map((record) => ["base", record.at]), ...candidate.map((record) => ["candidate", record.at])]
    .sort((a, b) => a[1].localeCompare(b[1]))
    .map(([side]) => side);
  const times = [...base, ...candidate].map((record) => record.at);
  return new Set(times).size === times.length && order.every((side, index) => index === 0 || side !== order[index - 1]);
}

function refuse(problems) {
  if (!problems.length) return;
  for (const problem of problems) console.error(problem);
  process.exit(1);
}
const median = (values) => {
  const sorted = [...values].sort((a, b) => a - b);
  const middle = sorted.length / 2;
  return sorted.length % 2 ? sorted[Math.floor(middle)] : (sorted[middle - 1] + sorted[middle]) / 2;
};
const spread = (values) => Number((Math.max(...values) / Math.min(...values) - 1).toFixed(4));

function byConfiguration(records, modes = CONFIGURATIONS) {
  const configurations = {};
  for (const record of records)
    for (const result of record.results)
      if (modes.includes(result.mode)) (configurations[result.mode] ??= []).push(result);
  return configurations;
}

function summarize(manifestPath, runs) {
  if (!manifestPath || !runs.length) fail(usage);
  const records = runs.map(read);
  refuse([
    ...validate(records, 5, "baseline"),
    ...(records.length && !sameEnvironment(records) ? ["baseline runs used different browsers or devices"] : []),
  ]);
  const performance = {
    page: "/office/studio?measure", window: "1280x720", device: records[0].results[0].gpu,
    browser: "Chrome " + records[0].browser, runs: records.length, configs: {},
  };
  for (const [mode, list] of Object.entries(byConfiguration(records))) {
    const cpu = list.map((result) => result.cpuRenderMs.p95);
    const gpu = list.map((result) => result.gpuRenderMs?.p95);
    const cpuSpread = spread(cpu);
    const gpuSpread = gpu.every((value) => value != null) ? spread(gpu) : null;
    performance.configs[mode] = {
      fps: list.map((result) => result.fps), p95FrameIntervalMs: list.map((result) => result.p95Ms),
      pixels: list[0].pixels.join("x"), staffCount: list[0].staffCount,
      cpuRenderMs: list.map((result) => result.cpuRenderMs), gpuRenderMs: list.map((result) => result.gpuRenderMs),
      gpuSampleRatio: list.map((result) => result.gpuSampleRatio),
      cpuP95Spread: cpuSpread, cpuP95Allowance: Math.max(0.05, cpuSpread),
      gpuP95Spread: gpuSpread, gpuP95Allowance: gpuSpread == null ? null : Math.max(0.05, gpuSpread),
    };
  }
  console.log(JSON.stringify(performance, null, 2));
  if (manifestPath !== "-") {
    const manifest = read(manifestPath);
    manifest.performance = performance;
    writeFileSync(manifestPath, JSON.stringify(manifest, null, 2) + "\n");
  }
}

function judge(manifestPath, rest) {
  const split = rest.indexOf("--candidate");
  if (!manifestPath || rest[0] !== "--base" || split < 2 || split === rest.length - 1) fail(usage);
  const { configs, browser: baselineBrowser, device } = read(manifestPath).performance;
  const baseRecords = rest.slice(1, split).map(read);
  const candidateRecords = rest.slice(split + 1).map(read);
  const records = [...baseRecords, ...candidateRecords];
  refuse([
    ...validate(baseRecords, 3, "base"),
    ...validate(candidateRecords, 3, "candidate", CANDIDATE_CONFIGURATIONS),
    ...(new Set(records.map((record) => record.at)).size !== records.length ? ["the same run was given to base and candidate"] : []),
    ...(records.length && !sameEnvironment(records) ? ["base and candidate runs used different browsers or devices"] : []),
    ...(baseRecords.length && candidateRecords.length && !alternated(baseRecords, candidateRecords)
      ? ["base and candidate runs were not measured alternately"] : []),
  ]);
  if (records.some((record) => record.results.some((result) => result.gpu !== device)))
    refuse([`allowances were measured on ${device}; measure the base and candidate on that device`]);
  if (baselineBrowser !== "Chrome " + baseRecords[0].browser)
    console.error(`note: allowances were measured with ${baselineBrowser}, this comparison uses Chrome ${baseRecords[0].browser}`);
  const base = byConfiguration(baseRecords);
  const candidate = byConfiguration(candidateRecords, CANDIDATE_CONFIGURATIONS);
  let passed = true;
  for (const mode of CANDIDATE_CONFIGURATIONS) {
    const reference = mode === "mesh" ? "mesh" : "props";
    const allowance = configs[reference];
    const before = base[reference] ?? [];
    const after = candidate[mode] ?? [];
    const checks = [];
    const fps = [median(before.map((r) => r.fps)), median(after.map((r) => r.fps))];
    checks.push({ metric: "fps", base: fps[0], candidate: fps[1], limit: fps[0] * 0.95, ok: fps[1] >= fps[0] * 0.95 });
    for (const [metric, key, limit] of [
      ["cpu p95", "cpuRenderMs", allowance.cpuP95Allowance],
      ["gpu p95", "gpuRenderMs", allowance.gpuP95Allowance],
    ]) {
      const valid = [before, after].every((list) => list.length && list.every((r) => r[key]?.p95 != null));
      const values = valid ? [median(before.map((r) => r[key].p95)), median(after.map((r) => r[key].p95))] : [null, null];
      const ceiling = valid && limit != null ? values[0] * (1 + limit) : null;
      checks.push({ metric, base: values[0], candidate: values[1], limit: ceiling, ok: ceiling != null && values[1] <= ceiling });
    }
    for (const check of checks) {
      passed &&= check.ok;
      console.log([mode, check.metric, check.base, check.candidate, check.limit, check.ok ? "pass" : "fail"].join("\t"));
    }
  }
  process.exit(passed ? 0 : 1);
}

if (command === "run") await run(...args);
else if (command === "summarize") summarize(args[0], args.slice(1));
else if (command === "judge") judge(args[0], args.slice(1));
else fail(usage);
