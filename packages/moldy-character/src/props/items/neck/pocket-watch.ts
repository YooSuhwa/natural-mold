import type { Recipe, RecipeTools } from "../../recipe-builder";

export const studio = "neck/pocket-watch";

type Point = number[];

function radius(y: number) {
  const slope = (0.795 - 0.705) / 0.622;
  return (0.795 - slope * (y + 0.35)) / Math.sqrt(1 - slope * slope);
}

function point(x: number, y: number, lift = 0): Point {
  const r = radius(y);
  return [x, y, Math.sqrt(Math.max(0.001, r * r - x * x)) + lift];
}

function rearCord(g: RecipeTools, width: number, color: string, finish: string, sideHeight: number) {
  const points: Point[] = [];
  for (let i = 0; i <= 16; i++) {
    const a = 1.12 + ((2 * Math.PI - 2.24) * i) / 16;
    const y = sideHeight + 0.065 * (1 - Math.cos(a));
    const r = point(0, y, 0.016)[2];
    points.push([r * Math.sin(a), y, r * Math.cos(a)]);
  }
  g.tube(points, width, color, finish);
  return [points[points.length - 1], points[0]];
}

function straps(g: RecipeTools, left: Point, right: Point, color: string, width: number, finish = "fabric", sideHeight = 0.114) {
  const ends = rearCord(g, width, color, finish, sideHeight);
  [left, right].forEach((lug, i) => {
    const start = ends[i],
      route = [start];
    for (let k = 1; k < 6; k++) {
      const t = k / 6,
        x = start[0] + (lug[0] - start[0]) * t;
      const y = start[1] + (lug[1] - start[1]) * t - 0.025 * Math.sin(Math.PI * t);
      route.push(point(x, y, 0.017 + (lug[2] - point(lug[0], lug[1])[2] - 0.017) * Math.pow(t, 3)));
    }
    route.push(lug);
    g.tube(route, width, color, finish);
  });
}

export const recipe: Recipe = (g) => {
  const x = -0.099,
    y = -0.152,
    z = point(x, y, 0.06)[2];
  straps(g, [x - 0.03, 0.075, z], [x + 0.03, 0.075, z], "#9c784c", 0.012, "metal");
  g.ring([x, 0.044, z], 0.043, 0.01, "#c2975a", "metal");
  g.rod([x, y + 0.104, z], [x, y + 0.158, z], 0.018, 0.025, "#a88256", "metal");
  g.lathe([x, y, z], [[0.112, -0.022], [0.135, -0.015], [0.139, 0.009], [0.132, 0.028], [0.119, 0.034]], "#c09a5f", "metal", [Math.PI / 2, 0, 0]);
  g.ell([x, y, z + 0.028], [0.115, 0.115, 0.011], "#eee0bf", "ceramic");
  for (let i = 0; i < 4; i++) {
    const a = (i * Math.PI) / 2,
      xx = x + 0.09 * Math.sin(a),
      yy = y + 0.09 * Math.cos(a);
    g.box([xx, yy, z + 0.039], [0.006, 0.012, 0.003], 0.003, "#756759", "matte", [0, 0, -a]);
  }
  g.rod([x, y, z + 0.046], [x - 0.048, y + 0.035, z + 0.046], 0.008, 0.006, "#54666a", "metal");
  g.rod([x, y, z + 0.047], [x + 0.062, y + 0.047, z + 0.047], 0.007, 0.004, "#54666a", "metal");
  g.ell([x, y, z + 0.048], [0.013, 0.013, 0.007], "#a97a54", "metal");
};
