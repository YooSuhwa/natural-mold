import type { Recipe } from "../../recipe-builder";

export const studio = "hand/pocket-compass";

export const recipe: Recipe = (g) => {
  const cx = -0.072,
    cy = 0.09,
    cz = 0.272,
    gold = "#b98d4f";
  g.ring([-0.069, 0.284, 0.246], 0.045, 0.012, gold, "metal");
  g.rod([cx, 0.224, 0.25], [cx, 0.255, 0.25], 0.019, 0.016, gold, "metal");
  g.lathe([cx, cy, cz], [[0, -0.044], [0.13, -0.044], [0.153, -0.037], [0.166, -0.021], [0.164, 0.018], [0.155, 0.035], [0.14, 0.039], [0.137, 0.024], [0, 0.022]], gold, "metal", [Math.PI / 2, 0, 0]);
  g.ell([cx, cy, cz + 0.026], [0.141, 0.141, 0.007], "#ece8c9", "ceramic");
  for (let i = 0; i < 8; i++) {
    const a = (i * Math.PI) / 4,
      len = i % 2 ? 0.01 : 0.02;
    g.rod([cx + Math.sin(a) * (0.123 - len), cy + Math.cos(a) * (0.123 - len), cz + 0.036], [cx + Math.sin(a) * 0.124, cy + Math.cos(a) * 0.124, cz + 0.036], 0.0045, 0.0045, "#796e59", "matte");
  }
  g.plate([cx, cy, cz + 0.04], [[-0.103, -0.055], [0.019, -0.029], [0.012, 0.03]], 0.009, 0.003, "#467e82", "metal");
  g.plate([cx, cy, cz + 0.041], [[0.107, 0.075], [-0.015, 0.026], [0.012, -0.029]], 0.009, 0.003, "#c36e5c", "ceramic");
  g.ell([cx, cy, cz + 0.052], [0.018, 0.018, 0.009], gold, "metal");
};
