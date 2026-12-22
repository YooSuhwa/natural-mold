import type { Recipe } from "../../recipe-builder";
import { brass, eyes, gold, officeFace, path, tea } from "../face-shapes";

export const studio = "face/browline";

const panto = path(
  [-0.17, 0.07],
  [
    [-0.17, 0.144, -0.08, 0.147, -0.006, 0.149],
    [0.08, 0.151, 0.18, 0.145, 0.185, 0.09],
    [0.197, 0.007, 0.157, -0.104, 0.091, -0.14],
    [0.029, -0.17, -0.075, -0.16, -0.122, -0.108],
    [-0.156, -0.072, -0.173, 0.008, -0.17, 0.07],
  ],
  5,
).slice(0, -1);

export const recipe: Recipe = (g) => {
  const brow = path([-0.17, 0.072], [[-0.17, 0.144, -0.08, 0.147, -0.006, 0.149], [0.08, 0.151, 0.18, 0.145, 0.185, 0.09]], 6);
  eyes(g, { outline: panto, rim: gold, mat: "metal", r: 0.012, brow, browR: 0.032, browColor: "#916244", browMat: "wood", armColor: tea, armMat: "wood", hinge: [0.182, 0.099], bridge: [-0.17, 0.07], bridgeColor: brass }, officeFace);
};
