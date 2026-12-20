import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { packageId, studioKeys } from "./check-excluded.mjs";

const packageRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const root = resolve(packageRoot, "../..");
const { chromium } = createRequire(join(root, "frontend/package.json"))("@playwright/test");

const STUDIO_SLOTS = { hat: "head", top: "top", face: "face", neck: "neck", hand: "hand" };
const STUDIO_FILES = { hat: "hats.js", face: "faces.js", neck: "necks.js", top: "tops.js", hand: "hands.js" };
const SLOTS = ["top", "head", "face", "neck", "hand"];
const LIMIT_TRIANGLES = 9032;
const AGENT = "00000000-0000-4000-8000-000000000001";

const args = process.argv.slice(2);
const wanted = args.find((arg) => !arg.startsWith("--") && args[args.indexOf(arg) - 1] !== "--out");
const outFlag = args.indexOf("--out");
if (!wanted || !wanted.includes("/") || (outFlag >= 0 && !args[outFlag + 1])) {
  console.error("usage: node packages/moldy-character/scripts/prop-review-sheet.mjs <slot>/<id> [--out <sheet.png>]");
  console.error("       <slot>/<id> is a package key (head/ribbed-beanie) or a studio key (hat/ribbedBeanie)");
  process.exit(2);
}

const catalog = JSON.parse(readFileSync(join(packageRoot, "catalog/items.json"), "utf8"));
const studio = [...studioKeys()];

function resolveTarget(key) {
  const [slot, id] = key.split("/");
  const office = catalog.items.find((item) => item.slot === slot && item.id === id);
  const studioKey = studio.includes(key)
    ? key
    : studio.find((entry) => {
        const [studioSlot, studioId] = entry.split("/");
        return STUDIO_SLOTS[studioSlot] === slot && packageId(studioId) === id;
      });
  if (office) return { kind: "office", slot, id, label: office.ko, source: office.source, studioKey };
  const packageSlot = studioKey ? STUDIO_SLOTS[studioKey.split("/")[0]] : slot;
  const packageItem = studioKey ? packageId(studioKey.split("/")[1]) : id;
  const itemFile = join(packageRoot, "src/props/items", packageSlot, packageItem + ".ts");
  if (existsSync(itemFile)) return { kind: "item", slot: packageSlot, id: packageItem, studioKey, itemFile };
  if (studioKey) {
    const studioSlot = studioKey.split("/")[0];
    return {
      kind: "studio",
      slot: packageSlot,
      id: packageItem,
      studioKey,
      slotFile: readFileSync(join(packageRoot, "legacy/recipes", STUDIO_FILES[studioSlot]), "utf8"),
    };
  }
  console.error(`unknown prop ${key}: not in catalog/items.json, src/props/items/ or legacy/recipes/`);
  process.exit(2);
}

const target = resolveTarget(wanted);
const out = resolve(outFlag >= 0 ? args[outFlag + 1] : `prop-review-${target.slot}-${target.id}.png`);
const officeItems = (slot) => catalog.items.filter((item) => item.slot === slot && item.source === "office" && !item.hidden);

const work = mkdtempSync(join(tmpdir(), "moldy-prop-review-"));
const bundle = join(work, "moldy.js");
const entry = join(work, "entry.ts");
const source = join(packageRoot, "src");
writeFileSync(
  entry,
  [
    `export * as T from ${JSON.stringify(realpathSync(join(packageRoot, "node_modules/three/build/three.module.js")))};`,
    `export * from ${JSON.stringify(join(source, "index.ts"))};`,
    `export { defaultAppearance, expressions } from ${JSON.stringify(join(source, "appearance.ts"))};`,
    `export { createRecipeProp } from ${JSON.stringify(join(source, "props/recipe-adapter.ts"))};`,
    target.kind === "item" ? `export * as item from ${JSON.stringify(target.itemFile)};` : "export const item = null;",
  ].join("\n"),
);
const built = spawnSync("bun", ["build", entry, "--target=browser", "--format=esm", "--outfile", bundle], {
  encoding: "utf8",
});
if (built.status !== 0) {
  console.error(built.stderr || built.stdout);
  process.exit(1);
}

