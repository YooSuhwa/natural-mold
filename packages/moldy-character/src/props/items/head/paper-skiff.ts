import type { Recipe } from "../../recipe-builder";
import { pipe } from "../hat-shapes";

export const studio = "hat/paper-skiff";

export const recipe: Recipe = (g) => {
  const ivory = "#f8e9c9",
    reverse = "#dfcda8",
    seam = "#c5a985",
    print = "#c77567";
  g.plate([0, 0.893, 0.335], [[-0.483, 0], [-0.047, 0.462], [0.055, 0.449], [0.475, 0]], 0.021, 0.008, ivory, "matte", [-0.76, 0, 0]);
  g.plate([0, 0.893, -0.29], [[-0.475, 0], [-0.055, 0.441], [0.05, 0.449], [0.468, 0]], 0.021, 0.008, reverse, "matte", [0.68, 0, 0]);
  for (const side of [-1, 1]) {
    const front = [side * 0.476, 0.893, 0.335],
      back = [side * 0.468, 0.893, -0.29];
    const tuck = [side * 0.422, 0.899, 0.018],
      tip = [side * 0.05, 1.222, 0.013];
    const fold = [side * 0.053, 1.213, 0.018];
    g.surface([[front, tuck], [tip, fold]], ivory, "matte", 0.01);
    g.surface([[tuck, back], [fold, tip]], reverse, "matte", 0.01);
  }
  const cuff = [[-0.495, -0.027], [-0.422, 0.083], [-0.291, 0.105], [0.337, 0.098], [0.479, 0.056], [0.455, -0.02], [0.207, -0.031], [-0.2, -0.039]];
  g.plate([0, 0.893, 0.347], cuff, 0.022, 0.005, ivory, "matte", [-0.45, 0, -0.018]);
  g.plate([0, 0.893, 0.364], [[-0.474, -0.008], [-0.437, 0.081], [0.446, 0.089], [0.457, 0.002]], 0.008, 0.002, print, "matte", [-0.45, 0, -0.018]);
  g.plate([0, 0.893, -0.306], cuff, 0.014, 0.005, ivory, "matte", [0.44, 0, 0.012]);
  pipe(g, [[-0.055, 1.22, 0.025], [-0.01, 1.166, 0.09], [0.094, 1.083, 0.176], [0.215, 0.974, 0.275]], 0.012, seam, "matte");
};
