import type { Recipe } from "../../recipe-builder";
import { grown } from "../shapes";

export const studio = "hand/paper-fan";

const SCALE = 0.96;

export const recipe: Recipe = (tools) => {
  const hinge = [-0.043, -0.028, 0.245],
    sectors = 9,
    a0 = -1.08,
    a1 = 1.05;
  const paper = ["#e8bbad", "#f0ccbb"],
    ribs = "#bc9170";
  const g = grown(tools, hinge, SCALE);
  function onArc(angle: number, radius: number) {
    return [Math.sin(angle) * radius, Math.cos(angle) * radius];
  }
  function foldPoint(angle: number, radius: number, ridge: number) {
    const [x, y] = onArc(angle, radius);
    return [hinge[0] + x, hinge[1] + y, hinge[2] + 0.006 + ridge * 0.094 * radius];
  }
  for (let i = 0; i < sectors; i++) {
    const a = a0 + ((a1 - a0) * i) / sectors,
      b = a0 + ((a1 - a0) * (i + 1)) / sectors,
      c = (a + b) / 2;
    for (const [aa, bb, ra, rb, dye] of [[a, c, 0, 1, paper[0]], [c, b, 1, 0, paper[1]]] as [number, number, number, number, string][]) {
      g.surface([0.117, 0.262, 0.387].map((r) => [foldPoint(aa, r, ra), foldPoint(bb, r, rb)]), dye, "matte", 0.006);
    }
  }
  for (let i = 0; i <= sectors; i++) {
    const angle = a0 + ((a1 - a0) * i) / sectors,
      tip = onArc(angle, 0.381);
    g.rod(hinge, [hinge[0] + tip[0], hinge[1] + tip[1], hinge[2] + 0.013], i === 0 || i === sectors ? 0.012 : 0.008, 0.006, ribs, "wood");
  }
  g.rod(hinge, [0.075, -0.085, 0.232], 0.02, 0.019, ribs, "wood");
  g.ell([hinge[0], hinge[1], 0.268], [0.018, 0.018, 0.008], "#d8b472", "metal");
};
