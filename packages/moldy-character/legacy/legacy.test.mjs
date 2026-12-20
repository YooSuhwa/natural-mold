import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join, relative } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const legacy = dirname(fileURLToPath(import.meta.url));
const root = join(legacy, "../../..");
const sources = JSON.parse(readFileSync(join(legacy, "sources.json"), "utf8"));
const slotFiles = ["hats.js", "faces.js", "necks.js", "tops.js", "hands.js"];

function wardrobe(read) {
  const window = {};
  for (const name of ["mesh.js", ...slotFiles]) new Function("window", read(name))(window);
  return window.MoldyWardrobe;
}

const recipes = join(legacy, "recipes");
const copiedRecipe = (name) => readFileSync(join(name === "mesh.js" ? join(recipes, "_shared") : recipes, name), "utf8");

const studioFiles = new Map();

function readStudioFile(path) {
  try {
    return readFileSync(join(root, path), "utf8");
  } catch {
    try {
      return execFileSync("git", ["show", `${sources.files[0].commit}:${path}`], {
        cwd: root,
        encoding: "utf8",
        stdio: ["ignore", "pipe", "ignore"],
        maxBuffer: 1 << 24,
      });
    } catch {
      return null;
    }
  }
}

function studioFile(path) {
  if (!studioFiles.has(path)) studioFiles.set(path, readStudioFile(path));
  return studioFiles.get(path);
}

const studioWardrobe = sources.files.find((entry) => entry.path.endsWith("_shared/mesh.js")).source.replace(/mesh\.js$/, "");
const studioAvailable = studioFile(studioWardrobe + "mesh.js") !== null;
const STUDIO_READ_TIMEOUT = 30_000;

function summarize(library) {
  const hash = createHash("sha256");
  const slots = {};
  const items = library.list();
  for (const { slot, id } of items) {
    slots[slot] = (slots[slot] ?? 0) + 1;
    const mesh = library.mesh(slot, id);
    hash.update(`${slot}/${id}\n`);
    for (const key of ["positions", "normals", "colors", "materials"]) {
      const values = mesh[key];
      expect(values).toBeInstanceOf(Float32Array);
      hash.update(Buffer.from(values.buffer, values.byteOffset, values.byteLength));
    }
  }
  return { items: items.length, slots, sha256: hash.digest("hex") };
}

function files(dir) {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? files(path) : [relative(legacy, path)];
  });
}

describe("studio recipe copies", () => {
  it("build the same 100 meshes as the recorded studio wardrobe", () => {
    const copy = summarize(wardrobe(copiedRecipe));
    expect(copy).toEqual(sources.recipes);
    expect(copy.items).toBe(100);
  });

  it.runIf(Boolean(process.env.CI))("can read the recorded studio sources in CI", () => {
    expect(studioAvailable).toBe(true);
  });

  it.skipIf(!studioAvailable)("match the recorded studio wardrobe", () => {
    expect(summarize(wardrobe((name) => studioFile(studioWardrobe + name)))).toEqual(sources.recipes);
  }, STUDIO_READ_TIMEOUT);

  it("record the origin of every copied file", () => {
    const copied = files(legacy).filter((path) => path.endsWith(".js")).sort();
    expect(sources.files.map((entry) => entry.path).sort()).toEqual(copied);
    for (const entry of sources.files) {
      expect(entry.commit).toMatch(/^[0-9a-f]{40}$/);
      expect(entry.source).toMatch(/^frontend\/public\/vendor\/moldy-studio\//);
      expect(entry.lines.length).toBeGreaterThan(0);
      for (const [start, end] of entry.lines) expect(end).toBeGreaterThanOrEqual(start);
    }
  });
});


function tokens(text) {
  const ts = createRequire(import.meta.url)("typescript");
  const file = ts.createSourceFile("copy.js", text, ts.ScriptTarget.Latest, true, ts.ScriptKind.JS);
  const list = [];
  const visit = (node) => {
    const children = node.getChildren(file);
    if (!children.length) list.push(node.getText(file));
    for (const child of children) visit(child);
  };
  visit(file);
  return list;
}

describe("studio source copies", () => {
  it.skipIf(!studioAvailable)("keep the code of their recorded source lines with only comments removed", () => {
    for (const entry of sources.files) {
      const lines = studioFile(entry.source).split("\n");
      const original = entry.lines.map(([start, end]) => lines.slice(start - 1, end).join("\n")).join("\n");
      const copy = readFileSync(join(legacy, entry.path), "utf8");
      expect(tokens(copy), entry.path).toEqual(tokens(original));
    }
  }, STUDIO_READ_TIMEOUT);
});
