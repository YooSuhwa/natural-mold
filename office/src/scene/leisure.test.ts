import { Vector3 } from "three";
import { expect, it } from "vitest";
import { LeisureDirector } from "./leisure";
import { OfficeTraffic } from "./traffic";
import { WaterBreak } from "./water-break";

function floorSpot(id: string, x: number, z: number) {
  const use = new Vector3(x, 0, z);
  return { id, use, approach: use };
}

function actorsAtDesks(random = Math.random, winter = false) {
  const desks = [0, 1, 2, 3, 4, 5].map((i) => ({
    ...floorSpot("desk-" + i, i * 2, -2),
    chair: { left: i * 2 - 0.4, right: i * 2 + 0.4, back: -2.4, front: -1.6 },
  }));
  const door = floorSpot("door", -8, -7);
  const water = floorSpot("water", 2, 4);
  const traffic = new OfficeTraffic(
    {
      desks,
      boxes: [],
      limits: { left: -10, right: 20, back: -10, front: 10 },
      leisure: {
        coffee: floorSpot("coffee", 3, 5),
        coffeeQueue0: floorSpot("queue-0", 1, 5),
        coffeeQueue1: floorSpot("queue-1", -1, 5),
        coffeeQueue2: floorSpot("queue-2", -3, 5),
        window: floorSpot("window", 7, -5),
        windowFriend: floorSpot("windowFriend", 9, -5),
        plant: floorSpot("plant", 3, 2),
        sofa0: floorSpot("sofa-left", 7, 2),
        sofa1: floorSpot("sofa-right", 9, 2),
      },
      meeting: [],
      presenter: floorSpot("board-presenter", 0, -4),
      meetingWait: [],
      approval: [],
      water,
      waterWait: floorSpot("water-wait", 5, 4),
      doorways: { entrance: door.use, greenhouse: door.use },
      visits: { entrance: door, greenhouse: door },
    },
    desks.map((d) => ({ id: d.id, radius: 0.31 })),
  );
  const breaks = new WaterBreak(traffic);
  const director = new LeisureDirector(traffic, breaks, random, undefined, undefined, () => winter);
  desks.forEach((_, i) => director.updateWork(i, "idle"));
  return { traffic, breaks, director };
}

it("preserves an ongoing break through a busy read but never starts another or ignores incoming work", () => {
  const { director, breaks } = actorsAtDesks();
  expect(director.request("sofaChat", 0, 1)).toBe(true);
  const original = director.views()[0];
  director.updateWork(0, "unknown", true);
  director.updateWork(1, "unknown", true);
  director.updateWork(2, "unknown", true);
  expect(director.views()[0]?.id).toBe(original.id);
  expect(breaks.work[2]).toBe("unknown");
  expect(director.request("window", 2)).toBe(false);
  director.updateWork(1, "busy", true);
  expect(director.views()).toHaveLength(0);
});

it("cancels a break when the active list is missing and the live timeline is no longer verified", () => {
  const { director } = actorsAtDesks();
  expect(director.request("window", 0)).toBe(true);
  director.updateWork(0, "unknown", false);
  expect(director.views()).toHaveLength(0);
});

it("reserves separate winter window spots, releases both on work and never recruits busy peers", () => {
  const { director, traffic } = actorsAtDesks(Math.random, true);
  director.updateWork(1, "busy");
  expect(director.request("window", 0)).toBe(true);
  expect(director.views()[0].actors).toEqual([0, 2]);
  expect(traffic.members[2].target).toBe(traffic.floor.leisure.windowFriend);
  expect(director.request("window", 3)).toBe(false);
  director.updateWork(2, "busy");
  expect(director.views()).toHaveLength(0);
  expect(traffic.members[0].target).toBe(traffic.floor.desks[0]);
  for (const i of [0, 4, 5]) director.updateWork(i, "busy");
  expect(director.request("window", 3)).toBe(true);
  expect(director.views()[0].actors).toEqual([3]);
});

it("skips an occupied outlet for leisure, while the explicit water rehearsal can queue", () => {
  const { director, breaks } = actorsAtDesks();
  expect(director.request("plant", 0)).toBe(true);
  expect(director.request("water", 1)).toBe(false);
  expect(breaks.waiting).toEqual([]);
  expect(director.requestWaterBreak(1)).toBe(true);
  expect(breaks.waiting).toEqual([1]);
  director.cancel(0);
  expect(breaks.owner).toBe(1);
  expect(director.request("water", 2)).toBe(false);
  expect(director.request("coffee", 2)).toBe(true);
  director.reset();
  expect(breaks.outletFree).toBe(true);
  expect(director.snapshot().work).toEqual(Array(6).fill("unknown"));
  expect(director.snapshot().claims).toEqual([]);
  expect(director.request("nap", 3)).toBe(false);
});

it("keeps coffee in FIFO order and preserves existing work when an actor opens their wardrobe", () => {
  const { director } = actorsAtDesks();
  for (const i of [0, 1, 2, 3])
    expect(director.request("coffee", i)).toBe(true);
  expect(director.request("coffee", 4)).toBe(false);
  director.setEditing(0, true);
  expect(director.views()[0].phase).toBe("approaching");
  director.updateWork(0, "busy");
  expect(director.views().map((r) => [r.actors[0], r.phase])).toEqual([
    [1, "approaching"],
    [2, "queued"],
    [3, "queued"],
  ]);
  director.updateWork(2, "unknown");
  director.updateWork(1, "busy");
  expect(director.views().map((r) => [r.actors[0], r.phase])).toEqual([
    [3, "approaching"],
  ]);
});

