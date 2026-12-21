import { createHash } from "node:crypto";
import { existsSync, readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import * as T from "three";
import { describe, expect, it } from "vitest";
import { CATALOG_ITEMS } from "../catalog.generated";
import { eyeHeight } from "../character/surface";
import { placement, recipeGeometry, STUDIO_FACE } from "./recipe-adapter";
import { buildMesh, finishIndex, RECIPE_FINISHES } from "./recipe-builder";

const here = fileURLToPath(new URL(".", import.meta.url));
const recipes = join(here, "../../legacy/recipes");
const slotFiles = ["hats.js", "faces.js", "necks.js", "tops.js", "hands.js"];
const ARRAYS = ["positions", "normals", "colors", "materials"];
const REVISED = new Set(["face/halfmoon", "face/labshield", "hand/fountain-pen", "hand/sealed-letter", "top/top-ginkgo", "top/top-lotus-leaf", "top/top-bells", "top/top-lavender", "top/top-cherries", "top/top-mandarin", "top/top-acorn", "top/top-peach", "top/top-strawberry", "top/top-paper-crane", "head/paper-skiff", "face/aviator", "face/cateye", "face/browline", "face/honeycomb", "face/swim-goggles", "face/peach-petals", "face/orbital", "face/gingham-patch", "face/kitten-paint", "face/butterfly-clip", "neck/poppy-pin", "hand/paper-fan", "hand/folding-rule", "hand/sand-timer"]);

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

function shapeHash(arrays) {
  const hash = createHash("sha256");
  for (const key of ARRAYS) hash.update(Buffer.from(arrays[key].buffer, arrays[key].byteOffset, arrays[key].byteLength));
  return hash.digest("hex");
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

const REVISED_SHAPES = {
  "face/halfmoon": [3076, "c2162995d99f48e9150274c5dc6f905daaf3124ac8ae0b2d07c40ca21365d906"],
  "face/labshield": [4604, "9070864126be7d74480b5894c48e4932db3579186cc671856173cb345b35b525"],
  "hand/fountain-pen": [1100, "d144e99bff0333b1bd35a30e6d47f1eb2c94d0e4c3414efc0eecc85772d581fa"],
  "hand/folding-rule": [4452, "8bbf491d78abcc2f6e3a2ceadf7c63c618d5cd50c98a3c493545f591f0938efb"],
  "hand/sealed-letter": [1340, "38de38495120bcaefd45adb572b28d4036f66d6ce9fe9ee231d4034779e6ee89"],
  "hand/sand-timer": [2744, "508525b603253fcff124ccc070605e9d756aeccc2fe8f52f620a50f405bfbcdd"],
  "top/top-ginkgo": [2176, "6c1177d44f1ae62854eafaa5da82181a0456cfa39234d15fb55dc86d9a310f13"],
  "top/top-lotus-leaf": [2552, "1a75c3ab586e19549545518ab401046213887f1f376816bf5db5a628baa7ebc3"],
  "top/top-bells": [2988, "0eab56c474f635d2ceb194984317dcd1021662e30cda7873b5af4717c9aea474"],
  "top/top-lavender": [6340, "6b8223b5a77d5e2b01ae7b418258706d1eddf0227c0f7d3134f0b2c5f337412d"],
  "top/top-cherries": [2116, "11b6cc6f70856983cabd8d8e1b71b64653783bdb9ce9bdd660d39414234799da"],
  "top/top-mandarin": [1316, "28b332dbfe6dbe04be6a84b14ba631be563ed01f2bf01da9986e500f903c5f8c"],
  "top/top-acorn": [1848, "c2930b9cbb0a165766e442d3e8ed334f85430c8036792f0ae985de0049c1f820"],
  "top/top-peach": [1620, "d2cac3191a025c2774873595b6175c75a18edae624857681247334d0e995df95"],
  "top/top-strawberry": [2680, "3503df2ad90a409042a17cc144ed8dd9cffcf297de74b7f080f1d475f1eeecae"],
  "top/top-paper-crane": [480, "cd3d2fc4448e05d22ba0c8f90b497a9d257fc538204bcc4d62bbb0b90853b2ef"],
  "head/paper-skiff": [724, "b44e9ec09d5c40b7ff5769882cc53fdcb5c61cc4e48424bb6dbeac68163f1655"],
  "face/aviator": [4248, "24a8caade7105f725d3a2c08adef8c7f8187cf81fe07c62703d239eedae49a45"],
  "face/cateye": [4436, "d0034fb7e9278dcbe98a0ea4a4d070774c99723a9492778ae8878be04c653586"],
  "face/browline": [4316, "6639a035a1079bf9c087c6d68bcffc88a19bece782fe5d073a35bece139efbb1"],
  "face/honeycomb": [3276, "118d5cd4898d8fa95698f3993cba0d72e3744a3eface51e90784788735369b51"],
  "face/swim-goggles": [8364, "b9804f4f09df23c35319212477495a1c3d2cbd4f0941843744adbaaf8894dd1d"],
  "face/peach-petals": [1296, "f00ace0c3115aa7df71a0ffebcf50f981464e220cfc8c6fb7cb56d6dafdf551f"],
  "face/orbital": [1244, "ed25e259d7d9af3cef24cd2c3aabfe0fd740872fb402ff6b0c5d5ea3e6ce0de5"],
  "face/gingham-patch": [1332, "818e340dde1625884ed5b899ec8b34d6f0774be245bf32b956379b44f1d486a9"],
  "face/kitten-paint": [976, "ad3ddc36414f8071fcfe3b2491fe109d3cc1b990dd6b242caaf59027284cd3b1"],
  "face/butterfly-clip": [1360, "2cf5e13da1c33a6e6e8e8ca95d3a3771a33a7bea04358d078e8d5e80dfa37bed"],
  "neck/poppy-pin": [2416, "afac2cf8c5a2b4ae4016f115d6b083cf19d3319dfb40336ffedab0b4d593eea4"],
  "hand/paper-fan": [1760, "f8d44290e30f9dd8610ff461de83ad1a4dbb52977eeae03b591129659f646fb6"],
};

const NEW_SHAPES = {
  "neck/coin-pouch": [5524, "d8b1acfc8e7b07468d7809e14076570d479541448437e05094bf696d66452ec3"],
  "hand/chart-board": [1152, "bf3f838714f887e4e6b5a792485fc078151c510dcd0c103b6d482d467e8ee85f"],
  "hand/calculator": [828, "0a474885422554ea043fb2399bbee3ebfa9f08aca53df52f269a600ce9310bb5"],
  "hand/globe": [2596, "25e961e462c42a835dd52e3b354a497d46297121866dc954604df7843c7e55e1"],
  "hand/padlock": [1160, "014b3cb95497bb18981953228eead5c59c32f67b618fb92f19a8529d05df6123"],
  "hand/smartphone": [912, "facef90812e60584a9807d22a22cb111a801fec3191db2a95ac6920c6c304adb"],
  "hand/clipboard": [1412, "5641bb19c464be5bbdd6660d99e11ccb9e3426da44c24bd9cb634ce48771fb31"],
  "hand/desk-calendar": [1480, "5a5c43f1516a265a2fb66877ead36d1613345e5142cd21557e6c2dc3073806d7"],
  "hand/megaphone": [1764, "890c6f2fdfc3a83f8528e7d98e329620ee0fc8e54749ee7e807121b8879e7f20"],
  "hand/folded-newspaper": [356, "94e0fefb86bbd931b103203d6ba2458673e074a1fa68e43f34b10fb49975b618"],
  "hand/laptop": [968, "c04dc9584968751e4311df8515ef49372e9d170c1020857c64853d2a2286fa6d"],
};

const LIMIT_TRIANGLES = 9032;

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
      if (file.key in REVISED_SHAPES || !item.studio) continue;
      expect(typeof item.recipe, file.key).toBe("function");
      expect(builds.has(item.studio), item.studio).toBe(true);
      const [slot, id] = item.studio.split("/");
      expect(sameArrays(buildMesh(item.recipe), legacy.mesh(slot, id)), file.key).toBe(true);
    }
  });

  it("keeps the revised shape of each revised item apart from its studio recipe", async () => {
    expect(Object.keys(REVISED_SHAPES).sort()).toEqual([...REVISED].sort());
    for (const [key, [triangles, sha256]] of Object.entries(REVISED_SHAPES)) {
      const item = await import(join(here, "items", key + ".ts"));
      const arrays = buildMesh(item.recipe);
      expect(arrays.positions.length / 9, key).toBe(triangles);
      expect(shapeHash(arrays), key).toBe(sha256);
      const [slot, id] = item.studio.split("/");
      expect(sameArrays(arrays, legacy.mesh(slot, id)), key).toBe(false);
    }
  });
});

