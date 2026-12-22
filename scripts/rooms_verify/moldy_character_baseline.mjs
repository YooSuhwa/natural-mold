import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { release, type } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "../..");
const frontend = createRequire(join(root, "frontend/package.json"));
const { chromium } = frontend("@playwright/test");
const sharp = frontend("sharp");

const args = process.argv.slice(2);
function option(name) {
  const at = args.indexOf(name);
  if (at < 0) return undefined;
  return args.splice(at, 2)[1] ?? "";
}
const compareDir = option("--compare");
const source = option("--source") ?? root;
const [base, output] = args;
if (!base || !output || compareDir === "" || source === "") {
  console.error(
    "usage: node scripts/rooms_verify/moldy_character_baseline.mjs <office-dev-url> <output> [--compare <dir>] [--source <worktree serving the office>]",
  );
  process.exit(2);
}
if (compareDir && resolve(compareDir) === resolve(output)) {
  console.error("output and --compare must be different directories");
  process.exit(2);
}

const agentId = "00000000-0000-4000-8000-000000000001";
const slotCases = {
  shape: ["normal", "tall", "chubby", "mini"],
  top: ["sprout", "flower", "antenna", "none"],
  head: ["none", "mailcap", "headphones", "hardhat", "beret", "crown", "ribbon", "beanie", "party", "chef"],
  face: ["none", "glasses", "sunglasses", "monocle", "heart"],
  neck: ["none", "bowtie", "scarf", "tie", "bell"],
  hand: ["none", "book", "mug", "wrench", "magnifier", "pencil", "pea-pod-cushion", "leaf-coaster"],
};
const tintCases = ["#5fd6b4", "#4cc3c9", "#8fd36a", "#7cbcf0", "#b49ce0", "#ffaf85", "#f6a3c6", "#f0d264", "#9aa3ad"];
const expressionCases = ["neutral", "focus", "think", "happy", "surprised", "nervous", "sad", "error", "sleep", "loading", "wink"];
const comboCases = [
  ["combo-1", { tint: "#7cbcf0", shape: "tall", top: "flower", head: "beret", face: "glasses", neck: "scarf", hand: "magnifier" }, "happy"],
  ["combo-2", { tint: "#ffaf85", shape: "chubby", top: "antenna", head: "headphones", face: "monocle", neck: "tie", hand: "mug" }, "focus"],
  ["combo-3", { tint: "#9aa3ad", shape: "mini", top: "none", head: "chef", face: "heart", neck: "bell", hand: "pea-pod-cushion" }, "think"],
];
const sceneCases = [
  ["holiday-christmas", "christmas"],
  ["holiday-halloween", "halloween"],
  ["team-lead", "lead"],
];

const git = (...command) => {
  try {
    return execFileSync("git", ["-C", source, ...command], { encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] }).trim();
  } catch (error) {
    console.error(`git ${command.join(" ")} failed in ${source}: ${String(error.stderr ?? error.message).trim()}`);
    process.exit(2);
  }
};
const sourceInfo = {
  base: git("merge-base", "HEAD", "origin/main"),
  head: git("rev-parse", "HEAD"),
  dirty: git("status", "--porcelain", "--untracked-files=no") !== "",
};

