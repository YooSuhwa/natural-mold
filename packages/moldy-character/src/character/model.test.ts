import * as T from "three";
import { afterEach, describe, expect, it, vi } from "vitest";
import { appearanceOptions, defaultAppearance } from "../appearance";
import { MoldyKit } from "../kit";
import { createEmployee, defaultLook } from "./model";
import { bodyDimensions, type MoldyShape } from "./shape";
import { bodyGeometry } from "./surface";

describe("default employee appearance", () => {
  it("reproduces a roster member’s appearance after a reorder or re-entry", () => {
    const ids = [
      "a1f058d4-2e3d-4d63-98a9-030a7a3d660e",
      "ef9cf800-4bfa-4a09-9920-abc26ac8a9ce",
    ];
    const initial = ids.map(defaultLook);
    expect([...ids].reverse().map(defaultLook).reverse()).toEqual(initial);
    expect(initial.every((look) => /^#[a-f0-9]{6}$/.test(look.tint))).toBe(
      true,
    );
  });
});

describe("wardrobe body dimensions", () => {
  it("contains every transformed body vertex in its floor radius and keeps the base at the seat", () => {
    const mesh = bodyGeometry();
    const positions = mesh.getAttribute("position");
    for (const shape of [
      "mini",
      "normal",
      "tall",
      "chubby",
    ] as const satisfies readonly MoldyShape[]) {
      const size = bodyDimensions(shape);
      const scaledRadii = Array.from(
        { length: positions.count },
        (_, i) =>
          Math.hypot(positions.getX(i), positions.getZ(i)) * size.widthScale,
      );
      expect(Math.max(...scaledRadii)).toBeLessThanOrEqual(
        size.radius + 0.00001,
      );
      expect(Math.max(...scaledRadii)).toBeCloseTo(size.radius, 2);
      mesh.computeBoundingBox();
      expect(mesh.boundingBox!.min.y * size.heightScale).toBe(0);
    }
    expect(bodyDimensions("mini").radius).toBeLessThan(
      bodyDimensions("tall").radius,
    );
    expect(bodyDimensions("chubby").radius).toBeGreaterThan(
      bodyDimensions("normal").radius,
    );
    expect(bodyDimensions("tall").heightScale).toBeGreaterThan(
      bodyDimensions("normal").heightScale,
    );
    mesh.dispose();
  });
});

describe("characters sharing one kit", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("keeps the other character's geometry, materials and textures when one is disposed", () => {
    const gradient = { addColorStop() {} };
    const paint = new Proxy(
      { createLinearGradient: () => gradient, createRadialGradient: () => gradient },
      { get: (context, key) => Reflect.get(context, key) ?? (() => undefined) },
    );
    vi.stubGlobal("document", {
      createElement: () => ({ width: 0, height: 0, getContext: () => paint }),
    });
    for (const hand of appearanceOptions.hand) {
      const kit = new MoldyKit();
      const parent = new T.Group();
      const look = { ...defaultAppearance("a"), head: "crown", face: "glasses", neck: "scarf", hand } as const;
      const first = createEmployee(kit, parent, "a", look);
      const second = createEmployee(kit, parent, "b", look);
      const released: string[] = [];
      second.root.traverse((node) => {
        if (!(node instanceof T.Mesh)) return;
        const materials = Array.isArray(node.material) ? node.material : [node.material];
        const resources: T.EventDispatcher<{ dispose: object }>[] = [node.geometry, ...materials];
        for (const material of materials)
          for (const value of Object.values(material))
            if (value instanceof T.Texture) resources.push(value);
        for (const resource of resources)
          resource.addEventListener("dispose", () => released.push(node.name || node.type));
      });
      first.dispose();
      expect(first.root.parent).toBeNull();
      expect(second.root.parent).toBe(parent);
      expect(released, hand).toEqual([]);
      second.dispose();
      kit.dispose();
    }
  });
});

