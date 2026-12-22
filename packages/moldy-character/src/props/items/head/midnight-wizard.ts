import type { Recipe } from "../../recipe-builder";
import { cap } from "../hat-shapes";

export const studio = "hat/midnight-wizard";

export const recipe: Recipe = (g) => {
  const indigo = "#52567f",
    binding = "#8987aa",
    brass = "#e7bd73";
  const base = [0.04, 0.904, -0.004],
    cant = 0.11;
  cap(g, base, [[0, -0.033], [0.35, -0.038], [0.468, -0.017], [0.491, 0.005], [0.485, 0.022], [0.451, 0.024], [0.36, 0.015], [0, 0.012]], indigo, cant);
  cap(g, base, [[0.464, -0.014], [0.488, -0.006], [0.492, 0.005], [0.485, 0.012], [0.47, 0.006]], binding, cant);
  const folds = [
    [0.04, 0.904, 0.323], [0.035, 0.964, 0.288], [0.018, 1.044, 0.233], [-0.002, 1.126, 0.176],
    [-0.025, 1.194, 0.123], [-0.052, 1.249, 0.088], [-0.089, 1.29, 0.064], [-0.135, 1.309, 0.045],
    [-0.183, 1.306, 0.028], [-0.216, 1.289, 0.014], [-0.239, 1.263, 0.001],
  ];
  const sections = folds.map(([x, y, r], j) => {
    const previous = folds[Math.max(0, j - 1)],
      next = folds[Math.min(folds.length - 1, j + 1)];
    const dx = next[0] - previous[0],
      dy = next[1] - previous[1],
      length = Math.hypot(dx, dy);
    return Array.from({ length: 33 }, (_, i) => {
      const a = (i * Math.PI) / 16,
        radius = r * (1 + 0.036 * Math.cos(3 * a + 0.18 * j));
      return [x + (dy / length) * radius * Math.cos(a), y - (dx / length) * radius * Math.cos(a), -0.004 - radius * Math.sin(a)];
    });
  });
  g.surface(sections, indigo, "fabric");
  cap(g, base, [[0.313, 0.02], [0.324, 0.03], [0.301, 0.063], [0.289, 0.078], [0.277, 0.074]], "#a18ba5", cant);
  g.plate([0.042, 1.03, 0.249], [[0, 0.067], [0.014, 0.02], [0.052, 0.001], [0.016, -0.009], [0.004, -0.051], [-0.012, -0.015], [-0.048, -0.002], [-0.015, 0.016]], 0.012, 0.004, brass, "fabric", [-0.49, 0, -0.18]);
};