const browser = await chromium.launch({
  args: ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"],
});
const started = Date.now();
let result;
try {
  const page = await browser.newPage({
    viewport: { width: 400, height: 400 },
    deviceScaleFactor: 1,
    reducedMotion: "reduce",
  });
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.addInitScript(() => {
    window.process = { env: {} };
    const getContext = HTMLCanvasElement.prototype.getContext;
    HTMLCanvasElement.prototype.getContext = function (kind, attributes) {
      return getContext.call(
        this,
        kind,
        kind.startsWith("webgl") ? { ...attributes, preserveDrawingBuffer: true } : attributes,
      );
    };
  });
  await page.route("**/office/__moldy_character_baseline", (route) =>
    route.fulfill({
      contentType: "text/html",
      body: `<!doctype html><html><head><style>canvas{width:256px;height:256px;display:block}</style>
<script type="module">import RefreshRuntime from "/office/@react-refresh";
RefreshRuntime.injectIntoGlobalHook(window);
window.$RefreshReg$ = () => {};
window.$RefreshSig$ = () => (type) => type;
window.__vite_plugin_react_preamble_installed__ = true;</script>
</head><body><div id="editor"></div></body></html>`,
    }),
  );
  await page.goto(new URL("/office/__moldy_character_baseline", base).href);
  await page.waitForFunction(() => window.__vite_plugin_react_preamble_installed__);
  result = await page.evaluate(
    async ({ agentId, slotCases, tintCases, expressionCases, comboCases, sceneCases }) => {
      const M = await import(new URL("/office/src/characters/baseline-entry.ts", location.href).href);
      const baseLook = { ...M.defaultAppearance(agentId), neck: "none" };
      const editor = [];
      for (const [slot, values] of Object.entries(slotCases))
        for (const value of values) editor.push([`${slot}-${value}`, { ...baseLook, [slot]: value }, "neutral"]);
      for (const tint of tintCases) editor.push([`tint-${tint.slice(1)}`, { ...baseLook, tint }, "neutral"]);
      for (const expression of expressionCases) editor.push([`expr-${expression}`, baseLook, expression]);
      editor.push(...comboCases);
      const frame = () => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)));
      const shots = {};
      const reactRoot = M.createRoot(document.getElementById("editor"));
      for (const [name, look, expression] of editor) {
        M.flushSync(() =>
          reactRoot.render(
            M.createElement(M.AppearancePreview, {
              agentId, appearance: look, expression, label: "preview", errorLabel: "error",
            }),
          ),
        );
        await frame();
        const canvas = document.querySelector("#editor canvas");
        if (!canvas || canvas.width !== 256) throw new Error(`editor canvas missing for ${name}`);
        shots[name] = canvas.toDataURL("image/png");
      }
      const editorCanvas = document.querySelector("#editor canvas");
      const editorGl = editorCanvas.getContext("webgl2");
      const debug = editorGl.getExtension("WEBGL_debug_renderer_info");
      const renderer = debug ? editorGl.getParameter(debug.UNMASKED_RENDERER_WEBGL) : editorGl.getParameter(editorGl.RENDERER);
      reactRoot.unmount();

      const { T } = M;
      const canvas = document.createElement("canvas");
      canvas.width = canvas.height = 256;
      document.body.append(canvas);
      const gl = new T.WebGLRenderer({ canvas, antialias: true, alpha: true, preserveDrawingBuffer: true });
      gl.setClearColor(0, 0);
      gl.setPixelRatio(1);
      gl.setSize(256, 256, false);
      gl.toneMapping = T.ACESFilmicToneMapping;
      gl.toneMappingExposure = 1.05;
      gl.shadowMap.enabled = true;
      gl.shadowMap.type = T.VSMShadowMap;
      const scene = new T.Scene();
      const kit = new M.ModelKit();
      const stage = kit.group(scene);
      const reflection = M.reflectedInterior();
      scene.environment = reflection;
      scene.environmentIntensity = 0.45;
      const key = new T.DirectionalLight(0xfff4de, 2.6);
      key.position.set(-2.2, 4, 3.5);
      key.castShadow = true;
      key.shadow.mapSize.set(512, 512);
      Object.assign(key.shadow.camera, { left: -2, right: 2, top: 2.4, bottom: -2, near: 0.2, far: 10 });
      key.shadow.camera.updateProjectionMatrix();
      key.shadow.bias = -0.001;
      key.shadow.normalBias = 0.014;
      key.shadow.radius = 4;
      const rim = new T.DirectionalLight(0xf7e6c6, 1.4);
      rim.position.set(2, 3, -2);
      scene.add(new T.HemisphereLight(0xfff7e7, 0xd5ba99, 1.45), key, rim);
      kit.cylinder(stage, "#bb9671", 1.12, 1.07, 0.09, 0, -0.105, 0);
      kit.cylinder(stage, "#e7cbaa", 1.14, 1.14, 0.075, 0, -0.038, 0);
      const camera = new T.OrthographicCamera(-1.52, 1.52, 1.52, -1.52, 0.1, 20);
      camera.position.set(0.85, 1.86, 4.2);
      camera.lookAt(0, 1.07, 0);
      for (const [name, decoration] of sceneCases) {
        const actor = M.createEmployee(kit, stage, agentId, baseLook);
        const { widthScale, heightScale } = M.bodyDimensions(baseLook.shape);
        actor.root.scale.set(widthScale, heightScale, widthScale);
        actor.setAppearance(baseLook);
        actor.setExpression("neutral");
        if (decoration === "lead") actor.setTeamLead(true);
        else actor.setHolidayHat(decoration);
        actor.update(0.5);
        actor.update(0.5);
        gl.render(scene, camera);
        shots[name] = canvas.toDataURL("image/png");
        actor.dispose();
        stage.remove(actor.root);
      }
      kit.dispose();
      reflection.dispose();
      gl.dispose();
      return { shots, renderer, editorCount: editor.length };
    },
    { agentId, slotCases, tintCases, expressionCases, comboCases, sceneCases },
  );
  if (errors.length) throw new Error("page errors: " + errors.join("; "));
} finally {
  await browser.close();
}

