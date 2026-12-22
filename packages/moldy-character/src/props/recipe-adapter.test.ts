import * as T from "three";
import { afterEach, describe, expect, it, vi } from "vitest";
import { defaultAppearance } from "../appearance";
import { eyeHeight, radiusAt } from "../character/surface";
import { createWardrobe } from "../character/wardrobe";
import { MoldyKit } from "../kit";
import { OFFICE_FINISHES, RECIPE_FINISH_PRESETS } from "./finishes";
import {
  createRecipeProp,
  FACE_SPREAD,
  HAND_OFFSET,
  NECK_DROP,
  packageId,
  packageSlot,
  placement,
  PropGeometryCache,
  recipeGeometry,
  STUDIO_BODY,
  STUDIO_FACE,
  STUDIO_SCALE,
  TOP_SLOT_Y,
} from "./recipe-adapter";
import { buildMesh, RECIPE_FINISHES, type Recipe } from "./recipe-builder";

afterEach(() => vi.unstubAllGlobals());

const everyFinish: Recipe = (g) => {
  RECIPE_FINISHES.forEach((finish, index) => g.box([index * 0.1, 0, 0], [0.03, 0.03, 0.03], 0.01, "#88aa66", finish));
};

const pen: Recipe = (g) => {
  g.rod([0.04, 0.02, 0.25], [-0.1, 0.4, 0.3], 0.03, 0.04, "#344f65", "ceramic");
  g.ell([0, 0.1, 0.26], [0.04, 0.05, 0.03], "#e7ba74", "metal");
  g.plate([0, 0, 0.3], [[-0.02, 0], [0.02, 0], [0, 0.05]], 0.01, 0.002, "#394b4d", "rubber");
};

