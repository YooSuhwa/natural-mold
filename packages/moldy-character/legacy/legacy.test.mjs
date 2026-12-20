import { createHash } from "node:crypto";
import { existsSync, readFileSync, readdirSync, statSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join, relative } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const legacy = dirname(fileURLToPath(import.meta.url));
const root = join(legacy, "../../..");
const sources = JSON.parse(readFileSync(join(legacy, "sources.json"), "utf8"));
const slotFiles = ["hats.js", "faces.js", "necks.js", "tops.js", "hands.js"];

function wardrobe(dir, shared) {
  const window = {};
  for (const file of [join(shared, "mesh.js"), ...slotFiles.map((name) => join(dir, name))])
    new Function("window", readFileSync(file, "utf8"))(window);
  return window.MoldyWardrobe;
}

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
    const copy = summarize(wardrobe(join(legacy, "recipes"), join(legacy, "recipes/_shared")));
    expect(copy).toEqual(sources.recipes);
    expect(copy.items).toBe(100);
  });

  const original = join(root, "frontend/public/vendor/moldy-studio/wardrobe");
  it.skipIf(!existsSync(original))("match the studio wardrobe while the original files are in the repository", () => {
    expect(summarize(wardrobe(original, original))).toEqual(sources.recipes);
  });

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

const studio = join(root, "frontend/public/vendor/moldy-studio");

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
  it.skipIf(!existsSync(studio))("keep the code of their recorded source lines with only comments removed", () => {
    for (const entry of sources.files) {
      const lines = readFileSync(join(root, entry.source), "utf8").split("\n");
      const original = entry.lines.map(([start, end]) => lines.slice(start - 1, end).join("\n")).join("\n");
      const copy = readFileSync(join(legacy, entry.path), "utf8");
      expect(tokens(copy), entry.path).toEqual(tokens(original));
    }
  });
});
