import { describe, expect, it } from "vitest";
import { defaultLook } from "./model";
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
