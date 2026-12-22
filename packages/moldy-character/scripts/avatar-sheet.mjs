import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "../../..");
const frontend = createRequire(join(root, "frontend/package.json"));
const { chromium } = frontend("@playwright/test");

const args = process.argv.slice(2);
if (args.length !== 2 || args[0] !== "--out") {
  console.error("usage: node packages/moldy-character/scripts/avatar-sheet.mjs --out <dir>");
  process.exit(2);
}
const out = resolve(args[1]);
const baselineDir = join(root, "packages/moldy-character/fixtures/baseline");
const SIZES = [28, 40, 56, 208];
const EDITOR_HAND_RATIO = JSON.parse(
  readFileSync(join(root, "packages/moldy-character/fixtures/avatar-hand-editor.json"), "utf8"),
);

const AGENT = "00000000-0000-4000-8000-000000000001";
const SLOTS = {
  shape: ["normal", "tall", "chubby", "mini"],
  top: ["sprout", "flower", "antenna", "none"],
  head: ["none", "mailcap", "headphones", "hardhat", "beret", "crown", "ribbon", "beanie", "party", "chef"],
  face: ["none", "glasses", "sunglasses", "monocle", "heart"],
  neck: ["none", "bowtie", "scarf", "tie", "bell"],
  hand: ["none", "book", "mug", "wrench", "magnifier", "pencil", "pea-pod-cushion", "leaf-coaster"],
};
const TINTS = ["#5fd6b4", "#4cc3c9", "#8fd36a", "#7cbcf0", "#b49ce0", "#ffaf85", "#f6a3c6", "#f0d264", "#9aa3ad"];
const COMBOS = [
  ["combo-1", { tint: "#7cbcf0", shape: "tall", top: "flower", head: "beret", face: "glasses", neck: "scarf", hand: "magnifier" }],
  ["combo-2", { tint: "#ffaf85", shape: "chubby", top: "antenna", head: "headphones", face: "monocle", neck: "tie", hand: "mug" }],
  ["combo-3", { tint: "#9aa3ad", shape: "mini", top: "none", head: "chef", face: "heart", neck: "bell", hand: "pea-pod-cushion" }],
];
const names = [
  ...Object.entries(SLOTS).flatMap(([slot, values]) => values.map((value) => `${slot}-${value}`)),
  ...TINTS.map((tint) => `tint-${tint.slice(1)}`),
  ...COMBOS.map(([name]) => name),
];
const before = Object.fromEntries(
  names.map((name) => [name, readFileSync(join(baselineDir, `${name}.png`)).toString("base64")]),
);

