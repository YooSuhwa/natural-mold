import type { Recipe } from "../../recipe-builder";
import { blade, bladePoint, grown } from "../shapes";

export const studio = "top/topLavender";

export const recipe: Recipe = (tools) => {
  const g = grown(tools, [0, 0.95, 0], 1.15);
  function spike(x: number, y: number, len: number, angle: number, hue: string[]) {
    const p = [x, y, 0];
    const place = (a: number, b: number, c: number) => bladePoint(p, angle, 0.06, a, b, c);
    g.tube([place(0, 0, 0), place(0.002, len * 0.49, 0.006), place(0.002, len * 0.9, 0)], 0.011, "#82976e", "leaf");
    for (let k = 0; k < 4; k++) {
      const level = len * (0.46 + k * 0.123),
        wide = 0.026 - k * 0.003,
        sz = 1 - k * 0.065;
      for (let j = 0; j < 3; j++) {
        const a = (j * 2 * Math.PI) / 3 + (k % 2) * 1.05;
        const center = place(Math.sin(a) * wide, level, Math.cos(a) * wide + 0.004);
        g.ell(center, [0.027 * sz, 0.048 * sz, 0.025 * sz], hue[k % 2], "matte", [0.3 * Math.cos(a), 0, angle - 0.44 * Math.sin(a)]);
      }
    }
    g.ell(place(0, len * 0.955, 0), [0.023, 0.036, 0.024], hue[1], "matte", [0, 0, angle]);
  }
  spike(-0.015, 0.947, 0.369, 0.4, ["#9779b6", "#b19ac9"]);
  spike(0.009, 0.943, 0.337, -0.51, ["#856ca4", "#a68bbd"]);
  blade(g, [-0.005, 0.964, 0.022], 0.139, 0.024, 1.17, -0.15, "#8aa67c", 0.004);
};
