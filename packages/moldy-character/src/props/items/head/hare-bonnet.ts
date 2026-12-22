import type { Recipe } from "../../recipe-builder";
import { cap, pipe } from "../hat-shapes";

export const studio = "hat/hare-bonnet";

export const recipe: Recipe = (g) => {
  const linen = "#efdbc6",
    lining = "#dbaaa1",
    trim = "#c79e8b";
  cap(g, [0, 0.872, -0.015], [[0, -0.02], [0.418, -0.02], [0.442, 0.017], [0.424, 0.084], [0.375, 0.16], [0.268, 0.22], [0.12, 0.251], [0, 0.257]], linen, -0.045);
  for (const side of [-1, 1]) {
    const x = side * 0.174,
      lean = -side * (side < 0 ? 0.34 : 0.215);
    const y = side < 0 ? 1.207 : 1.219;
    g.ell([x, y, -0.004], [0.069, 0.183, 0.06], linen, "fabric", [0.06, 0, lean]);
    g.ell([x + side * 0.004, y + 0.013, 0.045], [0.041, 0.129, 0.021], lining, "fabric", [0.06, 0, lean]);
    g.ell([side * 0.388, 0.878, 0.084], [0.082, 0.1, 0.142], linen, "fabric", [0, side * 0.23, -side * 0.18]);
  }
  pipe(g, [[-0.4, 0.867, 0.137], [-0.327, 0.889, 0.256], [-0.159, 0.907, 0.352], [0, 0.907, 0.393], [0.157, 0.901, 0.365], [0.337, 0.872, 0.26], [0.4, 0.843, 0.141]], 0.012, trim);
};
