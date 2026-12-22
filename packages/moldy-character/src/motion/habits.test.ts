import * as T from "three";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { defaultAppearance, type Appearance } from "../appearance";
import { createEmployee } from "../character/model";
import { MoldyKit } from "../kit";
import { bodyDimensions } from "../character/shape";
import { HABIT_DURATION, habitCurve, wornHabit, type GearSlot } from "./habits";
import { GESTURES } from "./gestures";

const base: Appearance = {
  ...defaultAppearance("habit"), head: "none", top: "none", face: "none", neck: "none", hand: "none",
};
const kit = new MoldyKit();
let actor: ReturnType<typeof createEmployee>;
beforeEach(() => {
  const gradient = { addColorStop() {} };
  const context = new Proxy(
    { createLinearGradient: () => gradient, createRadialGradient: () => gradient },
    { get: (target, key) => Reflect.get(target, key) ?? (() => undefined) },
  );
  vi.stubGlobal("document", { createElement: () => ({ getContext: () => context }) });
  actor = createEmployee(kit, new T.Group(), "habit", base);
});
afterEach(() => {
  actor.dispose();
  kit.dispose();
  vi.unstubAllGlobals();
});

function slot(name: GearSlot) {
  return actor.root.getObjectByName(`wardrobe-${name}`)!;
}

it.each([
  ["face", "glasses", "glasses", 1.7, "left"],
  ["face", "aviator", "glasses", 1.7, "left"],
  ["head", "crown", "crown", 2.1, "left"],
  ["hand", "mug", "mug", 2.35, "right"],
] as const)("moves the %s item %s with its hand, then restores the exact attachment", (name, item, kind, duration, side) => {
  actor.setAppearance({ ...base, [name]: item });
  const prop = slot(name).children[0];
  const transform = () => [...prop.position.toArray(), ...prop.quaternion.toArray()];
  const original = transform();
  const hand = () => actor.handPoint(side, new T.Vector3());
  const start = hand();
  const curve = habitCurve(kind, false);
  expect(HABIT_DURATION[kind]).toBe(duration);
  for (const p of [0, 1]) expect(curve.frame(p).weight).toBe(0);
  expect(actor.gearHabit()).toBe(kind);
  actor.update(0);
  expect(transform()).toEqual(original);
  expect(start.distanceTo(hand())).toBeLessThan(1e-6);
  actor.update(duration * 0.5);
  expect(hand().y).toBeGreaterThan(start.y + 0.2);
  expect(transform()).not.toEqual(original);
  expect(actor.gearHabit()).toBeNull();
  if (kind === "mug") {
    const rim = prop.localToWorld(new T.Vector3(-0.045, 0.065, -0.05));
    expect(rim.distanceTo(actor.mouthPoint(new T.Vector3()))).toBeLessThan(0.055);
  }
  actor.update(duration);
  expect(actor.busy()).toBe(false);
  expect(slot(name).children[0]).toBe(prop);
  expect(transform()).toEqual(original);
  expect(hand().distanceTo(actor.bodyPoint(new T.Vector3(start.x, start.y, start.z)))).toBeLessThan(0.01);
});

it("uses only paired frames and honors slot choice, reduced motion and hand occupancy", () => {
  const all = { ...base, head: "crown", face: "heart", hand: "mug" } as const;
  expect(wornHabit(all)).toBe("crown");
  expect(wornHabit(all, "face")).toBe("glasses");
  expect(wornHabit(all, "hand")).toBe("mug");
  for (const face of ["monocle", "lapidary", "kitten-paint", "stage-mic", "none"] as const)
    expect(wornHabit({ ...base, face })).toBeNull();
  expect(actor.gearHabit()).toBeNull();
  actor.setAppearance(all);
  actor.setHandOccupied(true);
  expect(actor.gearHabit()).toBeNull();
  actor.setHandOccupied(false);
  actor.setState("answer");
  expect(actor.gearHabit()).toBeNull();
  actor.setState("idle");
  actor.setEyesCovered(true);
  expect(actor.gearHabit()).toBeNull();
  const reduced = createEmployee(kit, new T.Group(), "reduced", all, { reducedMotion: () => true });
  expect(reduced.gearHabit()).toBeNull();
  reduced.dispose();
});

