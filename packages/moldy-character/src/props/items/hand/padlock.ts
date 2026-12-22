import type { Recipe } from "../../recipe-builder";
import { type Euler, held, grown } from "../shapes";

export const recipe: Recipe = (tools) => {
  const g = grown(tools, [0, -0.04, 0.2], 1.3);
  const rot: Euler = [-0.1, -0.3, 0.08];
  const at = held([-0.025, 0.03, 0.2], rot);
  const shackle = [at(-0.078, 0.04, 0), at(-0.078, 0.13, 0)];
  for (let i = 1; i < 8; i++) {
    const a = Math.PI - (Math.PI * i) / 8;
    shackle.push(at(0.078 * Math.cos(a), 0.13 + 0.078 * Math.sin(a), 0));
  }
  shackle.push(at(0.078, 0.13, 0), at(0.078, 0.04, 0));
  g.tube(shackle, 0.022, "#b9c1c8", "metal");
  g.box(at(0, -0.05, 0), [0.128, 0.108, 0.046], 0.022, "#d8a73c", "metal", rot);
  g.box(at(0, 0.052, 0), [0.11, 0.008, 0.04], 0, "#b78a2c", "metal", rot);
  g.ell(at(0, -0.03, 0.045), [0.022, 0.022, 0.006], "#3b3030", "matte", rot);
  g.box(at(0, -0.068, 0.045), [0.009, 0.032, 0.005], 0, "#3b3030", "matte", rot);
};
