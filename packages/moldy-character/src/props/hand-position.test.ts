import * as T from "three";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { appearanceOptions, defaultAppearance } from "../appearance";
import { itemsFor } from "../catalog";
import { MoldyKit } from "../kit";
import { ARM_LENGTH, createJellyHand, createJellySkin } from "../character/jelly-hand";
import { createEmployee } from "../character/model";
import { bodyDimensions } from "../character/shape";
import { radiusAt } from "../character/surface";

const PALM_REACH = 1.25;
const PAD_RADIUS = createJellyHand(createJellySkin(), 1, "pad").mesh.geometry.boundingSphere!.radius - ARM_LENGTH;
const CENTER_DRIFT = 0.01;
const CENTER: Record<string, [number, number, number]> = {
  book: [0.001, 0, 0],
  mug: [0.029, 0, 0],
  wrench: [0, 0.033, -0.01],
  magnifier: [0, 0.062, -0.016],
  pencil: [0, -0.009, -0.004],
  "pea-pod-cushion": [-0.102, 0.039, 0.033],
  "leaf-coaster": [-0.038, 0.059, 0.05],
  "field-journal": [-0.081, 0.082, 0.106],
  "fountain-pen": [0.007, 0.121, 0.099],
  "paint-palette": [-0.084, 0.104, 0.103],
  "pocket-cassette": [-0.075, 0.108, 0.091],
  "wooden-stamp": [-0.011, 0.078, 0.126],
  "folding-rule": [-0.071, 0.084, 0.096],
  "tape-cutter": [-0.084, 0.133, 0.1],
  "trail-map": [-0.056, 0.104, 0.11],
  "sealed-letter": [-0.079, 0.096, 0.08],
  "pocket-compass": [-0.046, 0.116, 0.102],
  "stage-mic": [0.001, 0.093, 0.077],
  "brass-bell": [-0.064, -0.038, 0.173],
  "sand-timer": [-0.06, 0.058, 0.111],
  "chart-board": [-0.034, 0.097, 0.063],
  calculator: [-0.017, 0.075, 0.06],
  globe: [-0.016, 0.122, 0.094],
  padlock: [-0.019, 0.074, 0.081],
  smartphone: [-0.012, 0.075, 0.06],
  clipboard: [-0.026, 0.106, 0.06],
  "desk-calendar": [-0.018, 0.076, 0.078],
  megaphone: [0.09, 0.108, 0.117],
  "folded-newspaper": [-0.021, 0.091, 0.058],
  laptop: [-0.143, 0.072, 0.09],
  "paper-fan": [-0.029, 0.112, 0.092],
  "watering-can": [-0.114, 0.049, 0.159],
  "tulip-bouquet": [-0.022, 0.136, 0.084],
};

beforeEach(() => {
  const gradient = { addColorStop() {} };
  const paint = new Proxy(
    { createLinearGradient: () => gradient, createRadialGradient: () => gradient },
    { get: (context, key) => Reflect.get(context, key) ?? (() => undefined) },
  );
  vi.stubGlobal("document", { createElement: () => ({ width: 0, height: 0, getContext: () => paint }) });
});
afterEach(() => vi.unstubAllGlobals());

function measure(hand: (typeof appearanceOptions.hand)[number], shape: (typeof appearanceOptions.shape)[number], holdUp: boolean) {
  const kit = new MoldyKit();
  const scene = new T.Group();
  const moldy = createEmployee(kit, scene, "hand-check", { ...defaultAppearance("hand-check"), shape, hand }, { clock: () => 0, reducedMotion: () => true });
  const { widthScale, heightScale } = bodyDimensions(shape);
  moldy.root.scale.set(widthScale, heightScale, widthScale);
  moldy.holdUp(holdUp);
  moldy.update(0);
  scene.updateMatrixWorld(true);
  const slot = moldy.root.getObjectByName("wardrobe-hand")!;
  const body = slot.parent!;
  const tip = moldy.handPoint("right", new T.Vector3());
  const toBody = body.matrixWorld.clone().invert();
  const world = new T.Vector3();
  const local = new T.Vector3();
  let palm = Infinity;
  let depth = -Infinity;
  const box = new T.Box3();
  slot.traverse((node) => {
    if (!(node instanceof T.Mesh)) return;
    const position = node.geometry.getAttribute("position");
    for (let i = 0; i < position.count; i++) {
      world.fromBufferAttribute(position, i).applyMatrix4(node.matrixWorld);
      palm = Math.min(palm, world.distanceTo(tip));
      local.copy(world).applyMatrix4(toBody);
      box.expandByPoint(local);
      if (local.y >= 0 && local.y <= 1) depth = Math.max(depth, radiusAt(local.y) - Math.hypot(local.x, local.z));
    }
  });
  const reach = PAD_RADIUS * moldy.root.scale.x;
  const center = box.getCenter(new T.Vector3()).sub(tip.applyMatrix4(toBody));
  moldy.dispose();
  kit.dispose();
  return { palm: palm / reach, depth, center };
}

describe("hand props", () => {
  const held = new Set<string>(itemsFor("hand").filter((item) => item.source !== "office").map((item) => item.id));
  it("checks the ported and new hand props", () => {
    expect(itemsFor("hand").filter((item) => item.source === "studio").length).toBeGreaterThan(0);
    expect(itemsFor("hand").filter((item) => item.source === "new").length).toBeGreaterThan(0);
  });
  for (const hand of appearanceOptions.hand.filter((item) => item !== "none"))
    it(`keeps ${hand} ${held.has(hand) ? "against the palm and " : ""}outside the body for every shape and pose`, () => {
      for (const shape of appearanceOptions.shape)
        for (const holdUp of [false, true]) {
          const { palm, depth, center } = measure(hand, shape, holdUp);
          const label = `${hand} ${shape} ${holdUp ? "holdUp" : "rest"}`;
          if (held.has(hand)) expect(palm, label).toBeLessThanOrEqual(PALM_REACH);
          expect(depth, label).toBeLessThan(0);
          expect(CENTER, label).toHaveProperty([hand]);
          expect(center.distanceTo(new T.Vector3(...CENTER[hand])), label).toBeLessThanOrEqual(CENTER_DRIFT);
        }
    });
});
