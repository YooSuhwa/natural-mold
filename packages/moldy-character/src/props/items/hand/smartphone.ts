import type { Recipe } from "../../recipe-builder";
import { type Euler, held, rect, grown } from "../shapes";

export const recipe: Recipe = (tools) => {
  const g = grown(tools, [0, -0.04, 0.2], 1.3);
  const rot: Euler = [-0.1, -0.28, 0.1];
  const at = held([-0.015, 0.055, 0.19], rot);
  g.box(at(0, 0, 0), [0.102, 0.192, 0.017], 0.015, "#2e3440", "matte", rot);
  g.plate(at(0, 0, 0.017), rect(0.088, 0.168), 0.004, 0, "#9bd8f2", "matte", rot);
  for (const [x, y, color] of [[-0.022, 0.085, "#ffffff"], [0.024, 0.012, "#7bd389"], [-0.022, -0.061, "#ffffff"]] as const)
    g.plate(at(x, y, 0.021), rect(0.052, 0.027), 0.005, 0.002, color, "matte", rot);
  g.ell(at(0, 0.18, 0.017), [0.007, 0.007, 0.004], "#11151b", "matte", rot);
  g.box(at(0, -0.152, 0.02), [0.03, 0.004, 0.002], 0, "#2e3440", "matte", rot);
};
