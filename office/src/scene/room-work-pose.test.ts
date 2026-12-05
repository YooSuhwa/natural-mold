import {
  createJellyHand,
  createJellySkin,
} from "../characters/moldy/jelly-hand";
import { Group, Matrix4, Mesh, Vector3 } from "three";
import { afterEach, expect, it, vi } from "vitest";
import { appearanceOptions } from "@moldy/room-client/appearance";
import { createEmployee } from "../characters/moldy/model";
import { bodyDimensions } from "../characters/moldy/shape";
import { deskFixture } from "./fixtures";
import { ModelKit } from "./model";
import { applyRoomWorkPose, clearRoomWorkPose } from "./room-work-pose";

afterEach(() => vi.unstubAllGlobals());

it("keeps typing hands above the desktop on all four seated bodies and releases the hands on departure", () => {
  const brush = new Proxy(
    {},
    {
      get: (_, name) =>
        name === "createLinearGradient" || name === "createRadialGradient"
          ? () => ({ addColorStop() {} })
          : () => {},
    },
  );
  vi.stubGlobal("document", {
    createElement: () => ({ getContext: () => brush }),
  });
  const kit = new ModelKit(),
    room = new Group();
  const station = new Group();
  room.add(station);
  station.position.set(-3.7, 0.08, 1.65);
  const desk = deskFixture(station);
  const actor = createEmployee(kit, room, "worker");
  actor.root.position.copy(desk.point("seat"));
  const arms: Mesh[] = [];
  actor.root.traverse((part) => {
    if (part instanceof Mesh && part.userData.character === "worker")
      arms.push(part);
  });
  expect(arms).toHaveLength(2);
  const p = new Vector3(),
    transform = new Matrix4();
  const toDesk = new Matrix4().copy(station.matrixWorld).invert();
  for (const shape of appearanceOptions.shape) {
    const { widthScale, heightScale } = bodyDimensions(shape);
    actor.root.scale.set(widthScale, heightScale, widthScale);
    let minimum = Infinity,
      key = Infinity;
    for (let frame = 0; frame < 16; frame++) {
      const seconds = frame / 12;
      actor.update(seconds);
      applyRoomWorkPose(actor, "running", seconds, desk);
      actor.root.updateWorldMatrix(true, true);
      for (const arm of arms) {
        transform.multiplyMatrices(toDesk, arm.matrixWorld);
        const points = arm.geometry.getAttribute("position");
        for (let i = 0; i < points.count; i++) {
          p.fromBufferAttribute(points, i).applyMatrix4(transform);
          if (Math.abs(p.x + 0.47) < 0.28 && Math.abs(p.z + 0.255) < 0.105)
            key = Math.min(key, p.y);
          if (Math.abs(p.x) < 1.25 && Math.abs(p.z) < 0.59)
            minimum = Math.min(minimum, p.y);
        }
      }
    }
    expect(minimum, shape).toBeGreaterThan(1.2);
    // Key strips are centred at 1.262, with 0.004 half-height.
    expect(key, shape).toBeGreaterThanOrEqual(1.266);
    expect(key, shape).toBeLessThan(1.28);
    expect(actor.root.getObjectByName("wardrobe-hand")!.visible).toBe(false);
    applyRoomWorkPose(actor, "queued", 2, desk);
    expect(actor.root.getObjectByName("wardrobe-hand")!.visible).toBe(true);
    const rest = actor.handPoint("left", new Vector3()).clone();
    applyRoomWorkPose(actor, "waiting", 2, desk);
    expect(
      actor.handPoint("left", new Vector3()).distanceTo(rest),
    ).toBeGreaterThan(0.15);
    clearRoomWorkPose(actor);
    expect(actor.root.getObjectByName("wardrobe-hand")!.visible).toBe(true);
  }
  actor.dispose();
  kit.dispose();
});

it("restores the original drinking wrist curve even when the next target is unchanged", () => {
  const material = createJellySkin();
  const hand = createJellyHand(material, 1, "worker");
  const tip = new Vector3(0.4, 0.55, 0.8);
  const positions = hand.mesh.geometry.getAttribute("position");
  hand.update(tip, 0.55);
  const original = positions.array.slice();
  hand.update(tip, 0.55, true);
  expect(positions.array).not.toEqual(original);
  hand.update(tip, 0.55);
  expect(positions.array).toEqual(original);
  hand.mesh.geometry.dispose();
  material.dispose();
});