describe("recipe adapter", () => {
  it("keeps the vertex count and the bounding box of the recipe arrays", () => {
    for (const recipe of [pen, everyFinish]) {
      const arrays = buildMesh(recipe);
      const geometry = recipeGeometry(arrays);
      const box = new T.Box3();
      for (let i = 0; i < arrays.positions.length; i += 3)
        box.expandByPoint(new T.Vector3().fromArray(arrays.positions, i));
      expect(geometry.getAttribute("position").count).toBe(arrays.positions.length / 3);
      expect(geometry.getAttribute("color").count).toBe(arrays.colors.length / 3);
      expect(geometry.boundingBox!.equals(box)).toBe(true);
    }
  });

  it("groups triangles by finish and keeps each triangle whole", () => {
    const geometry = recipeGeometry(buildMesh(everyFinish));
    expect(geometry.groups.map((group) => group.materialIndex)).toEqual([0, 1, 2, 3, 4, 5, 6, 7, 8]);
    const positions = geometry.getAttribute("position");
    for (const group of geometry.groups) {
      expect(group.count % 3).toBe(0);
      for (let vertex = group.start; vertex < group.start + group.count; vertex++)
        expect(Math.abs(positions.getX(vertex) - group.materialIndex! * 0.1)).toBeLessThan(0.031);
    }
  });

  it("maps every studio finish to one office preset and keeps the presets of the office props", () => {
    expect(RECIPE_FINISH_PRESETS).toEqual({
      matte: "paint",
      ceramic: "paint",
      metal: "paint",
      fabric: "felt",
      wood: "paint",
      leaf: "paint",
      lens: "glass",
      rubber: "plain",
      uncoated: "plain",
    });
    expect(Object.keys(RECIPE_FINISH_PRESETS)).toEqual([...RECIPE_FINISHES]);
    expect(OFFICE_FINISHES).toEqual({
      paint: { roughness: 0.83, metalness: 0 },
      plain: { roughness: 1, metalness: 0 },
      glass: { roughness: 1, metalness: 0, transparent: true, opacity: 0.6 },
      felt: { roughness: 0.96, sheen: 0.36, sheenColor: "#c5cd98", sheenRoughness: 0.91 },
    });
    const kit = new MoldyKit();
    const paint = kit.shape(new T.Group(), "probe", () => new T.BufferGeometry(), "#123456", 0, 0, 0).material as T.MeshStandardMaterial;
    expect([paint.roughness, paint.metalness]).toEqual([0.83, 0]);
    kit.dispose();
  });

  it("gives the office magnifier lens the glass preset", () => {
    vi.stubGlobal("document", { createElement: () => ({ getContext: () => ({ fillRect() {} }) }) });
    const kit = new MoldyKit();
    const body = new T.Group();
    createWardrobe(kit, body).apply({ ...defaultAppearance("example"), hand: "magnifier" });
    const lenses: T.MeshStandardMaterial[] = [];
    body.traverse((node) => {
      const material = (node as T.Mesh).material as T.MeshStandardMaterial | undefined;
      if (material?.transparent) lenses.push(material);
    });
    expect(lenses).toHaveLength(1);
    const [lens] = lenses;
    expect({ roughness: lens.roughness, metalness: lens.metalness, transparent: lens.transparent, opacity: lens.opacity }).toEqual(
      OFFICE_FINISHES.glass,
    );
    expect(lens.side).toBe(T.FrontSide);
    kit.dispose();
  });

  it("turns the sRGB vertex colors of a recipe into linear colors", () => {
    const flat: Recipe = (g) => g.box([0, 0, 0], [0.1, 0.1, 0.1], 0.01, "#808080", "matte");
    const arrays = buildMesh(flat);
    const colors = recipeGeometry(arrays).getAttribute("color");
    expect(arrays.colors[0]).toBeCloseTo(128 / 255, 6);
    for (let vertex = 0; vertex < colors.count; vertex++)
      for (const value of [colors.getX(vertex), colors.getY(vertex), colors.getZ(vertex)]) expect(value).toBeCloseTo(0.2158605, 5);
    const ramp = {
      positions: new Float32Array(9),
      normals: new Float32Array(9),
      colors: new Float32Array([0, 0.02, 0.04045, 0.5, 0.5, 0.5, 1, 1, 1]),
      materials: new Float32Array(3),
    };
    expect([...recipeGeometry(ramp).getAttribute("color").array].map((value) => Number(value.toFixed(6)))).toEqual([
      0, 0.001548, 0.003131, 0.214041, 0.214041, 0.214041, 1, 1, 1,
    ]);
  });

  it("places the studio wrist origin on the office hand slot with the body scale and no extra turn", () => {
    expect(STUDIO_SCALE).toBeCloseTo(1 / 1.563, 12);
    expect(placement("hand")).toEqual({ position: [...HAND_OFFSET], scale: [STUDIO_SCALE, STUDIO_SCALE, STUDIO_SCALE] });
    expect(HAND_OFFSET).toEqual([0, 0, -0.04]);
    expect(placement("head").position[1]).toBeCloseTo(-STUDIO_BODY.base * STUDIO_SCALE, 12);
    expect(placement("top").position[1]).toBeCloseTo(-STUDIO_BODY.base * STUDIO_SCALE - TOP_SLOT_Y, 12);
    vi.stubGlobal("document", { createElement: () => ({ getContext: () => ({ fillRect() {} }) }) });
    const kit = new MoldyKit();
    const body = new T.Group();
    body.scale.set(1.32, 1.32, 1.32);
    const wardrobe = createWardrobe(kit, body);
    wardrobe.apply(defaultAppearance("example"));
    const slot = body.getObjectByName("wardrobe-hand")!;
    const tip = new T.Vector3(0.61, 0.33, 0.27);
    wardrobe.moveHand(tip);
    slot.rotation.x = -0.3;
    const prop = createRecipeProp(kit, "hand", "pen", pen);
    slot.add(prop.object);
    body.updateMatrixWorld(true);
    const wrist = prop.object.localToWorld(new T.Vector3());
    expect(wrist.distanceTo(slot.localToWorld(new T.Vector3(...HAND_OFFSET)))).toBeLessThan(1e-9);
    expect(prop.object.quaternion.equals(new T.Quaternion())).toBe(true);
    const unit = prop.object.localToWorld(new T.Vector3(0, 0, 1)).sub(wrist).length();
    expect(unit).toBeCloseTo(STUDIO_SCALE * 1.32, 9);
    const studioTip = new T.Vector3(0.1, -0.05, 0.25);
    const officeTip = prop.object.localToWorld(studioTip.clone());
    const expected = slot.localToWorld(studioTip.clone().multiplyScalar(STUDIO_SCALE).add(new T.Vector3(...HAND_OFFSET)));
    expect(officeTip.distanceTo(expected)).toBeLessThan(1e-9);
    prop.release();
    expect(slot.children).toHaveLength(0);
    kit.dispose();
  });

  it("puts the studio eye line and face centre on the office eyes and spreads the face to the office head", () => {
    const { position, scale } = placement("face");
    const office = (point: readonly number[]) => point.map((value, axis) => value * scale[axis] + position[axis]);
    const [x, y] = office([STUDIO_FACE.centerX, STUDIO_FACE.eyeY, 0]);
    expect(x).toBeCloseTo(0, 12);
    expect(y).toBeCloseTo(eyeHeight, 12);
    const front = office([STUDIO_FACE.centerX, STUDIO_FACE.eyeY, STUDIO_FACE.radius]);
    expect(front[2]).toBeCloseTo(radiusAt(eyeHeight), 12);
    expect(scale[1]).toBe(STUDIO_SCALE);
    expect(FACE_SPREAD).toBeGreaterThan(1.1);
    expect(FACE_SPREAD).toBeLessThan(1.2);
    expect(FACE_SPREAD).toBeCloseTo(1.1418, 4);
  });

  it("lowers the neck slot to where the studio chest cone lies on the office body", () => {
    const { position, scale } = placement("neck");
    expect(position[1]).toBeCloseTo(-STUDIO_BODY.base * STUDIO_SCALE - NECK_DROP, 12);
    const slope = (0.795 - 0.705) / 0.622;
    const chest = (y: number) => (0.795 - slope * (y + 0.35)) / Math.sqrt(1 - slope * slope);
    for (let y = -0.3; y <= 0.2; y += 0.05) {
      const office = y * scale[1] + position[1];
      expect(Math.abs(chest(y) * scale[0] - radiusAt(office))).toBeLessThan(0.01);
    }
    const misfit = (drop: number) => {
      const gaps = [];
      for (let y = -0.3; y <= 0.2; y += 0.05)
        gaps.push(chest(y) * STUDIO_SCALE - radiusAt((y - STUDIO_BODY.base) * STUDIO_SCALE - drop));
      return Math.hypot(...gaps) / Math.sqrt(gaps.length);
    };
    const drops = Array.from({ length: 13 }, (_, step) => step / 100);
    expect(drops.reduce((best, drop) => (misfit(drop) < misfit(best) ? drop : best))).toBe(NECK_DROP);
    expect(NECK_DROP).toBe(0.06);
  });

  it("converts studio keys to package slot and kebab-case ids", () => {
    expect(packageSlot("hat")).toBe("head");
    expect(packageSlot("top")).toBe("top");
    expect(packageSlot("shoe")).toBeNull();
    expect(packageId("ribbedBeanie")).toBe("ribbed-beanie");
    expect(packageId("topLotusLeaf")).toBe("top-lotus-leaf");
    expect(packageId("stage-mic")).toBe("stage-mic");
  });
});

