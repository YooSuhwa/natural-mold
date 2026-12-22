import type { RecipeTools } from "../recipe-builder";

export type Point = number[];

export const TAU = Math.PI * 2;
export const mix = (a: number, b: number, t: number) => a + (b - a) * t;

export function radius(y: number) {
  const slope = (0.795 - 0.705) / 0.622;
  return (0.795 - slope * (y + 0.35)) / Math.sqrt(1 - slope * slope);
}

export function point(x: number, y: number, lift = 0): Point {
  const r = radius(y);
  return [x, y, Math.sqrt(Math.max(0.001, r * r - x * x)) + lift];
}

export function path(g: RecipeTools, points: Point[], lift: number, r: number, color: string, material: string) {
  g.tube(points.map(([x, y]) => point(x, y, lift)), r, color, material);
}

export function around(angle: number, backY: number, frontY: number, lift: number): Point {
  const z = Math.cos(angle),
    y = mix(backY, frontY, Math.pow((1 + z) / 2, 2.2));
  const r = radius(y) + lift;
  return [Math.sin(angle) * r, y, z * r];
}

export function loop(g: RecipeTools, backY: number, frontY: number, r: number, color: string, material: string) {
  const pts = Array.from({ length: 33 }, (_, i) => around((i * TAU) / 32, backY, frontY, 0.01));
  g.tube(pts, r, color, material);
}

export function backBand(g: RecipeTools, x: number, endY: number, r: number, color: string, lift = 0.021) {
  const start = Math.asin(x / (radius(endY) + lift));
  const pts = Array.from({ length: 33 }, (_, i) => {
    const a = mix(start, TAU - start, i / 32);
    const y = endY + 0.052 * (Math.cos(start) - Math.cos(a));
    const surface = radius(y) + lift;
    return [surface * Math.sin(a), y, surface * Math.cos(a)];
  });
  g.tube(pts, r, color, "fabric");
}

export function cloth(g: RecipeTools, columns: Point[], color: string, lift = 0.025, puff = 0.023) {
  const rows: Point[][] = [];
  for (let j = 0; j <= 4; j++) {
    const t = j / 4;
    rows.push(
      columns.map(([x, top, bottom], i) => {
        const s = i / (columns.length - 1);
        return point(x, mix(top, bottom, t), lift + puff * Math.sin(Math.PI * t) * Math.sin(Math.PI * s));
      }),
    );
  }
  g.surface(rows.reverse(), color, "fabric", 0.018);
}

export function patch(g: RecipeTools, x: number, y: number, outline: Point[], depth: number, color: string, material: string, height = 0.045, rotation = 0) {
  g.plate(point(x, y, height), outline, depth, Math.min(0.012, depth * 0.28), color, material, [0, 0, rotation]);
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

export function straps(g: RecipeTools, left: Point, right: Point, color: string, width: number, finish = "fabric", sideHeight = 0.114) {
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
