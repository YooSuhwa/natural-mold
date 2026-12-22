import type { Recipe } from "../../recipe-builder";
import { foldedFacet } from "../shapes";

export const studio = "top/topShell";

export const recipe: Recipe = (g) => {
  const cx = -0.008,
    cy = 0.985,
    cz = -0.008,
    radius = 0.29,
    spread = 1.05;
  const sector = (angle: number, r: number, front: number) => [cx + Math.sin(angle) * r, cy + Math.cos(angle) * r * 0.95, cz + r * r * 0.42 + front];
  for (let i = 0; i < 7; i++) {
    const left = -spread + (2 * spread * i) / 7,
      right = -spread + (2 * spread * (i + 1)) / 7,
      mid = (left + right) / 2;
    const fan = Math.cos(mid * 0.67),
      reach = radius * (0.78 + 0.22 * fan),
      ridge = sector(mid, reach, 0.017);
    const l = sector(left, reach * 0.935, -0.002),
      r = sector(right, reach * 0.935, -0.002),
      foot = sector(mid, 0.007, 0);
    foldedFacet(g, foot, l, ridge, i % 2 ? "#DFA9A3" : "#E6B0A7");
    foldedFacet(g, foot, ridge, r, i % 2 ? "#F1C6B2" : "#F4CBB8");
    g.tube([l, sector((left + mid) / 2, reach * 0.99, 0.006), ridge, sector((mid + right) / 2, reach * 0.99, 0.006), r], 0.008, "#F7D8C0", "ceramic");
    g.rod(sector(mid, 0.05, 0.003), sector(mid, reach * 0.91, 0.014), 0.008, 0.004, "#F2C8B5", "ceramic");
  }
  g.ell([cx, 0.977, 0.067], [0.146, 0.034, 0.12], "#E3AEA4", "ceramic");
  g.ell([cx + 0.009, 1.033, 0.096], [0.067, 0.065, 0.061], "#F5EBD3", "ceramic");
};
