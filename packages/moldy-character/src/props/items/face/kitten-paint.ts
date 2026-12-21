import type { Recipe } from "../../recipe-builder";
import { cheek, faceX, laid, officeFace, path, sides, stroke } from "../face-shapes";
import { grown } from "../shapes";

export const studio = "face/kittenPaint";

const GROW = 1.35;
const clay = "#d68170";

const nose = path(
  [0, -0.037],
  [
    [-0.01, -0.036, -0.064, 0.006, -0.048, 0.022],
    [-0.035, 0.04, 0.036, 0.039, 0.048, 0.022],
    [0.063, 0.006, 0.011, -0.033, 0, -0.037],
  ],
  5,
).slice(0, -1);

export const recipe: Recipe = (tools) => {
  const b = cheek(0.02, 0.477, 0.013, officeFace);
  laid(grown(tools, b.origin, GROW), b, nose, 0.014, 0.004, clay, "matte");
  for (const s of sides) {
    const p = cheek(faceX + s * 0.429, 0.411, 0.014, officeFace);
    const g = grown(tools, p.origin, GROW);
    stroke(g, p, [[s * -0.062, 0.018], [s * 0.052, 0.042]], 0.01, "#986953", "matte", 0.003);
    stroke(g, p, [[s * -0.057, -0.014], [s * 0.061, -0.026]], 0.009, "#986953", "matte", 0.003);
  }
};
