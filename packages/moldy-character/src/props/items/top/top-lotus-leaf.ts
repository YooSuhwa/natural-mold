import type { Recipe } from "../../recipe-builder";
import { bladePoint } from "../shapes";

export const studio = "top/topLotusLeaf";

export const recipe: Recipe = (g) => {
  const base = [0, 1.169, 0.01];
  g.tube([[-0.044, 0.939, -0.035], [-0.047, 1.02, -0.036], [-0.023, 1.108, -0.041], [0, 1.162, -0.025]], 0.018, "#779660", "leaf");
  const rows: number[][][] = [];
  for (let j = 0; j <= 9; j++) {
    const r = 1 - j * 0.11099,
      row: number[][] = [];
    for (let i = 0; i <= 48; i++) {
      const a = 0.2 + ((2 * Math.PI - 0.38) * i) / 48,
        edge = 1 - 0.035 * Math.cos(a * 9);
      const x = 0.281 * r * Math.cos(a) * edge,
        y = 0.157 * r * Math.sin(a) * edge;
      const fold = 0.022 * r * r * (0.5 + 0.5 * Math.cos(a * 8)) - 0.028 * (1 - r * r);
      row.push(bladePoint(base, -0.17, -0.4, x, y, fold));
    }
    rows.push(row);
  }
  g.surface(rows, "#79ad8b", "leaf", 0.011);
  g.ell([-0.094, 1.183, 0.063], [0.052, 0.044, 0.047], "#b2e2d6", "ceramic");
  g.ell([0.125, 1.138, 0.041], [0.029, 0.022, 0.026], "#c5e8db", "ceramic");
};
