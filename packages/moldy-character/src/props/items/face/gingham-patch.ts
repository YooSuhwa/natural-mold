import type { Recipe } from "../../recipe-builder";
import { cheek, laid, officeFace, path, stroke } from "../face-shapes";
import { grown } from "../shapes";

export const studio = "face/ginghamPatch";

const GROW = 1.35;

export const recipe: Recipe = (tools) => {
  const b = cheek(0.435, 0.416, 0.024, officeFace);
  const g = grown(tools, b.origin, GROW);
  const a = 0.29,
    c = Math.cos(a),
    s = Math.sin(a);
  const pt = (x: number, y: number) => [1.14 * (x * c - y * s), 1.28 * (x * s + y * c)];
  const outline = path(
    [-0.119, -0.022],
    [
      [-0.119, -0.038, -0.106, -0.049, -0.088, -0.049],
      [-0.021, -0.05, 0.063, -0.048, 0.095, -0.046],
      [0.111, -0.044, 0.121, -0.032, 0.12, -0.013],
      [0.117, 0.012, 0.124, 0.044, 0.093, 0.046],
      [0.044, 0.049, -0.027, 0.051, -0.088, 0.049],
      [-0.109, 0.049, -0.12, 0.038, -0.12, 0.021],
      [-0.12, 0.006, -0.12, -0.007, -0.119, -0.022],
    ],
    4,
  )
    .slice(0, -1)
    .map((p) => pt(p[0], p[1]));
  laid(g, b, outline, 0.017, 0.004, "#d4987b", "fabric");
  for (const x of [-0.04, 0, 0.04]) stroke(g, b, [pt(x, -0.042), pt(x, 0.044)], 0.006, "#efd6b8", "fabric", 0.011);
  for (const y of [-0.019, 0.018]) stroke(g, b, [pt(-0.111, y), pt(0.112, y)], 0.006, "#ecd0ad", "fabric", 0.011);
};
