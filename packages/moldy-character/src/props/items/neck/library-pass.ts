import type { Recipe, RecipeTools } from "../../recipe-builder";

export const studio = "neck/library-pass";

type Point = number[];

const mix = (a: number, b: number, t: number) => a + (b - a) * t;

function radius(y: number) {
  const slope = (0.795 - 0.705) / 0.622;
  return (0.795 - slope * (y + 0.35)) / Math.sqrt(1 - slope * slope);
}

function point(x: number, y: number, lift = 0): Point {
  const r = radius(y);
  return [x, y, Math.sqrt(Math.max(0.001, r * r - x * x)) + lift];
}

function path(g: RecipeTools, points: Point[], lift: number, r: number, color: string, material: string) {
  g.tube(points.map(([x, y]) => point(x, y, lift)), r, color, material);
}

const TAU = Math.PI * 2;

function backBand(g: RecipeTools, x: number, endY: number, r: number, color: string, lift = 0.021) {
  const start = Math.asin(x / (radius(endY) + lift));
  const pts = Array.from({ length: 33 }, (_, i) => {
    const a = mix(start, TAU - start, i / 32);
    const y = endY + 0.052 * (Math.cos(start) - Math.cos(a));
    const surface = radius(y) + lift;
    return [surface * Math.sin(a), y, surface * Math.cos(a)];
  });
  g.tube(pts, r, color, "fabric");
}

export const recipe: Recipe = (g) => {
  const strap = "#688775";
  backBand(g, 0.406, 0.122, 0.019, strap);
  path(g, [[-0.406, 0.122], [-0.285, 0.072], [-0.128, -0.022], [-0.056, -0.09], [-0.009, -0.105], [0.096, -0.05], [0.241, 0.052], [0.406, 0.122]], 0.032, 0.019, strap, "fabric");
  const x = -0.01,
    y = -0.218;
  g.box(point(x, y, 0.049), [0.134, 0.096, 0.024], 0.019, "#61867a", "rubber", [0, 0, -0.065]);
  g.box(point(x, y, 0.077), [0.12, 0.081, 0.012], 0.014, "#efdfb7", "matte", [0, 0, -0.065]);
  const cardFront = point(x, y, 0.077)[2] + 0.012,
    twist = -0.065;
  const print = (dx: number, dy: number) => [x + dx * Math.cos(twist) - dy * Math.sin(twist), y + dx * Math.sin(twist) + dy * Math.cos(twist), cardFront + 0.001];
  g.ell(print(-0.054, 0.016), [0.035, 0.032, 0.004], "#bb7768", "matte", [0, 0, twist]);
  g.ell(print(-0.054, -0.028), [0.045, 0.019, 0.004], "#bb7768", "matte", [0, 0, twist]);
  g.tube([print(0.016, 0.023), print(0.086, 0.023)], 0.006, "#597768", "matte");
  g.tube([print(0.016, -0.002), print(0.068, -0.002)], 0.0045, "#a1a78e", "matte");
  g.box(point(-0.006, -0.103, 0.061), [0.022, 0.023, 0.014], 0.006, "#b2aaa0", "metal");
};
