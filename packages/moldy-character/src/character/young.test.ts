import * as T from "three";
import { expect, it, onTestFinished, vi } from "vitest";
import { defaultAppearance } from "../appearance";
import { MoldyKit } from "../kit";
import { createJellyHand, createJellySkin, REST_PALM } from "./jelly-hand";
import { bodyGeometry, paintFace, radiusAt } from "./surface";
import { createWardrobe } from "./wardrobe";
import { createYouth } from "./young";

function rig() {
  const kit = new MoldyKit();
  const body = new T.Group();
  const skin = createJellySkin();
  const palm = createJellySkin();
  const adult = bodyGeometry();
  const mesh = new T.Mesh(adult, skin);
  body.add(mesh);
  const hands = [-1, 1].map((side) => {
    const arm = createJellyHand(palm, side, "child");
    body.add(arm.mount);
    arm.update(new T.Vector3(side * REST_PALM.x, REST_PALM.y, REST_PALM.z));
    return arm;
  });
  const wardrobe = createWardrobe(kit, body);
  const look = { ...defaultAppearance("child"), head: "beret", face: "glasses", top: "sprout", neck: "scarf", hand: "mug" } as const;
  wardrobe.apply(look);
  const youth = createYouth(mesh, hands, body);
  const set = (on: boolean) => {
    const changed = youth.set(on);
    if (changed) for (const arm of hands) arm.repose(1);
    return changed;
  };
  onTestFinished(() => {
    youth.dispose();
    wardrobe.dispose();
    for (const arm of hands) arm.mesh.geometry.dispose();
    adult.dispose();
    palm.dispose();
    skin.dispose();
    kit.dispose();
  });
  return { body, hands, mesh, youth, set, wardrobe, look, kit };
}

it("rounds both cheeks above the same sole, lowers the mouth and shoulders, and restores the adult pose exactly", () => {
  const { mesh, hands, youth, set } = rig();
  const adult = mesh.geometry;
  const positions = adult.getAttribute("position");
  const before = positions.array.slice();
  const armPositions = () => hands.map((arm) => arm.mesh.geometry.getAttribute("position").array.slice());
  const tips = () => hands.map((arm) => arm.tipWorld(new T.Vector3()));
  const start = armPositions();
  const targets = tips();
  const mouth = youth.mouthPoint(new T.Vector3());
  expect(youth.on).toBe(false);
  expect(set(false)).toBe(false);
  expect(set(true)).toBe(true);
  expect(youth.on).toBe(true);
  const child = mesh.geometry.getAttribute("position");
  const cheeks = new T.Box3();
  for (let i = 0; i < positions.count; i++) {
    const point = new T.Vector3().fromBufferAttribute(child, i);
    if (point.y < 0.1) expect(point.toArray()).toEqual(Array.from(before.slice(i * 3, i * 3 + 3)));
    if (point.y > 0.47 && point.y < 0.56) cheeks.expandByPoint(point);
  }
  expect(cheeks.max.x).toBeGreaterThan(0.5);
  expect(cheeks.min.x).toBeLessThan(-0.5);
  const lowered = youth.mouthPoint(new T.Vector3());
  expect(lowered.y).toBeCloseTo(mouth.y - 0.044);
  expect(lowered.z).toBe(radiusAt(lowered.y));
  for (const [i, arm] of hands.entries()) {
    const shoulder = arm.mesh.localToWorld(new T.Vector3());
    expect(shoulder.y).toBeCloseTo(0.42);
    expect(shoulder.x).toBeCloseTo(i ? 0.365 : -0.365);
    expect(arm.tipWorld(new T.Vector3()).distanceTo(targets[i])).toBeLessThan(1e-8);
    expect(arm.mesh.geometry.getAttribute("position").array).not.toEqual(start[i]);
  }
  expect(set(false)).toBe(true);
  expect(mesh.geometry).toBe(adult);
  expect(positions.array).toEqual(before);
  expect(armPositions()).toEqual(start);
  expect(tips()).toEqual(targets);
  expect(youth.mouthPoint(new T.Vector3())).toEqual(mouth);
});