it("drops a running accessory habit when a room activity takes the hand", () => {
  actor.setAppearance({ ...base, hand: "mug" });
  const mug = slot("hand").children[0];
  const transform = () => [...mug.position.toArray(), ...mug.quaternion.toArray()];
  const original = transform();
  expect(actor.gearHabit()).toBe("mug");
  actor.update(0);
  actor.update(HABIT_DURATION.mug * 0.5);
  expect(transform()).not.toEqual(original);
  actor.setHandOccupied(true);
  expect(transform()).toEqual(original);
  actor.update(HABIT_DURATION.mug * 0.5 + 0.01);
  actor.update(HABIT_DURATION.mug - 0.05);
  expect(transform()).toEqual(original);
  expect(actor.busy()).toBe(false);
  actor.setHandOccupied(false);
  expect(actor.gearHabit()).toBe("mug");
});

it("does not leave the previous accessory adjustment on a new look or on cancellation", () => {
  actor.setAppearance({ ...base, head: "crown" });
  actor.gearHabit();
  actor.update(0);
  actor.update(0.5);
  const crown = slot("head").children[0];
  expect(crown.rotation.z).toBeLessThan(-0.1);
  actor.stopGearHabit();
  actor.update(0.6);
  actor.update(0.9);
  expect(crown.rotation.z).toBe(0);
  expect(actor.gearHabit()).toBe("crown");
  actor.update(1);
  actor.update(1.5);
  actor.setAppearance({ ...base, head: "beanie" });
  actor.update(1.6);
  actor.update(2);
  expect(slot("head").children[0].rotation.z).toBe(0);
  expect(actor.busy()).toBe(false);
});

it.each(["none", "book"] as const)("pinches with the free hand when holding %s", async (hand) => {
  actor.setAppearance({ ...base, hand });
  const playing = actor.play("finger_heart");
  actor.update(0);
  actor.update(1.45);
  const heart = actor.root.getObjectByName("finger-heart")!;
  expect(heart.visible).toBe(true);
  expect(heart.position.x * (hand === "book" ? -1 : 1)).toBeGreaterThan(0.25);
  actor.update(GESTURES.finger_heart.duration);
  await playing;
  expect(heart.visible).toBe(false);
  expect(actor.busy()).toBe(false);
});

it("restores the adult face, arms and accessories after a conversation in the young form", () => {
  actor.setAppearance({ ...base, face: "glasses", head: "crown" });
  actor.update(0);
  const mouth = () => actor.mouthPoint(new T.Vector3());
  const original = mouth();
  const face = slot("face").position.clone();
  actor.setYoung(true);
  expect(mouth().y).toBeLessThan(original.y - 0.03);
  expect(slot("face").position.y).toBeLessThan(face.y);
  actor.setState("done");
  actor.update(1);
  let peak = 0;
  for (let tick = 1; tick <= 60; tick++) {
    actor.update(1 + tick / 60);
    peak = Math.max(peak, actor.attach("head-decoration").position.y);
  }
  expect(peak).toBeGreaterThan(0.05);
  actor.setState("idle");
  actor.setYoung(false);
  actor.update(0);
  expect(mouth().distanceTo(original)).toBeLessThan(1e-7);
  expect(slot("face").position).toEqual(face);
  expect(actor.busy()).toBe(false);
});

it.each(["normal", "mini", "tall", "chubby"] as const)("touches the crown rim and holds the mug by its handle on %s", (shape) => {
  const { widthScale, heightScale } = bodyDimensions(shape);
  actor.root.scale.set(widthScale, heightScale, widthScale);
  actor.setAppearance({ ...base, shape, head: "crown", hand: "mug" });
  actor.update(0);
  actor.gearHabit("head");
  actor.update(0);
  actor.update(1.05);
  const crown = slot("head").children[0];
  const hand = actor.handPoint("left", new T.Vector3());
  const local = crown.worldToLocal(hand);
  const radius = Math.hypot(local.x, local.z);
  const rim = new T.Vector3(local.x * 0.23 / radius, T.MathUtils.clamp(local.y, 0.955, 1.085), local.z * 0.23 / radius);
  expect(crown.localToWorld(rim).distanceTo(actor.handPoint("left", hand)) / widthScale).toBeLessThan(0.035);
  actor.update(2.1);
  actor.gearHabit("hand");
  actor.update(3);
  actor.update(4.175);
  const mug = slot("hand").children[0];
  const tip = mug.worldToLocal(actor.handPoint("right", hand));
  expect(tip.x).toBeGreaterThan(0.09);
  expect(tip.distanceTo(new T.Vector3(0.075, 0, 0))).toBeLessThan(0.06);
  expect(mug.localToWorld(new T.Vector3(-0.045, 0.065, -0.05)).distanceTo(actor.mouthPoint(hand)) / widthScale).toBeLessThan(0.055);
});

