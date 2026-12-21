import * as T from "three";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { appearanceOptions, defaultAppearance } from "../appearance";
import { itemsFor } from "../catalog";
import { MoldyKit } from "../kit";
import { ARM_LENGTH, createJellyHand, createJellySkin } from "../character/jelly-hand";
import { createEmployee } from "../character/model";
import { bodyDimensions } from "../character/shape";
import { mouthHeight, radiusAt } from "../character/surface";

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
  "tulip-bouquet": [0.085, 0.134, 0.092],
  "potted-succulent": [-0.061, 0.064, 0.101],
  "firefly-jar": [-0.063, 0.088, 0.124],
  "camp-lantern": [-0.061, -0.028, 0.161],
  "small-ukulele": [-0.027, 0.025, 0.138],
  "soft-serve": [-0.02, 0.113, 0.092],
  "wood-tambourine": [-0.05, 0.14, 0.106],
  "picnic-basket": [0.01, -0.045, 0.142],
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

function mount(
  hand: (typeof appearanceOptions.hand)[number],
  shape: (typeof appearanceOptions.shape)[number],
  holdUp: boolean,
  face: (typeof appearanceOptions.face)[number] = "none",
) {
  const kit = new MoldyKit();
  const scene = new T.Group();
  const moldy = createEmployee(kit, scene, "hand-check", { ...defaultAppearance("hand-check"), shape, hand, face }, { clock: () => 0, reducedMotion: () => true });
  const { widthScale, heightScale } = bodyDimensions(shape);
  moldy.root.scale.set(widthScale, heightScale, widthScale);
  moldy.holdUp(holdUp);
  moldy.update(0);
  scene.updateMatrixWorld(true);
  return { kit, moldy };
}

function measure(hand: (typeof appearanceOptions.hand)[number], shape: (typeof appearanceOptions.shape)[number], holdUp: boolean) {
  const { kit, moldy } = mount(hand, shape, holdUp);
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

describe("mouth clearance", () => {
  const smileRadius = 0.07;
  const noseClearance = 0.53;
  const mouth = new T.Box3(
    new T.Vector3(-smileRadius, mouthHeight - smileRadius, 0),
    new T.Vector3(smileRadius, noseClearance, 2),
  );
  for (const shape of appearanceOptions.shape) {
    for (const slot of ["hand", "face"] as const) {
      const item = slot === "hand" ? "tulip-bouquet" : "kitten-paint";
      it(`keeps ${item} clear of the open smile and O mouths on ${shape} in holdUp`, () => {
        const { kit, moldy } = mount("tulip-bouquet", shape, true, "kitten-paint");
        const prop = moldy.root.getObjectByName("wardrobe-" + slot)!;
        const toBody = prop.parent!.matrixWorld.clone().invert();
        const triangle = new T.Triangle();
        let triangles = 0;
        let overlaps = 0;
        prop.traverse((node) => {
          if (!(node instanceof T.Mesh)) return;
          const position = node.geometry.getAttribute("position");
          const transform = toBody.clone().multiply(node.matrixWorld);
          for (let i = 0; i < position.count; i += 3) {
            triangle.setFromAttributeAndIndices(position, i, i + 1, i + 2);
            triangle.a.applyMatrix4(transform);
            triangle.b.applyMatrix4(transform);
            triangle.c.applyMatrix4(transform);
            triangles++;
            if (mouth.intersectsTriangle(triangle)) overlaps++;
          }
        });
        moldy.dispose();
        kit.dispose();
        expect(triangles).toBeGreaterThan(0);
        expect(overlaps).toBe(0);
      });
    }
  }
});