if (!/swiftshader/i.test(result.renderer)) {
  console.error(`expected a SwiftShader renderer, got ${result.renderer}`);
  process.exit(1);
}
mkdirSync(output, { recursive: true });
for (const file of readdirSync(output)) if (file.endsWith(".png")) rmSync(join(output, file));
const names = Object.keys(result.shots);
for (const name of names) writeFileSync(join(output, name + ".png"), Buffer.from(result.shots[name].split(",")[1], "base64"));
const manifest = {
  ...sourceInfo,
  renderer: result.renderer,
  count: names.length,
  editorCount: result.editorCount,
  sceneCount: names.length - result.editorCount,
  durationMs: Date.now() - started,
  os: `${type()} ${release()}`,
  chromium: browser.version(),
  size: 256,
  devicePixelRatio: 1,
};
const manifestPath = join(output, "manifest.json");
const previous = existsSync(manifestPath) ? JSON.parse(readFileSync(manifestPath, "utf8")) : {};
if (previous.performance) manifest.performance = previous.performance;
writeFileSync(manifestPath, JSON.stringify(manifest, null, 2) + "\n");

async function pixels(file) {
  return sharp(file).ensureAlpha().raw().toBuffer();
}
async function difference(left, right) {
  const [a, b] = await Promise.all([pixels(left), pixels(right)]);
  if (a.length !== b.length) return { pixels: Math.max(a.length, b.length) / 4, max: 255 };
  let count = 0;
  let max = 0;
  for (let i = 0; i < a.length; i += 4) {
    const channel = Math.max(
      Math.abs(a[i] - b[i]), Math.abs(a[i + 1] - b[i + 1]),
      Math.abs(a[i + 2] - b[i + 2]), Math.abs(a[i + 3] - b[i + 3]),
    );
    if (channel) {
      count += 1;
      max = Math.max(max, channel);
    }
  }
  return { pixels: count, max };
}

const shapes = ["normal", "tall", "chubby", "mini"].map((shape) => join(output, `shape-${shape}.png`));
for (let i = 0; i < shapes.length; i += 1)
  for (let j = i + 1; j < shapes.length; j += 1)
    if ((await difference(shapes[i], shapes[j])).pixels === 0) {
      console.error(`body shapes render identically: ${shapes[i]} ${shapes[j]}`);
      process.exit(1);
    }

console.log(JSON.stringify({ count: manifest.count, renderer: manifest.renderer, durationMs: manifest.durationMs }));
if (compareDir) {
  const expected = readdirSync(compareDir).filter((file) => file.endsWith(".png")).sort();
  const actual = names.map((name) => name + ".png").sort();
  const missing = expected.filter((file) => !actual.includes(file));
  const extra = actual.filter((file) => !expected.includes(file));
  let total = 0;
  let max = 0;
  const changed = [];
  for (const file of actual.filter((name) => expected.includes(name))) {
    const diff = await difference(join(compareDir, file), join(output, file));
    total += diff.pixels;
    max = Math.max(max, diff.max);
    if (diff.pixels) changed.push(`${file}:${diff.pixels}px/max${diff.max}`);
  }
  const baseline = JSON.parse(readFileSync(join(compareDir, "manifest.json"), "utf8"));
  const environment = ["os", "chromium", "renderer"].filter((key) => baseline[key] !== manifest[key]);
  const report = {
    files: actual.length, diffPixels: total, maxChannelDiff: max, changed, missing, extra,
    environment: environment.map((key) => `${key}: ${baseline[key]} -> ${manifest[key]}`),
    against: { base: baseline.base, head: baseline.head, renderer: baseline.renderer },
  };
  console.log(JSON.stringify(report));
  if (environment.length) console.error("the baseline was captured in a different environment; capture both sides on this machine");
  if (total || missing.length || extra.length || environment.length) process.exit(1);
}