const work = mkdtempSync(join(tmpdir(), "moldy-avatar-sheet-"));
const bundle = join(work, "moldy.js");
const entry = join(work, "entry.ts");
const source = join(root, "packages/moldy-character/src");
writeFileSync(
  entry,
  [`export * from ${JSON.stringify(join(source, "index.ts"))};`,
    `export { defaultAppearance } from ${JSON.stringify(join(source, "appearance.ts"))};`,
    `export { EMPLOYEE_TINTS, TINT_PRESETS } from ${JSON.stringify(join(source, "catalog.generated.ts"))};`].join("\n"),
);
const built = spawnSync(
  "bun",
  ["build", entry, "--target=browser", "--format=esm", "--outfile", bundle],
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
let result;
try {
  const page = await browser.newPage({ viewport: { width: 400, height: 400 }, deviceScaleFactor: 1 });
  page.on("pageerror", (error) => errors.push(error.message));
  await page.route("http://moldy.local/**", (route) =>
    route.request().url().endsWith("/moldy.js")
      ? route.fulfill({ contentType: "text/javascript", body: readFileSync(bundle) })
      : route.fulfill({ contentType: "text/html", body: "<!doctype html><body></body>" }),
  );
  await page.goto("http://moldy.local/");
  result = await page.evaluate(
    async ({ agent, slots, tints, combos, sizes, before }) => {
      const M = await import("/moldy.js");
      const base = { ...M.defaultAppearance(agent), neck: "none" };
      const items = [];
      for (const [slot, values] of Object.entries(slots))
        for (const value of values) items.push({ name: `${slot}-${value}`, appearance: { ...base, [slot]: value } });
      for (const tint of tints) items.push({ name: `tint-${tint.slice(1)}`, appearance: { ...base, tint } });
      for (const [name, look] of combos) items.push({ name, appearance: { ...base, ...look } });
      const distinct = new Map();
      for (const item of items) distinct.set(JSON.stringify(item.appearance), item.name);
      items.push({ name: "smallest", appearance: { ...base, shape: "mini", top: "none", hand: "none" } });
      const extra = [...M.TINT_PRESETS, ...M.EMPLOYEE_TINTS].filter((tint) => !tints.includes(tint));
      for (const tint of extra) items.push({ name: `tint-${tint.slice(1)}`, appearance: { ...base, tint } });

      const toBase64 = async (blob) => {
        const bytes = new Uint8Array(await blob.arrayBuffer());
        let text = "";
        for (let i = 0; i < bytes.length; i += 0x8000) text += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
        return btoa(text);
      };
      const pixels = async (blob) => {
        const bitmap = await createImageBitmap(blob);
        const canvas = new OffscreenCanvas(bitmap.width, bitmap.height);
        const context = canvas.getContext("2d");
        context.drawImage(bitmap, 0, 0);
        return context.getImageData(0, 0, bitmap.width, bitmap.height).data;
      };
      const rgb = (hex) => {
        const value = Number.parseInt(hex.slice(1), 16);
        return [(value >> 16) & 255, (value >> 8) & 255, value & 255];
      };

      const started = performance.now();
      const first = await M.capture(items.map(({ name, appearance }) => ({ id: agent, appearance, name })));
      const elapsed = performance.now() - started;
      const second = await M.capture(items.map(({ appearance }) => ({ id: agent, appearance })));
      const shots = {};
      const coverage = {};
      const data = {};
      let identical = true;
      for (const [index, item] of items.entries()) {
        const [a, b] = [first[index], second[index]];
        const [x, y] = [await pixels(a), await pixels(b)];
        if (x.length !== y.length || x.some((value, i) => value !== y[i])) identical = false;
        const background = rgb(M.avatarBackground(item.appearance.tint));
        let covered = 0;
        for (let i = 0; i < x.length; i += 4)
          if (Math.abs(x[i] - background[0]) > 2 || Math.abs(x[i + 1] - background[1]) > 2 || Math.abs(x[i + 2] - background[2]) > 2)
            covered++;
        coverage[item.name] = covered / (x.length / 4);
        data[item.name] = x;
        shots[item.name] = await toBase64(a);
      }

      const size = M.CAPTURE_SIZE;
      const center = size / 2;
      const none = data["hand-none"];
      const bg = rgb(M.avatarBackground(base.tint));
      let character = 0;
      for (let i = 0; i < none.length; i += 4)
        if (none[i] !== bg[0] || none[i + 1] !== bg[1] || none[i + 2] !== bg[2]) character++;
      const hands = {};
      for (const hand of slots.hand.filter((value) => value !== "none")) {
        const held = data[`hand-${hand}`];
        let inside = 0;
        let total = 0;
        for (let p = 0; p < held.length / 4; p++) {
          const i = p * 4;
          if (held[i] === none[i] && held[i + 1] === none[i + 1] && held[i + 2] === none[i + 2] && held[i + 3] === none[i + 3]) continue;
          total++;
          const [px, py] = [(p % size) + 0.5, Math.floor(p / size) + 0.5];
          if ((px - center) ** 2 + (py - center) ** 2 <= center ** 2) inside++;
        }
        hands[hand] = { pixels: total, insideCircle: inside, ratio: inside / character };
      }

      const decode = async (base64) => createImageBitmap(await (await fetch(`data:image/png;base64,${base64}`)).blob());
      const sheet = async (entries, cell, columns, label) => {
        const gap = Math.max(4, Math.round(cell / 8));
        const rows = Math.ceil(entries.length / columns);
        const head = 20;
        const canvas = new OffscreenCanvas(columns * (cell + gap) + gap, rows * (cell + gap) + gap + head);
        const context = canvas.getContext("2d");
        context.fillStyle = "#ffffff";
        context.fillRect(0, 0, canvas.width, canvas.height);
        context.fillStyle = "#333333";
        context.font = "12px sans-serif";
        context.fillText(label, gap, 14);
        context.imageSmoothingQuality = "high";
        for (const [index, entry] of entries.entries()) {
          const x = gap + (index % columns) * (cell + gap);
          const y = head + gap + Math.floor(index / columns) * (cell + gap);
          context.save();
          context.beginPath();
          context.arc(x + cell / 2, y + cell / 2, cell / 2, 0, Math.PI * 2);
          context.clip();
          if (entry.fill) {
            context.fillStyle = entry.fill;
            context.fillRect(x, y, cell, cell);
          }
          context.drawImage(await decode(entry.image), x, y, cell, cell);
          context.restore();
        }
        return toBase64(await canvas.convertToBlob({ type: "image/png" }));
      };
      const sheetNames = [...items.slice(0, 48).map(({ name }) => name), "smallest"];
      const sheets = {};
      for (const cell of sizes) {
        const columns = cell >= 200 ? 7 : 13;
        sheets[`after-${cell}`] = await sheet(
          sheetNames.map((name) => ({ image: shots[name] })),
          cell,
          columns,
          `after: avatar capture ${size}px shown at ${cell}px (48 + smallest)`,
        );
        sheets[`before-${cell}`] = await sheet(
          sheetNames.slice(0, 48).map((name) => ({ image: before[name], fill: M.AVATAR_BACKGROUNDS[0] })),
          cell,
          columns,
          `before: editor baseline 256px shown at ${cell}px (48)`,
        );
      }

      const palette = [...M.TINT_PRESETS, ...M.EMPLOYEE_TINTS];
      const swatches = [];
      for (const tint of palette) {
        const name = `tint-${tint.slice(1)}`;
        swatches.push({
          tint,
          chosen: M.avatarBackground(tint),
          distances: Object.fromEntries(M.AVATAR_BACKGROUNDS.map((color) => [color, M.colorDistance(tint, color)])),
          image: shots[name] ?? shots[`tint-${tint.slice(1)}`],
        });
      }
      const paletteSheet = await sheet(
        swatches.map(({ image }) => ({ image })),
        104,
        8,
        `presets ${M.TINT_PRESETS.length} + agent colors ${M.EMPLOYEE_TINTS.length}`,
      );

      return {
        shots,
        sheets: { ...sheets, palette: paletteSheet },
        coverage,
        distinct: distinct.size,
        identical,
        hands,
        character,
        swatches: swatches.map(({ image, ...rest }) => rest),
        seconds: elapsed / 1000,
        captureVersion: M.CAPTURE_VERSION,
        minCoverage: M.CAPTURE_MIN_COVERAGE,
      };
    },
    { agent: AGENT, slots: SLOTS, tints: TINTS, combos: COMBOS, sizes: SIZES, before },
  );
  const renderer = await page.evaluate(() => {
    const gl = document.createElement("canvas").getContext("webgl2");
    const info = gl.getExtension("WEBGL_debug_renderer_info");
    return info ? gl.getParameter(info.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER);
  });
  result.renderer = renderer;
  result.chromium = browser.version();
} finally {
  await browser.close();
  rmSync(work, { recursive: true, force: true });
}
if (errors.length) {
  console.error(errors.join("\n"));
  process.exit(1);
}
if (!/swiftshader/i.test(result.renderer)) {
  console.error(`expected SwiftShader, got ${result.renderer}`);
  process.exit(1);
}

mkdirSync(join(out, "shots"), { recursive: true });
for (const file of readdirSync(join(out, "shots"))) if (file.endsWith(".png")) rmSync(join(out, "shots", file));
for (const [name, image] of Object.entries(result.shots)) writeFileSync(join(out, "shots", `${name}.png`), Buffer.from(image, "base64"));
for (const [name, image] of Object.entries(result.sheets)) writeFileSync(join(out, `sheet-${name}.png`), Buffer.from(image, "base64"));

const sheetCoverage = Object.entries(result.coverage).filter(([name]) => names.includes(name) || name === "smallest");
const lowest = sheetCoverage.reduce((low, entry) => (entry[1] < low[1] ? entry : low));
const hands = Object.fromEntries(
  Object.entries(result.hands).map(([hand, value]) => {
    const editor = EDITOR_HAND_RATIO.out[hand] / EDITOR_HAND_RATIO.opaquePixels;
    return [hand, { ...value, editorRatio: editor, pass: value.ratio >= editor }];
  }),
);
const report = {
  captureVersion: result.captureVersion,
  renderer: result.renderer,
  chromium: result.chromium,
  images: Object.keys(result.shots).length,
  distinctLooks: result.distinct,
  identicalOnRecapture: result.identical,
  captureSeconds: result.seconds,
  characterPixels: result.character,
  hands,
  coverage: result.coverage,
  lowestCoverage: { name: lowest[0], value: lowest[1], half: lowest[1] / 2 },
  minCoverage: result.minCoverage,
  palette: result.swatches,
};
writeFileSync(join(out, "report.json"), JSON.stringify(report, null, 1) + "\n");
const failures = [];
if (!result.identical) failures.push("recapture differs");
for (const [hand, value] of Object.entries(hands)) if (!value.pass) failures.push(`hand ${hand} below editor ratio`);
if (result.minCoverage > lowest[1] / 2 + 1e-9) failures.push(`CAPTURE_MIN_COVERAGE above half of the lowest coverage (${lowest[0]})`);
for (const swatch of result.swatches) if (swatch.distances[swatch.chosen] < 25) failures.push(`tint ${swatch.tint} has no contrasting background`);
console.log(JSON.stringify({ ...report, coverage: undefined, palette: undefined }, null, 1));
if (failures.length) {
  console.error(failures.join("\n"));
  process.exit(1);
}
