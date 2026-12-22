import { defaultAppearance, type Appearance } from "@moldy/room-client/appearance";
import { Group, Vector3 } from "three";
import { afterEach, expect, it, vi } from "vitest";
import { createEmployee, HABIT_DURATION, MoldyKit } from "../characters/moldy";
import { GearHabits } from "./gear-habits";

const base: Appearance = {
  ...defaultAppearance("desk"), head: "none", face: "none", hand: "none", top: "none", neck: "none",
};
const all = { ...base, head: "crown", face: "glasses", hand: "mug" } as const;

afterEach(() => vi.unstubAllGlobals());

it.each([
  ["head", "crown", "crown"], ["face", "glasses", "glasses"],
  ["face", "sunglasses", "glasses"], ["hand", "mug", "mug"],
] as const)("plays the worn %s item %s only after the personality cycle", (slot, item, kind) => {
  const paint = new Proxy({}, {
    get: (_, key) => key === "createLinearGradient" || key === "createRadialGradient"
      ? () => ({ addColorStop() {} }) : () => {},
  });
  vi.stubGlobal("document", { createElement: () => ({ getContext: () => paint }) });
  const kit = new MoldyKit();
  const look = { ...base, [slot]: item };
  const actor = createEmployee(kit, new Group(), "desk", look);
  const queue = new GearHabits();
  try {
    expect(queue.choose("desk", look, "tidy", true)).toBeNull();
    expect(queue.due(() => false)).toBeUndefined();
    expect(queue.due(() => true)).toBe("desk");
    const selected = queue.choose("desk", look, "tidy", true);
    expect(selected).toBe(slot);
    expect(actor.gearHabit(selected!)).toBe(kind);
    actor.update(0);
    const side = slot === "hand" ? "right" : "left";
    const start = actor.handPoint(side, new Vector3()).y;
    actor.update(HABIT_DURATION[kind] / 2);
    expect(actor.handPoint(side, new Vector3()).y).toBeGreaterThan(start + 0.2);
    actor.update(HABIT_DURATION[kind]);
    expect(actor.busy()).toBe(false);
    expect(queue.due(() => true)).toBeUndefined();
    expect(queue.choose("desk", look, "tidy", true)).toBeNull();
  } finally {
    actor.dispose();
    kit.dispose();
  }
});

it("rotates all worn items and clears a pending turn when the employee leaves or opts out", () => {
  const queue = new GearHabits();
  expect(Array.from({ length: 8 }, () => queue.choose("A", all, "sleepy", true)))
    .toEqual([null, "head", null, "face", null, "hand", null, "head"]);
  expect(queue.choose("B", all, "thoughtful", true)).toBeNull();
  expect(queue.choose("B", all, "off", true)).toBeNull();
  expect(queue.due(() => true)).toBeUndefined();
  expect(queue.choose("B", base, "tidy", true)).toBeNull();
  expect(queue.due(() => true)).toBeUndefined();
  expect(queue.choose("A", all, "tidy", true)).toBeNull();
  queue.clear("A");
  expect(queue.due(() => true)).toBeUndefined();
  expect(queue.choose("A", all, "social", false)).toBe("head");
});

it("checks the current look again instead of playing a removed item", () => {
  const queue = new GearHabits();
  expect(queue.choose("A", all, "bouncy", true)).toBeNull();
  expect(queue.choose("A", { ...base, hand: "mug" }, "bouncy", true)).toBe("hand");
  expect(queue.choose("B", all, "bouncy", true)).toBeNull();
  expect(queue.choose("B", base, "bouncy", true)).toBeNull();
  expect(queue.due(() => true)).toBeUndefined();
});

it("gives a newly selected personality priority over a previously deferred accessory", () => {
  const queue = new GearHabits();
  expect(queue.choose("A", all, "tidy", true)).toBeNull();
  expect(queue.choose("A", all, "bouncy", true)).toBeNull();
  expect(queue.choose("A", all, "bouncy", true)).toBe("head");
  expect(queue.choose("A", all, "bouncy", true)).toBeNull();
  queue.sync("A", "off");
  queue.sync("A", "bouncy");
  expect(queue.due(() => true)).toBeUndefined();
  expect(queue.choose("A", all, "bouncy", true)).toBeNull();
  expect(queue.choose("A", all, "bouncy", true)).toBe("head");
});
