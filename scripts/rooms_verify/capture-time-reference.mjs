import { writeFileSync } from "node:fs";
import { createRequire } from "node:module";

const [repo, base, mode, entry, rateArgument, out] = process.argv.slice(2);
if (!repo || !base || !["sw", "gpu"].includes(mode) || !entry || !rateArgument) {
  console.error("usage: RENDER_SIZE=512 node scripts/rooms_verify/capture-time-reference.mjs <repo> <office-url> sw|gpu <entry> <cpu-rate> [out]");
  process.exit(2);
}
const { chromium } = createRequire(repo + "/frontend/package.json")("@playwright/test");
const gpu = mode === "gpu";
const renderSize = Number(process.env.RENDER_SIZE || 1024);
const args = gpu
  ? ["--use-angle=metal", "--enable-gpu", "--ignore-gpu-blocklist"]
  : ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"];
const browser = await chromium.launch(gpu ? { channel: "chrome", headless: true, args } : { args });
const rate = Number(rateArgument);
const results = {};
try {
  const page = await browser.newPage({ viewport: { width: 400, height: 400 }, deviceScaleFactor: 1 });
  await page.addInitScript(() => {
    window.process = { env: {} };
  });
  await page.route("**/office/__cap", (route) =>
    route.fulfill({
      contentType: "text/html",
      body: `<!doctype html><html><head><script type="module">import RefreshRuntime from "/office/@react-refresh";
RefreshRuntime.injectIntoGlobalHook(window);
window.$RefreshReg$ = () => {};
window.$RefreshSig$ = () => (type) => type;
window.__vite_plugin_react_preamble_installed__ = true;</script></head><body></body></html>`,
    }),
  );
  await page.goto(new URL("/office/__cap", base).href);
  await page.waitForFunction(() => window.__vite_plugin_react_preamble_installed__);
  await page.evaluate(async (path) => {
    window.M = await import(new URL(path, location.href).href);
  }, "/office/src/" + entry);
  const cdp = await page.context().newCDPSession(page);
  await cdp.send("Emulation.setCPUThrottlingRate", { rate });
  results["cpu" + rate] = await page.evaluate(async (size) => {
    const { T, ModelKit, reflectedInterior, defaultAppearance, createEmployee, bodyDimensions } = window.M;
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = size;
    const renderer = new T.WebGLRenderer({ canvas, antialias: true, alpha: false, preserveDrawingBuffer: true });
    renderer.setPixelRatio(1);
    renderer.setSize(size, size, false);
    renderer.setClearColor(0xf3ebe0, 1);
    renderer.toneMapping = T.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 1.05;
    renderer.shadowMap.enabled = true;
    renderer.shadowMap.type = T.VSMShadowMap;
    const scene = new T.Scene();
    const kit = new ModelKit();
    const stage = kit.group(scene);
    scene.environment = reflectedInterior();
    scene.environmentIntensity = 0.45;
    const key = new T.DirectionalLight(0xfff4de, 2.6);
    key.position.set(-2.2, 4, 3.5);
    key.castShadow = true;
    key.shadow.mapSize.set(1024, 1024);
    scene.add(new T.HemisphereLight(0xfff7e7, 0xd5ba99, 1.45), key);
    const camera = new T.OrthographicCamera(-1.19, 1.19, 1.19, -1.19, 0.1, 20);
    camera.position.set(0.5, 1.98, 4.2);
    camera.lookAt(0, 1.32, 0);
    const id = "00000000-0000-4000-8000-000000000001";
    const looks = [
      { ...defaultAppearance(id), head: "beret", face: "glasses", neck: "scarf", hand: "magnifier" },
      { ...defaultAppearance(id), top: "flower", hand: "book" },
      { ...defaultAppearance(id), head: "chef", hand: "mug" },
    ];
    const small = document.createElement("canvas");
    small.width = small.height = 512;
    const scale = small.getContext("2d");
    const times = [];
    for (let round = 0; round < 2; round++)
      for (const look of looks) {
        const started = performance.now();
        const actor = createEmployee(kit, stage, id, look);
        const body = bodyDimensions(look.shape);
        actor.root.scale.set(body.widthScale, body.heightScale, body.widthScale);
        actor.setAppearance(look);
        actor.update(0.5);
        actor.update(0.5);
        renderer.render(scene, camera);
        if (size === 512) await new Promise((done) => canvas.toBlob(done, "image/png"));
        else {
          scale.imageSmoothingQuality = "high";
          scale.drawImage(canvas, 0, 0, 512, 512);
          await new Promise((done) => small.toBlob(done, "image/png"));
        }
        times.push(Math.round(performance.now() - started));
        actor.dispose?.();
        stage.remove(actor.root);
      }
    const gl = renderer.getContext();
    const info = gl.getExtension("WEBGL_debug_renderer_info");
    return { renderer: info ? gl.getParameter(info.UNMASKED_RENDERER_WEBGL) : "?", times, renderSize: size };
  }, renderSize);
  results.meta = {
    mode: gpu ? "gpu" : "swiftshader",
    entry,
    rates: [rate],
    freshBrowser: true,
    renderSize,
    chromium: browser.version(),
    at: new Date().toISOString(),
  };
} finally {
  await browser.close();
}
console.log(JSON.stringify(results));
if (out) writeFileSync(out, JSON.stringify(results, null, 1));
