import type { Recipe } from "../../recipe-builder";
import { cream, eyes, officeFace, path } from "../face-shapes";

export const studio = "face/cateye";

const cat = path(
  [-0.169, 0.054],
  [
    [-0.154, 0.145, -0.047, 0.13, 0.03, 0.133],
    [0.109, 0.142, 0.168, 0.208, 0.214, 0.186],
    [0.202, 0.105, 0.197, -0.007, 0.146, -0.068],
    [0.095, -0.139, -0.037, -0.151, -0.107, -0.101],
    [-0.151, -0.075, -0.179, 0.006, -0.169, 0.054],
  ],
  5,
).slice(0, -1);

export const recipe: Recipe = (g) => {
  const sweep = path([-0.169, 0.054], [[-0.154, 0.142, -0.047, 0.131, 0.03, 0.133], [0.109, 0.142, 0.168, 0.208, 0.214, 0.186]], 5);
  eyes(g, { outline: cat, space: 0.236, rim: "#8c5562", brow: sweep, browColor: "#ab6573", browR: 0.022, hinge: [0.201, 0.135], bridge: [-0.166, 0.065], hardware: cream, armColor: "#89525e" }, officeFace);
};
