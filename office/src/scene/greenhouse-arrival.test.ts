import { Group, Vector3 } from "three";
import { afterEach, expect, it, vi } from "vitest";
import { createEmployee } from "../characters/moldy/model";
import { bodyDimensions } from "../characters/moldy/shape";
import { ModelKit } from "./model";
import { emerge, growthSeconds } from "./greenhouse-arrival";

afterEach(() => vi.unstubAllGlobals());

it.each(["mini", "tall", "normal", "chubby"] as const)(
  "clears the pot before a %s newcomer grows to full size and releases both hands",
  (shape) => {
    const brush = new Proxy({}, {
      get: (_, name) => name === "createLinearGradient" || name === "createRadialGradient"
        ? () => ({ addColorStop() {} }) : () => {},
    });
    vi.stubGlobal("document", { createElement: () => ({ getContext: () => brush }) });
    const kit = new ModelKit();
    const employee = createEmployee(kit, new Group(), "new");
    const { root } = employee;
    const pot = new Vector3(-16.21, 0.81, 5.33);
    const landing = new Vector3(-14.79, 0.16, 5.5);
    const dimensions = bodyDimensions(shape);
    const previous = new Vector3();
    let peak = 0;
    try {
      for (let i = 0; i <= 60 * growthSeconds; i++) {
        const age = i / 60;
        emerge(employee, dimensions, pot, landing, age);
        const p = root.position;
        peak = Math.max(peak, p.y);
        if (i) expect(p.distanceTo(previous)).toBeLessThan(0.06);
        if (age > 1.92 && p.y < pot.y) {
          const clearance = Math.hypot(p.x - pot.x, p.z - pot.z) - 0.58;
          expect(clearance).toBeGreaterThan(0.52 * root.scale.x);
        }
        previous.copy(p);
      }
      expect(peak).toBeGreaterThan(1.04);
      expect(root.position.distanceTo(landing)).toBeLessThan(1e-6);
      expect(root.scale.x).toBeCloseTo(dimensions.widthScale);
      expect(root.scale.y).toBeCloseTo(dimensions.heightScale);
      expect(root.getObjectByName("wardrobe-hand")!.visible).toBe(true);
    } finally {
      employee.dispose();
      kit.dispose();
    }
  },
);