it("cancels both partners and releases both seats when the invited actor takes work", () => {
  const { director, traffic } = actorsAtDesks();
  expect(director.request("sofaChat", 5, 4)).toBe(true);
  expect(director.request("sofaChat", 3, 2)).toBe(false);
  director.updateWork(4, "busy");
  expect(director.views()).toEqual([]);
  expect(
    [4, 5].every((i) => traffic.members[i].target === traffic.floor.desks[i]),
  ).toBe(true);
  expect(director.request("sofaChat", 3, 2)).toBe(true);
});

it("vacates a desk without leaving a collision body, a leisure partner or a stale work status", () => {
  const { director, traffic, breaks } = actorsAtDesks();
  expect(director.request("sofaChat", 0, 1)).toBe(true);
  director.setEditing(0, true);
  traffic.tick(0.2);
  director.retire(0);
  traffic.setOccupant(0, null);
  expect(director.views()).toEqual([]);
  expect(director.snapshot().claims).toEqual([]);
  expect(traffic.members[1].target).toBe(traffic.floor.desks[1]);
  expect(traffic.members[0]).toMatchObject({
    id: "",
    active: false,
    occupied: null,
    journey: null,
    path: [],
  });
  director.updateWork(0, "idle");
  expect(breaks.work[0]).toBe("unknown");
  expect(director.request("stretch", 0)).toBe(false);
  expect(breaks.request(0)).toBe(false);

  traffic.send(2, traffic.floor.desks[0]);
  for (let i = 0; i < 100; i++) traffic.tick(0.2);
  expect(traffic.members[2].occupied).toBe(traffic.floor.desks[0]);
  traffic.send(2, traffic.floor.desks[2]);
  for (let i = 0; i < 100; i++) traffic.tick(0.2);

  traffic.setOccupant(0, { id: "incoming-employee", radius: 0.51 });
  expect(traffic.members[0]).toMatchObject({
    id: "incoming-employee",
    active: true,
    radius: 0.51,
    occupied: traffic.floor.desks[0],
    phase: "using",
  });
  expect(traffic.members[0].position).toEqual(traffic.floor.desks[0].use);
  expect(director.request("nap", 0)).toBe(false);
  director.updateWork(0, "idle");
  expect(director.request("nap", 0)).toBe(true);
});

it("hands the water outlet to its waiting employee when the current owner leaves the room", () => {
  const { director, traffic, breaks } = actorsAtDesks();
  expect(director.requestWaterBreak(0)).toBe(true);
  expect(director.requestWaterBreak(3)).toBe(true);
  director.retire(0);
  traffic.setOccupant(0, null);
  expect(breaks.owner).toBe(3);
  expect(breaks.waiting).toEqual([]);
  expect(director.views().map((r) => r.actors)).toEqual([[3]]);
});

it("selects another automatic break immediately when the preferred water outlet is occupied", () => {
  const draws = [0, 0, 0.001, 1, 0.001, 0.001, 0.99];
  const { director, traffic, breaks } = actorsAtDesks(
    () => draws.shift() ?? 0.001,
  );
  expect(director.request("water", 0)).toBe(true);
  for (let i = 2; i < 6; i++) director.updateWork(i, "unknown");
  director.setAutomatic(true);
  for (let i = 0; i < 12; i++) {
    traffic.tick(0.2);
    director.tick(0.2, "noon");
  }
  expect(director.views().map((r) => r.key)).toEqual(["water", "stretch"]);
  expect(breaks.waiting).toEqual([]);
});

it("reserves both partners during a return and drops a suggestion if either gets work", () => {
  const { traffic, director } = actorsAtDesks();
  expect(director.request("coffee", 0)).toBe(true);
  for (let i = 0; i < 40; i++) { traffic.tick(.03); director.tick(.03, "noon"); }
  expect(director.suggest("sofaChat", 0, 1)).toBe(true);
  expect(director.pending(1)).toBe("sofaChat");
  expect(director.suggest("sofaChat", 0, 0)).toBe(false);
  director.updateWork(1, "busy");
  expect(director.pending(0)).toBeUndefined();
  expect(director.suggest("sofaChat", 0, 1)).toBe(false);
  expect(director.suggest("sofaChat", 0, 2)).toBe(true);
  for (let i = 0; i < 300 && !director.views().length; i++) {
    traffic.tick(.03); director.tick(.03, "morning");
  }
  expect(director.views()).toMatchObject([{ key: "sofaChat", actors: [0, 2] }]);
  director.cancel(2);
  expect(director.views()).toHaveLength(0);
  expect(director.pending(0)).toBeUndefined();
});

it("queues a suggested break for a claimed seat without interrupting its owner", () => {
  const { traffic, director } = actorsAtDesks();
  expect(director.suggest("window", 0)).toBe(true);
  expect(director.suggest("window", 2)).toBe(true);
  expect(director.views()).toMatchObject([{ key: "window", actors: [0] }]);
  expect(director.pending(2)).toBe("window");
  director.retire(0);
  traffic.tick(.03);
  director.tick(.03, "evening");
  expect(director.views()).toMatchObject([{ key: "window", actors: [2] }]);
  director.cancelAll();
  expect(director.pending(2)).toBeUndefined();
});
