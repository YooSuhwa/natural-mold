import { describe, expect, it } from "vitest";
import { bodyDimensions } from "../characters/moldy/shape";
import { AutomaticDoor } from "./automatic-door";

const doorway = { x: -14, z: 5.5 };
const dt = 1 / 60;

function person(offset: number, radius: number) {
  return { position: { x: doorway.x + offset, z: doorway.z }, radius };
}

function walk(
  door: AutomaticDoor,
  member: ReturnType<typeof person>,
  goalX: number,
) {
  const fractions = [];
  for (let i = 0; i < 900 && member.position.x !== goalX; i++) {
    door.advance(dt, [member]);
    const dx = goalX - member.position.x;
    const next = {
      x: member.position.x + Math.sign(dx) * Math.min(Math.abs(dx), 2.2 * dt),
      z: member.position.z,
    };
    if (door.allowsStep(member.position, next, member.radius)) {
      member.position = next;
    }
    if (Math.abs(member.position.x - doorway.x) <= member.radius) {
      expect(door.openness, "body overlaps threshold").toBe(1);
    }
    fractions.push(door.openness);
  }
  expect(member.position.x).toBe(goalX);
  return fractions;
}

function settle(door: AutomaticDoor, members: ReturnType<typeof person>[]) {
  for (let i = 0; i < 180; i++) door.advance(dt, members);
}

describe("automatic office door", () => {
  it.each(["mini", "chubby"] as const)(
    "opens before the %s body enters from either side and closes after it clears the opening",
    (shape) => {
      const door = new AutomaticDoor(doorway);
      const member = person(3, bodyDimensions(shape).radius);
      expect(door.openness).toBe(0);
      for (const side of [-1, 1]) {
        const fractions = walk(door, member, doorway.x + side * 3);
        expect(fractions.some((n) => n > 0 && n < 1)).toBe(true);
        expect(fractions).toContain(1);
        settle(door, [member]);
        expect(door.openness).toBe(0);
      }
    },
  );

  it("holds for a stationary body and reopens for the next arrival while closing", () => {
    const door = new AutomaticDoor(doorway);
    const radius = bodyDimensions("chubby").radius;
    const first = person(-3, radius);
    walk(door, first, doorway.x);
    settle(door, [first]);
    expect(door.openness).toBe(1);
    // As the first person clears the sensor, another approaches from inside.
    const away = person(3, radius);
    for (let i = 0; i < 180 && door.openness === 1; i++) {
      door.advance(dt, [away]);
    }
    expect(door.openness).toBeGreaterThan(0);
    expect(door.openness).toBeLessThan(1);
    const second = person(radius + 0.1, radius);
    walk(door, second, doorway.x - 3);
    settle(door, [second]);
    expect(door.openness).toBe(0);
  });
});
