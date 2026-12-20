import type { Recipe } from "../../recipe-builder";
import { eyes, gold, officeFace } from "../face-shapes";

export const studio = "face/honeycomb";

function clippedHex() {
  const points = [[0.202, 0.015], [0.123, 0.139], [-0.093, 0.145], [-0.186, 0.041], [-0.132, -0.095], [-0.02, -0.148], [0.127, -0.11]];
  const result: number[][] = [];
  points.forEach((b, i) => {
    const a = points[(i + points.length - 1) % points.length],
      c = points[(i + 1) % points.length];
    result.push([0.13 * a[0] + 0.87 * b[0], 0.13 * a[1] + 0.87 * b[1]], b, [0.13 * c[0] + 0.87 * b[0], 0.13 * c[1] + 0.87 * b[1]]);
  });
  return result;
}

export const recipe: Recipe = (g) => {
  eyes(g, { outline: clippedHex(), y: 0.589, space: 0.245, rim: "#839c96", r: 0.018, bridgeColor: gold, bridgeMat: "metal", hinge: [0.2, 0.021], bridge: [-0.182, 0.046], rise: 0.032, armColor: "#a6916a", hardware: gold }, officeFace);
};
