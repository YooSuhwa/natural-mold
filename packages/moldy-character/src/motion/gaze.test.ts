import { defaultAppearance } from "../appearance";
import * as T from "three";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MoldyKit } from "../kit";
import { createGaze, GAZE_IDLE, quantize } from "./gaze";

vi.mock("../character/surface", async (load) => {
  const real = await load<typeof import("../character/surface")>();
  return { ...real, paintFace: vi.fn(real.paintFace) };
});

const { paintFace } = await import("../character/surface");
const { createEmployee } = await import("../character/model");

beforeEach(() => {
  const gradient = { addColorStop() {} };
  const paint = new Proxy(
    { createLinearGradient: () => gradient, createRadialGradient: () => gradient },
    { get: (context, key) => Reflect.get(context, key) ?? (() => undefined) },
  );
  vi.stubGlobal("document", {
    createElement: () => ({ width: 0, height: 0, getContext: () => paint }),
  });
  vi.mocked(paintFace).mockClear();
});
afterEach(() => vi.unstubAllGlobals());

function eyes() {
  const calls = vi.mocked(paintFace).mock.calls;
  const last = calls.at(-1)!;
  return [last[5], last[6]];
}

function character() {
  const kit = new MoldyKit();
  const moldy = createEmployee(kit, new T.Group(), "gaze-test");
  return { moldy, kit };
}

function run(moldy: ReturnType<typeof createEmployee>, from: number, to: number) {
  for (let time = from; time <= to + 1e-9; time += 1 / 60) moldy.update(time);
}

