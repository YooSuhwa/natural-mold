import { appearanceOptions, defaultAppearance } from "@moldy/room-client/appearance";
import { Group, Mesh } from "three";
import { expect, it, vi } from "vitest";
import { createEmployee } from "../characters/moldy";
import { MEASURE_PROPS } from "./measure";
import { ModelKit } from "./model";

it("measures a maximum triangle count in every wardrobe slot", () => {
  const paint = new Proxy({}, {
    get: (_, key) => key === "createLinearGradient" || key === "createRadialGradient"
      ? () => ({ addColorStop() {} }) : () => {},
  });
  vi.stubGlobal("document", { createElement: () => ({ getContext: () => paint }) });
  const kit = new ModelKit();
  const actor = createEmployee(kit, new Group(), "measure");
  const base = defaultAppearance("measure");
  try {
    for (const slot of ["top", "head", "face", "neck", "hand"] as const) {
      const mount = actor.root.getObjectByName("wardrobe-" + slot)!;
      const counts = new Map<string, number>();
      for (const id of appearanceOptions[slot]) {
        actor.setAppearance({ ...base, [slot]: id });
        let triangles = 0;
        mount.traverseVisible(node => {
          if (!(node instanceof Mesh)) return;
          const geometry = node.geometry;
          triangles += (geometry.index?.count ?? geometry.getAttribute("position").count) / 3;
        });
        counts.set(id, triangles);
      }
      const [heaviest, maximum] = [...counts].sort((a, b) => b[1] - a[1])[0];
      expect(maximum).toBeGreaterThan(0);
      expect.soft(counts.get(MEASURE_PROPS[slot]), `${slot}: ${heaviest}`).toBe(maximum);
    }
  } finally {
    actor.dispose();
    kit.dispose();
    vi.unstubAllGlobals();
  }
});
