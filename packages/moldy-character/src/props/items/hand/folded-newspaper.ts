import type { Recipe } from "../../recipe-builder";
import { type Euler, held, rect } from "../shapes";

export const recipe: Recipe = (g) => {
  const rot: Euler = [-0.08, -0.27, 0.1];
  const at = held([-0.045, 0.115, 0.2], rot);
  const back: Euler = [rot[0] + 0.05, rot[1] - 0.04, rot[2] + 0.03];
  g.plate(at(0.012, -0.012, -0.016), rect(0.16, 0.205), 0.008, 0.002, "#e3ddd0", "matte", back);
  g.plate(at(0, 0, 0), rect(0.16, 0.205), 0.008, 0.002, "#f1ede2", "matte", rot);
  g.rod(at(-0.16, 0.205, -0.008), at(0.16, 0.205, -0.008), 0.011, 0.011, "#e9e4d8", "matte");
  g.box(at(0, 0.16, 0.006), [0.14, 0.024, 0.003], 0, "#2f3338", "matte", rot);
  g.box(at(-0.02, 0.1, 0.006), [0.12, 0.012, 0.003], 0, "#4a5058", "matte", rot);
  g.box(at(-0.05, 0.072, 0.006), [0.09, 0.009, 0.003], 0, "#4a5058", "matte", rot);
  g.box(at(0.055, -0.03, 0.006), [0.075, 0.062, 0.003], 0, "#8fa3b6", "matte", rot);
  for (let i = 0; i < 6; i++) g.box(at(-0.088, 0.03 - i * 0.03, 0.006), [0.056, 0.0045, 0.003], 0, "#9a9a96", "matte", rot);
  for (let i = 0; i < 3; i++) g.box(at(0.055, -0.115 - i * 0.03, 0.006), [0.075, 0.0045, 0.003], 0, "#9a9a96", "matte", rot);
};
