import type { Recipe } from "../../recipe-builder";
import { backBand, cloth, mix, path, point } from "../neck-shapes";

export const studio = "neck/petal-collar";

export const recipe: Recipe = (g) => {
  backBand(g, 0.506, 0.129, 0.022, "#d9bfd0");
  const wing = [[0.012, 0.092, -0.006], [0.072, 0.129, -0.084], [0.137, 0.146, -0.116], [0.211, 0.155, -0.105], [0.257, 0.16, -0.069], [0.293, 0.165, -0.021], [0.349, 0.169, -0.049], [0.399, 0.167, -0.034], [0.455, 0.163, 0.007], [0.514, 0.166, 0.086]];
  for (const side of [-1, 1]) {
    const cols = wing.map(([x, t, b]) => [side * x, t, b]);
    if (side < 0) cols.reverse();
    cloth(g, cols, "#f5e2d1", 0.031, 0.028);
    path(g, cols.map(([x, t, b]) => [x, mix(b, t, 0.105)]), 0.044, 0.01, "#d3aaab", "fabric");
  }
  g.ell(point(0, 0.046, 0.067), [0.042, 0.039, 0.025], "#b88386", "ceramic");
};
