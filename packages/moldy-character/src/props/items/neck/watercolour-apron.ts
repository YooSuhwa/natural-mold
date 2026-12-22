import type { Recipe, RecipeTools } from "../../recipe-builder";

export const studio = "neck/watercolour-apron";

type Point = number[];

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
  const z = point(0, -0.145, 0.036)[2],
    y = -0.15;
  straps(g, point(-0.107, 0.13, 0.042), point(0.107, 0.13, 0.042), "#c99865", 0.018, "fabric", 0.218);
  const sections = [[-0.38, 0.229], [-0.354, 0.249], [-0.289, 0.25], [-0.141, 0.234], [-0.071, 0.21], [-0.051, 0.182], [0.035, 0.145], [0.111, 0.132], [0.136, 0.116]];
  function bibPoint(x: number, h: number, width: number, extra = 0) {
    const u = x / width;
    return point(x, h, 0.028 + 0.018 * (1 - u * u) + 0.012 * Math.cos(u * 8) * Math.max(0, -h / 0.38) + extra);
  }
  const rows = sections.map(([h, width], j) =>
    Array.from({ length: 11 }, (_, i) => {
      const u = (i - 5) / 5,
        hem = j < 2 ? 0.01 * u * u + 0.006 * Math.sin(u * 5) : 0;
      return bibPoint(u * width, h + hem, width);
    }),
  );
  g.surface(rows, "#658d99", "fabric", 0.014);
  g.plate([0.01, y - 0.101, z + 0.046], [[-0.121, 0.067], [0.121, 0.067], [0.11, -0.058], [0.086, -0.08], [-0.081, -0.08], [-0.108, -0.05]], 0.025, 0.008, "#91aca9", "fabric");
  path(g, [[-0.107, 0.124], [-0.053, 0.122], [0.007, 0.122], [0.06, 0.123], [0.111, 0.124]], 0.054, 0.005, "#bfbd9b", "fabric");
  const ferrule = bibPoint(-0.052, y + 0.121, 0.17, 0.013),
    tip = bibPoint(-0.048, y + 0.149, 0.16, 0.014);
  g.rod([-0.069, -0.225, z + 0.039], ferrule, 0.01, 0.012, "#d19b56", "wood");
  g.rod(ferrule, tip, 0.013, 0.018, "#dfc8a1", "metal");
  g.ell(bibPoint(-0.046, y + 0.161, 0.16, 0.016), [0.019, 0.031, 0.013], "#a85a58", "matte", [0, 0, -0.12]);
  g.rod([0.003, -0.223, z + 0.039], bibPoint(0.069, y + 0.14, 0.16, 0.011), 0.009, 0.011, "#e4b776", "wood");
  g.ell(bibPoint(0.073, y + 0.15, 0.16, 0.013), [0.018, 0.029, 0.013], "#696983", "fabric", [0, 0, -0.35]);
  const dots: [number, number, number, number, string][] = [[0.155, 0.012, 0.022, 0.234, "#df9d7a"], [0.124, 0.038, 0.012, 0.224, "#ecd09a"], [-0.169, -0.147, 0.016, 0.25, "#d3bec7"]];
  for (const [x, yy, r, w, c] of dots) g.ell(bibPoint(x, yy + y, w, 0.003), [r, r * 0.84, 0.005], c, "matte", [0, (0.35 * x) / w, 0]);
};
