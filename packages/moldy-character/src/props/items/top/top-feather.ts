import type { Recipe } from "../../recipe-builder";
import { foldedFacet } from "../shapes";

export const studio = "top/topFeather";

export const recipe: Recipe = (g) => {
  const sea = "#3F8C8B",
    light = "#7DB4A9",
    dark = "#306F75",
    pearl = "#E2C590";
  const wide = (p: number[]) => [p[0] * 1.24, p[1], p[2]];
  const feather = (a: number[], b: number[], c: number[], color: string) => foldedFacet(g, wide(a), wide(b), wide(c), color);
  const q = [-0.058, 0.941, 0.006],
    tip = [0.165, 1.368, -0.043];
  const axis = [[-0.03, 1.025, 0.019], [0.003, 1.095, 0.022], [0.047, 1.169, 0.016], [0.1, 1.259, -0.001], tip];
  g.tube([q, [-0.047, 0.983, 0.012], axis[0]].map(wide), 0.012, "#A9784E", "wood");
  const left = [axis[0], [-0.093, 1.111, -0.003], [-0.085, 1.2, -0.02], [-0.002, 1.3, -0.036], tip];
  const right = [axis[0], [0.098, 1.102, -0.013], [0.156, 1.19, -0.027], [0.176, 1.267, -0.035], tip];
  function strip(edge: number[][], i: number, color: string) {
    if (i > 0) feather(axis[i], edge[i], edge[i + 1], color);
    if (i < 3) feather(axis[i], edge[i + 1], axis[i + 1], color);
  }
  strip(left, 0, sea);
  const splitL = [-0.033, 1.147, -0.004],
    lipL = [-0.094, 1.148, -0.012],
    tipL = [-0.093, 1.162, -0.014];
  feather(axis[1], left[1], lipL, sea);
  feather(axis[1], lipL, splitL, sea);
  feather(axis[1], splitL, axis[2], light);
  feather(splitL, tipL, left[2], light);
  feather(splitL, left[2], axis[2], light);
  strip(left, 2, light);
  strip(left, 3, light);
  strip(right, 0, dark);
  (
    [
      [1, [0.067, 1.138, 0.003], [0.133, 1.144, -0.019], [0.136, 1.157, -0.023]],
      [2, [0.115, 1.226, -0.008], [0.171, 1.227, -0.03], [0.173, 1.24, -0.032]],
    ] as [number, number[], number[], number[]][]
  ).forEach(([i, split, before, after]) => {
    feather(axis[i], right[i], before, dark);
    feather(axis[i], before, split, dark);
    feather(axis[i], split, axis[i + 1], sea);
    feather(split, after, right[i + 1], sea);
    feather(split, right[i + 1], axis[i + 1], sea);
  });
  strip(right, 3, sea);
  for (let i = 0; i < 4; i++) g.rod(wide(axis[i]), wide(axis[i + 1]), 0.009 - i * 0.0019, 0.0071 - i * 0.0019, pearl, "matte");
};
