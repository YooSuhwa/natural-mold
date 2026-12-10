import { expect, it } from "vitest";
import { Vector3 } from "three";
import { ReviewTraffic } from "./review-traffic";
import { OfficeTraffic } from "./traffic";

function station(id: string, x: number, z: number) {
  const use = new Vector3(x, 0, z);
  return { id, use, approach: use };
}

function office() {
  const desks = Array.from({ length: 6 }, (_, i) => {
    const x = i * 1.9;
    return {
      ...station("desk-" + i, x, -3),
      approach: new Vector3(x, 0, -1.8),
      chair: { left: x - 0.4, right: x + 0.4, back: -3.4, front: -2.6 },
    };
  });
  const approval = desks.map((_, i) => station("approval-" + i, i * 1.7, 3));
  const door = station("greenhouse", -6, -7);
  const sim = new OfficeTraffic(
    {
      desks,
      approval,
      meeting: [],
      presenter: station("board-presenter", 11, 2),
      meetingWait: [],
      boxes: desks.map((desk) => desk.chair),
      leisure: {},
      limits: { left: -10, right: 20, back: -10, front: 10 },
      doorways: { greenhouse: door.use, entrance: door.use },
      visits: { greenhouse: door, entrance: door },
      water: station("water", 14, 5),
      waterWait: station("water-wait", 16, 5),
    },
    desks.map((_, i) => ({ id: "actor-" + i, radius: i % 2 ? 0.53 : 0.33 })),
  );
  const line = new ReviewTraffic(sim, { x: 0, z: 5 });
  function advance(count = 280) {
    for (let i = 0; i < count; i++) {
      const previous = sim.members.map((m) => m.position.clone());
      line.tick();
      sim.tick(0.05);
      for (const [seat, actor] of sim.members.entries()) {
        expect(previous[seat].distanceTo(actor.position)).toBeLessThan(0.14);
        for (const other of sim.members.slice(seat + 1))
          expect(actor.position.distanceTo(other.position)).toBeGreaterThan(
            actor.radius + other.radius - 0.00001,
          );
      }
    }
    line.tick();
  }
  return { sim, line, advance };
}
function wait(target: number, actor?: number) {
  return {
    id: "wait-" + target,
    assignmentId: "assignment-" + target,
    agentId: actor === undefined ? undefined : "actor-" + actor,
  };
}
const yes = () => true;

it("assigns at most one real body to each of the first six authorized queue markers", () => {
  const { line, advance } = office();
  const approvals = [
    wait(1, 0),
    wait(2, 0),
    wait(3),
    wait(4, 9),
    wait(5, 1),
    wait(6, 2),
    wait(7, 3),
    wait(8, 4),
  ];
  line.update(approvals, (actor) => actor !== "actor-2");
  advance();
  expect(
    line.snapshot().map((r) => [r.targetId, r.agentId, r.place, r.arrived]),
  ).toEqual([
    ["wait-1", "actor-0", "approval-0", true],
    ["wait-5", "actor-1", "approval-4", true],
  ]);
  expect(line.owns(2)).toBe(false);
  line.update(approvals.slice(1), yes);
  advance();
  expect(line.snapshot().map((r) => [r.targetId, r.index, r.arrived])).toEqual([
    ["wait-2", 0, true],
    ["wait-5", 3, true],
    ["wait-6", 4, true],
    ["wait-7", 5, true],
  ]);
});

it("lets a returning actor finish their own trip, and yields to a nursery trip or seat reassignment", () => {
  const { sim, line, advance } = office();
  sim.send(0, sim.floor.water);
  sim.tick(0.2);
  line.update([wait(1, 0)], yes);
  expect(line.snapshot()).toEqual([]);
  sim.send(0, sim.floor.desks[0]);
  advance();
  expect(line.snapshot()[0].arrived).toBe(true);
  sim.send(0, sim.floor.visits.greenhouse);
  line.clear();
  expect(sim.members[0].target).toBe(sim.floor.visits.greenhouse);
  sim.setOccupant(0, { id: "replacement", radius: 0.45 });
  line.update([wait(1, 0)], yes);
  expect(line.owns(0)).toBe(false);
  expect(sim.members[0].occupied).toBe(sim.floor.desks[0]);
});

it("releases a displaced employee when an earlier request ends and the remaining approvals reorder", () => {
  const { sim, line, advance } = office();
  line.update([wait(1, 0), wait(2, 1), wait(3, 0)], yes);
  advance();
  line.update([wait(2, 1), wait(3, 0)], yes);
  advance(520);
  expect(line.snapshot().map((r) => [r.agentId, r.index, r.arrived])).toEqual([
    ["actor-1", 0, true],
    ["actor-0", 1, true],
  ]);
  line.update([wait(2, 1), wait(3, 0)], () => false);
  advance();
  expect(line.snapshot()).toEqual([]);
  expect(
    sim.members.slice(0, 2).every((m, i) => m.occupied === sim.floor.desks[i]),
  ).toBe(true);
});
