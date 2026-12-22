import type { Recipe } from "../../recipe-builder";
import { fruitsLeaf, grown } from "../shapes";

export const studio = "top/topPeach";

export const recipe: Recipe = (tools) => {
  const g = grown(tools, [0, 0.95, 0], 1.35);
  const peach = [[0, -0.132], [0.026, -0.125], [0.06, -0.11], [0.095, -0.088], [0.126, -0.057], [0.149, -0.016], [0.16, 0.022], [0.161, 0.052], [0.15, 0.085], [0.127, 0.112], [0.098, 0.127], [0.07, 0.132], [0.046, 0.126], [0.027, 0.114], [0, 0.106]];
  const grid = peach.map((row) => {
    const r = row[0],
      h = row[1],
      height = (h + 0.132) / 0.264;
    return Array.from({ length: 45 }, (_, j) => {
      const a = -Math.PI + (2 * Math.PI * j) / 44,
        creaseAngle = 0.22 + 0.2 * height;
      const side = Math.sin(a - creaseAngle);
      const pinch = Math.exp((-side * side) / 0.043);
      const front = 0.78 + 0.22 * Math.cos(a - creaseAngle);
      const radius = r * (1 - 0.17 * pinch * front);
      const lobes = 0.015 * (1 - pinch) * Math.pow(height, 2) * Math.min(1, r / 0.04);
      return [0.005 + radius * Math.sin(a) - 0.013 * (1 - height) * (1 - height), 1.088 + h + lobes, 0.008 + radius * Math.cos(a)];
    });
  });
  g.surface(grid, "#f1aa91", "matte");
  g.rod([0.005, 1.193, 0.008], [-0.009, 1.24, -0.005], 0.012, 0.009, "#866548", "wood");
  fruitsLeaf(g, [-0.005, 1.218, -0.005], 0.133, 0.044, "#85a66a", 2.88, 0.53);
};
