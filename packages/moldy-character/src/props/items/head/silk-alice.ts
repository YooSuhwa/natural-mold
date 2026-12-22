import type { Recipe } from "../../recipe-builder";
import { pipe } from "../hat-shapes";

export const studio = "hat/silkAlice";

export const recipe: Recipe = (g) => {
  const points: number[][] = [],
    edging: number[][] = [],
    n = 18;
  for (let i = 0; i <= n; i++) {
    const a = -1.4 + (2.8 * i) / n;
    points.push([0.699 * Math.sin(a), 0.274 + 0.691 * Math.cos(a), 0.09 + 0.036 * Math.cos(a)]);
    edging.push([0.699 * Math.sin(a), 0.275 + 0.692 * Math.cos(a), 0.128 + 0.034 * Math.cos(a)]);
  }
  pipe(g, points, 0.044, "#ac6379");
  pipe(g, edging, 0.014, "#d78591");
  const loop = [[0, -0.027], [-0.035, 0.01], [-0.098, 0.09], [-0.165, 0.112], [-0.201, 0.08], [-0.192, 0.009], [-0.171, -0.033], [-0.105, -0.045], [-0.047, -0.027]];
  g.plate([0.306, 0.941, 0.17], loop, 0.085, 0.018, "#da8a99", "fabric", [0.03, -0.22, -0.42]);
  g.plate([0.31, 0.941, 0.173], loop.map((p) => [-p[0], p[1]]), 0.09, 0.018, "#c4748a", "fabric", [-0.08, 0.3, 0.2]);
  pipe(g, [[0.303, 0.946, 0.217], [0.237, 0.978, 0.226], [0.186, 1.02, 0.242]], 0.011, "#edacaf");
  pipe(g, [[0.321, 0.944, 0.222], [0.385, 0.962, 0.218], [0.439, 0.972, 0.211]], 0.01, "#e79ba4");
  g.ell([0.306, 0.95, 0.213], [0.053, 0.06, 0.055], "#a95c72", "fabric", [0, 0, -0.26]);
};
