import { createEmployee } from "../characters/moldy/model";
import { appearanceOptions } from "@moldy/room-client/appearance";
import { soloLeisureArt } from "./leisure-solo";
import { Box3, Group, Mesh, MeshStandardMaterial, PerspectiveCamera, Raycaster, Vector3 } from "three";
import { courierFocus } from "./work-focus";
import { radiusAt } from "../characters/moldy/surface";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { bodyDimensions } from "../characters/moldy/shape";
import { ModelKit } from "./model";
import { clearPath } from "./navigation";
import { liveReception } from "./live-reception";
import { officeFloor, type Place } from "./office-floor";
import { createRoom } from "./room";
import { OfficeTraffic } from "./traffic";

beforeEach(() => {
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

describe("office reactions", () => {
  it("keeps winter parcels in the palms of all 16 body pairings and clears the visit on interruption", () => {
    const kit = new ModelKit();
    const room = createRoom(kit, "Reception");
    const cast = ["a", "b"].map(id => createEmployee(kit, room.root, id));
    const art = soloLeisureArt(room, cast);
    const spots = officeFloor(room).leisure;
    const places = [spots.window, spots.windowFriend];
    const pose = (seconds: number) => {
      cast.forEach(actor => actor.update(seconds));
      art.draw([{ id: 1, actors: [0, 1], key: "window", step: "watching", phase: "using",
        places, seconds, progress: seconds / 12 }]);
    };
    try {
      room.setSky("noon", "clear", "christmas");
      const parcel = room.root.getObjectByName("winter-gift")!;
      for (const a of appearanceOptions.shape) for (const b of appearanceOptions.shape) {
        for (const [i, shape] of [a, b].entries()) {
          const { widthScale: w, heightScale: h } = bodyDimensions(shape);
          cast[i].root.position.copy(places[i].use);
          cast[i].root.scale.set(w, h, w);
        }
        for (const t of [5, 6.1, 6.99, 7.12, 7.24, 8.15, 9.42]) {
          pose(t);
          expect(parcel.visible).toBe(true);
          for (const i of t < 6.98 ? [0] : t > 7.3 ? [1] : [0, 1]) {
            const tip = cast[i].handPoint(i ? "left" : "right", new Vector3());
            const edge = parcel.localToWorld(new Vector3(i ? 0.207 : -0.207, 0, 0));
            expect(tip.distanceTo(edge), [a, b, t, i].join("/")).toBeLessThan(0.012);
          }
        }
      }
      art.draw([]);
      expect(parcel.visible).toBe(false);
      room.setSky("noon", "clear", "halloween");
      pose(3.96);
      const ghost = room.root.getObjectByName("window-boo")!;
      expect(ghost.visible).toBe(true);
      room.setSky("noon", "rain", "default");
      pose(3.45);
      expect(ghost.visible).toBe(false);
      const splash = room.root.getObjectByName("window-droplet")!;
      expect(splash.visible).toBe(true);
      for (const part of splash.children)
        if (part.visible && part instanceof Mesh) expect(part.scale.length()).toBeLessThan(0.06);
      art.draw([]);
      expect(splash.visible).toBe(false);
    } finally {
      art.dispose();
      cast.forEach(actor => actor.dispose());
      room.dispose();
      kit.dispose();
    }
  });

  it("rotates through four massages per employee even if another employee uses the chair", () => {
    const kit = new ModelKit();
    const room = createRoom(kit, "Reception");
    const faces = ["", ""];
    const cast = faces.map((_, i) => ({
      root: new Group(),
      setExpression: (face: string) => { faces[i] = face; },
    }));
    const art = soloLeisureArt(room, cast);
    try {
      const session = (id: number, actor: number) => {
        const samples = [2, 3.52, 5, 9, 12.9, 15.25].map(seconds => {
          art.draw([{ id, actors: [actor], key: "massage", step: "massage", phase: "using",
            places: [], seconds, progress: seconds / 18 }]);
          return faces[actor];
        });
        art.draw([]);
        return samples.join("/");
      };
      const first = session(1, 0);
      expect(session(2, 1)).toBe(first);
      expect(new Set([first, session(4, 0), session(7, 0), session(10, 0)]).size).toBe(4);
      expect(session(11, 0)).toBe(first);
    } finally {
      art.dispose();
      room.dispose();
      kit.dispose();
    }
  });

  it("keeps the recipient and the envelope visible as the courier lands at every desk", () => {
    const kit = new ModelKit();
    const room = createRoom(kit, "Reception");
    const camera = new PerspectiveCamera(31, 1.6, 0.1, 130);
    const ray = new Raycaster();
    const bird = room.root.getObjectByName("courier-beak")!.parent!.parent!;
    let elapsed = 0;
    try {
      for (const [index, desk] of room.workstations.entries()) {
        const letter = desk.point("delivery");
        room.reception.dispatch(String(index), letter);
        const faces = (["mini", "normal", "tall", "chubby"] as const).map((shape) => {
          const { heightScale, widthScale } = bodyDimensions(shape);
          return desk.point("seat").add(new Vector3(0, 0.6 * heightScale, radiusAt(0.6) * widthScale));
        });
        let approach = 0;
        let landed = false;
        for (let frame = 0; frame < 160; frame++) {
          elapsed += 0.04;
          room.reception.tick(elapsed, 0.04);
          const tracking = room.reception.courierTracking();
          if (!tracking) continue;
          expect(tracking.approach - approach).toBeGreaterThanOrEqual(0);
          expect(tracking.approach - approach).toBeLessThan(0.05);
          approach = tracking.approach;
          if (room.reception.courierState().phase !== "drop") continue;
          landed = true;
          expect(approach).toBe(1);
          bird.updateWorldMatrix(true, true);
          for (const aspect of [1.6, 390 / 844]) {
            const shot = courierFocus(tracking, aspect);
            camera.aspect = aspect;
            camera.updateProjectionMatrix();
            camera.position.copy(shot.target).add(shot.offset);
            camera.lookAt(shot.target);
            camera.updateMatrixWorld();
            for (const point of [...faces, letter]) {
              const projected = point.clone().project(camera);
              expect(Math.abs(projected.x)).toBeLessThan(0.85);
              expect(projected.y).toBeGreaterThan(-0.63);
              expect(projected.y).toBeLessThan(0.8);
              ray.set(camera.position, point.clone().sub(camera.position).normalize());
              ray.far = camera.position.distanceTo(point);
              expect(ray.intersectObject(bird, true)).toHaveLength(0);
            }
          }
        }
        expect(landed).toBe(true);
      }
    } finally {
      kit.dispose();
    }
  });

  it.each([0.32, 1.1, 2.58, 3.58])("resumes a verified delivery at %s seconds without a second pickup", (at) => {
    const kit = new ModelKit();
    const room = createRoom(kit, "Reception");
    const canvas = { dataset: {} } as HTMLCanvasElement;
    const people = [{ id: "a", name: "Agent", tint: "#74b8ca" }];
    const seats = ["a"];
    const delivery = { key: "assignment", agentId: "a", receivedAt: "2026-12-15" };
    const reception = liveReception(canvas, room.reception, seats, () => room.workstations[0].point("delivery"));
    const state = {
      pending: [], receipts: ["receipt"], deliveries: [delivery], assigned: [], muted: true, label: "", sharedLabel: "",
    };
    const mail = room.root.getObjectByName("dispatch-envelope")!;
    let elapsed = 0;
    const advance = (dt: number) => {
      elapsed += dt;
      reception.tick(elapsed, dt, false);
      return room.reception.courierState();
    };
    try {
      reception.update(state, people);
      advance(0.04);
      advance(0.74);
      advance(0.01);
      for (let frame = 1; frame < Math.round(at * 100); frame++) advance(0.01);
      const before = room.reception.courierState();
      const beak = room.root.getObjectByName("courier-beak")!;
      const birdAt = beak.getWorldPosition(new Vector3());
      const envelopeAt = mail.getWorldPosition(new Vector3());
      const size = mail.getWorldScale(new Vector3());
      expect(before).toMatchObject({ active: delivery.key, started: 1, drops: 0 });

      seats.length = 0;
      reception.update(null, [], true);
      reception.update(null, [], true);
      expect(advance(1)).toMatchObject({ phase: "idle", active: null, drops: 0 });
      expect(canvas.dataset.officeCourierAssignment).toBe("");
      expect(canvas.dataset.officeCourierRecipient).toBe("");
      expect(canvas.dataset.officeMailboxSlots).toBe("[]");
      expect(mail.visible).toBe(false);

      seats.push("a");
      reception.update(state, people);
      const resumed = advance(0.001);
      expect(resumed).toMatchObject({ phase: before.phase, active: delivery.key, started: 1, drops: 0 });
      expect(beak.getWorldPosition(new Vector3()).distanceTo(birdAt)).toBeLessThan(0.04);
      expect(mail.getWorldPosition(new Vector3()).distanceTo(envelopeAt)).toBeLessThan(0.04);
      expect(mail.getWorldScale(new Vector3()).distanceTo(size)).toBeLessThan(0.01);
      for (let frame = 0; frame < 170; frame++) advance(0.04);
      expect(advance(0.04)).toMatchObject({ phase: "idle", started: 1, drops: 1 });
      expect(canvas.dataset.officeReceptionChimes).toBe("1");
    } finally {
      reception.dispose();
      room.dispose();
      kit.dispose();
    }
  });

  it.each(["revoked", "changed", "reduced", "newAssignment"])(
    "discards an interrupted delivery when its route is no longer valid (%s)",
    (reason) => {
      const kit = new ModelKit();
      const room = createRoom(kit, "Reception");
      const canvas = { dataset: {} } as HTMLCanvasElement;
      const people = ["a", "b"].map(id => ({ id, name: id, tint: "#74b8ca" }));
      const seats = ["a", "b"];
      const reception = liveReception(canvas, room.reception, seats, i => room.workstations[i].point("delivery"));
      const delivery = { key: "first", agentId: "a", receivedAt: "2026-12-15" };
      const state = { pending: [], receipts: [], deliveries: [delivery], assigned: [], muted: true, label: "", sharedLabel: "" };
      try {
        reception.update(state, people);
        for (let f = 0; f < 80; f++) reception.tick(f * 0.04, 0.04, false);
        expect(room.reception.courierState()).toMatchObject({ phase: "flying", started: 1 });
        reception.update(null, [], true);
        reception.tick(3.2, 0.04, reason === "reduced");
        if (reason === "revoked") reception.update(null, []);
        if (reason === "changed") seats.reverse();
        const current = reason === "newAssignment" ? { ...delivery, key: "second" } : delivery;
        reception.update({ ...state, deliveries: [current] }, people);
        reception.tick(4, 0.04, false);
        expect(room.reception.courierState()).toMatchObject({ active: null, drops: 0 });
        for (let f = 1; f <= 26; f++) reception.tick(4 + f * 0.04, 0.04, false);
        expect(room.reception.courierState()).toMatchObject({
          phase: "pickup", active: current.key, started: 2, drops: 0,
        });
        reception.update(null, []);
        reception.tick(6, 0.04, false);
        expect(room.reception.courierTracking()).toBeNull();
        expect(room.root.getObjectByName("dispatch-envelope")?.visible).toBe(false);
      } finally {
        reception.dispose();
        room.dispose();
        kit.dispose();
      }
    },
  );

  it("reacts at reception and only acknowledges a delivered letter at its assigned desk", () => {
    const kit = new ModelKit();
    const room = createRoom(kit, "Reception");
    const canvas = { dataset: {} } as HTMLCanvasElement;
    const people = ["a", "b"].map(id => ({ id, name: id, tint: "#74b8ca" }));
    const seats = ["a"];
    const reception = liveReception(canvas, room.reception, seats, () => room.workstations[0].point("delivery"));
    const state = { pending: [], receipts: [], deliveries: [], assigned: [], muted: true, label: "", sharedLabel: "" };
    let elapsed = 0;
    const advance = (frames: number, reduced = false) => {
      for (let i = 0; i < frames; i++) reception.tick(elapsed += 0.04, 0.04, reduced);
      return room.reception.courierState();
    };
    try {
      reception.update(state, people);
      room.reception.react("failed");
      expect(advance(15)).toMatchObject({ reaction: "failed", started: 0 });
      const drop = room.root.getObjectByName("courier-fluster")!;
      expect(drop.visible).toBe(true);
      expect(drop.scale.y).toBeCloseTo(0.073, 4);
      reception.update({ ...state, pending: ["x"], receipts: ["x"] }, people);
      expect(advance(1).reaction).toBe("waiting");
      expect(drop.visible).toBe(false);
      const deliveries = people.map(({id}) => ({ key: id, agentId: id, receivedAt: "2026-12-15" }));
      reception.update({ ...state, deliveries, receipts: ["x", "y"] }, people);
      expect(advance(1).reaction).toBe("received");
      expect(advance(25).phase).toBe("pickup");
      expect(reception.arrivalFor(0, elapsed)).toBeNull();
      expect(advance(92).drops).toBe(1);
      expect(reception.arrivalFor(0, elapsed)).not.toBeNull();
      expect(reception.arrivalFor(1, elapsed)).toBeNull();
      expect(JSON.parse(canvas.dataset.officeMailboxSlots!)).toEqual([{id: "a", count: 0}, {id: "b", count: 1}]);
      expect(advance(55).reaction).toBe("proud");
      expect(reception.arrivalFor(0, elapsed)).toBeNull();
      room.reception.react("failed");
      expect(advance(1, true)).toMatchObject({ reaction: "idle", drops: 1, started: 1 });
    } finally {
      reception.dispose();
      room.dispose();
      kit.dispose();
    }
  });
});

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
        const trim = skin === "christmas" ? "winter-conservatory" : "harvest-conservatory";
        room.setSkin(skin);
        const decoration = room.root.getObjectByName(trim)!;
        expect(decoration.visible).toBe(true);
        room.setSkin("default");
        expect(decoration.visible).toBe(false);
        room.setSkin(skin);
        expect(room.root.getObjectsByProperty("name", trim)).toEqual([decoration]);
        const blooms = room.root.getObjectsByProperty("name", "nursery-blossom");
        expect(blooms).toHaveLength(9);
        room.glasshouse.grow(1);
        expect(blooms[0].scale.x).toBeGreaterThan(blooms[8].scale.x);
        room.glasshouse.grow(6);
        expect(blooms.every(b => b.scale.x === 0.48)).toBe(true);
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

  it("keeps the falling letter clear of the mug, lamp, books and trays at every desk", () => {
    const kit = new ModelKit();
    const room = createRoom(kit, "Reception");
    const desk = room.reception;
    const mail = room.root.getObjectByName("dispatch-envelope")!;
    const hits = new Set<string>();
    try {
      for (const [i, station] of room.workstations.entries()) {
        const obstacles: Box3[] = [];
        const delivery = station.point("delivery");
        station.group.updateWorldMatrix(true, true);
        station.group.traverseVisible(item => {
          if (!(item instanceof Mesh)) return;
          const box = new Box3().setFromObject(item);
          if (box.max.y > delivery.y - 0.01) obstacles.push(box);
        });
        const key = String(i);
        desk.retainDeliveries(new Set([key]));
        desk.dispatch(key, station.point("delivery"));
        for (let frame = 0; frame < 160; frame++) {
          desk.tick(frame / 25, 1 / 25);
          if (frame < 80 || frame >= 94) continue;
          mail.updateWorldMatrix(true, true);
          const envelope = new Box3().setFromObject(mail);
          for (const box of obstacles) {
            if (envelope.intersectsBox(box)) {
              const center = station.group.worldToLocal(box.getCenter(new Vector3()));
              hits.add(i + " " + center.toArray().map(x => x.toFixed(2)).join(","));
            }
          }
        }
      }
      expect([...hits]).toEqual([]);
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
      const pickup = counter.mailboxes.pickupPoint("employee")!;
      counter.dispatch("assignment", recipient, pickup);
      expect(mail.getWorldPosition(new Vector3()).distanceTo(pickup.position)).toBeLessThan(1e-6);
      for (let i = 1; i <= 12; i++) counter.tick(i * 0.05, 0.05);
      const extended = mail.getWorldPosition(new Vector3());
      expect(extended.distanceTo(pickup.position)).toBeGreaterThan(0.3);
      counter.tick(0.65, 0.05);
      expect(counter.courierState().mailAtBeak).toBe(true);
      expect(mail.getWorldPosition(new Vector3()).distanceTo(extended)).toBeLessThan(1e-6);
      expect(mail.getWorldQuaternion(pickup.orientation.clone()).angleTo(pickup.orientation)).toBeLessThan(1e-6);
      expect(mail.getWorldScale(new Vector3()).x).toBeCloseTo(pickup.scale);
      for (let i = 14; i <= 40; i++) counter.tick(i * 0.05, 0.05);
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
