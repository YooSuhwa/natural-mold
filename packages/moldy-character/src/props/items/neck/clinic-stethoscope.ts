import type { Recipe, RecipeTools } from "../../recipe-builder";

export const studio = "neck/clinic-stethoscope";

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

export const recipe: Recipe = (g) => {
  const ends = rearCord(g, 0.02, "#548184", "rubber", 0.112);
  g.tube([ends[0], point(-0.52, 0.135, 0.018), point(-0.426, 0.039, 0.019), point(-0.399, -0.111, 0.019), point(-0.334, -0.208, 0.022), point(-0.244, -0.213, 0.023), point(-0.178, -0.148, 0.023)], 0.021, "#548184", "rubber");
  path(g, [[-0.178, -0.15], [-0.145, -0.082], [-0.137, 0.008], [-0.145, 0.08]], 0.025, 0.015, "#bcaa8b", "metal");
  path(g, [[-0.178, -0.15], [-0.214, -0.06], [-0.23, 0.028], [-0.223, 0.099]], 0.026, 0.015, "#bcaa8b", "metal");
  for (const [x, y] of [[-0.145, 0.081], [-0.223, 0.1]]) g.ell(point(x, y, 0.029), [0.026, 0.032, 0.024], "#3e565a", "rubber");
  g.tube([ends[1], point(0.513, 0.086, 0.019), point(0.419, 0.032, 0.02), point(0.29, -0.064, 0.022), point(0.244, -0.129, 0.025), point(0.242, -0.191, 0.032)], 0.021, "#548184", "rubber");
  const z = point(0.241, -0.218, 0.039)[2];
  g.ell([0.241, -0.218, z], [0.091, 0.091, 0.038], "#b7ae97", "metal", [0, 0.27, 0]);
  g.ell([0.247, -0.218, z + 0.028], [0.071, 0.074, 0.022], "#e8ddbe", "ceramic", [0, 0.27, 0]);
  g.ell([0.251, -0.215, z + 0.047], [0.042, 0.044, 0.008], "#98afaa", "matte", [0, 0.27, 0]);
};
