import type { Recipe } from "../../recipe-builder";
import { cap } from "../hat-shapes";

export const studio = "hat/sleepingTassel";

export const recipe: Recipe = (g) => {
  const o = [-0.02, 0.858, -0.022];
  const stations = [
    [-0.02, 0.853, 0.394, 0.386], [-0.02, 0.89, 0.42, 0.408], [-0.016, 0.952, 0.421, 0.389],
    [-0.001, 1.015, 0.385, 0.347], [0.044, 1.073, 0.306, 0.286], [0.117, 1.122, 0.223, 0.215],
    [0.221, 1.145, 0.138, 0.148], [0.323, 1.124, 0.094, 0.105], [0.404, 1.082, 0.064, 0.067],
    [0.456, 1.019, 0.037, 0.04], [0.471, 0.974, 0.015, 0.018],
  ];
  const rows = stations.map((s, i) => {
    const before = stations[Math.max(0, i - 1)],
      after = stations[Math.min(stations.length - 1, i + 1)];
    const dx = after[0] - before[0],
      dy = after[1] - before[1],
      l = Math.hypot(dx, dy),
      row: number[][] = [];
    for (let j = 0; j <= 36; j++) {
      const a = (2 * Math.PI * j) / 36,
        v = s[2] * Math.sin(a);
      row.push([s[0] + (dy / l) * v, s[1] - (dx / l) * v, -0.02 + s[3] * Math.cos(a)]);
    }
    return row;
  });
  g.surface(rows, "#a395bc", "fabric", 0.008);
  g.rod([0.47, 0.982, -0.018], [0.478, 0.933, 0.004], 0.017, 0.014, "#e4cba2", "fabric");
  g.ell([0.477, 0.899, 0.008], [0.051, 0.057, 0.052], "#ecd9ba", "fabric");
  cap(g, o, [[0.374, -0.016], [0.416, -0.012], [0.435, 0.008], [0.438, 0.046], [0.426, 0.064], [0.41, 0.066]], "#d2c3d6");
  const moon = [[-0.013, 0.06], [-0.043, 0.044], [-0.058, 0.012], [-0.05, -0.026], [-0.019, -0.047], [0.018, -0.045], [0.046, -0.022], [0.018, -0.022], [-0.009, -0.006], [-0.02, 0.018]];
  g.plate([-0.094, 0.98, 0.389], moon, 0.016, 0.006, "#efdbaf", "fabric", [-0.49, -0.22, 0.18]);
};
