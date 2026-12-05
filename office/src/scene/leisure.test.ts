import { Vector3 } from "three";
import { expect, it } from "vitest";
import { LeisureDirector } from "./leisure";
import { OfficeTraffic } from "./traffic";
import { WaterBreak } from "./water-break";

function floorSpot(id: string, x: number, z: number) {
  const use = new Vector3(x, 0, z);
  return { id, use, approach: use };
}

function actorsAtDesks(random = Math.random) {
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
        plant: floorSpot("plant", 3, 2),
        sofa0: floorSpot("sofa-left", 7, 2),
        sofa1: floorSpot("sofa-right", 9, 2),
      },
      meeting: [],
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
  const director = new LeisureDirector(traffic, breaks, random);
  desks.forEach((_, i) => director.updateWork(i, "idle"));
  return { traffic, breaks, director };
}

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

it("selects another automatic break immediately when the preferred water outlet is occupied", () => {
  // After the scheduler delay and employee offset, the water candidate draws
  // the shortest weighted delay, then stretch. Other candidates draw longer delays.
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
