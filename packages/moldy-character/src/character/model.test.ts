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
