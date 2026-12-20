import type { Recipe } from "../../recipe-builder";
import { type Euler, held, grown } from "../shapes";

export const recipe: Recipe = (tools) => {
  const g = grown(tools, [0, -0.04, 0.2], 1.3);
  const rot: Euler = [-0.12, -0.28, 0.06];
  const at = held([-0.02, 0.055, 0.19], rot);
  g.box(at(0, 0, 0), [0.13, 0.185, 0.026], 0.018, "#3f4a56", "matte", rot);
  g.box(at(0, 0.112, 0.024), [0.104, 0.046, 0.006], 0, "#b8d4a8", "matte", rot);
  for (const [x, w] of [[0.055, 0.02], [0.002, 0.02], [-0.05, 0.02]]) g.box(at(x, 0.112, 0.031), [w, 0.024, 0.002], 0, "#4c5c46", "matte", rot);
  for (let row = 0; row < 4; row++)
    for (let col = 0; col < 4; col++) {
      const color = col === 3 ? "#f29a4a" : row === 0 ? "#c9ced4" : "#eeebe4";
      g.box(at(-0.078 + col * 0.052, 0.025 - row * 0.054, 0.029), [0.02, 0.019, 0.007], 0, color, "matte", rot);
    }
};
