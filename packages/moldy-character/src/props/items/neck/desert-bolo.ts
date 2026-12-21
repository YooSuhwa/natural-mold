import type { Recipe } from "../../recipe-builder";
import { loop, path, point } from "../neck-shapes";

export const studio = "neck/desert-bolo";

export const recipe: Recipe = (g) => {
  const cord = "#6e5345",
    brass = "#ba9357";
  loop(g, 0.151, 0.052, 0.018, cord, "wood");
  path(g, [[-0.14, 0.07], [-0.07, 0.042], [-0.014, 0.005], [-0.042, -0.106], [-0.087, -0.219]], 0.038, 0.016, cord, "wood");
  path(g, [[0.14, 0.07], [0.07, 0.042], [0.014, 0.005], [0.046, -0.109], [0.07, -0.247]], 0.038, 0.016, cord, "wood");
  for (const [x, y, a] of [[-0.087, -0.242, 0.24], [0.071, -0.269, -0.18]]) g.ell(point(x, y, 0.04), [0.02, 0.047, 0.02], brass, "metal", [0, 0, -a]);
  g.ell(point(0, 0.011, 0.071), [0.084, 0.105, 0.039], brass, "metal");
  g.ell(point(0, 0.012, 0.101), [0.063, 0.081, 0.03], "#58a59e", "ceramic");
  path(g, [[-0.024, 0.066], [-0.005, 0.019], [0.024, -0.005], [0.033, -0.043]], 0.132, 0.005, "#78b8ac", "ceramic");
};
