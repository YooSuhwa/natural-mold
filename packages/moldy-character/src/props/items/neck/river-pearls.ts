import type { Recipe } from "../../recipe-builder";
import { around, loop } from "../neck-shapes";

export const studio = "neck/river-pearls";

export const recipe: Recipe = (g) => {
  loop(g, 0.15, -0.087, 0.014, "#c2a381", "fabric");
  for (let i = -11; i <= 11; i++) {
    const a = i * 0.129,
      c = around(a, 0.15, -0.087, 0.027);
    const r = 0.061 - 0.029 * Math.min(1, Math.abs(a) / 1.5);
    g.ell(c, [r * 1.02, r * (0.94 + 0.055 * Math.cos(i * 2.1)), r * 0.86], i % 3 === 0 ? "#edd8c5" : "#f7ebd8", "ceramic", [0, a, 0]);
  }
};
