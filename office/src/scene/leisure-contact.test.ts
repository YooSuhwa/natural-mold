import { defaultAppearance } from "@moldy/room-client/appearance";
import { Group, Vector3 } from "three";
import { afterAll, beforeAll, expect, it, vi } from "vitest";
import { createEmployee } from "../characters/moldy";
import { bodyDimensions, type MoldyShape } from "../characters/moldy";
import { coffeeArt } from "./leisure-coffee";
import { soloLeisureArt } from "./leisure-solo";
import { ModelKit } from "./model";
import { officeFloor } from "./office-floor";
import { createRoom } from "./room";
import { OfficeTraffic } from "./traffic";
import { WaterBreak } from "./water-break";
import { waterProps } from "./water-props";

const kit = new ModelKit();
let room: ReturnType<typeof createRoom>;
beforeAll(() => {
  const brush = new Proxy({}, {
    get: (_, name) => name === "createLinearGradient" || name === "createRadialGradient"
      ? () => ({ addColorStop() {} }) : () => {},
  });
  vi.stubGlobal("document", { createElement: () => ({ getContext: () => brush }) });
  room = createRoom(kit, "Reception");
});
afterAll(() => {
  room.dispose();
  kit.dispose();
  vi.unstubAllGlobals();
});

const sizes: MoldyShape[] = ["normal", "chubby", "tall", "mini"];
function employee(shape: MoldyShape) {
  const actor = createEmployee(kit, room.root, "test-" + shape);
  const { widthScale, heightScale } = bodyDimensions(shape);
  actor.root.scale.set(widthScale, heightScale, widthScale);
  actor.update(0);
  return actor;
}

it.each(sizes)("leaves the water cup on the tray until pickup and holds it through the sip (%s)", shape => {
  const actor = employee(shape);
  const water = new WaterBreak(new OfficeTraffic(officeFloor(room), [{ id: shape, radius: bodyDimensions(shape).radius }]));
  const props = waterProps(room, [actor]);
  actor.root.position.copy(room.water.point("approach"));
  actor.root.rotation.y = Math.PI / 2;
  water.owner = 0;
  const cup = room.root.getObjectByName("dispenser-cup")!;
  const grip = () => cup.localToWorld(new Vector3(-0.09, 0.11, -0.035));
  const graspError = () => actor.handPoint("right", new Vector3()).distanceTo(grip());
  const pressError = () => actor.handPoint("left", new Vector3()).distanceTo(room.water.point("button"));
  try {
    water.phase = "filling";
    props.draw(water);
    expect(props.status().stream).toBe(false);
    const base = cup.position.clone();
    water.elapsed = 1.1;
    props.draw(water);
    expect(props.status().stream).toBe(true);
    expect(pressError()).toBeLessThan(0.001);
    expect(graspError()).toBeGreaterThan(0.2);
    water.elapsed = 2.39;
    props.draw(water);
    expect(cup.position.distanceTo(base)).toBeLessThan(0.0001);
    expect(pressError()).toBeLessThan(0.001);
    expect(graspError()).toBeLessThan(0.001);
    water.phase = "drinking";
    let worst = 0;
    for (let i = 0; i < 80; i++) {
      water.elapsed = i / 25;
      actor.update(2.4 + water.elapsed);
      props.draw(water);
      worst = Math.max(worst, graspError());
    }
    expect(worst).toBeLessThan(0.001);
    expect(props.status().stream).toBe(false);
    water.owner = null;
    props.draw(water);
    expect(cup.visible).toBe(false);
  } finally {
    props.dispose();
    actor.dispose();
  }
});

it.each(sizes)("contacts the switch, then takes the cup off the coffee machine (%s)", shape => {
  const actor = employee(shape);
  const root = new Group();
  room.root.add(root);
  const art = coffeeArt(room, kit, root);
  actor.root.position.copy(room.coffee.point("approach"));
  actor.root.rotation.y = Math.PI;
  const draw = (progress: number) => art.draw({
    id: 1, key: "coffee", phase: "using", step: "brewing",
    progress, seconds: 3.6 * progress, actors: [0], places: [],
  }, actor);
  try {
    const press = draw(0.15);
    expect(press.contacts.map(c => c.side)).toEqual(["left"]);
    expect(press.contacts[0].error).toBeLessThan(0.001);
    const pour = draw(0.47);
    expect(pour.props).toContain("coffee-stream");
    expect(pour.contacts).toHaveLength(0);
    for (let frame = 70; frame <= 100; frame++) {
      const holding = draw(frame / 100);
      expect(holding.contacts.map(c => c.side)).toEqual(["right"]);
      expect(holding.contacts[0].error).toBeLessThan(0.001);
    }
  } finally {
    art.reset(1);
    root.removeFromParent();
    actor.dispose();
  }
});
it.each(sizes)("keeps sleepy eyes above the keyboard and both palms on the desk (%s)", shape => {
  const actor = employee(shape);
  const desk = room.workstations[0];
  actor.root.position.copy(desk.point("seat"));
  const art = soloLeisureArt(room, [actor]);
  let lowestEye = Infinity;
  let worstContact = 0;
  try {
    for (let frame = 0; frame <= 200; frame++) {
      const seconds = frame / 10;
      actor.update(seconds);
      art.draw([{ id: 1, key: "nap", phase: "using", step: "sleeping",
        progress: seconds / 20, seconds, actors: [0], places: [] }]);
      const { contacts } = art.snapshot().active[0];
      expect(contacts).toHaveLength(2);
      worstContact = Math.max(worstContact, ...contacts.map(c => c.error ?? Infinity));
      for (const x of [-0.2, 0.2]) {
        const eye = actor.bodyPoint(new Vector3(x, 0.6, 0.44));
        lowestEye = Math.min(lowestEye, desk.group.worldToLocal(eye).y);
      }
    }
    expect(lowestEye).toBeGreaterThan(1.29);
    expect(worstContact).toBeLessThan(0.001);
  } finally {
    art.dispose();
    actor.dispose();
  }
});

it.each(sizes)("hides the worn watering can while carrying a cup or the room can and restores it on release (%s)", shape => {
  const actor = employee(shape);
  actor.setAppearance({ ...defaultAppearance("gardener"), shape, hand: "watering-can" });
  const hand = actor.root.getObjectByName("wardrobe-hand")!;
  const wearable = hand.children[0];
  const art = soloLeisureArt(room, [actor]);
  try {
    expect(wearable).toBeDefined();
    for (const [key, steps] of [["coffee", ["brewing", "sipping"]], ["plant", ["lifting", "filling", "watering"]]] as const) {
      expect(hand.visible).toBe(true);
      for (const step of steps) {
        for (const phase of ["approaching", "using"] as const) {
          art.draw([{ id: 1, key, phase, step, progress: 0.5, seconds: 2, actors: [0], places: [] }]);
          const empty = phase === "approaching" && step === steps[0];
          expect(hand.visible).toBe(empty);
          if (!empty) {
            const active = art.snapshot().active[0];
            expect(active.key).toBe(key);
            expect(active.props).toContain(key === "plant" ? "leisure-can" : "coffee-cup");
          }
        }
      }
      art.draw([]);
      expect(hand.visible).toBe(true);
      expect(hand.children[0]).toBe(wearable);
    }
  } finally {
    art.dispose();
    actor.dispose();
  }
});
