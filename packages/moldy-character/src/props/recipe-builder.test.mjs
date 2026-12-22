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
const REVISED = new Set(["face/halfmoon", "face/labshield", "hand/fountain-pen", "hand/sealed-letter", "top/top-ginkgo", "top/top-lotus-leaf", "top/top-bells", "top/top-lavender", "top/top-cherries", "top/top-mandarin", "top/top-acorn", "top/top-peach", "top/top-strawberry", "top/top-paper-crane", "head/paper-skiff", "face/aviator", "face/cateye", "face/browline", "face/honeycomb", "face/swim-goggles", "face/peach-petals", "face/orbital", "face/gingham-patch", "face/kitten-paint", "face/butterfly-clip", "neck/poppy-pin", "hand/paper-fan", "hand/folding-rule", "hand/sand-timer", "hand/firefly-jar", "hand/tulip-bouquet"]);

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
  for (const key of ARRAYS) {
    const values = key === "materials" ? arrays[key] : Int32Array.from(arrays[key], (value) => Math.round(value * 1e5));
    hash.update(Buffer.from(values.buffer, values.byteOffset, values.byteLength));
  }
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

const files = itemFiles();
const items = new Map(await Promise.all(files.map(async ({ key, path }) => [key, await import(path)])));

function arrayBox(arrays) {
  const box = new T.Box3();
  const point = new T.Vector3();
  for (let i = 0; i < arrays.positions.length; i += 3) box.expandByPoint(point.fromArray(arrays.positions, i));
  return box;
}

const REVISED_SHAPES = {
  "face/halfmoon": [3076, "89862825be9352b0938ab778e0684cde2e2b2f120a618225d0038f3d4d535b8b"],
  "face/labshield": [4604, "eeb0800cae7644479616cd7c6621eec0273409f5e4ec0cc2c9eda3407edb4612"],
  "hand/fountain-pen": [1100, "a52f8c4c257f10aa8112eb6a164ef20627e2f65e4988e3acc0bb921e1ab002d4"],
  "hand/folding-rule": [4452, "638409bec2c786bebf17071a19e86d0413d961956ecf60afc6f1c824a76b773f"],
  "hand/sealed-letter": [1340, "31df3431a00036636bdd73dbaebfde8b0074cf298c6cc7e8ce133c86cc8fe7fd"],
  "hand/sand-timer": [2744, "f50cb54cba35ca85b810eb5050a9ec7fc63a087b03058917a7af9bd4bfacd825"],
  "top/top-ginkgo": [2176, "0519cac37ed5915e3cb45767eb2aa580ca56afde64d0fc1f6e8033893b957da8"],
  "top/top-lotus-leaf": [2552, "e6bee383cdb4e4de77a85a779f92d6f85765e633705f8b0b7ed4541d827b42f4"],
  "top/top-bells": [2988, "00d18ce3ce5cb6115823b573e995c65f0f41e48379a30e5c382cbc066ab67b47"],
  "top/top-lavender": [6340, "89b08ec4082aac8f2cc49169e0d9ee71b4de5b808e9fb94521247f91bbafb508"],
  "top/top-cherries": [2116, "d2a4115079bcfa9aa9a9c97b94e8aaf84e700b8ba81fe41ccfb82905f2c75772"],
  "top/top-mandarin": [1316, "76efba6ebb626f557322812be2d31128bc25fcb5a4f2b705d1c2a50cd60d3bf3"],
  "top/top-acorn": [1848, "5bc9d808c981856d02bff76c516ca09693d38a1d4d3046b1bb8e5dcf0d3f2f33"],
  "top/top-peach": [1620, "1b02e5142ef668dc6c103b128653195d18e0ebce85c367955f42c9cd21aa89a0"],
  "top/top-strawberry": [2680, "4723ef0006ec30f217b1f247c2f7a4eacd01b59c296cd204152a116937ed2200"],
  "top/top-paper-crane": [480, "d59acadc21abd9d56a2315a18b5a00809209bcba768d69c39839ccf44f3ac6d5"],
  "head/paper-skiff": [724, "c8f1dbdb35df1110fd7b2a6a7c4e8e2da7302a29364720cfb17991e823356eab"],
  "face/aviator": [4248, "2eb32d30d3692cb2a1bc9440617955ea9074f258768a8fd6793a13c6edf36ac3"],
  "face/cateye": [4436, "a3b6149b8ca411155ca1b3454c9e1346b0461baa7135d35cf9237415301d919b"],
  "face/browline": [4316, "b000a988d01f150a0aaa24109e55ebaae791bf42cf69f3a841d9aa433d62cc6d"],
  "face/honeycomb": [3276, "7327dc309805a8c2b7768046453380ed43fd9521279452fd3915b46c22fb3f7f"],
  "face/swim-goggles": [8364, "1e17f6ce1ecabf55f954a6e1a234cd2f7d7c34efe1a5228ef0acbfde96a90fd5"],
  "face/peach-petals": [1296, "1dead83e4a380be5de60a160db32ab865f9fe77897049d2ef3c2aed20ae5e4ef"],
  "face/orbital": [1244, "6875da99adb44a87cb80d9ab1b75b92c6db42391e47e0a7525fe436357d7a7c6"],
  "face/gingham-patch": [1332, "6d6cd66dd734bb31faa0ed5ec55433569c9679ed254236ccdfe7ee83f0aa0768"],
  "face/kitten-paint": [976, "be64208409b23d3f8d18b814e048578237093ee9c769e51ba2aa4ba444c1342b"],
  "face/butterfly-clip": [1360, "d0a1af11c168af6f43789724669bba68394d80c48ba3226b1baed93ce5f67400"],
  "neck/poppy-pin": [2416, "32b58073ef668599d7dea09a26cd7012e3f0944e95d3775309f806de29c4755a"],
  "hand/paper-fan": [1760, "2866162a66fdc7329ae828eb46fc0a1a0afa4c1ef4d0332c3b87b96ba0f83e86"],
  "hand/tulip-bouquet": [4032, "e066690341f1397562d5fd840f85007360831b14186ee4b3b87379bfd7dc0ba1"],
  "hand/firefly-jar": [3764, "d1a63e64c7686b4713c38a6cd87f10e9f84eeb9b31ba9d366de70ac52f8c1fa4"],
};

