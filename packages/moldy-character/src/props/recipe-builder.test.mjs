import { existsSync, readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import * as T from "three";
import { describe, expect, it } from "vitest";
import { recipeGeometry } from "./recipe-adapter";
import { buildMesh, finishIndex, RECIPE_FINISHES } from "./recipe-builder";

const here = fileURLToPath(new URL(".", import.meta.url));
const recipes = join(here, "../../legacy/recipes");
const slotFiles = ["hats.js", "faces.js", "necks.js", "tops.js", "hands.js"];
const ARRAYS = ["positions", "normals", "colors", "materials"];
const REVISED = new Set([]);

function legacyWardrobe() {
  const window = {};
  new Function("window", readFileSync(join(recipes, "_shared/mesh.js"), "utf8"))(window);
  for (const name of slotFiles) new Function("window", readFileSync(join(recipes, name), "utf8"))(window);
  return window.MoldyWardrobe;
}

function legacyRecipes() {
  const builds = new Map();
  const window = { MoldyWardrobe: { define: (slot, id, _label, build) => builds.set(slot + "/" + id, build) } };
  for (const name of slotFiles) new Function("window", readFileSync(join(recipes, name), "utf8"))(window);
  return builds;
}

function sameArrays(actual, expected) {
  return ARRAYS.every((key) => {
    const [a, b] = [actual[key], expected[key]];
    return (
      a instanceof Float32Array &&
      a.length === b.length &&
      Buffer.from(a.buffer, a.byteOffset, a.byteLength).equals(Buffer.from(b.buffer, b.byteOffset, b.byteLength))
    );
  });
}

function itemFiles() {
  const root = join(here, "items");
  if (!existsSync(root)) return [];
  return readdirSync(root, { withFileTypes: true })
    .filter((entry) => entry.isDirectory())
    .flatMap((slot) =>
      readdirSync(join(root, slot.name))
        .filter((name) => name.endsWith(".ts") && !name.endsWith(".test.ts"))
        .map((name) => ({ key: slot.name + "/" + name.slice(0, -3), path: join(root, slot.name, name) })),
    );
}

function arrayBox(arrays) {
  const box = new T.Box3();
  const point = new T.Vector3();
  for (let i = 0; i < arrays.positions.length; i += 3) box.expandByPoint(point.fromArray(arrays.positions, i));
  return box;
}

const legacy = legacyWardrobe();
const builds = legacyRecipes();

describe("recipe builder", () => {
  it("runs the studio recipe files without a DOM and gives four matching arrays for all 100 items", () => {
    const items = legacy.list();
    expect(items).toHaveLength(100);
    for (const { slot, id } of items) {
      const mesh = legacy.mesh(slot, id);
      const vertices = mesh.positions.length / 3;
      expect(vertices, slot + "/" + id).toBeGreaterThan(0);
      for (const key of ARRAYS) expect(mesh[key]).toBeInstanceOf(Float32Array);
      expect(mesh.normals.length).toBe(vertices * 3);
      expect(mesh.colors.length).toBe(vertices * 3);
      expect(mesh.materials.length).toBe(vertices);
    }
  });

  it("builds the same arrays as the studio mesh.js for every registered key", () => {
    const keys = legacy.list().map(({ slot, id }) => slot + "/" + id);
    expect([...builds.keys()].sort()).toEqual([...keys].sort());
    const different = keys.filter((key) => {
      const [slot, id] = key.split("/");
      return !sameArrays(buildMesh(builds.get(key)), legacy.mesh(slot, id));
    });
    expect(different).toEqual([]);
  });

  it("keeps the studio finish numbers and aliases", () => {
    expect(RECIPE_FINISHES.map((name) => finishIndex(name))).toEqual([0, 1, 2, 3, 4, 5, 6, 7, 8]);
    expect(["felt", "glass", "gold", undefined, "unknown"].map(finishIndex)).toEqual([3, 6, 2, 0, 0]);
  });

  it("keeps the vertex count and the bounding box of every studio recipe in the adapter", () => {
    for (const [key, recipe] of builds) {
      const arrays = buildMesh(recipe);
      const geometry = recipeGeometry(arrays);
      const vertices = arrays.positions.length / 3;
      expect(geometry.getAttribute("position").count, key).toBe(vertices);
      expect(geometry.getAttribute("normal").count, key).toBe(vertices);
      expect(geometry.getAttribute("color").count, key).toBe(vertices);
      expect(geometry.boundingBox.equals(arrayBox(arrays)), key).toBe(true);
      const expected = new Map();
      for (const value of arrays.materials) expected.set(value, (expected.get(value) ?? 0) + 1);
      let covered = 0;
      for (const group of geometry.groups) {
        expect(group.start, key).toBe(covered);
        covered += group.count;
      }
      expect(covered, key).toBe(vertices);
      expect(new Map(geometry.groups.map((group) => [group.materialIndex, group.count])), key).toEqual(expected);
      const order = Array.from({ length: vertices / 3 }, (_, index) => index).sort(
        (a, b) => arrays.materials[a * 3] - arrays.materials[b * 3] || a - b,
      );
      const sorted = new Float32Array(order.flatMap((triangle) => [...arrays.positions.subarray(triangle * 9, triangle * 9 + 9)]));
      expect(Buffer.from(geometry.getAttribute("position").array.buffer).equals(Buffer.from(sorted.buffer)), key).toBe(true);
      geometry.dispose();
    }
  });

  it("matches each ported item that was not revised with the studio recipe of the same key", async () => {
    const files = itemFiles();
    for (const key of REVISED) expect(files.map((file) => file.key), key).toContain(key);
    for (const file of files) {
      const item = await import(file.path);
      if (REVISED.has(file.key) || !item.studio) continue;
      expect(typeof item.recipe, file.key).toBe("function");
      expect(builds.has(item.studio), item.studio).toBe(true);
      const [slot, id] = item.studio.split("/");
      expect(sameArrays(buildMesh(item.recipe), legacy.mesh(slot, id)), file.key).toBe(true);
    }
  });
});
