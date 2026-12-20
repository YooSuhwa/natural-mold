import * as T from "three";
import type { Slot } from "../catalog";
import { eyeHeight, radiusAt } from "../character/surface";
import type { MoldyKit } from "../kit";
import { recipeMaterials } from "./finishes";
import { buildMesh, RECIPE_FINISHES, type Recipe, type RecipeArrays } from "./recipe-builder";

export const STUDIO_BODY = { base: -0.586, top: 0.977 } as const;
export const STUDIO_SCALE = 1 / (STUDIO_BODY.top - STUDIO_BODY.base);
export const TOP_SLOT_Y = 0.97;
export const HAND_OFFSET = [0, 0, -0.04] as const;
export const STUDIO_FACE = { eyeY: 0.58, centerX: 0.02, radius: 0.634 } as const;
export const FACE_SPREAD = radiusAt(eyeHeight) / (STUDIO_FACE.radius * STUDIO_SCALE);
export const NECK_DROP = 0.06;

export const STUDIO_SLOTS: Readonly<Record<string, Slot>> = {
  hat: "head",
  top: "top",
  face: "face",
  neck: "neck",
  hand: "hand",
};

export function packageSlot(studioSlot: string): Slot | null {
  return STUDIO_SLOTS[studioSlot] ?? null;
}

export function packageId(studioId: string) {
  return studioId.replace(/([a-z0-9])([A-Z])/g, "$1-$2").toLowerCase();
}

type Triple = [number, number, number];

export function placement(slot: Slot): { position: Triple; scale: Triple } {
  const even: Triple = [STUDIO_SCALE, STUDIO_SCALE, STUDIO_SCALE];
  if (slot === "hand") return { position: [...HAND_OFFSET], scale: even };
  if (slot === "face") {
    const spread = STUDIO_SCALE * FACE_SPREAD;
    return {
      position: [-STUDIO_FACE.centerX * spread, eyeHeight - STUDIO_FACE.eyeY * STUDIO_SCALE, 0],
      scale: [spread, STUDIO_SCALE, spread],
    };
  }
  const y = -STUDIO_BODY.base * STUDIO_SCALE - (slot === "top" ? TOP_SLOT_Y : slot === "neck" ? NECK_DROP : 0);
  return { position: [0, y, 0], scale: even };
}

const linear = (value: number) =>
  value < 0.04045 ? value * 0.0773993808 : Math.pow(value * 0.9478672986 + 0.0521327014, 2.4);

export function recipeGeometry(arrays: RecipeArrays): T.BufferGeometry {
  const vertices = arrays.positions.length / 3;
  if (arrays.normals.length !== vertices * 3 || arrays.colors.length !== vertices * 3 || arrays.materials.length !== vertices)
    throw new Error("recipe arrays have different vertex counts");
  if (vertices % 3) throw new Error("recipe arrays must hold whole triangles");
  const triangles = vertices / 3;
  const order = Array.from({ length: triangles }, (_, index) => index);
  order.sort((a, b) => arrays.materials[a * 3] - arrays.materials[b * 3] || a - b);
  const positions = new Float32Array(vertices * 3);
  const normals = new Float32Array(vertices * 3);
  const colors = new Float32Array(vertices * 3);
  const geometry = new T.BufferGeometry();
  let start = 0;
  for (const [slotIndex, triangle] of order.entries()) {
    for (let corner = 0; corner < 3; corner++) {
      const from = (triangle * 3 + corner) * 3;
      const to = (slotIndex * 3 + corner) * 3;
      for (let axis = 0; axis < 3; axis++) {
        positions[to + axis] = arrays.positions[from + axis];
        normals[to + axis] = arrays.normals[from + axis];
        colors[to + axis] = linear(arrays.colors[from + axis]);
      }
    }
    const finish = arrays.materials[triangle * 3];
    const next = order[slotIndex + 1];
    if (next === undefined || arrays.materials[next * 3] !== finish) {
      const index = Math.min(RECIPE_FINISHES.length - 1, Math.max(0, Math.round(finish)));
      geometry.addGroup(start * 3, (slotIndex + 1 - start) * 3, index);
      start = slotIndex + 1;
    }
  }
  geometry.setAttribute("position", new T.BufferAttribute(positions, 3));
  geometry.setAttribute("normal", new T.BufferAttribute(normals, 3));
  geometry.setAttribute("color", new T.BufferAttribute(colors, 3));
  geometry.computeBoundingBox();
  geometry.computeBoundingSphere();
  return geometry;
}

interface CacheEntry {
  geometry: T.BufferGeometry;
  mounted: number;
}

export class PropGeometryCache {
  private entries = new Map<string, CacheEntry>();
  private idle = new Set<string>();

  constructor(readonly limit = 20) {}

  acquire(key: string, make: () => T.BufferGeometry) {
    let entry = this.entries.get(key);
    if (!entry) this.entries.set(key, (entry = { geometry: make(), mounted: 0 }));
    this.idle.delete(key);
    entry.mounted++;
    return entry.geometry;
  }

  release(key: string) {
    const entry = this.entries.get(key);
    if (!entry || entry.mounted === 0) return;
    if (--entry.mounted > 0) return;
    this.idle.add(key);
    for (const oldest of this.idle) {
      if (this.idle.size <= this.limit) break;
      this.idle.delete(oldest);
      this.entries.get(oldest)?.geometry.dispose();
      this.entries.delete(oldest);
    }
  }

  has(key: string) {
    return this.entries.has(key);
  }

  mounted(key: string) {
    return this.entries.get(key)?.mounted ?? 0;
  }

  get size() {
    return { mounted: this.entries.size - this.idle.size, idle: this.idle.size };
  }

  dispose() {
    for (const entry of this.entries.values()) entry.geometry.dispose();
    this.entries.clear();
    this.idle.clear();
  }
}

export interface RecipeProp {
  readonly object: T.Mesh;
  release(): void;
}

export function createRecipeProp(kit: MoldyKit, slot: Slot, key: string, recipe: Recipe): RecipeProp {
  const cacheKey = slot + "/" + key;
  const geometry = kit.propGeometry.acquire(cacheKey, () => recipeGeometry(buildMesh(recipe)));
  const object = new T.Mesh(geometry, recipeMaterials(kit));
  const { position, scale } = placement(slot);
  object.position.set(...position);
  object.scale.set(...scale);
  object.castShadow = object.receiveShadow = true;
  object.name = "prop-recipe:" + cacheKey;
  let released = false;
  return {
    object,
    release() {
      if (released) return;
      released = true;
      object.removeFromParent();
      kit.propGeometry.release(cacheKey);
    },
  };
}
