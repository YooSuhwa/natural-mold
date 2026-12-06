import { Box3, Mesh, MeshStandardMaterial, Vector3 } from "three";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { bodyDimensions } from "../characters/moldy/shape";
import { ModelKit } from "./model";
import { clearPath } from "./navigation";
import { liveReception } from "./live-reception";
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
  vi.stubGlobal("window", new EventTarget());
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
  it("delivers again after authorization is rechecked only if the first flight did not reach the desk", () => {
    const kit = new ModelKit();
    const room = createRoom(kit, "Reception");
    const canvas = { dataset: {} } as HTMLCanvasElement;
    const agentId = "employee";
    const employees = [{ id: agentId, name: "Employee", tint: "#74b8ca" }];
    const state = {
      deliveries: [{ key: "assignment", agentId, receivedAt: "2026-12-06", messageId: "message" }],
      assigned: [], pending: [], receipts: [], label: "", sharedLabel: "", muted: true,
    };
    const reception = liveReception(canvas, room.reception, [agentId], () => new Vector3(4, 1.3, 2));
    let elapsed = 0;
    const advance = (seconds: number) => {
      const until = elapsed + seconds;
      while (elapsed < until) {
        elapsed += 0.05;
        reception.tick(elapsed, 0.05, false);
      }
    };
    try {
      reception.update(state, employees);
      advance(3);
      expect(canvas.dataset.officeCourierPhase).toBe("flying");
      reception.update(null, []);
      expect(room.reception.courierState().phase).toBe("idle");
      advance(1);
      expect(canvas.dataset.officeCourierDrops).toBe("0");
      reception.update(state, employees);
      advance(5);
      expect(canvas.dataset.officeCourierDrops).toBe("1");
      reception.update(null, []);
      advance(1);
      reception.update(state, employees);
      advance(8);
      expect(canvas.dataset.officeCourierDrops).toBe("1");
      expect(canvas.dataset.officeCourierDeliveries).toBe("2");
    } finally {
      reception.dispose();
      room.dispose();
      kit.dispose();
    }
  });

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

  it("changes a real desk's postcard artwork in flight without reassigning or dropping twice", () => {
    const kit = new ModelKit();
    const room = createRoom(kit, "Reception");
    try {
      const counter = room.reception;
      counter.mailboxes.setPeople([{ id: "employee", name: "Employee", tint: "#74b8ca" }]);
      counter.mailboxes.setCounts(1, new Map([["employee", 1]]), "Waiting", "Unassigned");
      room.setSkin("christmas");
      expect(room.root.getObjectByName("office-shared-post")?.getObjectByName("office-post-christmas")?.visible).toBe(true);
      expect(room.root.getObjectByName("office-mailbox-post")?.getObjectByName("office-post-christmas")?.visible).toBe(true);
      const recipient = new Vector3(-7, 1.27, -3);
      const mail = room.root.getObjectByName("dispatch-envelope")!;
      counter.retainDeliveries(new Set(["assignment"]));
      counter.dispatch("assignment", recipient, counter.mailboxes.pickupPoint("employee"));
      for (let i = 1; i <= 40; i++) counter.tick(i * 0.05, 0.05);
      expect(counter.courierState()).toMatchObject({ active: "assignment", phase: "flying", mailAtBeak: true });
      const position = mail.position.clone();
      room.setSkin("halloween");
      expect(mail.getObjectByName("office-post-halloween")?.visible).toBe(true);
      expect(mail.getObjectByName("office-post-christmas")?.visible).toBe(false);
      expect(mail.position).toEqual(position);
      expect(counter.courierState()).toMatchObject({ active: "assignment", phase: "flying", started: 1 });
      for (let i = 41; i <= 130; i++) counter.tick(i * 0.05, 0.05);
      const delivered = room.root.getObjectByName("delivered-work-envelope")!;
      expect(delivered.getWorldPosition(new Vector3()).distanceTo(recipient)).toBeLessThan(1e-7);
      expect(delivered.userData.officeAssignmentId).toBe("assignment");
      expect(delivered.getObjectByName("office-post-halloween")?.visible).toBe(true);
      counter.dispatch("assignment", recipient);
      room.setSkin("default");
      expect(delivered.getObjectByName("office-post-default")?.visible).toBe(true);
      expect(counter.courierState()).toMatchObject({ phase: "idle", started: 1, drops: 1 });
    } finally {
      room.dispose();
      kit.dispose();
    }
  });
});
