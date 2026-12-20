import type { Recipe } from "../../recipe-builder";
import { cheek, laid, officeFace, oval, stroke } from "../face-shapes";
import { grown } from "../shapes";

export const studio = "face/orbital";

const GROW = 1.35;

function star4(size: number) {
  return [[0, size], [0.24 * size, 0.24 * size], [0.77 * size, 0], [0.24 * size, -0.2 * size], [0, -size], [-0.25 * size, -0.22 * size], [-0.76 * size, 0], [-0.25 * size, 0.23 * size]];
}

export const recipe: Recipe = (tools) => {
  const b = cheek(0.444, 0.414, 0.024, officeFace);
  const g = grown(tools, b.origin, GROW);
  g.ell(b.origin, [0.075, 0.067, 0.023], "#bd9875", "ceramic", b.rotation);
  const orbit = oval(0, 0, 0.111, 0.038, 25).map((p) => [p[0] * 0.94 - p[1] * 0.34, p[0] * 0.34 + p[1] * 0.94]);
  stroke(g, b, orbit.concat([orbit[0]]), 0.011, "#dbb77f", "metal", 0.021);
  const near = cheek(0.444 + (0.359 - 0.444) * GROW, 0.414 + (0.469 - 0.414) * GROW, 0.014, officeFace);
  laid(grown(tools, near.origin, GROW), near, star4(0.041), 0.014, 0.003, "#d4ac73", "metal");
  const far = cheek(-0.44, 0.419, 0.014, officeFace);
  laid(grown(tools, far.origin, GROW), far, star4(0.047), 0.016, 0.003, "#d6af80", "metal");
};