const NEW_SHAPES = {
  "neck/coin-pouch": [5524, "e6e79ad14708924c26f40a38e238999b90a38b311cf155dc3b151b485a6f8aef"],
  "hand/chart-board": [1152, "6584c64f7fd460fd6a158777aee8b85f7dce48f6329e5d774a6218fecc33544f"],
  "hand/calculator": [828, "563c13fbb01f43dd6cd7a8673cc52f9fe6c9dd77e90172b0e51166d86e9b2d4c"],
  "hand/globe": [2596, "dd63058c9f3d4ffed677285013cb3dce482af59b63fd84d828abcde02cb291cf"],
  "hand/padlock": [1160, "8d5271e439461a5f420120b85af5595781d94b5f835321868d7bed6c0ab0b54c"],
  "hand/smartphone": [912, "bcc303d8e0770d286823cd21308177a4be9e9fa84a03fec11eea5c434ed5992d"],
  "hand/clipboard": [1412, "42e5350a20cb6f63b9db47dff0ca3ad87d4c24423adbeb539b0948af738841ab"],
  "hand/desk-calendar": [1480, "f20f1c21c3e435449a4837c575feaf091d8304517bef28c5cb6b9b8724b0be0e"],
  "hand/megaphone": [1764, "bf8d4b165bbcac337cdb28eee62eb6f94d5f65934324416cd77bdb636f5827c9"],
  "hand/folded-newspaper": [356, "6d2b8ec07a8b15931f670437d728c3f40d0e874a380c871840eb187addab82ba"],
  "hand/laptop": [968, "40d4f180b3e427c2a346c8e4e05589da6a51ed674889692df33b56a521bd0c4b"],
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
    for (const key of REVISED) expect(files.map((file) => file.key), key).toContain(key);
    for (const file of files) {
      const item = items.get(file.key);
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
      const item = items.get(key);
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
      const item = items.get(key);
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
