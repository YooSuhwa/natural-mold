import type { Recipe } from "../../recipe-builder";
import { blade } from "../shapes";

export const studio = "top/topTulip";

export const recipe: Recipe = (g) => {
  g.tube([[-0.043, 0.94, -0.016], [-0.016, 1.027, -0.009], [0.012, 1.095, 0.002], [0.035, 1.151, 0.009]], 0.02, "#759d60", "leaf");
  blade(g, [-0.032, 0.966, -0.003], 0.223, 0.056, 0.77, -0.43, "#8bae72", 0.033);
  blade(g, [-0.011, 1.02, 0.007], 0.191, 0.041, -0.88, 0.05, "#79a365", 0.004);
  for (let k = 0; k < 6; k++) {
    const heading = ((k % 3) * 2 * Math.PI) / 3 + (k < 3 ? 0.15 : 1.1),
      outer = k < 3;
    const rows: number[][][] = [];
    for (let i = 0; i <= 11; i++) {
      const t = i / 11,
        row: number[][] = [];
      for (let j = 0; j <= 10; j++) {
        const v = j / 5 - 1,
          env = Math.sin(Math.PI * t);
        const radius = (outer ? 0.098 : 0.079) * (Math.sin(Math.PI * t * 0.69) + 0.14 * t * t + 0.19);
        const angle = heading + v * (0.37 + 0.56 * env + 0.15 * t),
          height = 0.17 * t - 0.039 * v * v * t * t;
        row.push([0.045 + radius * Math.sin(angle), 1.132 + height + (outer ? 0 : 0.033), 0.014 + radius * Math.cos(angle)]);
      }
      rows.push(row);
    }
    g.surface(rows, ["#d98785", "#e79d91", "#e49b8d", "#efb09a", "#db8c88", "#f0aa98"][k], "leaf", 0.008);
  }
};
