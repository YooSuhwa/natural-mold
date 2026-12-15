import { Group, Vector3 } from "three";
import { expect, it } from "vitest";
import { bodyDimensions } from "../characters/moldy/shape";
import { deskFixture } from "./fixtures";
import { bounds, type FloorBox } from "./navigation";
import type { officeFloor } from "./office-floor";
import { OfficeTraffic } from "./traffic";

const small = bodyDimensions("mini").radius;
const large = bodyDimensions("chubby").radius;

function standing(id: string, x: number, z: number) {
  const use = new Vector3(x, 0, z);
  return { id, use, approach: use };
}

type Desks = ReturnType<typeof officeFloor>["desks"];

function deskAt(id: string, x: number, seatZ: number) {
  const group = new Group();
  group.position.set(x, 0, seatZ + 1.47);
  const fixture = deskFixture(group);
  const [table, chair] = fixture.footprint().map(bounds);
  return {
    desk: {
      id,
      chair,
      use: fixture.point("seat"),
      approach: fixture.point("approach"),
    },
    table,
  };
}

function traffic(desks: Desks, boxes: FloorBox[]) {
  const water = standing("water", 4.5, -1.47);
  const entrance = new Vector3(-8, 0, -2),
    greenhouse = new Vector3(-8, 0, 3);
  return new OfficeTraffic(
    {
      limits: { left: -8, right: 8, back: -6, front: 6 },
      boxes: [...boxes, ...desks.map((desk) => desk.chair)],
      desks,
      leisure: {},
      meeting: [],
      presenter: standing("board-presenter", 0, -4),
      meetingWait: [],
      approval: [],
      water,
      waterWait: standing("water-wait", 2, 2),
      doorways: { entrance, greenhouse },
      visits: {
        entrance: standing("entrance", -7, -2),
        greenhouse: standing("greenhouse", -7, 3),
      },
    },
    desks.map((desk) => ({ id: desk.id, radius: small })),
  );
}

it("accelerates from rest and brakes before stopping at a freestanding fixture", () => {
  const { desk, table } = deskAt("desk-0", 0, -1.47);
  const sim = traffic([desk], [table]);
  const actor = sim.members[0];
  sim.send(0, sim.floor.water);
  const speeds: number[] = [];
  for (let frame = 0; frame < 200; frame++) {
    sim.tick(0.04);
    speeds.push(actor.speed);
    if (actor.occupied === sim.floor.water && actor.phase === "using") break;
  }
  expect(actor.occupied).toBe(sim.floor.water);
  expect(speeds[0]).toBeGreaterThan(0);
  expect(speeds[0]).toBeLessThan(speeds[1]);
  expect(speeds.at(-1)).toBe(0);
  expect(speeds.at(-2)!).toBeLessThan(Math.max(...speeds) / 2);
});

it("resizes at the assigned chair without moving or releasing its occupant", () => {
  const { desk, table } = deskAt("desk-0", 0, -1.47);
  const sim = traffic([desk], [table]);
  expect(sim.tryResize(0, large)).toBe(true);
  expect(sim.members[0].position).toEqual(desk.use);
  expect(sim.members[0].occupied).toBe(desk);
  expect(sim.members[0].radius).toBe(large);
});

it("keeps a smaller body through a narrow section and grows once the remaining route fits", () => {
  const { desk } = deskAt("desk-0", 0, -1.47);
  const aisleEdge = { left: 2.85, right: 3.05, back: -0.8, front: -0.45 };
  const sim = traffic([desk], [aisleEdge]);
  const member = sim.members[0];
  sim.send(0, sim.floor.water);
  for (let i = 0; i < 3; i++) sim.tick(0.2);
  expect(member.phase).toBe("walking");
  const path = member.path;
  const position = member.position.clone();
  expect(sim.tryResize(0, large)).toBe(false);
  expect(member.radius).toBe(small);
  expect(member.position).toEqual(position);
  expect(member.path).toBe(path);
  for (let i = 0; i < 16 && member.position.x < 3.95; i++) sim.tick(0.2);
  expect(member.position.x).toBeGreaterThanOrEqual(3.95);
  expect(sim.tryResize(0, large)).toBe(true);
  expect(member.journey).toBe(sim.floor.water);
  expect(member.path).toBe(path);
  sim.tick(0.2);
  sim.tick(0.2);
  expect(member.occupied).toBe(sim.floor.water);
  expect(member.radius).toBe(large);
  expect(sim.tryResize(0, small)).toBe(true);
  expect(member.phase).toBe("using");
});

it("protects a passing coworker's existing reservation when a stationary member grows", () => {
  const { desk } = deskAt("desk-0", 0, 0);
  const sim = traffic([desk, deskAt("desk-1", -3, 1.25).desk], []);
  sim.send(1, standing("approval", 3, 1.25));
  for (let i = 0; i < 3; i++) sim.tick(0.2);
  expect(sim.members[1].phase).toBe("walking");
  expect(sim.tryResize(0, large)).toBe(false);
  for (let i = 0; i < 16; i++) sim.tick(0.2);
  expect(sim.tryResize(0, large)).toBe(true);
  expect(sim.members[0].occupied).toBe(desk);
});

it("keeps the chair reserved and maintains the current leg when growing during departure or arrival", () => {
  const { desk, table } = deskAt("desk-0", 0, -1.47);
  const sim = traffic([desk], [table]);
  const member = sim.members[0];
  sim.send(0, sim.floor.water);
  sim.tick(0.1);
  expect(member.phase).toBe("leaving");
  expect(sim.tryResize(0, large)).toBe(true);
  expect(member.occupied).toBe(desk);
  expect(member.journey).toBe(sim.floor.water);
  for (let i = 0; i < 16; i++) sim.tick(0.2);
  expect(member.occupied).toBe(sim.floor.water);
  expect(sim.tryResize(0, small)).toBe(true);
  sim.send(0, desk);
  for (let i = 0; i < 80 && member.phase !== "entering"; i++) sim.tick(0.04);
  expect(member.phase).toBe("entering");
  expect(sim.tryResize(0, large)).toBe(true);
  expect(member.occupied).toBe(desk);
  for (let i = 0; i < 6; i++) sim.tick(0.2);
  expect(member.position).toEqual(desk.use);
  expect(member.phase).toBe("using");
});