describe("hands moving between poses", () => {
  afterEach(() => vi.unstubAllGlobals());

  function staged(reducedMotion = false) {
    const gradient = { addColorStop() {} };
    const paint = new Proxy(
      { createLinearGradient: () => gradient, createRadialGradient: () => gradient },
      { get: (context, key) => Reflect.get(context, key) ?? (() => undefined) },
    );
    vi.stubGlobal("document", {
      createElement: () => ({ width: 0, height: 0, getContext: () => paint }),
    });
    const kit = new MoldyKit();
    const parent = new T.Group();
    const actor = createEmployee(kit, parent, "rest", undefined, { reducedMotion: () => reducedMotion });
    const hand = () => actor.handPoint("right", new T.Vector3());
    return { kit, actor, hand };
  }

  it("places a reaching hand at once and lets it travel back when the reach ends", () => {
    const { kit, actor, hand } = staged();
    try {
      actor.update(0);
      const rest = hand();
      const far = actor.bodyPoint(new T.Vector3(0.6, 0.68, 0.21));
      actor.reach(null, far, "contact");
      actor.update(1 / 60);
      expect(hand().distanceTo(far)).toBeLessThan(0.01);
      let prior = hand(), frame = 2;
      for (; frame < 60; frame++) {
        actor.reach(null, null);
        actor.update(frame / 60);
        const now = hand();
        expect(now.distanceTo(prior)).toBeLessThan(0.05);
        if (frame === 2) expect(now.distanceTo(rest)).toBeGreaterThan(0.3);
        prior = now;
        if (!actor.busy(frame / 60)) break;
      }
      expect(frame).toBeLessThan(30);
      expect(hand().distanceTo(rest)).toBeLessThan(0.01);
    } finally {
      actor.dispose();
      kit.dispose();
    }
  });

  it("keeps a freed hand travelling while the next pose steers it", () => {
    const { kit, actor, hand } = staged();
    const walking = () => actor.bodyPoint(new T.Vector3(0.44, 0.2, 0.5));
    try {
      actor.update(0);
      actor.reach(null, actor.bodyPoint(new T.Vector3(0.6, 0.68, 0.21)), "contact");
      actor.update(1 / 60);
      let prior = hand();
      actor.reach(null, null);
      for (let frame = 2; frame < 40; frame++) {
        actor.reach(null, walking());
        actor.update(frame / 60);
        expect(hand().distanceTo(prior)).toBeLessThan(0.05);
        prior = hand();
      }
      expect(actor.busy(40 / 60)).toBe(false);
      expect(hand().distanceTo(walking())).toBeLessThan(0.01);
    } finally {
      actor.dispose();
      kit.dispose();
    }
  });

  it.each([
    ["free", undefined, false],
    ["typing", "typing", true],
  ] as const)("lets a %s hand travel to a new pose", (_, contact, occupied) => {
    const { kit, actor, hand } = staged();
    const pose = () => actor.bodyPoint(new T.Vector3(0.22, 0.62, 0.55));
    try {
      actor.update(0);
      actor.update(1 / 60);
      actor.setHandOccupied(occupied);
      let prior = hand();
      for (let frame = 2; frame < 40; frame++) {
        actor.reach(null, pose(), contact);
        actor.update(frame / 60);
        expect(hand().distanceTo(prior)).toBeLessThan(0.05);
        prior = hand();
      }
      expect(hand().distanceTo(pose())).toBeLessThan(0.01);
    } finally {
      actor.dispose();
      kit.dispose();
    }
  });

  it.each([
    ["presses", "contact", false],
    ["holds", undefined, true],
  ] as const)("places a hand that %s something at once, even on its way back", (_, contact, occupied) => {
    const { kit, actor, hand } = staged();
    const grip = () => actor.bodyPoint(new T.Vector3(0.3, 0.5, 0.6));
    try {
      actor.update(0);
      actor.reach(null, actor.bodyPoint(new T.Vector3(0.6, 0.68, 0.21)), "contact");
      actor.update(1 / 60);
      actor.reach(null, null);
      actor.update(2 / 60);
      expect(actor.busy(2 / 60)).toBe(true);
      actor.setHandOccupied(occupied);
      actor.reach(null, grip(), contact);
      expect(hand().distanceTo(grip())).toBeLessThan(0.01);
      actor.update(3 / 60);
      expect(actor.busy(3 / 60)).toBe(false);
    } finally {
      actor.dispose();
      kit.dispose();
    }
  });

  it("follows the last pose when a frame sets two", () => {
    const { kit, actor, hand } = staged();
    const walking = () => actor.bodyPoint(new T.Vector3(0.22, 0.24, 0.555));
    const waving = () => actor.bodyPoint(new T.Vector3(0.6, 0.62, 0.21));
    try {
      actor.update(0);
      actor.reach(null, walking());
      actor.update(1 / 60);
      let prior = hand();
      for (let frame = 2; frame < 60; frame++) {
        actor.reach(null, walking());
        actor.reach(null, waving());
        actor.update(frame / 60);
        expect(hand().distanceTo(prior)).toBeLessThan(0.05);
        prior = hand();
      }
      expect(actor.busy(1)).toBe(false);
      expect(hand().distanceTo(waving())).toBeLessThan(0.01);
    } finally {
      actor.dispose();
      kit.dispose();
    }
  });

  it.each([
    ["reduced motion is on", true, 1 / 60],
    ["time skips ahead", false, 0.5],
  ] as const)("returns the hand at once when %s", (_, reducedMotion, step) => {
    const { kit, actor, hand } = staged(reducedMotion);
    try {
      actor.update(0);
      const rest = hand();
      actor.reach(null, actor.bodyPoint(new T.Vector3(0.6, 0.68, 0.21)), "contact");
      actor.update(step);
      actor.reach(null, null);
      actor.update(2 * step);
      expect(hand().distanceTo(rest)).toBeLessThan(0.01);
    } finally {
      actor.dispose();
      kit.dispose();
    }
  });
});
