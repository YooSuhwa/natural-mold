import * as T from "three";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MoldyKit } from "../kit";
import { createEmployee } from "../character/model";
import { ARM_LENGTH, ARM_ROWS, ARM_SIDES } from "../character/jelly-hand";
import { radiusAt } from "../character/surface";
import { createLoginMotion, STROKE } from "./login";

beforeEach(() => {
  const gradient = { addColorStop() {} };
  const paint = new Proxy(
    { createLinearGradient: () => gradient, createRadialGradient: () => gradient },
    { get: (context, key) => Reflect.get(context, key) ?? (() => undefined) },
  );
  vi.stubGlobal("document", {
    createElement: () => ({ width: 0, height: 0, getContext: () => paint }),
  });
});
afterEach(() => vi.unstubAllGlobals());

function character(length: "fixed" | "fitted" = "fitted") {
  const kit = new MoldyKit();
  const scene = new T.Group();
  const moldy = createEmployee(kit, scene, "login-test", undefined, { arms: length });
  const arms: T.Mesh[] = [];
  moldy.root.traverse((node) => {
    if (node instanceof T.Mesh && node.material.userData.palm) arms.push(node);
  });
  return { moldy, kit, scene, arms };
}

function ring(mesh: T.Mesh, row: number) {
  const points = mesh.geometry.getAttribute("position");
  const center = new T.Vector3();
  const vertex = new T.Vector3();
  for (let j = 0; j < ARM_SIDES; j++) center.add(vertex.fromBufferAttribute(points, 1 + (row - 1) * ARM_SIDES + j));
  return center.divideScalar(ARM_SIDES);
}

function arcLength(mesh: T.Mesh) {
  let length = 0;
  for (let row = 2; row < ARM_ROWS; row++) length += ring(mesh, row).distanceTo(ring(mesh, row - 1));
  return length;
}

function tip(mesh: T.Mesh) {
  const points = mesh.geometry.getAttribute("position");
  return new T.Vector3().fromBufferAttribute(points, points.count - 1);
}

function pad(mesh: T.Mesh) {
  mesh.updateWorldMatrix(true, false);
  const center = new T.Vector3();
  for (let row = ARM_ROWS - 4; row < ARM_ROWS; row++) center.add(ring(mesh, row));
  return center.divideScalar(4).applyMatrix4(mesh.matrixWorld);
}

function eyes() {
  const radius = radiusAt(0.6);
  const angle = 0.17 / radius;
  return [-1, 1].map((side) => new T.Vector3(side * radius * Math.sin(angle), 0.6, radius * Math.cos(angle)));
}

function run(moldy: ReturnType<typeof createEmployee>, from: number, to: number, each?: () => void) {
  for (let time = from; time <= to + 1e-9; time += 1 / 60) {
    moldy.update(time);
    each?.();
  }
}

describe("login arms", () => {
  it.each(["fixed", "fitted"] as const)("bends %s arms around fixed shoulders to cover both eyes and only releases the right eye on reveal", (mode) => {
    const { moldy, kit, scene, arms } = character(mode);
    moldy.update(0);
    const shoulders = arms.map((arm) => new T.Vector3().setFromMatrixPosition(arm.matrix));
    const lengths = arms.map(arcLength);
    const tips = arms.map(tip);
    if (mode === "fixed") expect(lengths[0]).toBeGreaterThan(ARM_LENGTH - 0.07);
    else expect(lengths[0]).toBeLessThan(ARM_LENGTH - 0.2);
    const check = () => {
      for (const [i, arm] of arms.entries()) {
        expect(new T.Vector3().setFromMatrixPosition(arm.matrix).distanceTo(shoulders[i])).toBeLessThan(1e-9);
        const length = arcLength(arm), at = tip(arm);
        if (mode === "fixed") expect(length).toBeCloseTo(lengths[i], 2);
        else {
          expect(length).toBeLessThan(ARM_LENGTH);
          expect(Math.abs(length - lengths[i])).toBeLessThan(1.1 * at.distanceTo(tips[i]) + 0.004);
          lengths[i] = length;
          tips[i] = at;
        }
      }
    };
    moldy.setEyesCovered(true);
    run(moldy, 1 / 60, 1.2, check);
    scene.updateMatrixWorld(true);
    const [left, right] = eyes();
    const over = (palm: T.Vector3, eye: T.Vector3) => Math.hypot(palm.x - eye.x, palm.y - eye.y);
    expect(over(pad(arms[0]), left)).toBeLessThan(0.05);
    expect(over(pad(arms[1]), right)).toBeLessThan(0.05);
    for (const [i, eye] of [left, right].entries()) {
      expect(pad(arms[i]).z - eye.z).toBeGreaterThan(0);
      expect(pad(arms[i]).z - eye.z).toBeLessThan(0.15);
    }
    moldy.setEyesCovered(true, true);
    run(moldy, 1.2 + 1 / 60, 2.2, check);
    scene.updateMatrixWorld(true);
    expect(over(pad(arms[0]), left)).toBeLessThan(0.05);
    expect(over(pad(arms[1]), right)).toBeGreaterThan(0.2);
    moldy.setEyesCovered(false);
    run(moldy, 2.2 + 1 / 60, 3.2, check);
    expect(moldy.busy(3.2)).toBe(false);
    moldy.dispose();
    kit.dispose();
  });

  it("rests both hands out to the sides above the foot and releases the waving hand", async () => {
    const { moldy, kit, scene, arms } = character();
    const still = character();
    moldy.update(0);
    still.moldy.update(0);
    scene.updateMatrixWorld(true);
    for (const [i, arm] of arms.entries()) {
      const hand = pad(arm);
      expect(Math.sign(hand.x)).toBe(i ? 1 : -1);
      expect(Math.abs(hand.x)).toBeGreaterThan(0.95 * radiusAt(hand.y));
      expect(hand.y).toBeGreaterThan(0.1);
    }
    const waved = vi.fn();
    void moldy.play("wave").then(waved);
    run(moldy, 1 / 60, 0.5);
    run(still.moldy, 1 / 60, 0.5);
    moldy.typingImpulse();
    await Promise.resolve();
    expect(waved).toHaveBeenCalledOnce();
    run(moldy, 0.5 + 1 / 60, 1.5);
    run(still.moldy, 0.5 + 1 / 60, 1.5);
    for (const side of ["left", "right"] as const)
      expect(moldy.handPoint(side, new T.Vector3()).distanceTo(still.moldy.handPoint(side, new T.Vector3()))).toBeLessThan(0.01);
    for (const model of [moldy, still.moldy]) model.dispose();
    kit.dispose();
    still.kit.dispose();
  });

  it("does not start a gesture while the eyes are covered and cancels one when covering starts", async () => {
    const { moldy, kit } = character();
    moldy.update(0);
    const waved = vi.fn();
    void moldy.play("wave").then(waved);
    run(moldy, 1 / 60, 0.3);
    moldy.setEyesCovered(true);
    await Promise.resolve();
    expect(waved).toHaveBeenCalledOnce();
    await moldy.play("wave");
    run(moldy, 0.3 + 1 / 60, 1);
    expect(moldy.busy(1)).toBe(false);
    moldy.dispose();
    kit.dispose();
  });
});

