import type { Recipe } from "../../recipe-builder";
import { point, straps } from "../neck-shapes";

export const studio = "neck/honey-sling";

export const recipe: Recipe = (g) => {
  const x = 0.022,
    y = -0.215,
    z = point(x, y, 0.095)[2];
  straps(g, [x - 0.094, -0.098, z], [x + 0.091, -0.101, z], "#956b47", 0.017, "fabric");
  g.lathe([x, y, z], [[0.076, -0.109], [0.104, -0.1], [0.119, -0.085], [0.122, -0.038], [0.126, 0.031], [0.116, 0.083], [0.087, 0.102], [0.084, 0.128]], "#c78d47", "ceramic");
  g.lathe([x, y, z], [[0.087, 0.089], [0.113, 0.093], [0.112, 0.108], [0.09, 0.142], [0.045, 0.155]], "#e4bd77", "fabric");
  g.ring([x, y + 0.103, z], 0.102, 0.009, "#97623d", "fabric", [Math.PI / 2, 0, 0]);
  g.ell([x, y - 0.016, z + 0.119], [0.077, 0.052, 0.013], "#f2ddae", "matte");
  g.ell([x, y - 0.02, z + 0.132], [0.028, 0.014, 0.008], "#95764c", "matte", [0, 0, -0.3]);
  g.ell([x - 0.011, y + 0.001, z + 0.132], [0.013, 0.017, 0.005], "#c4d7ce", "ceramic", [0, 0, 0.49]);
  g.ell([x + 0.009, y + 0.001, z + 0.132], [0.013, 0.016, 0.005], "#c4d7ce", "ceramic", [0, 0, -0.52]);
};
