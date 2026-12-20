import type { Recipe } from "../../recipe-builder";
import { bladePoint } from "../shapes";

export const studio = "top/topGinkgo";

export const recipe: Recipe = (g) => {
  const root = [0.014, 1.029, 0.003];
  g.tube([[-0.052, 0.939, -0.01], [-0.038, 0.987, -0.01], root], 0.016, "#a4884f", "wood");
  const rows: number[][][] = [];
  for (let i = 0; i <= 10; i++) {
    const t = 0.002 + (0.998 * i) / 10,
      row: number[][] = [];
    for (let j = 0; j <= 44; j++) {
      const a = -1.08 + (2.16 * j) / 44;
      const dist = 1.15 * (0.244 + 0.011 * Math.cos(a * 2) - 0.051 * Math.exp((-a * a) / 0.012) - 0.008 * (1 + Math.cos(20 * a)) * 0.5);
      const x = dist * t * Math.sin(a),
        y = dist * t * Math.cos(a);
      const fold = 0.015 * t * Math.sin(a * 17) + 0.019 * t * t - 0.12 * Math.abs(x);
      row.push(bladePoint(root, -0.21, -0.18, x, y, fold));
    }
    rows.push(row);
  }
  g.surface(rows, "#e4b647", "leaf", 0.01);
};
