import { Box3, Mesh, MeshStandardMaterial } from "three";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { bodyDimensions } from "../characters/moldy/shape";
import { ModelKit } from "./model";
import { clearPath } from "./navigation";
import { officeFloor, type Place } from "./office-floor";
import { createRoom } from "./room";
import { OfficeTraffic } from "./traffic";

beforeEach(() => {
  // Room surfaces paint textures, but this check uses only the world geometry.
  const gradient = { addColorStop() {} };
  const paint = new Proxy({
    createLinearGradient: () => gradient,
    createRadialGradient: () => gradient,
  }, {
    get: (context, key) => Reflect.get(context, key) ?? (() => undefined),
  });
  vi.stubGlobal("document", {
    createElement() {
      const canvas = { width: 0, height: 0, getContext: () => paint };
      Object.assign(paint, { canvas });
      return canvas;
    },
  });
});

afterEach(() => vi.unstubAllGlobals());

describe("seasonal floor clearance", () => {
  it.each(["christmas", "halloween"] as const)(
    "keeps %s decorations clear of the walking routes and lounge approaches",
    (skin) => {
      const kit = new ModelKit();
      const room = createRoom(kit, "Reception");
      try {
        const original = officeFloor(room);
        room.setSkin(skin);
        const floor = officeFloor(room);
        expect(floor).toEqual(original);
        room.root.updateMatrixWorld(true);
        const props = room.root.getObjectByName("office-" + skin + "-lounge")!;
        const meshes: Box3[] = [];
        props.traverse((object) => {
          if (object instanceof Mesh) meshes.push(new Box3().setFromObject(object, true));
        });
        const reception = room.reception.point("visitor");
        for (const shape of ["mini", "normal", "tall", "chubby"] as const) {
          const { heightScale, radius } = bodyDimensions(shape);
          const footprint = meshes.filter(({ min }) => min.y <= heightScale)
            .map(({ min, max }) => ({ left: min.x, right: max.x, back: min.z, front: max.z }));
          const traffic = new OfficeTraffic(floor, [{ id: shape, radius }]);
          const employee = traffic.members[0];
          const visit = (place: Place) => {
            traffic.send(0, place);
            for (let frame = 0; frame < 1500 && employee.occupied !== place; frame++) {
              const previous = employee.position.clone();
              traffic.tick(0.04);
              expect(clearPath(previous, employee.position, radius, footprint), place.id).toBe(true);
            }
            expect(employee.occupied?.id, shape).toBe(place.id);
          };
          for (const desk of floor.desks) {
            traffic.setOccupant(0, { id: shape, radius }, desk);
            for (const place of [
              floor.visits.entrance, floor.visits.greenhouse, floor.water,
              floor.leisure.pingpong0, floor.leisure.pingpong1, floor.approval[0],
              { id: "reception", approach: reception, use: reception },
              floor.leisure.massage, floor.leisure.jukebox,
            ]) {
              visit(place);
              visit(desk);
            }
          }
        }
      } finally {
        room.dispose();
        kit.dispose();
      }
    },
  );

  it("replaces the corner planter and restores it with the existing floor plan", () => {
    const kit = new ModelKit();
    const room = createRoom(kit, "Reception");
    try {
      const plant = room.root.getObjectByName("office-lounge-corner-plant")!;
      room.setSkin("christmas");
      const tree = room.root.getObjectByName("office-christmas-lounge")!;
      expect(tree.position).toEqual(plant.position);
      expect(plant.visible).toBe(false);
      expect(new Box3().setFromObject(tree, true).max.y)
        .toBeGreaterThan(new Box3().setFromObject(plant, true).max.y + 0.9);
      const lamp = tree.getObjectByName("office-tree-twinkle-0") as Mesh;
      const paint = lamp.material as MeshStandardMaterial;
      const initial = paint.emissiveIntensity;
      room.tickSeasonal(0.5, false);
      expect(paint.emissiveIntensity).not.toBe(initial);
      room.tickSeasonal(0.5, true);
      const still = paint.emissiveIntensity;
      room.tickSeasonal(0.5, true);
      expect(paint.emissiveIntensity).toBe(still);
      room.setSkin("halloween");
      expect(tree.visible).toBe(false);
      expect(plant.visible).toBe(true);
      room.setSkin("default");
      expect(plant.visible).toBe(true);
    } finally {
      room.dispose();
      kit.dispose();
    }
  });
});
