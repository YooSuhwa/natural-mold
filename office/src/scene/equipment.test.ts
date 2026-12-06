import { Group, Mesh, MeshStandardMaterial } from "three";
import { describe, expect, it } from "vitest";
import { serverRack } from "./equipment";
import { ModelKit } from "./model";

describe("office server rack", () => {
  it("keeps its fourteen decoration lights steady when motion is reduced", () => {
    const model = new ModelKit();
    const group = new Group();
    try {
      const server = serverRack(model, group);
      const readLights = () => group.children.flatMap((child) => {
        if (!(child instanceof Mesh) || !(child.material instanceof MeshStandardMaterial)) return [];
        return child.material.emissive.getHex() ? [child.material.emissiveIntensity] : [];
      });
      server.tick(0, false);
      const normal = readLights();
      expect(normal).toHaveLength(14);
      server.tick(11, false);
      expect(readLights()).not.toEqual(normal);
      server.tick(11, true);
      const reduced = readLights();
      expect(reduced.every((intensity) => intensity > 0)).toBe(true);
      server.tick(35, true);
      expect(readLights()).toEqual(reduced);
    } finally {
      model.dispose();
    }
  });
});
