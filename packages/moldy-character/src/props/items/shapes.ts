import type { RecipeTools, Vec3 } from "../recipe-builder";

type Point = number[];
const pi = Math.PI;

export function bladePoint(root: Vec3, angle: number, pitch: number, x: number, y: number, z: number): Point {
  const up = y * Math.cos(pitch) - z * Math.sin(pitch);
  return [root[0] + x * Math.cos(angle) - up * Math.sin(angle), root[1] + x * Math.sin(angle) + up * Math.cos(angle), root[2] + y * Math.sin(pitch) + z * Math.cos(pitch)];
}

export function blade(g: RecipeTools, root: Vec3, length: number, halfWidth: number, angle: number, pitch: number, tint: string, curl: number) {
  const rows: Point[][] = [];
  const sections = halfWidth < 0.06 ? 7 : 10,
    strips = halfWidth < 0.06 ? 3 : 4;
  for (let i = 0; i <= sections; i++) {
    const t = i / sections,
      envelope = Math.pow(Math.max(0.001, Math.sin(pi * t)), 0.72),
      row: Point[] = [];
    for (let j = -strips; j <= strips; j++) {
      const side = j / strips,
        bend = (0.015 + halfWidth * 0.15) * envelope * (1 - side * side) + curl * t * t + 0.17 * halfWidth * t * side;
      row.push(bladePoint(root, angle, pitch, side * halfWidth * envelope, length * t, bend));
    }
    rows.push(row);
  }
  g.surface(rows, tint, "leaf", 0.008);
}

export function fan(g: RecipeTools, root: Vec3, outline: Point[], angle: number, pitch: number, tint: string, relief: (x: number, y: number, r: number) => number) {
  const center = outline.reduce((p, v) => [p[0] + v[0] / outline.length, p[1] + v[1] / outline.length], [0, 0]);
  const area = outline.reduce((sum, p, i) => {
    const q = outline[(i + 1) % outline.length];
    return sum + p[0] * q[1] - p[1] * q[0];
  }, 0);
  if (area < 0) outline = outline.slice().reverse();
  const rows: Point[][] = [];
  for (let j = 0; j <= 8; j++) {
    const r = 1 - j * 0.12499;
    rows.push(
      outline.concat([outline[0]]).map((p) => {
        const x = center[0] + r * (p[0] - center[0]),
          y = center[1] + r * (p[1] - center[1]);
        return bladePoint(root, angle, pitch, x, y, relief(x, y, r));
      }),
    );
  }
  g.surface(rows, tint, "leaf", 0.009);
}

export function fruitsLeaf(g: RecipeTools, base: Vec3, l: number, h: number, color: string, angle: number, pitch: number) {
  const c = Math.cos(angle),
    s = Math.sin(angle);
  function project(x: number, y: number, z: number) {
    const lifted = y * Math.cos(pitch) - z * Math.sin(pitch);
    return [base[0] + c * x - s * lifted, base[1] + s * x + c * lifted, base[2] + y * Math.sin(pitch) + z * Math.cos(pitch)];
  }
  const midline = (u: number) => 0.14 * h * Math.sin(u * Math.PI * 0.8);
  const ridge = (u: number) => 0.014 * Math.sin(u * Math.PI) - 0.013 * u * u;
  const sections = [0, 0.08, 0.22, 0.42, 0.62, 0.8, 0.94, 1];
  g.surface(
    sections.map((u) => {
      const w = Math.pow(Math.sin(Math.PI * u), 0.86) * h * (0.9 - 0.3 * u);
      return [1, 0.58, 0, -0.58, -1].map((v) => project(l * u, midline(u) + v * w, ridge(u) - 0.018 * Math.abs(v) * Math.sin(u * Math.PI) + 0.007 * v * u));
    }),
    color,
    "leaf",
    0.006,
  );
  g.tube(
    [0.045, 0.29, 0.55, 0.78].map((u) => project(l * u, midline(u), ridge(u) + 0.001)),
    0.0033,
    "#a5ba7a",
    "leaf",
  );
}

