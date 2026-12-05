import { describe, expect, it } from "vitest";
import { Group } from "three";
import { deskFixture, dispenserFixture } from "./fixtures";

describe("local furniture positions", () => {
  it("keeps the base of every body size level with the seat cushion", () => {
    const desk = new Group();
    desk.position.set(-7.5, 0.08, -2.7);
    const seat = deskFixture(desk).point("seat");
    expect(seat.x).toBe(-7.5);
    expect(seat.y).toBeCloseTo(0.08 + 0.57 + 0.22 / 2);
    expect(seat.z).toBeCloseTo(-2.7 - 1.05);
  });
  it("turns the dispenser approach and its nozzle into the room with the cabinet", () => {
    const group = new Group();
    group.position.set(13.28, 0, -4.4);
    group.rotation.y = -Math.PI / 2;
    const water = dispenserFixture(group);
    const back = Math.min(...water.footprint()[0].map((p) => p.x));
    expect(water.point("approach").x).toBeLessThan(back);
    expect(water.point("nozzle").x).toBeLessThan(back);
    expect(water.point("approach").z).toBeCloseTo(group.position.z);
    expect(water.point("nozzle").y).toBeGreaterThan(water.point("tray").y);
  });
});
