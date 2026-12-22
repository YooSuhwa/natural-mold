import type { Recipe } from "../../recipe-builder";
import { fan } from "../shapes";

export const studio = "top/topClover";

export const recipe: Recipe = (g) => {
  const joint = [0.018, 1.167, 0.018];
  g.tube([[-0.032, 0.941, -0.03], [-0.035, 1.02, 0], [-0.013, 1.091, 0.019], joint], 0.021, "#608651", "leaf");
  const heart: number[][] = [];
  for (let i = 0; i < 32; i++) {
    const a = (i * Math.PI) / 16,
      sx = Math.sin(a);
    heart.push([0.104 * sx * sx * sx, 0.005 + (0.17 / 29) * (17 + 13 * Math.cos(a) - 5 * Math.cos(2 * a) - 2 * Math.cos(3 * a) - Math.cos(4 * a))]);
  }
  [0.22, 1.76, 3.35, 4.86].forEach((a, i) => {
    fan(g, joint, heart, a, [-0.4, 0.12, 0.39, -0.59][i], ["#68a251", "#79b25b", "#499159", "#62a059"][i], (x, y, r) => 0.023 * (1 - r * r) + 0.13 * Math.abs(x) + 0.1 * y);
  });
  g.ell(joint, [0.022, 0.02, 0.021], "#8ab45d", "leaf");
};