export function fruitsInlay(g: RecipeTools, center: Vec3, a: number, rx: number, ry: number, depth: number, pitch: number, color: string, finish: string) {
  const cs = Math.cos(a),
    sn = Math.sin(a),
    ct = Math.cos(pitch),
    st = Math.sin(pitch);
  const grid = [-1, -0.62, 0, 0.62, 1].map((v) => {
    const w = Math.sqrt(1 - v * v);
    return [-1, -0.5, 0, 0.5, 1].map((u) => {
      const x = rx * u * w,
        y = ry * v,
        z = depth * w * Math.sqrt(1 - u * u);
      const radial = ct * z - st * y;
      return [center[0] + cs * x + sn * radial, center[1] + ct * y + st * z, center[2] - sn * x + cs * radial];
    });
  });
  g.surface(grid, color, finish);
}

export function foldedFacet(g: RecipeTools, a: Vec3, b: Vec3, c: Vec3, color: string) {
  const sub = (p: Vec3, q: Vec3) => p.map((x, i) => x - q[i]);
  const unit = (v: Point) => {
    const l = Math.hypot(...v);
    return v.map((x) => x / l);
  };
  const cross = (u: Point, v: Point) => [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]];
  const dot = (u: Point, v: Point) => u[0] * v[0] + u[1] * v[1] + u[2] * v[2];
  const u = unit(sub(b, a)),
    n = unit(cross(u, sub(c, a))),
    v = cross(n, u);
  const center = a.map((x, i) => (x + b[i] + c[i]) / 3);
  const shape = [a, b, c].map((p) => {
    const d = sub(p, center);
    return [dot(d, u), dot(d, v)];
  });
  g.plate(center, shape, 0.008, 0.002, color, "matte", [Math.atan2(v[2], n[2]), Math.asin(-Math.max(-1, Math.min(1, u[2]))), Math.atan2(u[1], u[0])]);
}

export function grown(g: RecipeTools, origin: Vec3, k: number): RecipeTools {
  const at = (p: Vec3) => p.map((value, axis) => origin[axis] + (value - origin[axis]) * k);
  const times = (values: Vec3) => values.map((value) => value * k);
  return {
    ell: (center, radii, hex, finish, rot) => g.ell(at(center), times(radii), hex, finish, rot),
    box: (center, half, bevel, hex, finish, rot) => g.box(at(center), times(half), bevel * k, hex, finish, rot),
    rod: (a, b, rA, rB, hex, finish) => g.rod(at(a), at(b), rA * k, rB * k, hex, finish),
    ring: (center, major, minor, hex, finish, rot, scale) => g.ring(at(center), major * k, minor * k, hex, finish, rot, scale),
    lathe: (center, profile, hex, finish, rot) => g.lathe(at(center), profile.map(times), hex, finish, rot),
    tube: (points, r, hex, finish) => g.tube(points.map(at), r * k, hex, finish),
    plate: (center, outline, depth, bevel, hex, finish, rot) => g.plate(at(center), outline.map(times), depth * k, bevel * k, hex, finish, rot),
    surface: (rows, hex, finish, thickness) => g.surface(rows.map((row) => row.map(at)), hex, finish, thickness === undefined ? undefined : thickness * k),
  };
}

export type Euler = [number, number, number];

export function turn([x, y, z]: Euler) {
  const cx = Math.cos(x),
    sx = Math.sin(x),
    cy = Math.cos(y),
    sy = Math.sin(y),
    cz = Math.cos(z),
    sz = Math.sin(z);
  return (v: Vec3): Point => {
    const a = v[1] * cx - v[2] * sx,
      b = v[1] * sx + v[2] * cx,
      c = v[0] * cy + b * sy;
    return [c * cz - a * sz, c * sz + a * cz, -v[0] * sy + b * cy];
  };
}

export function held(origin: Vec3, rot: Euler) {
  const r = turn(rot);
  return (x: number, y: number, z: number): Point => {
    const p = r([x, y, z]);
    return [origin[0] + p[0], origin[1] + p[1], origin[2] + p[2]];
  };
}

export function rect(halfWidth: number, halfHeight: number, x = 0, y = 0): Point[] {
  return [
    [x - halfWidth, y - halfHeight],
    [x + halfWidth, y - halfHeight],
    [x + halfWidth, y + halfHeight],
    [x - halfWidth, y + halfHeight],
  ];
}

export function onAxis(origin: number[], angle: number, x: number, y: number, z: number): Point {
  const cs = Math.cos(angle),
    sn = Math.sin(angle);
  return [origin[0] + cs * x - sn * y, origin[1] + sn * x + cs * y, origin[2] + z];
}
