import type { Recipe } from "../../recipe-builder";
import { STUDIO_FACE } from "../../recipe-adapter";
import { cream, eyes, officeFace, path, point, sides } from "../face-shapes";

export const studio = "face/swimGoggles";

const swim = path(
  [-0.16, 0.024],
  [
    [-0.16, 0.096, -0.07, 0.113, 0.013, 0.117],
    [0.126, 0.124, 0.192, 0.105, 0.197, 0.035],
    [0.2, -0.048, 0.129, -0.104, 0.019, -0.111],
    [-0.078, -0.12, -0.156, -0.084, -0.16, 0.024],
  ],
  6,
).slice(0, -1);

function strap(angle: number, side: number) {
  const back = (1 - Math.cos(angle)) * 0.5;
  const y = 0.59 - 0.067 * Math.sin(angle) ** 2 + side * (0.012 + 0.038 * back);
  const radial = officeFace.skin(STUDIO_FACE.centerX, y) + 0.011;
  return [STUDIO_FACE.centerX + radial * Math.sin(angle), y, radial * Math.cos(angle)];
}

export const recipe: Recipe = (g) => {
  const b = eyes(g, { outline: swim, y: 0.573, space: 0.244, lift: 0.071, rim: "#486f83", mat: "rubber", lens: "#8fbdbd", r: 0.029, bridge: [-0.159, 0.017], bridgeColor: "#d6a461", bridgeMat: "rubber", bridgeR: 0.02, rise: 0.015, arm: false }, officeFace);
  for (const side of sides) {
    const points = [point(b[1], 0.184, 0.032, 0)];
    const start = 0.86,
      span = 2 * (Math.PI - start);
    for (let i = 0; i <= 40; i++) points.push(strap(start + (span * i) / 40, side));
    points.push(point(b[-1], -0.184, 0.032, 0));
    g.tube(points, 0.015, "#6d9a9b", "rubber");
    g.box(strap(side * 0.98, 0), [0.032, 0.038, 0.019], 0.009, cream, "matte", [0, side * 0.98, 0]);
  }
};
