import type { Recipe, RecipeTools, Vec3 } from "../../recipe-builder";

export const studio = "hat/tasselSquare";

function cap(g: RecipeTools, at: Vec3, profile: readonly Vec3[], color: string, tilt?: number, finish?: string) {
  g.lathe(at, profile, color, finish || "fabric", [0, 0, tilt || 0]);
}

function pipe(g: RecipeTools, points: readonly Vec3[], radius: number, color: string, finish?: string) {
  g.tube(points, radius, color, finish || "fabric");
}

export const recipe: Recipe = (g) => {
  const plum = "#534d64";
  cap(g, [0, 0.87, -0.015], [[0, 0.004], [0.355, -0.037], [0.392, -0.014], [0.395, 0.067], [0.361, 0.149], [0.296, 0.188], [0, 0.186]], plum);
  g.box([0, 1.073, -0.01], [0.379, 0.024, 0.379], 0.019, "#49465f", "fabric", [0.169, 0.778, 0.119]);
  g.ell([0, 1.102, -0.01], [0.031, 0.015, 0.031], "#b39568", "fabric");
  pipe(g, [[0, 1.11, -0.01], [0.134, 1.096, 0.055], [0.272, 1.089, 0.119], [0.363, 1.083, 0.156], [0.372, 1.075, 0.16], [0.375, 0.968, 0.161]], 0.01, "#e2b86f");
  g.ell([0.375, 0.951, 0.161], [0.023, 0.026, 0.022], "#bc8e4c", "metal");
  cap(g, [0.375, 0.866, 0.161], [[0, 0.0], [0.037, 0.001], [0.042, 0.011], [0.034, 0.035], [0.016, 0.073], [0, 0.076]], "#e8b766", 0.035);
};
