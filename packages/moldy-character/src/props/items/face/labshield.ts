import { eyeHeight, radiusAt } from "../../../character/surface";
import { FACE_SPREAD, STUDIO_FACE, STUDIO_SCALE } from "../../recipe-adapter";
import type { Recipe, RecipeTools } from "../../recipe-builder";

export const studio = "face/labshield";

type Point = number[];
interface Base {
  origin: Point;
  rotation: Point;
}
interface Frame {
  outline: Point[];
  y: number;
  space: number;
  lift: number;
  rim: string;
  mat: string;
  r: number;
  bridge: Point;
  rise: number;
  armColor: string;
  hinge: Point;
  lens: string;
  bridgeR: number;
  hardware: string;
}

const silver = "#aebfc1";
const cream = "#f5dfba";
const sides = [-1, 1];
const faceX = 0.02;

function head(y: number) {
  return radiusAt(eyeHeight + (y - STUDIO_FACE.eyeY) * STUDIO_SCALE) / (STUDIO_SCALE * FACE_SPREAD);
}

function skin(x: number, y: number) {
  const r = head(y),
    dx = x - STUDIO_FACE.centerX;
  return Math.sqrt(Math.max(0.004, r * r - dx * dx));
}

function plane(x: number, y: number, lift: number): Base {
  const z = skin(x, y);
  const rx = -Math.atan((head(y - 0.01) - head(y + 0.01)) / 0.02);
  return { origin: [x, y, z + lift], rotation: [rx, Math.atan2(x - STUDIO_FACE.centerX, z), 0] };
}

function point(base: Base, x: number, y: number, z: number): Point {
  const rx = base.rotation[0],
    ry = base.rotation[1];
  const zz = y * Math.sin(rx) + z * Math.cos(rx);
  return [
    base.origin[0] + x * Math.cos(ry) + zz * Math.sin(ry),
    base.origin[1] + y * Math.cos(rx) - z * Math.sin(rx),
    base.origin[2] - x * Math.sin(ry) + zz * Math.cos(ry),
  ];
}

function path(start: Point, segments: Point[], detail: number) {
  const pts = [start];
  let prev = start;
  for (const c of segments) {
    for (let k = 1; k <= detail; k++) {
      const t = k / detail,
        u = 1 - t;
      pts.push([
        u * u * u * prev[0] + 3 * u * u * t * c[0] + 3 * u * t * t * c[2] + t * t * t * c[4],
        u * u * u * prev[1] + 3 * u * u * t * c[1] + 3 * u * t * t * c[3] + t * t * t * c[5],
      ]);
    }
    prev = [c[4], c[5]];
  }
  return pts;
}

function stroke(g: RecipeTools, base: Base, points: Point[], radius: number, color: string, material: string) {
  g.tube(points.map((p) => point(base, p[0], p[1], 0)), radius, color, material || "matte");
}

function eyes(g: RecipeTools, opts: Frame) {
  const baseFor: Record<number, Base> = {};
  for (const side of sides) {
    const base = plane(faceX + side * (opts.space || 0.234), opts.y || 0.58, opts.lift || 0.053);
    baseFor[side] = base;
    const points = opts.outline.map((p) => [side * p[0], p[1]]);
    if (opts.lens) {
      const outline = points.slice();
      if (side < 0) outline.reverse();
      g.plate(point(base, 0, 0, -0.006), outline, 0.011, 0.003, opts.lens, "lens", base.rotation);
    }
    stroke(g, base, points.concat([points[0]]), opts.r || 0.016, opts.rim, opts.mat || "matte");
    const hx = opts.hinge || [0.184, 0.04],
      joint = point(base, hx[0] * side, hx[1], 0);
    const span = [joint];
    for (const knot of [[0.8, 0, 0.026], [0.98, -0.003, 0.023], [1.18, -0.012, 0.021], [1.39, -0.036, 0.019], [1.57, -0.069, 0.012]]) {
      const y = joint[1] + knot[1],
        radius = head(y) + knot[2];
      span.push([STUDIO_FACE.centerX + side * radius * Math.sin(knot[0]), y, radius * Math.cos(knot[0])]);
    }
    g.tube(span, 0.014, opts.armColor || opts.rim, opts.mat || "matte");
    g.ell(joint, [0.026, 0.018, 0.019], opts.hardware, "metal");
  }
  const b = opts.bridge || [-0.164, 0.055],
    l = point(baseFor[-1], -b[0], b[1], 0.004),
    r = point(baseFor[1], b[0], b[1], 0.004);
  const rise = opts.rise == null ? 0.03 : opts.rise;
  g.tube(
    [
      l,
      [l[0] + (faceX - l[0]) * 0.55, l[1] + rise * 0.8, l[2] + 0.011],
      [faceX, (l[1] + r[1]) / 2 + rise, (l[2] + r[2]) / 2 + 0.019],
      [r[0] + (faceX - r[0]) * 0.55, r[1] + rise * 0.8, r[2] + 0.011],
      r,
    ],
    opts.bridgeR || 0.013,
    opts.rim,
    opts.mat || "matte",
  );
  return baseFor;
}

const shield = path(
  [-0.171, 0.081],
  [
    [-0.165, 0.151, -0.041, 0.156, 0.05, 0.151],
    [0.143, 0.149, 0.203, 0.145, 0.214, 0.086],
    [0.228, 0.006, 0.192, -0.088, 0.124, -0.11],
    [0.04, -0.133, -0.046, -0.131, -0.107, -0.09],
    [-0.123, -0.026, -0.137, 0.01, -0.171, 0.027],
    [-0.181, 0.045, -0.173, 0.061, -0.171, 0.081],
  ],
  5,
).slice(0, -1);

export const recipe: Recipe = (g) => {
  const b = eyes(g, {
    outline: shield,
    y: 0.584,
    space: 0.225,
    lift: 0.084,
    lens: "#c7d9d4",
    rim: "#a6c1bd",
    mat: "matte",
    r: 0.018,
    bridge: [-0.171, 0.08],
    bridgeR: 0.021,
    rise: 0.027,
    hinge: [0.204, 0.104],
    armColor: "#6c8e87",
    hardware: silver,
  });
  for (const s of sides) {
    const a = point(b[s], s * 0.177, 0.116, 0);
    g.ell(a, [0.036, 0.021, 0.022], cream, "rubber", b[s].rotation);
  }
};
