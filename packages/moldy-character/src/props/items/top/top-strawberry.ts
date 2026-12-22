import type { Recipe } from "../../recipe-builder";
import { fruitsInlay, grown } from "../shapes";

export const studio = "top/topStrawberry";

export const recipe: Recipe = (tools) => {
  const g = grown(tools, [0, 0.95, 0], 1.14);
  const profile = [[0, -0.143], [0.025, -0.134], [0.051, -0.115], [0.082, -0.084], [0.11, -0.049], [0.132, -0.008], [0.144, 0.032], [0.147, 0.064], [0.138, 0.091], [0.117, 0.108], [0.085, 0.115], [0.052, 0.113], [0.026, 0.102], [0, 0.098]];
  const width = 1.24,
    height = 1.145,
    tip = 0.953;
  const fy = (y: number) => tip + (y - tip) * height;
  const fruit = (x: number, y: number, z: number) => [x * width, fy(y), 0.008 + (z - 0.008) * width];
  g.lathe(fruit(0, 1.096, 0.008), profile.map((p) => [p[0] * width, p[1] * height]), "#dd5b66", "matte");
  [[-0.092, 0.074, 6], [-0.054, 0.106, 8], [-0.016, 0.128, 9], [0.028, 0.142, 10], [0.069, 0.145, 9]].forEach((row, j) => {
    for (let i = 0; i < row[2]; i++) {
      const a = ((i + 0.48 * (j % 2)) * 2 * Math.PI) / row[2] + 0.13,
        r = row[1];
      const slope = [-0.6, -0.52, -0.39, -0.18, 0.15][j];
      fruitsInlay(g, fruit(Math.sin(a) * r, 1.096 + row[0], 0.008 + Math.cos(a) * r), a, 0.0064, 0.0102, 0.0042, slope, "#f2c88b", "matte");
    }
  });
  for (let j = 0; j < 5; j++) {
    const dir = (2 * Math.PI * j) / 5 + 0.35,
      sn = Math.sin(dir),
      cs = Math.cos(dir);
    const length = 1 - 0.045 * (j % 2);
    const sections = [[0.005, 0.105, 0.006], [0.03, 0.117, 0.02], [0.061, 0.122, 0.034], [0.094, 0.121, 0.035], [0.116, 0.114, 0.03], [0.133, 0.102, 0.022], [0.144, 0.092, 0.013], [0.149, 0.084, 0.002]];
    const sepal = sections.map((s) =>
      [1, 0.48, 0, -0.48, -1].map((v) => {
        const r = s[0] * length,
          across = v * s[2];
        return fruit(sn * r + cs * across, 1.096 + s[1] + 0.0035 * (1 - v * v), 0.008 + cs * r - sn * across);
      }),
    );
    g.surface(sepal, j % 2 ? "#58884a" : "#67984f", "leaf", 0.0045);
  }
  g.tube([fruit(0, 1.195, 0.008), fruit(0.004, 1.233, 0.005), fruit(0.022, 1.256, -0.001), fruit(0.042, 1.267, -0.012)], 0.014, "#5d7d48", "leaf");
};
