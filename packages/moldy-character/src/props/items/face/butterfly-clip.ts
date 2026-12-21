import type { Recipe } from "../../recipe-builder";
import { brass, cheek, gold, laid, officeFace, path, point, sides, stroke } from "../face-shapes";
import { grown } from "../shapes";

export const studio = "face/butterflyClip";

const GROW = 1.35;

const wing = path(
  [0.005, 0],
  [
    [0.021, 0.043, 0.054, 0.105, 0.103, 0.096],
    [0.156, 0.082, 0.127, 0.027, 0.077, -0.005],
    [0.116, -0.024, 0.09, -0.076, 0.056, -0.066],
    [0.023, -0.06, 0.012, -0.026, 0.005, 0],
  ],
  5,
).slice(0, -1);

export const recipe: Recipe = (tools) => {
  const b = cheek(-0.465, 0.64, 0.032, officeFace);
  const g = grown(tools, b.origin, GROW);
  for (const s of sides) {
    laid(g, b, wing.map((p) => [p[0] * s * 1.22, (p[1] + s * 0.013) * 1.22]), 0.027, 0.005, s < 0 ? "#a498bb" : "#b4aac6", "ceramic");
    stroke(g, b, [[s * 0.024, 0.013], [s * 0.095, 0.068]], 0.009, "#ead2bc", "matte", 0.017);
  }
  g.ell(point(b, 0, 0.008, 0.02), [0.013, 0.061, 0.013], brass, "metal", b.rotation);
  g.ell(point(b, 0, 0.063, 0.022), [0.019, 0.019, 0.016], gold, "metal", b.rotation);
};
