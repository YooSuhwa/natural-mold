import type { Recipe } from "../../recipe-builder";

export const studio = "hand/trail-map";

type Panel = [number, number, number, string];

export const recipe: Recipe = (g) => {
  const panels: Panel[] = [[-0.219, 0.274, -0.34, "#e4e4b6"], [-0.083, 0.274, 0.34, "#f0e9c8"], [0.053, 0.274, -0.34, "#e7e5b9"]];
  const edge = [[-0.074, -0.136], [0.073, -0.123], [0.073, 0.127], [-0.074, 0.138]];
  panels.forEach((p, j) => {
    const c = [p[0], 0.103, p[1]],
      angle = p[2],
      cs = Math.cos(angle),
      sn = Math.sin(angle);
    const pt = (x: number, y: number, z: number) => [c[0] + x * cs + z * sn, c[1] + y, c[2] - x * sn + z * cs];
    const patch = (outline: number[][], dz: number, col: string) => g.plate(pt(0, 0, dz), outline, 0.003, 0.001, col, "matte", [0, angle, 0]);
    g.plate(c, edge, 0.019, 0.004, p[3], "matte", [0, angle, 0]);
    const heights = [[-0.029, -0.045, 0.02, 0.008], [0.008, -0.012, 0.057, 0.024], [0.024, -0.002, -0.043, -0.036]][j];
    patch([[-0.072, -0.13], [0.072, -0.12], [0.072, heights[3]], [0.024, heights[2]], [-0.036, heights[1]], [-0.072, heights[0]]], 0.011, "#90c2c1");
    let track = [[-0.073, 0.095], [-0.031, 0.066], [0.024, 0.086], [0.073, 0.055]];
    if (j === 1) track = [[-0.073, 0.055], [-0.026, 0.036], [0.014, 0.096], [0.073, 0.081]];
    if (j === 2) track = [[-0.073, 0.081], [-0.038, 0.037], [0.022, 0.054], [0.052, 0.079]];
    g.tube(track.map((t) => pt(t[0], t[1], 0.015)), 0.0065, "#be8166", "matte");
    if (j === 2) g.ell(pt(0.048, 0.077, 0.019), [0.014, 0.014, 0.007], "#ba6052", "matte", [0, angle, 0]);
  });
};
