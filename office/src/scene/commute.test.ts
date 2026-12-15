import { afterAll, beforeAll, expect, it, vi } from "vitest";
import { Commute, onShift, validShift } from "./commute";
import { bodyDimensions } from "../characters/moldy/shape";
import { ModelKit } from "./model";
import { officeFloor } from "./office-floor";
import { createRoom } from "./room";
import { OfficeTraffic } from "./traffic";

const kit = new ModelKit();
let room: ReturnType<typeof createRoom>;
beforeAll(() => {
  const brush = new Proxy({}, {
    get: (_, name) => name === "createLinearGradient" || name === "createRadialGradient"
      ? () => ({ addColorStop() {} }) : () => {},
  });
  vi.stubGlobal("document", { createElement: () => ({ getContext: () => brush }) });
  room = createRoom(kit, "접수");
});
afterAll(() => {
  room.dispose();
  kit.dispose();
  vi.unstubAllGlobals();
});

function office() {
  const floor = officeFloor(room);
  const shape = (["normal", "tall", "chubby", "mini"] as const);
  const occupant = (slot: number) => ({
    id: "agent-" + slot, radius: bodyDimensions(shape[slot % shape.length]).radius,
  });
  const traffic = new OfficeTraffic(floor, floor.desks.map((_, i) => occupant(i)));
  const commute = new Commute();
  const visited = new Set<number>();
  const busy = new Set<number>();
  function advance(seconds: number, working: boolean, reduced = false, reserved = false) {
    for (let frame = 0; frame < seconds * 20; frame++) {
      commute.tick(traffic, 0.05, (i) => working || busy.has(i) ? "on" : "off",
        occupant, reduced, reserved);
      traffic.tick(0.05);
      for (const [i, m] of traffic.members.entries()) {
        if (!m.active) continue;
        if (Math.abs(m.position.x - floor.doorways.entrance.x) < 0.24) {
          visited.add(i);
          expect(traffic.doors.entrance.openness).toBe(1);
        }
        for (const other of traffic.members.slice(i + 1)) {
          if (other.active && m.position.distanceTo(other.position) < m.radius + other.radius - 1e-5)
            throw Error("Intersecting commuters: " + m.id + " " + other.id);
        }
      }
    }
  }
  return { traffic, commute, visited, busy, advance };
}

it("uses local time at the exact minute, including overnight and disabled schedules", () => {
  const normal = { start: "09:00", end: "18:00" };
  const night = { start: "21:45", end: "05:15" };
  const at = (h: number, m: number) => new Date(2026, 11, 15, h, m);
  expect(validShift(normal)).toBe(true);
  for (const start of ["", "09", "24:05", "06:90", "18:00", null]) {
    expect(validShift({ start, end: normal.end })).toBe(false);
  }
  expect(onShift(normal, at(8, 59))).toBe(false);
  expect(onShift(normal, at(9, 0))).toBe(true);
  expect(onShift(normal, at(18, 0))).toBe(false);
  expect(onShift(night, at(21, 45))).toBe(true);
  expect(onShift(night, at(0, 15))).toBe(true);
  expect(onShift(night, at(5, 15))).toBe(false);
  expect(onShift(null, at(23, 59))).toBe(true);
});

it("sends six differently sized employees through the real doorway in both directions without overlap", () => {
  const { traffic, visited, advance, commute } = office();
  advance(96, false);
  expect(traffic.members.map(m => m.active)).toEqual(Array(6).fill(false));
  expect(visited.size).toBe(6);
  visited.clear();
  advance(96, true);
  expect(visited.size).toBe(6);
  expect(commute.active).toBe(false);
  expect(traffic.members.every((m, i) => m.occupied === traffic.floor.desks[i])).toBe(true);
});

it("keeps active workers, reserves the entrance and recalls only the requested teammate", () => {
  const { traffic, busy, advance, commute } = office();
  busy.add(2);
  advance(5, false, false, true);
  expect(commute.active).toBe(false);
  advance(88, false);
  expect(traffic.members.map(m => m.active)).toEqual([false, false, true, false, false, false]);
  busy.add(3);
  advance(20, false);
  expect(commute.stage(3)).toBeUndefined();
  expect(traffic.members[3].occupied).toBe(traffic.floor.desks[3]);
  expect(traffic.members.filter(m => m.active)).toHaveLength(2);
});

it("can recall a departing teammate and switch motion preferences mid-commute", () => {
  const { traffic, advance, commute } = office();
  advance(1, false);
  expect(commute.active).toBe(true);
  advance(12, true);
  expect(commute.active).toBe(false);
  advance(0.5, false, true);
  expect(traffic.members.some(m => m.active)).toBe(false);
  advance(0.5, true, true);
  expect(traffic.members.every(m => m.active)).toBe(true);
});
