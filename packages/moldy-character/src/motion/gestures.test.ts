import * as T from "three";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MoldyKit } from "../kit";
import { createEmployee } from "../character/model";
import { GESTURES, createGesturePlayer, envelope, fingerHeartCurve } from "./gestures";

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

describe("one-shot motion", () => {
  const cases = [
    ["finger_heart", 2.85, 0.57, "wink", "heart", 1],
    ["nod", 0.92, 0.245, undefined, "gazeY", -0.68],
    ["hop", 1.12, 0.4, undefined, "lift", 0.235],
    ["bow", 1.65, 0.5, "happy", "squash", -0.17],
    ["sway", 2.1, 0.375, undefined, "shift", -0.034],
    ["stretch", 2.26, 0.6, "sleep", "gazeY", 0.65],
    ["cheer", 1.67, 0.31, "happy", "gazeY", 0.44],
    ["shiver", 1.25, 0.375, "nervous", "shift", 0.031 * (1 - 0.42 * 0.375)],
    ["doze", 2.44, 0.6, "sleep", "tilt", 0.134],
    ["droop", 2.35, 0.65, "sad", "squash", -0.143],
    ["hesitate", 2.46, 0.26, "think", "tilt", -0.106],
    ["sigh", 2.58, 0.35, "sleep", "squash", 0.092],
    ["sheepish", 2.22, 0.42, "nervous", "gazeX", 0.78],
  ] as const;

  it.each(cases)(
    "%s starts at rest, reaches its accent and returns both hands",
    async (key, duration, phase, expression, field, value) => {
      const player = createGesturePlayer();
      const home = [new T.Vector3(-0.46, 0.16, 0.49), new T.Vector3(0.46, 0.16, 0.49)] as const;
      const out: [T.Vector3, T.Vector3] = [new T.Vector3(), new T.Vector3()];
      const step = (t: number) => player.step(8 + t, home, home, out);
      expect(GESTURES[key].duration).toBe(duration);
      const done = player.play(key);
      expect(player.frame).toBeNull();
      expect(step(0)).toBe(true);
      expect(out).toEqual(home);
      expect(player.frame?.weight).toBe(0);
      expect(player.frame?.expression).toBeUndefined();
      step(duration * phase);
      expect(player.frame?.weight).toBe(1);
      expect(player.frame?.expression).toBe(expression);
      expect(player.frame?.[field]).toBeCloseTo(value, 8);
      if (key === "nod") expect(out).toEqual(home);
      else {
        expect(out[0].x).toBeLessThan(0);
        expect(out[1].x).toBeGreaterThan(0);
        for (const i of [0, 1] as const) expect(out[i].distanceTo(home[i])).toBeGreaterThan(0.01);
      }
      step(duration * 0.905);
      expect(player.frame?.weight).toBeCloseTo(0.5);
      expect(player.frame?.expression).toBeUndefined();
      expect(GESTURES[key].frame(1).weight).toBe(0);
      expect(step(duration)).toBe(true);
      expect(out).toEqual(home);
      expect(player.frame).toBeNull();
      expect(step(duration + 1)).toBe(false);
      await done;
    },
  );

  it.each([
    ["finger_heart", 0.4, 0.77, "wink"],
    ["droop", 0.17, 0.85, "sad"],
    ["hesitate", 0.13, 0.83, "think"],
    ["sigh", 0.34, 0.82, "sleep"],
    ["sheepish", 0.2, 0.81, "nervous"],
  ] as const)("%s overrides the expression only in the specified interval", (key, start, end, expression) => {
    const { frame } = GESTURES[key];
    expect(frame(start - 0.001).expression).toBeUndefined();
    expect(frame(start).expression).toBe(expression);
    expect(frame(end - 0.001).expression).toBe(expression);
    expect(frame(end).expression).toBeUndefined();
  });

  it("looks toward the free hand, reaches forward, pinches and releases", () => {
    expect(GESTURES.finger_heart.frame(0.5).heartSide).toBe(1);
    for (const side of [-1, 1] as const) {
      const { frame } = fingerHeartCurve(side);
      const i = side < 0 ? 0 : 1;
      expect(frame(0.205).gazeX).toBeCloseTo(0.53 * side);
      expect(frame(0.267).heart).toBe(0);
      expect(frame(0.367).heart).toBeCloseTo(0.5);
      expect(frame(0.57).heartSide).toBe(side);
      expect(frame(0.57).hands[i]?.[0]).toBeCloseTo(0.47 * side);
      expect(frame(0.57).hands[i]?.[2]).toBeCloseTo(0.63);
      expect(frame(0.57).tilt).toBeCloseTo(0.065 * side);
      expect(frame(0.875).heart).toBe(0);
    }
  });

  it("keeps raw body and gaze values separate from the fade", () => {
    const droop = GESTURES.droop.frame(0.905);
    expect(droop.weight).toBeCloseTo(0.5);
    expect(droop.squash).toBeCloseTo(-0.143);
    expect(droop.gazeY).toBeCloseTo(-0.96);
    expect(GESTURES.nod.frame(0.67).gazeY).toBeCloseTo(-0.68 * 0.53);
    expect(GESTURES.hop.frame(0.775).squash).toBeCloseTo(-0.12);
    expect(GESTURES.sigh.frame(0.75).squash).toBeCloseTo(-0.123);
    expect(GESTURES.hesitate.frame(0.61).gazeX).toBeCloseTo(0.79);
  });

  it("raises both hands twice, wakes with a start and rubs the cheek", () => {
    const { frame } = GESTURES.cheer;
    for (const i of [0, 1] as const) {
      expect(frame(0.31).hands[i]?.[1]).toBeGreaterThan(0.82);
      expect(frame(0.52).hands[i]?.[1]).toBeLessThan(0.45);
      expect(frame(0.73).hands[i]?.[1]).toBeGreaterThan(0.73);
    }
    expect(GESTURES.doze.frame(0.699).expression).toBe("sleep");
    expect(GESTURES.doze.frame(0.7).expression).toBe("surprised");
    expect(GESTURES.doze.frame(0.795).gazeY).toBeCloseTo(0.4);
    expect(GESTURES.doze.frame(0.84).expression).toBeUndefined();
    expect(GESTURES.sheepish.frame(0.42).hands[0]?.[1]).toBeCloseTo(0.538);
    expect(GESTURES.sheepish.frame(0.625).hands[0]?.[1]).toBeCloseTo(0.5248);
  });

  it("drops the previous frame on interruption and on stop", async () => {
    const player = createGesturePlayer();
    const hands: [T.Vector3, T.Vector3] = [new T.Vector3(), new T.Vector3()];
    const out: [T.Vector3, T.Vector3] = [new T.Vector3(), new T.Vector3()];
    const first = player.play("finger_heart");
    player.step(1, hands, hands, out);
    player.step(2.5, hands, hands, out);
    expect(player.frame?.heart).toBe(1);
    const next = player.play("hop");
    expect(player.frame).toBeNull();
    await first;
    player.step(2.6, hands, hands, out);
    expect(player.frame?.weight).toBe(0);
    player.stop();
    expect(player.frame).toBeNull();
    await next;
  });
});
