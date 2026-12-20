import type { Recipe, RecipeTools } from "../../recipe-builder";

export const studio = "neck/film-camera";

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
  const y = -0.145,
    z = point(0, y, 0.048)[2],
    lensY = y - 0.012;
  straps(g, [-0.193, y + 0.077, z], [0.193, y + 0.077, z], "#745d51", 0.017, "fabric");
  g.box([0, y, z], [0.222, 0.127, 0.063], 0.034, "#427773", "matte");
  g.box([0, y + 0.082, z + 0.006], [0.224, 0.043, 0.068], 0.023, "#efe0c3", "metal");
  g.box([-0.128, y + 0.083, z + 0.075], [0.047, 0.019, 0.007], 0.006, "#3b5555", "lens");
  g.rod([0.132, y + 0.115, z], [0.132, y + 0.151, z], 0.032, 0.029, "#995544", "metal");
  g.lathe([0.015, lensY, z + 0.071], [[0.078, -0.008], [0.094, 0.002], [0.098, 0.012], [0.087, 0.024], [0.09, 0.046], [0.082, 0.054]], "#343f45", "rubber", [Math.PI / 2, 0, 0]);
  g.ring([0.015, lensY, z + 0.125], 0.069, 0.006, "#d2ae76", "metal");
  g.ell([0.015, lensY, z + 0.122], [0.063, 0.063, 0.013], "#426976", "lens");
  g.ell([-0.005, lensY + 0.022, z + 0.136], [0.015, 0.007, 0.002], "#dce9d7", "ceramic", [0, 0, 0.45]);
};
