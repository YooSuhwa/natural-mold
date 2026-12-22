import type { Recipe } from "../../recipe-builder";

export const studio = "top/topMushroom";

export const recipe: Recipe = (g) => {
  function toadstool(x: number, root: number, z: number, s: number, color: string) {
    const outline = (pairs: number[][]) => pairs.map((p) => [s * p[0], s * p[1]]);
    g.lathe([x, root, z], outline([[0, 0], [0.059, 0], [0.064, 0.016], [0.057, 0.044], [0.042, 0.102], [0.042, 0.166], [0.055, 0.184], [0, 0.187]]), "#E8D6B4", "matte");
    g.lathe([x, root, z], outline([[0, 0.174], [0.072, 0.165], [0.124, 0.171], [0.157, 0.181], [0.165, 0.191], [0, 0.195]]), "#EBD2AD", "matte");
    g.lathe([x, root, z], outline([[0, 0.187], [0.148, 0.183], [0.169, 0.191], [0.169, 0.205], [0.151, 0.231], [0.122, 0.265], [0.082, 0.295], [0.045, 0.307], [0.013, 0.308], [0, 0.309]]), color, "ceramic");
    [[-0.061, 0.28, 0.083, 0.025], [0.086, 0.244, 0.112, 0.02], [0.038, 0.308, -0.032, 0.018]].forEach((p) => {
      g.ell([x + p[0] * s, root + p[1] * s, z + p[2] * s], [p[3] * s, p[3] * 0.4 * s, p[3] * s], "#FFE1B9", "matte", [0.67, 0, 0.23]);
    });
  }
  toadstool(0.062, 0.949, -0.028, 1.04, "#C67767");
  toadstool(-0.125, 0.951, 0.07, 0.64, "#D99C62");
};
