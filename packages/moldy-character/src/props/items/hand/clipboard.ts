import type { Recipe } from "../../recipe-builder";
import { type Euler, held, rect } from "../shapes";

type Point = number[];

export const recipe: Recipe = (g) => {
  const rot: Euler = [-0.1, -0.26, 0.06];
  const at = held([-0.04, 0.125, 0.2], rot);
  g.plate(at(0, 0, 0), rect(0.17, 0.23), 0.024, 0.008, "#b07f4e", "wood", rot);
  g.plate(at(0, -0.022, 0.015), rect(0.145, 0.19), 0.008, 0.002, "#fbfaf5", "matte", rot);
  g.box(at(0, 0.2, 0.026), [0.078, 0.034, 0.013], 0.009, "#b9c0c7", "metal", rot);
  g.rod(at(-0.045, 0.236, 0.03), at(0.045, 0.236, 0.03), 0.012, 0.012, "#9aa2aa", "metal");
  [0.09, 0.02, -0.05, -0.12].forEach((y, row) => {
    g.box(at(-0.098, y, 0.021), [0.017, 0.017, 0.003], 0, "#5d6873", "matte", rot);
    g.box(at(-0.098, y, 0.023), [0.012, 0.012, 0.003], 0, "#fbfaf5", "matte", rot);
    g.box(at(0.022, y, 0.021), [0.082, 0.006, 0.003], 0, "#9aa3ad", "matte", rot);
    if (row > 2) return;
    const check: Point[] = [at(-0.112, y + 0.004, 0.03), at(-0.1, y - 0.01, 0.03), at(-0.076, y + 0.024, 0.03)];
    g.tube(check, 0.0065, "#3f9e5a", "matte");
  });
};
