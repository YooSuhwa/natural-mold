import type { Recipe } from "../../recipe-builder";
import { cap, pipe } from "../hat-shapes";

export const studio = "hat/towel-coils";

export const recipe: Recipe = (g) => {
  const terry = "#f5ddbc",
    edge = "#d7ac85",
    seam = "#ead1af";
  cap(g, [0, 0.869, -0.017], [[0, -0.014], [0.42, -0.014], [0.445, 0.014], [0.424, 0.084], [0.387, 0.145], [0.309, 0.203], [0.164, 0.233], [0, 0.241]], terry, 0.035);
  g.ell([0, 0.985, 0.116], [0.418, 0.088, 0.261], terry, "fabric", [0.047, 0, 0.036]);
  pipe(g, [[-0.34, 0.965, 0.273], [-0.15, 0.951, 0.339], [0.104, 0.963, 0.359], [0.337, 0.996, 0.276]], 0.008, seam);
  for (const side of [-1, 1]) {
    const cx = side * 0.396,
      cy = 1.006;
    g.ell([cx, cy, 0.045], [0.151, 0.153, 0.213], terry, "fabric", [0, side * 0.15, side * 0.13]);
    g.ell([cx + side * 0.012, cy + 0.004, 0.189], [0.133, 0.138, 0.08], terry, "fabric", [0, side * 0.16, 0]);
    const spiral: number[][] = [];
    for (let j = 0; j <= 28; j++) {
      const u = j / 28,
        angle = u * Math.PI * 3.6 - 0.53,
        radius = 0.012 + 0.086 * u;
      spiral.push([cx + side * (0.012 + radius * Math.cos(angle)), cy + 0.008 + radius * Math.sin(angle), 0.265 - 0.038 * u * u]);
    }
    pipe(g, spiral, 0.01, edge);
  }
};
