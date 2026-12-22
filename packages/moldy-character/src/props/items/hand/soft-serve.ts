import type { Recipe } from "../../recipe-builder";

export const studio = "hand/soft-serve";

export const recipe: Recipe = (g) => {
  const base = [-0.031, -0.172, 0.272],
    ringX = Math.PI / 2;
  g.lathe(base, [[0.014, 0], [0.023, 0.012], [0.111, 0.283], [0.116, 0.302], [0.117, 0.323], [0.104, 0.326]], "#d89b5f", "matte");
  for (const dir of [-1, 1])
    for (const start of [-1.18, -0.49, 0.2, 0.89]) {
      const line = [];
      for (let j = 0; j <= 6; j++) {
        const t = j / 6,
          y = 0.045 + 0.247 * t,
          a = start + dir * (t - 0.5) * 1.65,
          r = 0.024 + 0.09 * (y / 0.3);
        line.push([base[0] + r * Math.sin(a), base[1] + y, base[2] + r * Math.cos(a)]);
      }
      g.tube(line, 0.0038, "#efbd81", "matte");
    }
  g.ring([base[0], 0.155, base[2]], 0.112, 0.009, "#e8ac72", "matte", [ringX, 0, 0]);
  g.lathe([base[0], 0.144, base[2]], [[0.085, 0], [0.124, 0.02], [0.137, 0.05], [0.108, 0.099], [0.107, 0.127], [0.072, 0.183], [0.047, 0.209], [0.022, 0.234]], "#f0a9ab", "ceramic");
  const swirl = [];
  for (let i = 0; i <= 34; i++) {
    const t = i / 34,
      a = 2 * Math.PI * (2.18 * t + 0.13),
      r = 0.111 * (1 - 0.69 * t);
    swirl.push([base[0] + r * Math.cos(a), 0.186 + 0.185 * t, base[2] + r * Math.sin(a)]);
  }
  g.tube(swirl, 0.035, "#fac5bd", "ceramic");
  const end = swirl[swirl.length - 1],
    curl = [base[0] - 0.02, 0.388, base[2] + 0.023];
  g.rod(end, curl, 0.035, 0.018, "#f7bdb7", "ceramic");
  g.rod(curl, [base[0] - 0.038, 0.397, base[2] + 0.015], 0.018, 0.002, "#f8c4bb", "ceramic");
};
