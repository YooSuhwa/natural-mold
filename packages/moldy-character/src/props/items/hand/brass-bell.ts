import type { Recipe } from "../../recipe-builder";

export const studio = "hand/brass-bell";

function onAxis(origin: number[], angle: number, x: number, y: number, z: number) {
  const cs = Math.cos(angle),
    sn = Math.sin(angle);
  return [origin[0] + cs * x - sn * y, origin[1] + sn * x + cs * y, origin[2] + z];
}

export const recipe: Recipe = (g) => {
  const base = [-0.151, -0.163, 0.278],
    angle = -0.83,
    rot = [0, 0, angle];
  const p = (y: number) => onAxis(base, angle, 0, y, 0);
  g.lathe(base, [[0.143, -0.113], [0.174, -0.103], [0.178, -0.085], [0.153, -0.064], [0.116, -0.019], [0.089, 0.05], [0.069, 0.103], [0.038, 0.125], [0.024, 0.121], [0.049, 0.088], [0.065, 0.039], [0.095, -0.024], [0.134, -0.084], [0.143, -0.113]], "#d4a558", "metal", rot);
  g.rod(p(-0.124), p(0.043), 0.011, 0.009, "#74543a", "metal");
  g.ell(p(-0.126), [0.032, 0.035, 0.031], "#a77843", "metal");
  g.lathe(p(0.1), [[0.032, 0], [0.045, 0.025], [0.037, 0.074], [0.026, 0.1], [0.031, 0.196], [0.047, 0.235], [0.041, 0.262], [0.024, 0.275]], "#90583a", "wood", rot);
  g.rod(p(0.113), p(0.144), 0.041, 0.044, "#e5bd73", "metal");
};
