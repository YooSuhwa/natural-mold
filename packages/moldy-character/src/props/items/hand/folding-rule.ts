import type { Recipe } from "../../recipe-builder";

export const studio = "hand/folding-rule";

export const recipe: Recipe = (g) => {
  const pivots = [[0.075, -0.178], [-0.067, 0.327], [-0.236, 0.09], [-0.298, 0.288]];
  const shades = ["#d1a36a", "#ddba7e", "#d8ae72"];
  for (let i = 0; i < 3; i++) {
    const a = pivots[i],
      b = pivots[i + 1],
      dx = b[0] - a[0],
      dy = b[1] - a[1],
      len = Math.hypot(dx, dy);
    const nx = dy / len,
      ny = -dx / len,
      z = 0.242 + i * 0.02;
    g.box([(a[0] + b[0]) / 2, (a[1] + b[1]) / 2, z], [0.042, len / 2 + 0.016, 0.014], 0.012, shades[i], "wood", [0, 0, -Math.atan2(dx, dy)]);
    const count = Math.max(3, Math.round(len / 0.043));
    for (let j = 1; j < count; j++) {
      const f = j / count,
        x = a[0] + dx * f,
        y = a[1] + dy * f,
        tick = j % 2 ? 0.016 : 0.002;
      g.rod([x + nx * tick, y + ny * tick, z + 0.016], [x + nx * 0.036, y + ny * 0.036, z + 0.016], 0.0055, 0.0055, "#785e45", "matte");
    }
    if (i > 0) g.ell([a[0], a[1], z + 0.02], [0.027, 0.027, 0.009], "#997c55", "metal");
  }
};