describe("prop materials and geometry cache", () => {
  it("shares nine finish materials across every employee on the same kit", () => {
    for (const employees of [1, 6, 12]) {
      const kit = new MoldyKit();
      const materials = new Set<T.Material>();
      const props = [];
      for (let i = 0; i < employees; i++)
        for (const slot of ["top", "head", "face", "neck", "hand"] as const) {
          const prop = createRecipeProp(kit, slot, "every-finish-" + i, everyFinish);
          props.push(prop);
          for (const material of [prop.object.material].flat()) materials.add(material);
        }
      expect(materials.size, employees + " employees").toBe(9);
      for (const prop of props) prop.release();
      kit.dispose();
    }
  });

  it("keeps mounted shapes and drops only the oldest unmounted shape past twenty", () => {
    const cache = new PropGeometryCache();
    const made = new Map<string, T.BufferGeometry>();
    const disposed: string[] = [];
    const make = (key: string) => () => {
      const geometry = new T.BufferGeometry();
      geometry.addEventListener("dispose", () => disposed.push(key));
      made.set(key, geometry);
      return geometry;
    };
    const mounted = Array.from({ length: 30 }, (_, i) => "mounted-" + i);
    for (const key of mounted) cache.acquire(key, make(key));
    const idle = Array.from({ length: 21 }, (_, i) => "idle-" + i);
    for (const key of idle.slice(0, 20)) {
      cache.acquire(key, make(key));
      cache.release(key);
    }
    expect(cache.size).toEqual({ mounted: 30, idle: 20 });
    expect(disposed).toEqual([]);
    cache.acquire(idle[20], make(idle[20]));
    cache.release(idle[20]);
    expect(disposed).toEqual(["idle-0"]);
    expect(cache.size).toEqual({ mounted: 30, idle: 20 });
    for (const key of mounted) expect(cache.mounted(key)).toBe(1);
    expect(cache.has("idle-0")).toBe(false);
    expect(cache.has("idle-20")).toBe(true);
  });

  it("counts references so a shape worn twice stays until both are taken off", () => {
    const cache = new PropGeometryCache(0);
    let disposed = 0;
    const make = () => {
      const geometry = new T.BufferGeometry();
      geometry.addEventListener("dispose", () => disposed++);
      return geometry;
    };
    const first = cache.acquire("hand/pen", make);
    expect(cache.acquire("hand/pen", make)).toBe(first);
    cache.release("hand/pen");
    expect(disposed).toBe(0);
    cache.release("hand/pen");
    expect(disposed).toBe(1);
    cache.release("hand/pen");
    expect(cache.size).toEqual({ mounted: 0, idle: 0 });
  });

  it("releases a prop only once when it is taken off twice", () => {
    const kit = new MoldyKit();
    const first = createRecipeProp(kit, "hand", "pen", pen);
    const second = createRecipeProp(kit, "hand", "pen", pen);
    expect(second.object.geometry).toBe(first.object.geometry);
    expect(kit.propGeometry.mounted("hand/pen")).toBe(2);
    first.release();
    first.release();
    expect(kit.propGeometry.mounted("hand/pen")).toBe(1);
    expect(kit.propGeometry.size).toEqual({ mounted: 1, idle: 0 });
    second.release();
    expect(kit.propGeometry.size).toEqual({ mounted: 0, idle: 1 });
    kit.dispose();
  });

  it("reuses an unmounted shape and moves it back to mounted", () => {
    const cache = new PropGeometryCache();
    let built = 0;
    const make = () => (built++, new T.BufferGeometry());
    cache.acquire("neck/scarf", make);
    cache.release("neck/scarf");
    expect(cache.size).toEqual({ mounted: 0, idle: 1 });
    cache.acquire("neck/scarf", make);
    expect(built).toBe(1);
    expect(cache.size).toEqual({ mounted: 1, idle: 0 });
  });

  it("frees cached shapes with the kit", () => {
    const kit = new MoldyKit();
    const prop = createRecipeProp(kit, "hand", "pen", everyFinish);
    let disposed = false;
    prop.object.geometry.addEventListener("dispose", () => (disposed = true));
    kit.dispose();
    expect(disposed).toBe(true);
  });
});
