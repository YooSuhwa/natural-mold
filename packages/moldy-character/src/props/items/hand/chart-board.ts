import type { Recipe } from "../../recipe-builder";
import { type Euler, held, rect, grown } from "../shapes";

const BARS: [number, number, string][] = [
  [-0.118, 0.075, "#5aa9e6"],
  [-0.048, 0.125, "#f2a541"],
  [0.022, 0.095, "#6cc47a"],
  [0.092, 0.165, "#e5686b"],
];

export const recipe: Recipe = (tools) => {
  const g = grown(tools, [0, -0.04, 0.2], 1.2);
  const rot: Euler = [-0.08, -0.24, 0.05];
  const at = held([-0.045, 0.09, 0.205], rot);
  const base = -0.112;
  g.plate(at(0, 0, -0.004), rect(0.215, 0.165), 0.026, 0.008, "#55687a", "matte", rot);
  g.plate(at(0, 0, 0.006), rect(0.196, 0.146), 0.014, 0.003, "#f6f3ea", "matte", rot);
  for (const [x, h, color] of BARS) g.box(at(x, base + h / 2, 0.016), [0.024, h / 2, 0.005], 0, color, "matte", rot);
  g.box(at(-0.01, base - 0.006, 0.016), [0.162, 0.004, 0.004], 0, "#3e4a57", "matte", rot);
  g.box(at(-0.17, 0, 0.016), [0.004, 0.118, 0.004], 0, "#3e4a57", "matte", rot);
  const line = BARS.map(([x, h]) => at(x, base + h + 0.028, 0.023));
  g.tube(line, 0.007, "#2f3b48", "matte");
  for (const point of line) g.ell(point, [0.013, 0.013, 0.006], "#2f3b48", "matte", rot);
};
