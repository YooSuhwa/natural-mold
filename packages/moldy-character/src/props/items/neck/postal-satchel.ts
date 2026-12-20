import type { Recipe, RecipeTools } from "../../recipe-builder";

export const studio = "neck/postal-satchel";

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
  const cx = -0.19,
    cy = -0.213,
    cz = point(cx, cy, 0.057)[2],
    yaw = -0.24;
  const pos = (x: number, y: number, z: number) => [cx + x * Math.cos(yaw) + z * Math.sin(yaw), cy + y, cz - x * Math.sin(yaw) + z * Math.cos(yaw)];
  straps(g, pos(-0.18, 0.102, 0), pos(0.18, 0.102, 0), "#a35c3c", 0.029);
  g.box(pos(0, 0, 0), [0.216, 0.15, 0.055], 0.046, "#a76141", "matte", [0, yaw, 0]);
  g.plate(pos(0, 0.041, 0.059), [[-0.201, 0.08], [-0.201, -0.025], [-0.183, -0.058], [-0.052, -0.108], [0.02, -0.115], [0.182, -0.059], [0.203, -0.03], [0.201, 0.08]], 0.025, 0.011, "#cf8850", "matte", [0, yaw, 0]);
  g.box(pos(0.012, -0.066, 0.08), [0.029, 0.058, 0.012], 0.009, "#6d483a", "fabric", [0, yaw, 0]);
  g.box(pos(0.012, -0.052, 0.097), [0.036, 0.023, 0.006], 0.009, "#d6ae64", "metal", [0, yaw, 0]);
  for (const side of [-1, 1]) {
    g.ring(pos(side * 0.178, 0.111, 0.002), 0.024, 0.006, "#cda764", "metal", [0, yaw, 0]);
  }
};
