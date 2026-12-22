import type { Recipe } from "../../recipe-builder";
import { blade } from "../shapes";

export const studio = "top/topSunflower";

export const recipe: Recipe = (g) => {
  const center = [0.046, 1.167, 0.035];
  g.tube([[-0.056, 0.937, -0.025], [-0.04, 1.01, -0.01], [0.008, 1.095, 0.008], center], 0.02, "#809451", "leaf");
  blade(g, [-0.028, 1.026, 0.01], 0.168, 0.057, 1.04, -0.43, "#83a460", 0.009);
  for (let i = 0; i < 12; i++) {
    const a = (i * Math.PI) / 6 + 0.11;
    blade(g, center, 0.21, 0.059, a, -0.27 + 0.22 * Math.sin(i * 2), "#cd9340", -0.009);
    blade(g, [center[0], center[1], center[2] + 0.016], 0.183, 0.052, a + 0.21, 0.25 * Math.cos(i), "#f2bf4c", 0.023);
  }
  g.ell([0.046, 1.167, 0.077], [0.094, 0.09, 0.044], "#78553d", "matte");
  for (let j = 0; j < 15; j++) {
    const rr = 0.072 * Math.sqrt(j / 15),
      ph = j * 2.4;
    g.ell([0.046 + rr * Math.cos(ph), 1.167 + rr * Math.sin(ph), 0.077 + 0.043 * Math.sqrt(1 - (rr / 0.091) * (rr / 0.091))], [0.008, 0.008, 0.004], "#ab8050", "matte");
  }
};
