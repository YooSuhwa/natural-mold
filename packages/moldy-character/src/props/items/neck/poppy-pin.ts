import type { Recipe } from "../../recipe-builder";
import { path, point } from "../neck-shapes";
import { grown } from "../shapes";

export const studio = "neck/poppy-pin";

const GROW = 1.25;

export const recipe: Recipe = (tools) => {
  const x = -0.27,
    y = -0.023,
    c = point(x, y, 0.047);
  const g = grown(tools, c, GROW);
  path(g, [[x + 0.102, y - 0.193], [x + 0.035, y - 0.121], [x, y]], 0.038, 0.015, "#738263", "metal");
  g.ell(point(x + 0.081, y - 0.123, 0.046), [0.069, 0.032, 0.019], "#859574", "leaf", [0, -0.18, 0.58]);
  for (let i = 0; i < 4; i++) {
    const a = (i * Math.PI) / 2 + 0.34,
      dx = Math.cos(a) * 0.06,
      dy = Math.sin(a) * 0.05;
    g.ell([c[0] + dx, c[1] + dy, c[2] + 0.025], [0.08, 0.058, 0.025], i % 2 ? "#ce7371" : "#de8780", "ceramic", [0, -0.24, a + 0.22]);
  }
  g.ell([c[0], c[1], c[2] + 0.06], [0.04, 0.039, 0.022], "#685956", "ceramic");
  g.ell([c[0] - 0.006, c[1] + 0.003, c[2] + 0.078], [0.018, 0.017, 0.008], "#d5b574", "metal");
};
