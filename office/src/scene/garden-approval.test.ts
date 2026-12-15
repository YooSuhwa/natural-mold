import { Group, MeshBasicMaterial, Vector3 } from "three";
import { afterEach, describe, expect, it, vi } from "vitest";
import { bodyDimensions } from "../characters/moldy/shape";
import { ModelKit } from "./model";
import { greenhouse } from "./nursery";
import { approvalDesk } from "./stations";

const cleanup: Array<() => void> = [];
afterEach(() => {
  for (const release of cleanup.splice(0)) release();
  vi.unstubAllGlobals();
});

function models() {
  const kit = new ModelKit();
  cleanup.push(() => kit.dispose());
  const brush = new Proxy({}, { get: () => () => {} });
  vi.stubGlobal("document", { createElement: () => ({ getContext: () => brush }) });
  return kit;
}

describe("nursery", () => {
  it("keeps the bench clear of the planter and leaves room to land by the door", () => {
    const kit = models();
    const sky = new MeshBasicMaterial();
    cleanup.push(() => sky.dispose());
    const room = greenhouse(kit, new Group(), sky);
    const pot = room.point("sprout"), landing = room.point("approach");
    for (const shape of ["normal", "tall", "mini", "chubby"] as const) {
      const radius = bodyDimensions(shape).radius;
      for (const [min, , max] of room.footprint()) {
        const closest = landing.clone().clamp(min, max);
        expect(Math.hypot(closest.x - landing.x, closest.z - landing.z)).toBeGreaterThan(radius);
      }
    }
    for (const [min, , max] of room.footprint()) {
      if (min.x < pot.x && max.x > pot.x && min.z < pot.z && max.z > pot.z) continue;
      const closest = pot.clone().clamp(min, max);
      expect(Math.hypot(closest.x - pot.x, closest.z - pot.z)).toBeGreaterThan(0.62);
    }
    const seed = room.group.getObjectByName("nursery-seedling")!;
    room.grow(-1);
    expect(seed.visible).toBe(true);
    room.grow(0.35);
    expect(seed.visible).toBe(false);
    room.grow(3.9);
    expect(seed.visible).toBe(false);
    room.grow(5.2);
    expect(seed.visible).toBe(true);
    expect(seed.scale.x).toBe(1);
  });
});

describe("approval press", () => {
  it("feeds the page before the die lands, prints on contact and retracts before release", () => {
    const desk = approvalDesk(models(), new Group());
    const die = desk.group.getObjectByName("approval-die")!;
    const ink = desk.group.getObjectByName("approval-sprout-imprint")!;
    const paper = desk.group.getObjectByName("approval-sheet")!;
    const original = paper.position.clone();
    const point = desk.point("stamp");
    let touches = 0;
    for (let i = 0; i < 270; i++) {
      const t = i / 60;
      const visible = desk.stamp(t, false);
      expect(visible).toBe(t >= 0.63 && t < 4.2);
      expect(ink.visible).toBe(visible);
      const height = die.getWorldPosition(new Vector3()).y - point.y;
      expect(height).toBeGreaterThanOrEqual(-1e-7);
      if (height > 1e-6) continue;
      touches++;
      const mark = ink.getWorldPosition(new Vector3());
      expect(mark.x).toBeCloseTo(point.x, 6);
      expect(mark.z).toBeCloseTo(point.z, 6);
      expect(visible).toBe(true);
    }
    expect(touches).toBeGreaterThan(5);
    expect(paper.position).toEqual(original);
  });

  it("shows only the imprint in reduced motion and resets immediately on lost access", () => {
    const desk = approvalDesk(models(), new Group());
    const arm = desk.group.getObjectByName("approval-lever")!;
    const angle = arm.rotation.z;
    desk.stamp(0.67, false);
    expect(arm.rotation.z).toBeCloseTo(0);
    expect(desk.stamp(0.02, true)).toBe(true);
    expect(arm.rotation.z).toBe(angle);
    expect(desk.stamp(Infinity, false)).toBe(false);
    expect(desk.group.getObjectByName("approval-sprout-imprint")!.visible).toBe(false);
  });
});
