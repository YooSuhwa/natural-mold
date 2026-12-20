import { eyeHeight, radiusAt } from "../../character/surface";
import { FACE_SPREAD, STUDIO_FACE, STUDIO_SCALE } from "../recipe-adapter";
import type { RecipeTools } from "../recipe-builder";

type Point = number[];
export interface Base {
  origin: Point;
  rotation: Point;
}
export interface Frame {
  outline: Point[];
  space?: number;
  y?: number;
  lift?: number;
  lens?: string;
  rim: string;
  r?: number;
  mat?: string;
  brow?: Point[];
  browR?: number;
  browColor?: string;
  browMat?: string;
  arm?: boolean;
  hinge?: Point;
  armR?: number;
  armColor?: string;
  armMat?: string;
  hardware?: string;
  bridge?: Point;
  rise?: number;
  bridgeR?: number;
  bridgeColor?: string;
  bridgeMat?: string;
}

export const brass = "#ab784d",
  gold = "#dfb877",
  tea = "#6d5649",
  cream = "#f5dfba",
  sides = [-1, 1],
  faceX = 0.02;

export function path(start: Point, segments: Point[], detail: number) {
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

export function oval(cx: number, cy: number, w: number, h: number, count: number) {
  return Array.from({ length: count }, (_, i) => {
    const a = (i * 2 * Math.PI) / count;
    return [cx + w * Math.cos(a), cy + h * Math.sin(a)];
  });
}

export function point(base: Base, x: number, y: number, z: number): Point {
  const rx = base.rotation[0],
    ry = base.rotation[1];
  const zz = y * Math.sin(rx) + z * Math.cos(rx);
  return [
    base.origin[0] + x * Math.cos(ry) + zz * Math.sin(ry),
    base.origin[1] + y * Math.cos(rx) - z * Math.sin(rx),
    base.origin[2] - x * Math.sin(ry) + zz * Math.cos(ry),
  ];
}

export interface FaceSurface {
  skin(x: number, y: number): number;
  plane(x: number, y: number, lift: number): Base;
  around(side: number, radius: number, angle: number): number;
}

export const studioFace: FaceSurface = {
  skin(x, y) {
    const t = Math.max(0, Math.min(1, (y + 0.35) / 0.622));
    const r = 0.795 - 0.09 * t,
      dy = y - (-0.35 + 0.622 * t);
    return Math.sqrt(Math.max(0.004, r * r - dy * dy - x * x));
  },
  plane(x, y, lift) {
    const z = studioFace.skin(x, y);
    const rx = -Math.asin(Math.max(-0.72, Math.min(0.72, (y - 0.272) / 0.705)));
    return { origin: [x, y, z + lift], rotation: [rx, Math.atan2(x, z), 0] };
  },
  around(side, radius, angle) {
    return side * radius * Math.sin(angle);
  },
};

function officeHead(y: number) {
  return radiusAt(eyeHeight + (y - STUDIO_FACE.eyeY) * STUDIO_SCALE) / (STUDIO_SCALE * FACE_SPREAD);
}

export const officeFace: FaceSurface = {
  skin(x, y) {
    const r = officeHead(y),
      dx = x - STUDIO_FACE.centerX;
    return Math.sqrt(Math.max(0.004, r * r - dx * dx));
  },
  plane(x, y, lift) {
    const z = officeFace.skin(x, y);
    const rx = -Math.atan((officeHead(y - 0.01) - officeHead(y + 0.01)) / 0.02);
    return { origin: [x, y, z + lift], rotation: [rx, Math.atan2(x - STUDIO_FACE.centerX, z), 0] };
  },
  around(side, radius, angle) {
    return STUDIO_FACE.centerX + side * radius * Math.sin(angle);
  },
};

export function stroke(g: RecipeTools, base: Base, points: Point[], radius: number, color: string, material?: string, z?: number) {
  g.tube(points.map((p) => point(base, p[0], p[1], z || 0)), radius, color, material || "matte");
}

export function laid(g: RecipeTools, b: Base, outline: Point[], depth: number, bevel: number, color: string, material?: string) {
  g.plate(b.origin, outline, depth, bevel, color, material || "ceramic", b.rotation);
}

export function eyes(g: RecipeTools, opts: Frame, surface: FaceSurface = studioFace) {
  const baseFor: Record<number, Base> = {};
  for (const side of sides) {
    const base = surface.plane(faceX + side * (opts.space || 0.234), opts.y || 0.58, opts.lift || 0.053);
    baseFor[side] = base;
    const points = opts.outline.map((p) => [side * p[0], p[1]]);
    if (opts.lens) {
      const outline = points.slice();
      if (side < 0) outline.reverse();
      g.plate(point(base, 0, 0, -0.006), outline, 0.011, 0.003, opts.lens, "lens", base.rotation);
    }
    stroke(g, base, points.concat([points[0]]), opts.r || 0.016, opts.rim, opts.mat || "matte");
    if (opts.brow) stroke(g, base, opts.brow.map((p) => [p[0] * side, p[1]]), opts.browR || 0.024, opts.browColor || "", opts.browMat, 0.002);
    if (opts.arm !== false) {
      const hx = opts.hinge || [0.184, 0.04],
        joint = point(base, hx[0] * side, hx[1], 0);
      const span = [joint];
      for (const knot of [[0.8, 0, 0.026], [0.98, -0.003, 0.023], [1.18, -0.012, 0.021], [1.39, -0.036, 0.019], [1.57, -0.069, 0.012]]) {
        const y = joint[1] + knot[1],
          radius = surface.skin(surface === studioFace ? 0 : STUDIO_FACE.centerX, y) + knot[2];
        span.push([surface.around(side, radius, knot[0]), y, radius * Math.cos(knot[0])]);
      }
      g.tube(span, opts.armR || 0.014, opts.armColor || opts.rim, opts.armMat || opts.mat || "matte");
      g.ell(joint, [0.026, 0.018, 0.019], opts.hardware || gold, "metal");
    }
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
    opts.bridgeColor || opts.rim,
    opts.bridgeMat || opts.mat || "matte",
  );
  return baseFor;
}

export function cheek(x: number, y: number, lift?: number, surface: FaceSurface = studioFace) {
  return surface.plane(x, y, lift == null ? 0.011 : lift);
}
