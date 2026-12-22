import type { Recipe } from "../../recipe-builder";
import { fruitsInlay, grown } from "../shapes";

export const studio = "top/topAcorn";

export const recipe: Recipe = (tools) => {
  const g = grown(tools, [0, 0.95, 0], 1.2);
  g.lathe([0, 1.057, 0], [[0, -0.103], [0.022, -0.092], [0.05, -0.076], [0.079, -0.052], [0.103, -0.015], [0.121, 0.029], [0.123, 0.067], [0.113, 0.09], [0.087, 0.106], [0, 0.11]], "#bb8053", "wood", [0.04, 0, -0.14]);
  const capCenter = [0.013, 1.143, -0.002],
    tilt = -0.14;
  g.lathe(capCenter, [[0, -0.005], [0.11, -0.012], [0.132, -0.008], [0.143, 0.006], [0.146, 0.024], [0.14, 0.049], [0.124, 0.067], [0.101, 0.083], [0.066, 0.095], [0.032, 0.101], [0, 0.102]], "#8c684d", "matte", [0.04, 0, tilt]);
  const rows = [[0.142, 0.017, 11], [0.132, 0.046, 10], [0.1, 0.078, 8]];
  rows.forEach((row, j) => {
    for (let i = 0; i < row[2]; i++) {
      const a = (2 * Math.PI * (i + (j % 2) * 0.48)) / row[2],
        px = row[0] * Math.sin(a),
        py = row[1],
        pz = row[0] * Math.cos(a);
      fruitsInlay(g, [capCenter[0] + px * Math.cos(tilt) - py * Math.sin(tilt), capCenter[1] + px * Math.sin(tilt) + py * Math.cos(tilt), capCenter[2] + pz], a, 0.031 - j * 0.003, 0.014, 0.009, j * 0.28, j % 2 ? "#966f4f" : "#9d7959", "matte");
    }
  });
  g.tube([[0.028, 1.241, -0.002], [0.039, 1.274, -0.007], [0.064, 1.292, -0.016], [0.081, 1.294, -0.016]], 0.015, "#725b42", "wood");
};
