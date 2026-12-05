import { expect, it } from "vitest";
import { clearPath, findRoute } from "./navigation";
import { bodyDimensions } from "../characters/moldy/shape";

const limits = { left: -5, right: 5, back: -5, front: 5 };
const wall = { left: -0.12, right: 0.12, back: -2, front: 2 };

it.each(["mini", "chubby"] as const)(
  "routes the entire %s body around the end of a wall",
  (shape) => {
    const r = bodyDimensions(shape).radius,
      start = { x: -2, z: 0 },
      goal = { x: 2, z: 0 };
    const points = findRoute(start, goal, r, [wall], limits)!;
    expect(points.length).toBeGreaterThan(1);
    let last = start;
    for (const p of points) {
      expect(clearPath(last, p, r, [wall])).toBe(true);
      last = p;
    }
    expect(last).toEqual(goal);
    expect(
      findRoute(start, goal, r, [{ ...wall, back: -5, front: 5 }], limits),
    ).toBeNull();
    expect(findRoute(start, { x: 0, z: 0 }, r, [wall], limits)).toBeNull();
  },
);
it("rejects diagonal corner cuts and passes outside a rounded corner", () => {
  const box = { left: 0, right: 2, back: 0, front: 2 };
  expect(clearPath({ x: -1, z: 0 }, { x: 0, z: -1 }, 0.75, [box])).toBe(false);
  expect(clearPath({ x: -1, z: 0 }, { x: 0, z: -1 }, 0.68, [box])).toBe(true);
});
