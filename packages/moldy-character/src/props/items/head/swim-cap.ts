import type { Recipe } from "../../recipe-builder";
import { cap, pipe, travelSeam } from "../hat-shapes";

export const studio = "hat/swim-cap";

export const recipe: Recipe = (g) => {
  const origin = [0, 0.848, -0.015],
    shape = [[0, -0.006], [0.359, -0.006], [0.432, 0.003], [0.457, 0.025], [0.452, 0.09], [0.412, 0.179], [0.334, 0.251], [0.246, 0.29], [0.108, 0.315], [0, 0.32]];
  cap(g, origin, shape, "#6b9fc7", 0, "rubber");
  for (const s of [-1, 1]) travelSeam(g, origin, shape.slice(3), s * 0.83, "#c0dded", 0.013);
  cap(g, origin, [[0.445, 0.032], [0.459, 0.034], [0.46, 0.053], [0.454, 0.07], [0.447, 0.068], [0.445, 0.032]], "#e6a99b", 0, "rubber");
  for (const s of [-1, 1]) {
    const x = s * 0.148,
      yaw = s * 0.33;
    g.ell([x, 0.965, 0.41], [0.128, 0.072, 0.044], "#edb7a1", "rubber", [-0.21, yaw, s * 0.09]);
    g.ell([x + s * 0.005, 0.968, 0.435], [0.105, 0.055, 0.029], "#4a687e", "ceramic", [-0.21, yaw, s * 0.09]);
    g.ell([x + s * 0.008, 0.97, 0.44], [0.106, 0.056, 0.03], "#526d92", "lens", [-0.21, yaw, s * 0.09]);
    pipe(g, [[s * 0.258, 0.968, 0.366], [s * 0.317, 0.949, 0.329], [s * 0.361, 0.943, 0.27]], 0.018, "#e8aa98", "rubber");
  }
  pipe(g, [[-0.064, 0.966, 0.45], [0, 0.981, 0.467], [0.064, 0.966, 0.45]], 0.015, "#eebca6", "rubber");
};
