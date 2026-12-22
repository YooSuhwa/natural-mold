import type { Recipe } from "../../recipe-builder";
import { foldedFacet } from "../shapes";

export const studio = "top/topPinwheel";

export const recipe: Recipe = (g) => {
  g.rod([0.006, 0.936, -0.01], [0.011, 1.183, 0.001], 0.018, 0.014, "#AA8157", "wood");
  const hub = [0.012, 1.183, 0.035],
    colors = [["#EFA594", "#D9877F"], ["#EBCB84", "#D7AC6F"], ["#90C3AE", "#76A79A"], ["#A8B8D6", "#909EBF"]];
  colors.forEach((pair, i) => {
    const a = (i * Math.PI) / 2 + 0.17,
      co = Math.cos(a),
      sn = Math.sin(a);
    const p = (x: number, y: number, z: number) => [hub[0] + x * co - y * sn, hub[1] + x * sn + y * co, hub[2] + z];
    const center = p(0, 0, 0.016),
      ridge = p(0.092, 0.08, 0.061),
      corner = p(0.176, 0.093, -0.016),
      tab = p(0.166, -0.041, -0.01);
    foldedFacet(g, center, corner, ridge, pair[0]);
    foldedFacet(g, ridge, corner, tab, pair[1]);
    foldedFacet(g, center, ridge, tab, pair[0]);
  });
  g.ell([0.012, 1.183, 0.073], [0.029, 0.029, 0.02], "#DBA96B", "metal");
};
