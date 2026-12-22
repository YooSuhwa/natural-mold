import { describe, expect, it } from "vitest";
import { STATES, stateFrame } from "./states";

describe("conversation motion", () => {
  it("leaves idle neutral without moving either hand", () => {
    expect(Object.keys(STATES)).toHaveLength(9);
    for (const t of [0, 0.5, 60]) {
      expect(stateFrame("idle", t)).toEqual({ weight: 0, hands: [null, null], expression: "neutral" });
    }
  });

  it.each([
    ["think", "think"],
    ["work", "focus"],
    ["listen", "neutral"],
    ["answer", "neutral"],
    ["wait", "nervous"],
    ["sleep", "sleep"],
  ] as const)("%s eases into a sustained pose with its own expression", (state, expression) => {
    expect(stateFrame(state, -1)).toEqual(stateFrame(state, 0));
    expect(stateFrame(state, 0).weight).toBe(0);
    expect(stateFrame(state, 0.11).weight).toBeCloseTo(0.5);
    for (const t of [0.22, 1.1, 60]) {
      const frame = stateFrame(state, t);
      expect(frame.weight).toBe(1);
      expect(frame.expression).toBe(expression);
      expect(frame.hands[0]?.[0]).toBeLessThan(0);
      expect(frame.hands[1]?.[0]).toBeGreaterThan(0);
    }
  });

  it("tilts farther and glances up every 3.2 seconds while thinking", () => {
    expect(stateFrame("think", 0.4).tilt).toBeCloseTo(-0.071);
    for (const t of [1.075, 4.275]) {
      const frame = stateFrame("think", t);
      expect(frame.tilt).toBeCloseTo(-0.089);
      expect(frame.gazeX).toBeCloseTo(0.49);
      expect(frame.gazeY).toBeCloseTo(0.6);
      expect(frame.hands[0]?.[1]).toBeGreaterThan(0.59);
    }
  });

  it("alternates hands and follows each work beat with the eyes", () => {
    for (const offset of [0, 1.96]) {
      const left = stateFrame("work", offset + 0.275);
      const right = stateFrame("work", offset + 0.66);
      expect(left.gazeX).toBeCloseTo(-0.15);
      expect(right.gazeX).toBeCloseTo(0.15);
      expect(left.gazeY).toBeCloseTo(-0.32);
      expect(left.squash).toBeCloseTo(-0.012);
      expect(left.hands[0]?.[1]).toBeGreaterThan(0.47);
      expect(right.hands[1]?.[1]).toBeGreaterThan(0.45);
      expect(stateFrame("work", offset + 1.115).tilt).toBeCloseTo(-0.027 * 0.74);
      expect(stateFrame("work", offset + 1.44).tilt).toBeCloseTo(0.027 * 0.53);
    }
  });

  it("keeps the listening tilt while swaying the raised wrist", () => {
    const wrist = (theta: number) => stateFrame("listen", theta / 1.6);
    expect(wrist(Math.PI).tilt).toBe(0.025);
    expect(wrist(Math.PI / 2).hands[0]?.[0]).toBeLessThan(-0.525);
    expect(wrist(Math.PI * 1.5).hands[0]?.[0]).toBeGreaterThan(-0.52);
    expect(wrist(Math.PI * 2.5).hands[0]?.[0]).toBeCloseTo(-0.528);
  });

  it("gestures twice per answer phrase with a right-hand reply", () => {
    for (const offset of [0, 2.65]) {
      const accent = stateFrame("answer", offset + 0.47);
      expect(accent.gazeY).toBeCloseTo(0.035);
      expect(accent.squash).toBeCloseTo(-0.011);
      expect(accent.hands[0]?.[1]).toBeGreaterThan(0.73);
      expect(stateFrame("answer", offset + 1.11).hands[1]?.[1]).toBeGreaterThan(0.39);
      expect(stateFrame("answer", offset + 1.475).tilt).toBeCloseTo(0.024 * 0.64);
      expect(stateFrame("answer", offset + 2.3).tilt).toBe(0);
    }
  });

  it("waves the raised hand back and forth while waiting", () => {
    const wave = (theta: number) => stateFrame("wait", theta / 9).hands[0];
    expect(wave(Math.PI * 1.5)?.[0]).toBeGreaterThan(-0.55);
    expect(wave(Math.PI * 2.5)?.[0]).toBeLessThan(-0.65);
    expect(wave(Math.PI * 3.5)?.[0]).toBeCloseTo(-0.542);
    expect(wave(Math.PI)?.[1]).toBeCloseTo(0.84);
  });

  it("jumps once on completion, cheers for 1.3 seconds and stays happy", () => {
    expect(stateFrame("done", 0).weight).toBe(0);
    const hop = stateFrame("done", 0.07);
    expect(hop.lift).toBeGreaterThan(0.09);
    expect(hop.squash).toBeGreaterThan(0.06);
    const cheer = stateFrame("done", 0.65);
    expect(cheer.weight).toBe(1);
    expect(cheer.hands.map((hand) => hand?.[1])).toEqual([0.84, 0.84]);
    expect(cheer.expression).toBe("happy");
    expect(stateFrame("done", 1.2).weight).toBeLessThan(0.5);
    for (const t of [1.3, 3])
      expect(stateFrame("done", t)).toEqual({ weight: 0, hands: [null, null], expression: "happy" });
  });

  it("shakes only for the first half second of an error", () => {
    expect(stateFrame("error", 0).weight).toBe(0);
    expect(stateFrame("error", 0.1).shift).toBeCloseTo(-0.02782, 4);
    expect(stateFrame("error", 0.17).shift).toBeGreaterThan(0.02);
    for (const t of [0.5, 2]) {
      const frame = stateFrame("error", t);
      expect(frame.expression).toBe("error");
      expect(frame.shift).toBeCloseTo(0);
      expect(frame.hands[0]?.[1]).toBeLessThan(0.2);
    }
  });

  it("breathes slowly with both hands resting during sleep", () => {
    const breath = (theta: number) => stateFrame("sleep", theta / 1.1);
    expect(breath(Math.PI / 2).squash).toBeCloseTo(-0.01);
    expect(breath(Math.PI * 1.5).squash).toBeCloseTo(-0.04);
    expect(breath(Math.PI * 2.5).squash).toBeCloseTo(-0.01);
    expect(breath(Math.PI).gazeY).toBe(-0.25);
    expect(breath(Math.PI).hands).toEqual([
      [-0.46, 0.16, 0.49],
      [0.46, 0.16, 0.49],
    ]);
  });
});
