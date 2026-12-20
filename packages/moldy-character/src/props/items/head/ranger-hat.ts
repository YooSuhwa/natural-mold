import type { Recipe } from "../../recipe-builder";
import { cap, pipe } from "../hat-shapes";

export const studio = "hat/ranger-hat";

export const recipe: Recipe = (g) => {
  const origin = [-0.032, 0.88, -0.028];
  const brim: number[][][] = [];
  for (let i = 0; i <= 8; i++) {
    const u = i / 8,
      row: number[][] = [];
    for (let j = 0; j <= 48; j++) {
      const a = (j / 48) * Math.PI * 2,
        side = Math.cos(a),
        roll = Math.pow(Math.max(0, side), 2.5);
      const x = -0.023 + side * (0.35 + 0.254 * u) - 0.082 * roll * u * u;
      const z = -0.02 + Math.sin(a) * (0.336 + 0.18 * u);
      const y = 0.925 - 0.036 * u + 0.018 * u * u + 0.172 * roll * u * u - 0.025 * Math.sin(a) * u;
      row.push([x, y, z]);
    }
    brim.push(row);
  }
  g.surface(brim, "#c5a878", "fabric", 0.023);
  pipe(g, brim[brim.length - 1], 0.009, "#ad8c5b");
  cap(g, origin, [[0, 0], [0.355, 0], [0.432, 0.027], [0.428, 0.084], [0.391, 0.159], [0.37, 0.247], [0.339, 0.313], [0.297, 0.34], [0.244, 0.349], [0.17, 0.338], [0.092, 0.315], [0, 0.306]], "#d7bb87", -0.032);
  cap(g, origin, [[0.419, 0.049], [0.432, 0.052], [0.431, 0.072], [0.413, 0.116], [0.407, 0.127], [0.395, 0.127], [0.41, 0.086], [0.419, 0.049]], "#695e45", -0.032);
  g.ring([0.202, 0.97, 0.339], 0.036, 0.008, "#ebbd73", "metal", [0, 0.52, 0.1], [1.1, 0.78, 1]);
  g.ell([0.51, 1.022, 0.124], [0.03, 0.032, 0.021], "#af8758", "metal", [0, 0.55, 0]);
};