describe("login timing", () => {
  it("finishes each stroke during fast typing, then settles without replaying queued keys", () => {
    const motion = createLoginMotion();
    motion.step(0);
    expect(motion.typingImpulse(0.5)).toBe(true);
    expect(motion.typingImpulse(0.56)).toBe(false);
    expect(motion.typingImpulse(0.62)).toBe(true);
    expect(motion.typingImpulse(0.66)).toBe(false);
    expect(motion.step(0.68).beat).toBeGreaterThan(0.9);
    expect(motion.step(0.5 + STROKE).beat).toBe(0);
    expect(motion.step(0.9).beat).toBe(0);
    expect(motion.typingImpulse(0.9)).toBe(true);
    expect(motion.step(1.08).beat).toBeGreaterThan(0.9);
    expect(motion.step(1.4).beat).toBe(0);
    for (let time = 1.4; time < 3; time += 1 / 60) motion.step(time);
    expect(motion.busy(3)).toBe(false);
  });

  it("cancels a stroke when moving to a private field and does not resume it on focus", () => {
    const motion = createLoginMotion();
    motion.step(0);
    motion.typingImpulse(0);
    expect(motion.step(0.12).beat).toBeGreaterThan(0);
    motion.setEyesCovered(true, false, 0.13);
    expect(motion.step(0.14).beat).toBe(0);
    expect(motion.typingImpulse(0.15)).toBe(false);
    motion.setEyesCovered(false, false, 0.15);
    expect(motion.step(0.18).beat).toBe(0);
  });

  it("keeps twenty keys ten milliseconds apart from stacking and drops the stroke on the password field", () => {
    const motion = createLoginMotion();
    motion.step(0);
    const accepted: number[] = [];
    let deepest = 0;
    let highest = 0;
    for (let key = 0; key < 20; key++) {
      const time = 1 + key * 0.01;
      if (motion.typingImpulse(time)) accepted.push(time);
      const frame = motion.step(time + 0.005);
      deepest = Math.min(deepest, frame.squash);
      highest = Math.max(highest, frame.beat);
    }
    expect(accepted.map((time) => Math.round((time - 1) * 100))).toEqual([0, 9, 18]);
    expect(highest).toBeLessThanOrEqual(1);
    expect(deepest).toBeGreaterThan(-0.06);
    expect(motion.step(1.2).beat).toBeGreaterThan(0);
    motion.setEyesCovered(true, false, 1.2);
    expect(motion.step(1.21).beat).toBe(0);
  });

  it("shows surprise for a first failure and stays neutral for a repeat within 4.5 seconds", () => {
    const motion = createLoginMotion();
    expect(motion.react("failure", 1)).toBe("surprised");
    expect(motion.takeExpression(1.3)).toBeNull();
    expect(motion.busy(1.3)).toBe(true);
    expect(motion.takeExpression(1.49)).toBe("neutral");
    expect(motion.react("failure", 4)).toBe("neutral");
    expect(motion.takeExpression(4.5)).toBe("neutral");
    expect(motion.react("failure", 9)).toBe("surprised");
    expect(motion.react("success", 9.2)).toBe("happy");
    expect(motion.react("failure", 9.4)).toBeNull();
    expect(motion.setEyesCovered(true, false, 9.5)).toBe(false);
    expect(motion.typingImpulse(9.6)).toBe(false);
  });

  it("jumps to the covered pose and ignores typing when motion is reduced", () => {
    const motion = createLoginMotion(() => true);
    motion.step(0);
    motion.setEyesCovered(true, false, 0);
    expect(motion.step(0).cover).toBe(1);
    expect(motion.busy(0)).toBe(false);
    motion.setEyesCovered(false, false, 0.1);
    expect(motion.typingImpulse(0.2)).toBe(false);
    expect(motion.step(0.2)).toMatchObject({ cover: 0, beat: 0, squash: 0, tilt: 0 });
  });
});