describe("login gaze", () => {
  it("moves the eyes across the whole −1 to 1 range in finer steps than the office gaze", () => {
    const { moldy, kit } = character();
    moldy.update(0);
    let time = 0;
    for (const [x, y] of [[1, -1], [-1, 1], [0.25, -0.625], [3, -7]] as const) {
      moldy.setGaze({ x, y, source: "caret" });
      run(moldy, time + 1 / 60, time + 1);
      time += 1;
      expect(eyes()).toEqual([Math.max(-1, Math.min(1, x)), Math.max(-1, Math.min(1, y))]);
    }
    moldy.setGaze(null);
    run(moldy, time + 1 / 60, time + 1);
    expect(eyes()).toEqual([0, 0]);
    expect(moldy.busy(time + 1)).toBe(false);
    moldy.dispose();
    kit.dispose();
  });

  it("ignores the pointer for three seconds after caret input", () => {
    const gaze = createGaze();
    gaze.step(0);
    expect(gaze.set({ x: -0.5, y: 0.2, source: "caret" }, 0)).toBe(true);
    expect(gaze.set({ x: 1, y: 1, source: "pointer" }, 1)).toBe(false);
    expect(gaze.set({ x: 1, y: 1, source: "pointer" }, 2.9)).toBe(false);
    for (let time = 0; time < 2.9; time += 1 / 60) gaze.step(time);
    expect(gaze.step(2.9)).toMatchObject({ x: -0.5, y: 0.25 });
    expect(gaze.set({ x: 1, y: 1, source: "pointer" }, 3.1)).toBe(true);
  });

  it("returns to the front three seconds after the last input and then needs no frames", () => {
    const gaze = createGaze();
    gaze.step(0);
    gaze.set({ x: 0.5, y: 0, source: "pointer" }, 0);
    let time = 0;
    for (; time < 1; time += 1 / 60) gaze.step(time);
    expect(gaze.busy(time)).toBe(false);
    expect(gaze.wakeAt()).toBe(GAZE_IDLE);
    expect(gaze.busy(GAZE_IDLE)).toBe(true);
    for (time = GAZE_IDLE; time < GAZE_IDLE + 1.5; time += 1 / 60) gaze.step(time);
    expect(gaze.step(time)).toMatchObject({ x: 0, y: 0 });
    expect(gaze.busy(time)).toBe(false);
    expect(gaze.wakeAt()).toBeNull();
  });

  it("ignores gaze in the password pose, after signing in and when motion is reduced", () => {
    const { moldy, kit } = character();
    moldy.update(0);
    moldy.setEyesCovered(true);
    run(moldy, 1 / 60, 1);
    const covered = eyes();
    moldy.setGaze({ x: 1, y: 1, source: "caret" });
    run(moldy, 1 + 1 / 60, 2);
    expect(eyes()).toEqual(covered);
    moldy.react("success");
    moldy.setGaze({ x: 1, y: 1, source: "caret" });
    expect(moldy.busy(2)).toBe(true);
    run(moldy, 2 + 1 / 60, 3.5);
    expect(eyes()).toEqual([0, 0]);
    moldy.dispose();
    kit.dispose();
    const still = createGaze(() => true);
    expect(still.set({ x: 1, y: 0, source: "caret" }, 0)).toBe(false);
    expect(still.busy(0)).toBe(false);
  });

  it("drops the gaze when the eyes get covered so it does not come back after uncovering", () => {
    const { moldy, kit } = character();
    moldy.update(0);
    moldy.setGaze({ x: 1, y: 0, source: "caret" });
    run(moldy, 1 / 60, 1);
    expect(eyes()).toEqual([1, 0]);
    moldy.setEyesCovered(true);
    run(moldy, 1 + 1 / 60, 1.2);
    moldy.setEyesCovered(false);
    run(moldy, 1.2 + 1 / 60, 2.5);
    expect(eyes()).toEqual([0, 0]);
    moldy.dispose();
    kit.dispose();
  });

  it("keeps the eyes and the lean continuous when the eyes get covered", () => {
    const { moldy, kit } = character();
    moldy.update(0);
    moldy.setGaze({ x: 1, y: -1, source: "caret" });
    run(moldy, 1 / 60, 1);
    const body = moldy.root.children[0].children[0];
    let lean = body.rotation.z;
    let eye = eyes() as number[];
    moldy.setEyesCovered(true);
    for (let time = 1 + 1 / 60; time < 1.4; time += 1 / 60) {
      moldy.update(time);
      const next = eyes() as number[];
      expect(Math.abs(body.rotation.z - lean)).toBeLessThan(0.005);
      expect(Math.abs(next[0] - eye[0])).toBeLessThanOrEqual(1 / 3 + 1e-9);
      expect(Math.abs(next[1] - eye[1])).toBeLessThanOrEqual(1 / 3 + 1e-9);
      lean = body.rotation.z;
      eye = next;
    }
    expect(eye[0]).toBeLessThan(0.5);
    moldy.dispose();
    kit.dispose();
  });

  it.each([0.6, 0.85, 1])("does not jump or step back when a gaze to %s arrives while uncovering", (target) => {
    const { moldy, kit } = character();
    moldy.update(0);
    moldy.setEyesCovered(true);
    run(moldy, 1 / 60, 1);
    moldy.setEyesCovered(false);
    run(moldy, 1 + 1 / 60, 1.15);
    const from = vi.mocked(paintFace).mock.calls.length;
    moldy.setGaze({ x: target, y: 0, source: "caret" });
    run(moldy, 1.15 + 1 / 60, 2.5);
    const xs = vi.mocked(paintFace).mock.calls.slice(from).map((call) => call[5] as number);
    expect(xs.at(-1)).toBe(quantize(target));
    for (let i = 1; i < xs.length; i++) {
      expect(xs[i]).toBeGreaterThanOrEqual(xs[i - 1]);
      expect(xs[i] - xs[i - 1]).toBeLessThanOrEqual(1 / 3 + 1e-9);
    }
    moldy.dispose();
    kit.dispose();
  });

  it("starts from the wake time when it turns to the front or gets cleared after resting", () => {
    for (const clear of [false, true]) {
      const gaze = createGaze();
      gaze.step(0);
      gaze.set({ x: 1, y: 0, source: "pointer" }, 0);
      for (let time = 0; time < 1; time += 1 / 60) gaze.step(time);
      const wake = clear ? 2 : GAZE_IDLE;
      if (clear) gaze.set(null, wake);
      const first = gaze.step(wake).rawX;
      const second = gaze.step(wake + 1 / 60).rawX;
      expect(1 - first).toBeLessThan(1e-3);
      expect(first - second).toBeLessThan(0.03);
    }
  });

  it("snaps to the front as soon as motion becomes reduced", () => {
    let reduced = false;
    const gaze = createGaze(() => reduced);
    gaze.step(0);
    gaze.set({ x: 1, y: 0.5, source: "pointer" }, 0);
    for (let time = 0; time < 1; time += 1 / 60) gaze.step(time);
    expect(gaze.step(1).x).toBe(1);
    reduced = true;
    expect(gaze.step(1 + 1 / 60)).toMatchObject({ x: 0, y: 0, rawX: 0, rawY: 0 });
    expect(gaze.busy(1.1)).toBe(false);
  });

  it("starts from the input time after resting instead of jumping by the frame cap", () => {
    const slept = createGaze();
    slept.step(0);
    slept.set({ x: 1, y: 0, source: "pointer" }, 10);
    const awake = createGaze();
    awake.step(10);
    awake.set({ x: 1, y: 0, source: "pointer" }, 10);
    expect(slept.step(10.016).rawX).toBeCloseTo(awake.step(10.016).rawX, 12);
  });

  it("leans the body smoothly with the gaze instead of in steps", () => {
    const { moldy, kit } = character();
    moldy.update(0);
    moldy.setGaze({ x: 1, y: 0, source: "pointer" });
    const body = moldy.root.children[0].children[0];
    const leans = new Set<number>();
    for (let time = 1 / 60; time < 0.3; time += 1 / 60) {
      moldy.update(time);
      leans.add(Math.round(body.rotation.z * 1e6));
    }
    expect(leans.size).toBeGreaterThan(12);
    moldy.dispose();
    kit.dispose();
  });
});

it.each(["head", "face", "hand"] as const)("limits face uploads during a %s habit without losing the expression", (slot) => {
  const look = { ...defaultAppearance("gear"), head: "crown", face: "glasses", hand: "mug" } as const;
  const kit = new MoldyKit();
  const moldy = createEmployee(kit, new T.Group(), "gear", look);
  moldy.update(0.5);
  vi.mocked(paintFace).mockClear();
  moldy.gearHabit(slot);
  for (let tick = 0; tick <= 150; tick++) moldy.update(0.5 + tick / 60);
  const calls = vi.mocked(paintFace).mock.calls;
  expect(calls.length).toBeLessThanOrEqual(4);
  expect(calls.map((args) => args[3])).toContain({ head: "happy", face: "wink", hand: "sleep" }[slot]);
  const target = { head: [-1 / 3, 2 / 3], face: [-1 / 3, 0], hand: [1 / 3, -1 / 3] }[slot];
  const looks = calls.map((args) => [args[5], args[6]]);
  expect(looks).toContainEqual(target);
  for (const look of looks) expect([[0, 0], target]).toContainEqual(look);
  expect(eyes()).toEqual([0, 0]);
  moldy.dispose();
  kit.dispose();
});
