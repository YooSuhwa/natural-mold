import type { Recipe } from "../../recipe-builder";
import { brass, eyes, faceX, gold, officeFace, path, point, tea } from "../face-shapes";

export const studio = "face/aviator";

const aviator = path(
  [-0.17, 0.064],
  [
    [-0.177, 0.111, -0.128, 0.125, -0.043, 0.13],
    [0.069, 0.139, 0.171, 0.131, 0.19, 0.079],
    [0.219, 0.004, 0.145, -0.112, 0.082, -0.151],
    [0.003, -0.204, -0.074, -0.116, -0.112, -0.073],
    [-0.14, -0.038, -0.168, 0.013, -0.17, 0.064],
  ],
  5,
).slice(0, -1);

export const recipe: Recipe = (g) => {
  const b = eyes(g, { outline: aviator, space: 0.237, y: 0.592, rim: brass, mat: "metal", lens: "#527e76", bridge: [-0.158, 0.085], hinge: [0.194, 0.069], armColor: tea, r: 0.012 }, officeFace);
  g.tube([point(b[-1], 0.13, 0.118, 0), [faceX, 0.715, officeFace.skin(faceX, 0.715) + 0.054], point(b[1], -0.13, 0.118, 0)], 0.01, gold, "metal");
};