describe("new items", () => {
  it("keeps the shape of each new item under the triangle limit", async () => {
    const made = CATALOG_ITEMS.filter((item) => item.source === "new").map((item) => item.slot + "/" + item.id);
    expect(Object.keys(NEW_SHAPES).sort()).toEqual([...made].sort());
    for (const [key, [triangles, sha256]] of Object.entries(NEW_SHAPES)) {
      const item = await import(join(here, "items", key + ".ts"));
      expect(item.studio, key).toBeUndefined();
      const arrays = buildMesh(item.recipe);
      expect(arrays.positions.length / 9, key).toBe(triangles);
      expect(triangles, key).toBeLessThanOrEqual(LIMIT_TRIANGLES);
      expect(shapeHash(arrays), key).toBe(sha256);
      expect(new Set(arrays.materials).size, key).toBeLessThanOrEqual(RECIPE_FINISHES.length);
    }
  });
});

describe("studio face placement", () => {
  it("puts the default studio glasses eyes on the two office eyes", () => {
    const studio = readFileSync(join(recipes, "faces.js"), "utf8");
    const number = (pattern) => Number(studio.match(pattern)[1]);
    const faceX = number(/var faceX = ([\d.]+);/);
    const space = number(/opts\.space \|\| ([\d.]+)/);
    const eyeY = number(/opts\.y \|\| ([\d.]+)/);
    const skin = new Function(studio.match(/function skin\(x, y\) \{[\s\S]*?\n  \}/)[0] + "\nreturn skin;")();
    expect([STUDIO_FACE.centerX, STUDIO_FACE.eyeY]).toEqual([faceX, eyeY]);
    expect(STUDIO_FACE.radius).toBeCloseTo(skin(0, eyeY), 3);
    const { position, scale } = placement("face");
    for (const side of [-1, 1]) {
      expect((faceX + side * space) * scale[0] + position[0]).toBeCloseTo(side * 0.17, 2);
      expect(eyeY * scale[1] + position[1]).toBeCloseTo(eyeHeight, 12);
    }
  });
});
