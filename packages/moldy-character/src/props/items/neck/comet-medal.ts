import type { Recipe } from "../../recipe-builder";
import { backBand, cloth, mix, patch, path, point } from "../neck-shapes";

export const studio = "neck/comet-medal";

export const recipe: Recipe = (g) => {
  const blue = "#55788c",
    seam = "#d9bc85";
  backBand(g, 0.464, 0.111, 0.018, blue);
  for (const side of [-1, 1]) {
    const cols = [[0.015, -0.073, -0.108], [0.092, 0.001, -0.067], [0.21, 0.076, -0.002], [0.336, 0.11, 0.064], [0.465, 0.127, 0.099]].map(([x, t, b]) => [side * x, t, b]);
    if (side < 0) cols.reverse();
    cloth(g, cols, blue, 0.032, 0.012);
    path(g, cols.map(([x, t, b]) => [x, mix(b, t, 0.32)]), 0.055, 0.008, seam, "fabric");
  }
  g.ring(point(0, -0.105, 0.052), 0.023, 0.009, "#b69355", "metal");
  const c = point(0, -0.222, 0.049);
  g.ell(c, [0.115, 0.117, 0.036], "#c59b58", "metal");
  g.ring([0, c[1], c[2] + 0.021], 0.092, 0.008, "#e0be77", "metal");
  patch(g, 0, -0.218, [[0, 0.067], [0.012, 0.028], [0.05, 0.043], [0.027, 0.011], [0.062, -0.007], [0.022, -0.014], [0.028, -0.057], [-0.002, -0.024], [-0.037, -0.06], [-0.022, -0.012], [-0.06, 0.004], [-0.019, 0.018]], 0.015, "#f1d492", "metal", 0.094, -0.13);
};
