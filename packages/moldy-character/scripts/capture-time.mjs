import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "../../..");
const { chromium } = createRequire(join(root, "frontend/package.json"))("@playwright/test");
const args = process.argv.slice(2);
if (args.length > 2 || (args.length && args[0] !== "--out") || args.length === 1) {
  console.error("usage: node packages/moldy-character/scripts/capture-time.mjs [--out <file>]");
  process.exit(2);
}
const work = mkdtempSync(join(tmpdir(), "moldy-capture-time-"));
const source = join(root, "packages/moldy-character/src");
const entry = join(work, "entry.ts");
const bundle = join(work, "moldy.js");
writeFileSync(
  entry,
  [`export * from ${JSON.stringify(join(source, "index.ts"))};`,
    `export { defaultAppearance } from ${JSON.stringify(join(source, "appearance.ts"))};`].join("\n"),
);
const built = spawnSync("bun", ["build", entry, "--target=browser", "--format=esm", "--outfile", bundle], { encoding: "utf8" });
if (built.status !== 0) {
  console.error(built.stderr || built.stdout);
  process.exit(1);
}
const browser = await chromium.launch({ args: ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"] });
let result;
try {
  const page = await browser.newPage({ viewport: { width: 400, height: 400 }, deviceScaleFactor: 1 });
  await page.route("http://moldy.local/**", (route) =>
    route.request().url().endsWith("/moldy.js")
      ? route.fulfill({ contentType: "text/javascript", body: readFileSync(bundle) })
      : route.fulfill({ contentType: "text/html", body: "<!doctype html><body></body>" }),
  );
  await page.goto("http://moldy.local/");
  result = await page.evaluate(async () => {
    const M = await import("/moldy.js");
    const id = "00000000-0000-4000-8000-000000000001";
    const looks = [
      { ...M.defaultAppearance(id), head: "beret", face: "glasses", neck: "scarf", hand: "magnifier" },
      { ...M.defaultAppearance(id), top: "flower", hand: "book" },
      { ...M.defaultAppearance(id), head: "chef", hand: "mug" },
    ];
    const times = [];
    for (let round = 0; round < 2; round++)
      for (const appearance of looks) {
        const started = performance.now();
        await M.capture([{ id, appearance }]);
        times.push(Math.round(performance.now() - started));
      }
    const gl = document.createElement("canvas").getContext("webgl2");
    const info = gl.getExtension("WEBGL_debug_renderer_info");
    return { renderer: info ? gl.getParameter(info.UNMASKED_RENDERER_WEBGL) : "?", times, renderSize: M.CAPTURE_SIZE };
  });
  result.meta = { mode: "swiftshader", chromium: browser.version(), at: new Date().toISOString() };
} finally {
  await browser.close();
  rmSync(work, { recursive: true, force: true });
}
console.log(JSON.stringify(result));
if (args[1]) writeFileSync(resolve(args[1]), JSON.stringify(result, null, 1));
