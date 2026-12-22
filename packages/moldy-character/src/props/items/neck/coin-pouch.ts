import type { Recipe, RecipeTools } from "../../recipe-builder";

type Point = number[];

function radius(y: number) {
  const slope = (0.795 - 0.705) / 0.622;
  return (0.795 - slope * (y + 0.35)) / Math.sqrt(1 - slope * slope);
}

function point(x: number, y: number, lift = 0): Point {
  const r = radius(y);
  return [x, y, Math.sqrt(Math.max(0.001, r * r - x * x)) + lift];
}

function cord(g: RecipeTools, left: Point, right: Point, color: string, width: number) {
  const back: Point[] = [];
  for (let i = 0; i <= 16; i++) {
    const a = 1.12 + ((2 * Math.PI - 2.24) * i) / 16;
    const y = 0.114 + 0.065 * (1 - Math.cos(a));
    const r = point(0, y, 0.016)[2];
    back.push([r * Math.sin(a), y, r * Math.cos(a)]);
  }
  g.tube(back, width, color, "fabric");
  const ends = [back[back.length - 1], back[0]];
  [left, right].forEach((end, i) => {
    const start = ends[i],
      route = [start];
    for (let k = 1; k < 6; k++) {
      const t = k / 6,
        x = start[0] + (end[0] - start[0]) * t;
      const y = start[1] + (end[1] - start[1]) * t - 0.025 * Math.sin(Math.PI * t);
      route.push(point(x, y, 0.017 + (end[2] - point(end[0], end[1])[2] - 0.017) * Math.pow(t, 3)));
    }
    route.push(end);
    g.tube(route, width, color, "fabric");
  });
}

export const recipe: Recipe = (g) => {
  const x = -0.05,
    y = -0.2,
    z = point(x, y, 0.078)[2];
  cord(g, [x - 0.04, y + 0.15, z - 0.016], [x + 0.04, y + 0.15, z - 0.016], "#6b4a2c", 0.011);
  g.ell([x, y - 0.014, z], [0.165, 0.15, 0.078], "#9a6438", "fabric");
  g.ell([x, y + 0.126, z - 0.012], [0.07, 0.032, 0.056], "#87552f", "fabric");
  g.lathe([x, y + 0.142, z - 0.012], [[0.05, 0], [0.086, 0.032], [0.098, 0.062], [0.08, 0.07], [0.06, 0.046]], "#9a6438", "fabric");
  g.ring([x, y + 0.128, z - 0.012], 0.07, 0.012, "#5c3d22", "fabric", [Math.PI / 2, 0, 0]);
  g.ell([x - 0.064, y + 0.09, z + 0.045], [0.02, 0.02, 0.017], "#5c3d22", "fabric");
  g.lathe([x, y - 0.025, z + 0.07], [[0, -0.01], [0.07, -0.01], [0.077, 0], [0.07, 0.01], [0, 0.01]], "#f0c548", "metal", [Math.PI / 2, 0, 0]);
  g.ring([x, y - 0.025, z + 0.081], 0.05, 0.006, "#c9952e", "metal");
  g.box([x, y - 0.025, z + 0.082], [0.008, 0.032, 0.004], 0, "#c9952e", "metal");
  g.lathe([x + 0.03, y + 0.19, z - 0.01], [[0, -0.008], [0.05, -0.008], [0.056, 0], [0.05, 0.008], [0, 0.008]], "#f0c548", "metal", [Math.PI / 2 - 0.25, 0, 0.35]);
};