it("keeps both contact targets fixed during a compressed pose", () => {
  const { hands, set } = rig();
  const targets = hands.map((arm, i) => {
    arm.mount.scale.y = 1 / 0.93;
    arm.mount.position.y = 0.44 * (1 - arm.mount.scale.y);
    const target = new T.Vector3(i ? 0.48 : -0.48, 0.3, 0.52);
    arm.update(arm.mount.worldToLocal(target.clone()), 1, true);
    return target;
  });
  for (const on of [true, false]) {
    set(on);
    for (const [i, arm] of hands.entries())
      expect(arm.tipWorld(new T.Vector3()).distanceTo(targets[i])).toBeLessThan(1e-8);
  }
});

it("fits frames to the lowered eyes and keeps the cap and its decoration seated after wardrobe changes", () => {
  const { body, set, wardrobe, look } = rig();
  const slot = (name: string) => body.getObjectByName("wardrobe-" + name)!;
  const face = slot("face"), head = slot("head"), top = slot("top"), neck = slot("neck");
  const lens = face.children[0].children[0];
  const original = lens.getWorldPosition(new T.Vector3());
  const seat = top.position.clone();
  set(true);
  const revised = lens.getWorldPosition(new T.Vector3());
  expect(revised.y).toBeCloseTo(0.556, 5);
  expect(revised.x).toBeCloseTo(original.x * 1.08, 5);
  expect(revised.z - radiusAt(revised.y)).toBeCloseTo(original.z - radiusAt(original.y), 5);
  expect(head.scale.x).toBeCloseTo(1.08);
  expect(top.position).toEqual(seat);
  expect(neck.scale.x).toBeGreaterThan(1);
  wardrobe.apply({ ...look, head: "hardhat", face: "monocle" });
  expect(face.children[0].children[0].getWorldPosition(new T.Vector3()).y).toBeCloseTo(revised.y);
  expect(head.children[0].children[1].getWorldPosition(new T.Vector3()).y).toBeCloseTo(0.84);
  const newSeat = top.position.clone();
  expect(newSeat.y).toBeGreaterThan(seat.y);
  set(false);
  expect(top.position).toEqual(newSeat);
  for (const group of [head, face, neck]) {
    expect(group.scale.toArray()).toEqual([1, 1, 1]);
    expect(group.position.toArray()).toEqual([0, 0, 0]);
  }
});

it("reuses a private child mesh across toggles and releases only that mesh once", () => {
  const { mesh, set, youth, wardrobe, look, kit } = rig();
  wardrobe.apply({ ...look, head: "tassel-square", face: "halfmoon" });
  const adult = mesh.geometry;
  const releaseAdult = vi.spyOn(adult, "dispose");
  set(true);
  const child = mesh.geometry;
  const releaseChild = vi.spyOn(child, "dispose");
  for (let i = 0; i < 10; i++) {
    expect(set(true)).toBe(false);
    expect(set(false)).toBe(true);
    expect(mesh.geometry).toBe(adult);
    expect(set(true)).toBe(true);
    expect(mesh.geometry).toBe(child);
  }
  expect(releaseChild).not.toHaveBeenCalled();
  youth.dispose();
  youth.dispose();
  expect(releaseChild).toHaveBeenCalledOnce();
  expect(releaseAdult).not.toHaveBeenCalled();
  expect(mesh.geometry).toBe(adult);
  expect(kit.propGeometry.size.mounted).toBe(2);
});

it("lowers the painted eyes, cheeks and mouth and enlarges the eyes without changing adult drawing commands", () => {
  const draw = (on?: boolean) => {
    const translate = vi.fn(), scale = vi.fn();
    const gradient = { addColorStop() {} };
    const ctx = new Proxy(
      { translate, scale, createLinearGradient: () => gradient, createRadialGradient: () => gradient },
      { get: (target, key) => Reflect.get(target, key) ?? (() => undefined) },
    );
    paintFace({ getContext: () => ctx }, "#ffcc11", false, "neutral", 0, 0, 0, on);
    return { offsets: translate.mock.calls, scales: scale.mock.calls };
  };
  const adult = draw();
  const child = draw(true);
  expect(child.offsets).toHaveLength(5);
  for (const [i, [, y]] of child.offsets.entries()) expect(y).toBeGreaterThan(adult.offsets[i][1]);
  expect(child.scales.filter(([, y]) => y === 1.16)).toHaveLength(2);
  expect(draw(false)).toEqual(adult);
});
