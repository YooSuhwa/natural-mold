import * as T from "three";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MoldyKit } from "../kit";
import { createEmployee } from "../character/model";
import { GESTURES, envelope } from "./gestures";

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

function character() {
  const kit = new MoldyKit();
  const scene = new T.Group();
  const moldy = createEmployee(kit, scene, "gesture-test");
  scene.updateMatrixWorld(true);
  return { moldy, kit };
}

function hand(moldy: ReturnType<typeof createEmployee>, side: "left" | "right") {
  moldy.root.updateMatrixWorld(true);
  return moldy.handPoint(side, new T.Vector3());
}

function run(moldy: ReturnType<typeof createEmployee>, from: number, to: number) {
  for (let time = from; time <= to + 1e-9; time += 1 / 60) moldy.update(time);
}

describe("gesture curves", () => {
  it("starts and ends the wave at full rest weight inside 1.6 seconds", () => {
    expect(GESTURES.wave.duration).toBe(1.6);
    expect(envelope(0)).toBe(0);
    expect(envelope(1)).toBe(0);
    expect(GESTURES.wave.frame(0.5).weight).toBe(1);
  });
});

describe("playing a gesture", () => {
  it("raises the waving hand and returns it to rest when the wave ends", async () => {
    const { moldy, kit } = character();
    const still = character();
    moldy.update(0);
    still.moldy.update(0);
    const finished = vi.fn();
    void moldy.play("wave").then(finished);
    run(moldy, 1 / 60, 0.8);
    run(still.moldy, 1 / 60, 0.8);
    expect(hand(moldy, "left").y - hand(still.moldy, "left").y).toBeGreaterThan(0.25);
    run(moldy, 0.8 + 1 / 60, 1.7);
    run(still.moldy, 0.8 + 1 / 60, 1.7);
    await Promise.resolve();
    expect(finished).toHaveBeenCalledOnce();
    expect(hand(moldy, "left").distanceTo(hand(still.moldy, "left"))).toBeLessThan(1e-6);
    expect(hand(moldy, "right").distanceTo(hand(still.moldy, "right"))).toBeLessThan(1e-6);
    for (const { moldy: model, kit: shared } of [{ moldy, kit }, still]) {
      model.dispose();
      shared.dispose();
    }
  });

  it("continues from the current joint position when a new request arrives mid-gesture", async () => {
    const { moldy, kit } = character();
    moldy.update(0);
    const first = vi.fn();
    void moldy.play("wave").then(first);
    run(moldy, 1 / 60, 0.55);
    const before = hand(moldy, "left");
    const beforeRight = hand(moldy, "right");
    const second = vi.fn();
    void moldy.play("wave").then(second);
    await Promise.resolve();
    expect(first).toHaveBeenCalledOnce();
    moldy.update(0.55 + 1 / 60);
    expect(hand(moldy, "left").distanceTo(before)).toBeLessThan(0.02);
    expect(hand(moldy, "right").distanceTo(beforeRight)).toBeLessThan(0.02);
    run(moldy, 0.55 + 2 / 60, 2.3);
    await Promise.resolve();
    expect(second).toHaveBeenCalledOnce();
    moldy.dispose();
    kit.dispose();
  });

  it("keeps the arms untouched until a gesture is requested", () => {
    const { moldy, kit } = character();
    const arms: T.BufferAttribute[] = [];
    moldy.root.traverse((node) => {
      if (node instanceof T.Mesh && node.material.userData.palm)
        arms.push(node.geometry.getAttribute("position") as T.BufferAttribute);
    });
    expect(arms).toHaveLength(2);
    const versions = arms.map((points) => points.version);
    run(moldy, 0, 2);
    expect(arms.map((points) => points.version)).toEqual(versions);
    moldy.dispose();
    kit.dispose();
  });
});