const plan = {
  agent: AGENT,
  target: { kind: target.kind, source: target.source ?? null, slot: target.slot, id: target.id, studioKey: target.studioKey ?? null, label: target.label ?? null },
  slotFile: target.slotFile ?? null,
  sameSlot: officeItems(target.slot).map((item) => ({ id: item.id, label: item.ko })),
  others: SLOTS.filter((slot) => slot !== target.slot).flatMap((slot) =>
    officeItems(slot).map((item) => ({ slot, id: item.id, label: item.ko })),
  ),
  hands: officeItems("hand").map((item) => ({ id: item.id, label: item.ko })),
  limit: LIMIT_TRIANGLES,
};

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
  result = await page.evaluate(async (plan) => {
    const M = await import("/moldy.js");
    const { T } = M;
    const { target } = plan;
    const kit = new M.MoldyKit();
    let recipe = null;
    let label = target.label;
    if (target.kind === "studio") {
      const builds = new Map();
      const define = (slot, id, name, build) => builds.set(slot + "/" + id, { name, build });
      new Function("window", plan.slotFile)({ MoldyWardrobe: { define } });
      ({ build: recipe, name: label } = builds.get(target.studioKey));
    } else if (target.kind === "item") {
      recipe = M.item.recipe;
      label = M.item.label ?? target.id;
    }
    const base = { ...M.defaultAppearance(plan.agent), neck: "none" };
    const stages = new Map();
    const stageFor = (preset, size) => {
      const key = preset + ":" + size;
      if (!stages.has(key)) {
        const canvas = document.createElement("canvas");
        const stage = M.createStage(preset, canvas, {
          kit,
          maxDpr: 1,
          onDemand: true,
          manual: true,
          size: { width: size, height: size },
          time: M.CAPTURE_TIME,
        });
        stages.set(key, { canvas, stage });
      }
      return stages.get(key);
    };
    const triangles = (object) => {
      let count = 0;
      const materials = new Set();
      object.traverseVisible((node) => {
        if (!node.isMesh) return;
        const geometry = node.geometry;
        count += (geometry.index ? geometry.index.count : geometry.getAttribute("position").count) / 3;
        if (!Array.isArray(node.material)) materials.add(node.material);
        else for (const group of geometry.groups) materials.add(node.material[group.materialIndex]);
      });
      return { triangles: count, materials: materials.size };
    };

    function shot({ preset = "editor", size = 200, look = {}, wear = true, expression = "neutral", holdUp = false, background }) {
      const { canvas, stage } = stageFor(preset, size);
      const appearance = { ...base, ...look };
      if (wear && target.kind === "office") appearance[target.slot] = target.id;
      else appearance[target.slot] = look[target.slot] ?? "none";
      stage.setBackground(background === undefined ? M.avatarBackground(appearance.tint) : background);
      const moldy = stage.show(plan.agent, appearance);
      let prop = null;
      let holder = null;
      const mount = moldy.root.getObjectByName("wardrobe-" + target.slot);
      if (wear && target.kind !== "office") {
        prop = M.createRecipeProp(kit, target.slot, target.id, recipe);
        holder = prop.object;
        if (target.slot === "hand") {
          holder = new T.Group();
          holder.rotation.x = -0.3;
          holder.add(prop.object);
        }
        mount.add(holder);
      }
      moldy.holdUp(holdUp);
      stage.setExpression(expression);
      stage.render();
      const copy = new OffscreenCanvas(size, size);
      copy.getContext("2d").drawImage(canvas, 0, 0);
      moldy.root.updateMatrixWorld(true);
      const box = new T.Box3().setFromObject(mount, true);
      const tip = moldy.handPoint("right", new T.Vector3());
      const metrics = {
        size: box.isEmpty() ? null : box.getSize(new T.Vector3()).toArray().map((v) => +v.toFixed(4)),
        handDistance: box.isEmpty() ? null : +box.distanceToPoint(tip).toFixed(4),
        ...triangles(mount),
      };
      if (prop) {
        holder.removeFromParent();
        prop.release();
      }
      return { image: copy, metrics };
    }

    const pixels = (image) => image.getContext("2d").getImageData(0, 0, image.width, image.height).data;
    function avatarCoverage(look) {
      const bare = shot({ preset: "avatar", size: M.CAPTURE_SIZE, look, wear: false, holdUp: true });
      const worn = shot({ preset: "avatar", size: M.CAPTURE_SIZE, look, holdUp: true });
      const [a, b] = [pixels(bare.image), pixels(worn.image)];
      const size = M.CAPTURE_SIZE;
      const center = size / 2;
      let total = 0;
      let inside = 0;
      for (let p = 0; p < a.length / 4; p++) {
        const i = p * 4;
        if (a[i] === b[i] && a[i + 1] === b[i + 1] && a[i + 2] === b[i + 2]) continue;
        total++;
        const [x, y] = [(p % size) + 0.5, Math.floor(p / size) + 0.5];
        if ((x - center) ** 2 + (y - center) ** 2 <= center ** 2) inside++;
      }
      return { image: worn.image, changed: total, insideCircle: total ? +(inside / total).toFixed(4) : null };
    }

    const sections = [];
    const subject = target.id + " (" + (label ?? target.id) + ")";
    const officeLook = (id) => ({ [target.slot]: id });
    const officeShot = (id, options = {}) => shot({ ...options, look: { ...officeLook(id), ...(options.look ?? {}) }, wear: false });

    const main = shot({});
    const compare = [{ name: "▶ " + subject, ...main }];
    for (const item of plan.sameSlot)
      if (item.id !== target.id) compare.push({ name: item.id + " (" + item.label + ")", ...officeShot(item.id) });
    sections.push({ title: "재질·크기: 같은 칸 ③ 소품과 나란히 (편집기 조명, normal)", cell: 200, cells: compare });

    sections.push({
      title: "4체형 normal / tall / chubby / mini",
      cell: 200,
      cells: ["normal", "tall", "chubby", "mini"].map((shape) => ({ name: shape, ...shot({ look: { shape } }) })),
    });
    sections.push({
      title: "표정 11종",
      cell: 200,
      cells: M.expressions.map((expression) => ({ name: expression, ...shot({ expression }) })),
    });
    sections.push({
      title: "다른 칸 ③ 소품과 조합 (겹침, 관통)",
      cell: 160,
      cells: plan.others.map((other) => ({
        name: other.slot + "/" + other.id,
        ...shot({ look: { [other.slot]: other.id } }),
      })),
    });
    if (target.slot === "hand") {
      const poses = [];
      for (const holdUp of [false, true]) {
        const crop = holdUp ? [0.3, 0.42, 0.5] : [0.42, 0.4, 0.5];
        const name = (id) => (holdUp ? "holdUp " : "기본 ") + id;
        poses.push({ name: name("▶ " + target.id), crop, ...shot({ size: 400, holdUp }) });
        for (const item of plan.hands)
          if (item.id !== target.id) poses.push({ name: name(item.id), crop, ...officeShot(item.id, { size: 400, holdUp }) });
      }
      sections.push({ title: "손 위치: ③ 손 소품 7종과 같은 자세 (기본, holdUp), 오른손 부분 2배 확대", cell: 200, cells: poses });
    }
    const avatar = avatarCoverage({});
    const small = [{ name: "▶ " + target.id, image: avatar.image }];
    for (const item of plan.sameSlot)
      if (item.id !== target.id)
        small.push({ name: item.id, image: officeShot(item.id, { preset: "avatar", size: M.CAPTURE_SIZE, holdUp: true }).image });
    sections.push({ title: "작은 크기 식별: 아바타 규격 캡처를 28 / 40 / 56px로 표시", small: true, cells: small });

    const sameSizes = compare.slice(1).map((cell) => Math.max(...(cell.metrics.size ?? [0])));
    const targetSize = Math.max(...(main.metrics.size ?? [0]));
    const sameTriangles = compare.slice(1).map((cell) => cell.metrics.triangles);
    const report = {
      target: { ...target, label },
      triangles: main.metrics.triangles,
      limitTriangles: plan.limit,
      withinTriangleLimit: main.metrics.triangles <= plan.limit,
      materials: main.metrics.materials,
      size: main.metrics.size,
      sameSlotLargestSide: sameSizes.length ? [Math.min(...sameSizes), Math.max(...sameSizes)] : null,
      withinSameSlotSize: sameSizes.length ? targetSize >= Math.min(...sameSizes) && targetSize <= Math.max(...sameSizes) : null,
      sameSlotTriangles: sameTriangles.length ? [Math.min(...sameTriangles), Math.max(...sameTriangles)] : null,
      shapes: Object.fromEntries(sections[1].cells.map((cell) => [cell.name, cell.metrics])),
      handDistance:
        target.slot === "hand"
          ? Object.fromEntries(sections.find((section) => section.title.startsWith("손 위치")).cells.map((cell) => [cell.name, cell.metrics.handDistance]))
          : null,
      avatar: { changedPixels: avatar.changed, insideCircle: avatar.insideCircle },
    };

    const gap = 8;
    const head = 22;
    const columns = 8;
    const width = gap + columns * (200 + gap);
    const layout = sections.map((section) => {
      if (section.small) return { section, height: head + 2 * gap + 56 + 16 };
      const per = Math.max(1, Math.floor((width - gap) / (section.cell + gap)));
      const rows = Math.ceil(section.cells.length / per);
      return { section, per, height: head + rows * (section.cell + gap + 16) + gap };
    });
    const title = 60;
    const canvas = new OffscreenCanvas(width, title + layout.reduce((sum, entry) => sum + entry.height, 0));
    const context = canvas.getContext("2d");
    context.fillStyle = "#ffffff";
    context.fillRect(0, 0, canvas.width, canvas.height);
    context.fillStyle = "#222222";
    context.font = "bold 18px sans-serif";
    context.fillText(`소품 검수 시트 ${target.slot}/${target.id} ${label ?? ""}`, gap, 24);
    context.font = "13px sans-serif";
    context.fillText(
      [
        `출처 ${target.kind === "office" && target.source === "new" ? "신규" : target.kind === "office" && target.source !== "studio" ? "③" : target.kind === "item" ? "src/props/items" : "① " + target.studioKey}`,
        `삼각형 ${report.triangles.toLocaleString()} / 기준 ${plan.limit.toLocaleString()}`,
        `재질 ${report.materials}`,
        `크기 ${report.size?.join(" × ") ?? "-"}`,
        `아바타 원 안 ${report.avatar.insideCircle ?? "-"}`,
      ].join("   "),
      gap,
      46,
    );
    let y = title;
    for (const { section, per, height } of layout) {
      context.fillStyle = "#333333";
      context.font = "bold 14px sans-serif";
      context.fillText(section.title, gap, y + 16);
      context.font = "11px sans-serif";
      if (section.small) {
        let x = gap;
        for (const cell of section.cells) {
          for (const size of [28, 40, 56]) {
            context.save();
            context.beginPath();
            context.arc(x + size / 2, y + head + gap + 56 - size / 2, size / 2, 0, Math.PI * 2);
            context.clip();
            context.imageSmoothingQuality = "high";
            context.drawImage(cell.image, x, y + head + gap + 56 - size, size, size);
            context.restore();
            x += size + 4;
          }
          context.fillStyle = "#333333";
          context.fillText(cell.name, x - 132, y + head + gap + 56 + 13);
          x += 24;
        }
      } else {
        section.cells.forEach((cell, index) => {
          const x = gap + (index % per) * (section.cell + gap);
          const top = y + head + Math.floor(index / per) * (section.cell + gap + 16);
          if (cell.crop) {
            const [left, upper, side] = cell.crop.map((value) => value * cell.image.width);
            context.drawImage(cell.image, left, upper, side, side, x, top, section.cell, section.cell);
          } else context.drawImage(cell.image, x, top, section.cell, section.cell);
          context.fillStyle = "#333333";
          context.fillText(cell.name, x + 2, top + section.cell + 12, section.cell - 4);
        });
      }
      y += height;
    }
    for (const { stage } of stages.values()) stage.dispose();
    kit.dispose();
    const blob = await canvas.convertToBlob({ type: "image/png" });
    const bytes = new Uint8Array(await blob.arrayBuffer());
    let text = "";
    for (let i = 0; i < bytes.length; i += 0x8000) text += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
    const gl = document.createElement("canvas").getContext("webgl2");
    const info = gl.getExtension("WEBGL_debug_renderer_info");
    report.renderer = info ? gl.getParameter(info.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER);
    return { sheet: btoa(text), report };
  }, plan);
} finally {
  await browser.close();
  rmSync(work, { recursive: true, force: true });
}
if (errors.length) {
  console.error(errors.join("\n"));
  process.exit(1);
}
mkdirSync(dirname(out), { recursive: true });
writeFileSync(out, Buffer.from(result.sheet, "base64"));
const reportPath = out.replace(/\.png$/i, "") + ".json";
writeFileSync(reportPath, JSON.stringify({ ...result.report, sheet: out }, null, 1) + "\n");
console.log(JSON.stringify({ sheet: out, report: reportPath, ...result.report, shapes: undefined }, null, 1));
