import type { Recipe } from "../../recipe-builder";
import { cheek, laid, officeFace, path, point } from "../face-shapes";
import { grown } from "../shapes";

export const studio = "face/peachPetals";

const GROW = 1.35;

const petal = path(
  [0, 0.061],
  [
    [0.052, 0.057, 0.05, 0.005, 0.021, -0.033],
    [0.011, -0.044, 0.004, -0.049, 0, -0.049],
    [-0.01, -0.043, -0.056, -0.007, -0.044, 0.031],
    [-0.039, 0.056, -0.019, 0.069, 0, 0.061],
  ],
  4,
).slice(0, -1);

export const recipe: Recipe = (tools) => {
  const b = cheek(0.434, 0.434, 0.021, officeFace);
  const g = grown(tools, b.origin, GROW);
  for (let i = 0; i < 5; i++) {
    const a = (i * 2 * Math.PI) / 5 + 0.16,
      c = Math.cos(a),
      sn = Math.sin(a);
    const outline = petal.map((p) => {
      const x = p[0] * 0.99,
        y = p[1] * 1.05 + 0.055;
      return [x * c - y * sn, x * sn + y * c];
    });
    laid(g, b, outline, 0.021, 0.006, i % 2 ? "#e49e93" : "#d68a7a", "ceramic");
  }
  g.ell(point(b, 0, 0, 0.017), [0.025, 0.026, 0.011], "#e5bc77", "ceramic", b.rotation);
  const small = cheek(-0.439, 0.421, 0.017, officeFace);
  laid(grown(tools, small.origin, GROW), small, petal.map((p) => [p[0] * 0.87 - p[1] * 0.26, p[0] * 0.26 + p[1] * 0.87]), 0.017, 0.004, "#dd9c88", "matte");
};