it.each(["hop", "doze"] as const)("carries the body and both hands from %s into a nod", (gesture) => {
  void actor.play(gesture);
  actor.update(0);
  const time = GESTURES[gesture].duration * 0.4;
  actor.update(time);
  const before = [actor.handPoint("left", new T.Vector3()), actor.handPoint("right", new T.Vector3())];
  void actor.play("nod");
  actor.update(time + 1 / 60);
  expect(actor.handPoint("left", new T.Vector3()).distanceTo(before[0])).toBeLessThan(0.02);
  expect(actor.handPoint("right", new T.Vector3()).distanceTo(before[1])).toBeLessThan(0.02);
});

it.each(["wait", "answer", "think"] as const)("blends a nod back into %s, then idle", (state) => {
  const hand = () => actor.handPoint("left", new T.Vector3());
  actor.setState(state);
  actor.update(0);
  actor.update(0.5);
  void actor.play("nod");
  actor.update(0.52);
  actor.update(1.43999);
  const last = hand();
  actor.update(1.44001);
  expect(hand().distanceTo(last)).toBeLessThan(0.02);
  actor.update(1.8);
  const raised = hand();
  expect(raised.y).toBeGreaterThan(0.35);
  actor.setState("idle");
  actor.update(1.8 + 1 / 60);
  expect(hand().distanceTo(raised)).toBeLessThan(0.02);
  actor.update(2.1);
  expect(hand().y).toBeLessThan(0.18);
  expect(actor.busy()).toBe(false);
});

it.each(["done", "error"] as const)("starts %s immediately instead of losing the reaction under a heart", async (state) => {
  const ended = vi.fn();
  void actor.play("finger_heart").then(ended);
  actor.update(0);
  actor.update(1.24);
  actor.setState(state);
  await Promise.resolve();
  expect(ended).toHaveBeenCalledOnce();
  let peak = 0;
  for (let i = 0; i < 30; i++) {
    actor.update(1.25 + i / 60);
    expect(actor.root.getObjectByName("finger-heart")!.visible).toBe(false);
    const point = actor.attach("head-decoration").position;
    peak = Math.max(peak, state === "done" ? point.y : Math.abs(point.x));
  }
  expect(peak).toBeGreaterThan(state === "done" ? 0.045 : 0.025);
});

it("skips new motions and displays a still finger heart when motion is reduced", async () => {
  const reduced = createEmployee(kit, new T.Group(), "still", base, { reducedMotion: () => true });
  for (const name of Object.keys(GESTURES) as (keyof typeof GESTURES)[]) {
    if (name === "wave" || name === "finger_heart") continue;
    void reduced.play(name);
    expect(reduced.busy()).toBe(false);
  }
  const done = reduced.play("finger_heart");
  reduced.update(0);
  const heart = reduced.root.getObjectByName("finger-heart")!;
  const still = heart.position.clone();
  expect(heart.visible).toBe(true);
  reduced.update(2.5);
  expect(heart.visible).toBe(true);
  expect(heart.position.distanceTo(still)).toBeLessThan(0.01);
  reduced.update(2.85);
  await done;
  expect(heart.visible).toBe(false);
  reduced.dispose();
});

it.each(["hop", "finger_heart", "mug"] as const)("stops an active %s as soon as reduced motion is enabled", async (kind) => {
  let reduced = false;
  const model = createEmployee(kit, new T.Group(), "pref", { ...base, hand: "mug" }, { reducedMotion: () => reduced });
  const end = vi.fn();
  if (kind === "mug") expect(model.gearHabit()).toBe("mug");
  else void model.play(kind).then(end);
  model.update(0);
  model.update(kind === "hop" ? 0.1 : 1.2);
  expect(model.busy()).toBe(true);
  reduced = true;
  model.update(kind === "hop" ? 0.11 : 1.21);
  await Promise.resolve();
  if (kind !== "mug") expect(end).toHaveBeenCalledOnce();
  expect(model.busy()).toBe(false);
  expect(model.attach("head-decoration").position.y).toBe(0);
  expect(model.root.getObjectByName("finger-heart")?.visible ?? false).toBe(false);
  expect(model.root.getObjectByName("wardrobe-hand")!.children[0].position.x).toBe(0);
  model.update(1.45);
  expect(model.handPoint("right", new T.Vector3()).y).toBeLessThan(0.18);
  model.dispose();
});
