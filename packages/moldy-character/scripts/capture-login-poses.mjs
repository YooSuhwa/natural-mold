import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "../../..");
const frontend = createRequire(join(root, "frontend/package.json"));
const { chromium } = frontend("@playwright/test");

const args = process.argv.slice(2);
const at = args.indexOf("--out");
if (args.some((arg, i) => arg !== "--out" && args[i - 1] !== "--out")) {
  console.error("usage: node packages/moldy-character/scripts/capture-login-poses.mjs [--out <dir>]");
  process.exit(2);
}
const out = resolve(at >= 0 ? args[at + 1] : join(root, "frontend/public/moldy-login"));
const RENDER = 1168;
const QUALITY = 0.9;

const work = mkdtempSync(join(tmpdir(), "moldy-login-poses-"));
const bundle = join(work, "moldy.js");
const built = spawnSync(
  "bun",
  ["build", join(root, "packages/moldy-character/src/index.ts"), "--target=browser", "--format=esm", "--outfile", bundle],
  { encoding: "utf8" },
);
if (built.status !== 0) {
  console.error(built.stderr || built.stdout);
  process.exit(1);
}

const browser = await chromium.launch({
  args: ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"],
});
const errors = [];
let captured;
try {
  const page = await browser.newPage({ viewport: { width: 400, height: 400 }, deviceScaleFactor: 1 });
  page.on("pageerror", (error) => errors.push(error.message));
  await page.route("http://moldy.local/**", (route) =>
    route.request().url().endsWith("/moldy.js")
      ? route.fulfill({ contentType: "text/javascript", body: readFileSync(bundle) })
      : route.fulfill({ contentType: "text/html", body: "<!doctype html><body></body>" }),
  );
  await page.goto("http://moldy.local/");
  captured = await page.evaluate(async ({ size, quality }) => {
    const M = await import("/moldy.js");
    const canvas = document.createElement("canvas");
    let time = 0;
    const stage = M.createStage("login", canvas, {
      size: { width: size, height: size },
      maxDpr: 1,
      clock: () => time,
    });
    const small = document.createElement("canvas");
    small.width = small.height = size / 2;
    const scale = small.getContext("2d");
    scale.imageSmoothingQuality = "high";
    const run = (moldy, until) => {
      for (; time < until - 1e-9; ) {
        time = Math.min(until, time + 1 / 60);
        moldy.update(time);
      }
    };
    const shots = [];
    try {
      for (const name of M.LOGIN_POSE_IMAGES) {
        time = 0;
        const moldy = stage.show(M.LOGIN_ID, M.LOGIN_APPEARANCE);
        const input = M.loginPoseInput(name);
        if (input.gaze) moldy.setGaze({ ...input.gaze, source: "caret" });
        if (input.covered) moldy.setEyesCovered(true, Boolean(input.revealed));
        let end = 1.6;
        if (input.typing) {
          run(moldy, 1);
          moldy.typingImpulse();
          end = 1 + M.LOGIN_TYPING_PEAK;
        }
        run(moldy, end);
        stage.render();
        if (stage.contextLost) throw new Error("Login pose capture lost the graphics context");
        scale.clearRect(0, 0, small.width, small.height);
        scale.drawImage(canvas, 0, 0, small.width, small.height);
        const blob = await new Promise((resolve) => small.toBlob(resolve, "image/webp", quality));
        if (!blob) throw new Error("Login pose capture failed: " + name);
        const bytes = new Uint8Array(await blob.arrayBuffer());
        let binary = "";
        for (let i = 0; i < bytes.length; i += 0x8000) binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
        shots.push({ name, webp: btoa(binary), settled: input.typing ? null : !moldy.busy(end) });
      }
      const gl = canvas.getContext("webgl2");
      const debug = gl.getExtension("WEBGL_debug_renderer_info");
      return { shots, renderer: debug ? gl.getParameter(debug.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER) };
    } finally {
      stage.dispose();
    }
  }, { size: RENDER, quality: QUALITY });
} finally {
  await browser.close();
  rmSync(work, { recursive: true, force: true });
}

if (errors.length) {
  console.error(errors.join("\n"));
  process.exit(1);
}
if (!/swiftshader/i.test(captured.renderer)) {
  console.error("Login poses must be rendered with SwiftShader, got " + captured.renderer);
  process.exit(1);
}
const unsettled = captured.shots.filter((shot) => shot.settled === false).map((shot) => shot.name);
if (unsettled.length) {
  console.error("Login poses still moving at capture time: " + unsettled.join(", "));
  process.exit(1);
}

mkdirSync(out, { recursive: true });
const files = [];
for (const shot of captured.shots) {
  const image = Buffer.from(shot.webp, "base64");
  writeFileSync(join(out, shot.name + ".webp"), image);
  files.push({ name: shot.name + ".webp", bytes: image.length });
}
console.log(
  JSON.stringify({
    renderer: captured.renderer,
    size: RENDER / 2,
    quality: QUALITY,
    files,
    total: files.reduce((sum, file) => sum + file.bytes, 0),
  }),
);
