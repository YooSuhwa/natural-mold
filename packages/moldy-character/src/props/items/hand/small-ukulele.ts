import type { Recipe } from "../../recipe-builder";
import { onAxis } from "../shapes";

export const studio = "hand/small-ukulele";

function curvedOutline(start: number[], curves: number[][]) {
  const points = [start];
  for (const c of curves) {
    const p = points[points.length - 1];
    for (let i = 1; i <= 5; i++) {
      const t = i / 5,
        s = 1 - t,
        a = s * s * s,
        b = 3 * s * s * t,
        h = 3 * s * t * t,
        d = t * t * t;
      points.push([a * p[0] + b * c[0] + h * c[2] + d * c[4], a * p[1] + b * c[1] + h * c[3] + d * c[5]]);
    }
  }
  points.pop();
  return points;
}

export const recipe: Recipe = (g) => {
  const origin = [-0.076, -0.157, 0.268],
    angle = -0.41,
    rotation = [0, 0, angle];
  const p = (x: number, y: number, z: number) => onAxis(origin, angle, x, y, z);
  const body = curvedOutline(
    [0, -0.187],
    [
      [-0.15, -0.193, -0.191, -0.084, -0.119, -0.009],
      [-0.081, 0.039, -0.128, 0.085, -0.105, 0.132],
      [-0.082, 0.182, -0.024, 0.183, 0, 0.181],
      [0.05, 0.184, 0.104, 0.173, 0.113, 0.13],
      [0.128, 0.074, 0.078, 0.039, 0.113, -0.006],
      [0.198, -0.101, 0.139, -0.186, 0, -0.187],
    ],
  );
  g.plate(origin, body, 0.088, 0.013, "#a15d3c", "wood", rotation);
  g.plate(p(0, 0, 0.041), body, 0.014, 0.006, "#ecc388", "wood", rotation);
  g.box(p(0, 0.239, 0), [0.036, 0.161, 0.026], 0.012, "#764f3b", "wood", rotation);
  g.box(p(0, 0.239, 0.027), [0.034, 0.162, 0.006], 0.004, "#81523d", "wood", rotation);
  g.ell(p(0, 0.043, 0.053), [0.05, 0.05, 0.004], "#49382e", "matte", rotation);
  g.ring(p(0, 0.043, 0.054), 0.051, 0.005, "#e2b25f", "wood", rotation);
  g.box(p(0, -0.083, 0.059), [0.054, 0.014, 0.009], 0.005, "#654637", "wood", rotation);
  g.plate(p(0, 0.429, 0), [[-0.035, -0.051], [-0.053, 0.016], [-0.044, 0.058], [0.037, 0.066], [0.058, 0.035], [0.035, -0.051]], 0.043, 0.008, "#bd8053", "wood", rotation);
  for (const x of [-0.04, 0.04]) for (const y of [0.413, 0.454]) g.ell(p(x * 1.42, y, -0.005), [0.017, 0.013, 0.014], "#e8c999", "ceramic", rotation);
  for (const y of [0.131, 0.181, 0.228, 0.272, 0.314, 0.352]) g.rod(p(-0.031, y, 0.037), p(0.031, y, 0.037), 0.003, 0.003, "#d8b58a", "metal");
  for (const x of [-0.018, -0.006, 0.006, 0.018]) g.rod(p(x, -0.082, 0.071), p(x, 0.397, 0.041), 0.0021, 0.0021, "#f3dea9", "metal");
};
