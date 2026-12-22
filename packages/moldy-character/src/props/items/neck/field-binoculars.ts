import type { Recipe, RecipeTools } from "../../recipe-builder";

export const studio = "neck/field-binoculars";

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
  const z = point(0, -0.13, 0.075)[2],
    y = -0.133,
    tilt = -0.61;
  straps(g, [-0.14, -0.025, z], [0.14, -0.025, z], "#685940", 0.017);
  for (const side of [-1, 1]) {
    const x = side * 0.104;
    const prism = [[0.076, -0.14], [0.087, -0.12], [0.084, -0.068], [0.065, 0.015], [0.05, 0.036], [0.049, 0.097], [0.055, 0.107], [0.053, 0.129]];
    g.lathe([x, y, z], prism, "#426768", "matte", [tilt, 0, 0]);
    g.lathe([x, y, z], [[0.078, -0.142], [0.086, -0.134], [0.086, -0.119], [0.081, -0.116]], "#a78656", "metal", [tilt, 0, 0]);
    g.lathe([x, y, z], [[0.05, 0.085], [0.058, 0.091], [0.058, 0.116], [0.054, 0.126]], "#37464c", "rubber", [tilt, 0, 0]);
    g.ell([x, y - 0.146 * Math.cos(tilt), z - 0.146 * Math.sin(tilt)], [0.066, 0.01, 0.066], "#497988", "ceramic", [tilt, 0, 0]);
  }
  g.box([0, y + 0.015, z + 0.007], [0.087, 0.025, 0.027], 0.017, "#5e736c", "metal");
  g.lathe([0, y + 0.045, z + 0.026], [[0.022, -0.025], [0.032, -0.021], [0.032, 0.016], [0.021, 0.027]], "#aa915f", "metal");
};
