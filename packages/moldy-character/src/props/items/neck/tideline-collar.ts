import type { Recipe } from "../../recipe-builder";
import { backBand, cloth, mix, patch, path, point } from "../neck-shapes";

export const studio = "neck/tideline-collar";

export const recipe: Recipe = (g) => {
  const wing = [[0.015, -0.05, -0.112], [0.092, 0.049, -0.119], [0.198, 0.106, -0.057], [0.325, 0.154, 0.01], [0.444, 0.167, 0.071], [0.519, 0.162, 0.105]];
  backBand(g, 0.51, 0.138, 0.024, "#506c88");
  for (const side of [-1, 1]) {
    const cols = wing.map(([x, t, b]) => [side * x, t, b]);
    if (side < 0) cols.reverse();
    cloth(g, cols, "#46627c", 0.031, 0.021);
    path(g, cols.map(([x, t, b]) => [x, mix(b, t, 0.36)]), 0.06, 0.014, "#eedfbe", "fabric");
  }
  g.ell(point(0, -0.09, 0.065), [0.049, 0.042, 0.035], "#d69677", "fabric");
  patch(g, -0.015, -0.146, [[-0.033, 0.045], [0.015, 0.039], [0.05, -0.085], [0.004, -0.067], [-0.027, -0.093]], 0.032, "#dba588", "fabric", 0.066, 0.14);
};
