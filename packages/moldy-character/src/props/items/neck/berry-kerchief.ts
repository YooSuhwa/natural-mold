import type { Recipe } from "../../recipe-builder";
import { backBand, cloth, mix, patch, path, point } from "../neck-shapes";

export const studio = "neck/berry-kerchief";

export const recipe: Recipe = (g) => {
  const cols = [[-0.55, 0.143, 0.12], [-0.46, 0.143, 0.083], [-0.33, 0.117, 0.023], [-0.16, 0.104, -0.093], [-0.024, 0.107, -0.207], [0.025, 0.105, -0.203], [0.18, 0.109, -0.096], [0.36, 0.124, 0.014], [0.49, 0.132, 0.085], [0.54, 0.138, 0.111]];
  backBand(g, 0.53, 0.126, 0.024, "#af5454");
  cloth(g, cols, "#c46661", 0.033, 0.037);
  path(g, cols.slice(1, -1).map(([x, top, bottom]) => [x, mix(bottom, top, 0.22)]), 0.054, 0.01, "#f5cfab", "fabric");
  g.ell(point(0.435, 0.04, 0.035), [0.069, 0.052, 0.05], "#aa5151", "fabric", [0, 0.36, -0.36]);
  patch(g, 0.458, -0.037, [[-0.038, 0.074], [0.03, 0.056], [0.052, -0.066], [0.015, -0.037], [-0.008, -0.067]], 0.033, "#c46a62", "fabric", 0.062, 0.14);
};
