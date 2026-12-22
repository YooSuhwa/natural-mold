import type { Recipe } from "../../recipe-builder";

export const studio = "face/lapidary";

type Point = number[];
interface Base {
  origin: Point;
  rotation: Point;
}

const brass = "#ab784d",
  gold = "#dfb877",
  tea = "#6d5649";

function skin(x: number, y: number) {
  const t = Math.max(0, Math.min(1, (y + 0.35) / 0.622));
  const r = 0.795 - 0.09 * t,
    dy = y - (-0.35 + 0.622 * t);
  return Math.sqrt(Math.max(0.004, r * r - dy * dy - x * x));
}

function plane(x: number, y: number, lift: number): Base {
  const z = skin(x, y);
  const rx = -Math.asin(Math.max(-0.72, Math.min(0.72, (y - 0.272) / 0.705)));
  return { origin: [x, y, z + lift], rotation: [rx, Math.atan2(x, z), 0] };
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

function oval(cx: number, cy: number, w: number, h: number, count: number) {
  return Array.from({ length: count }, (_, i) => {
    const a = (i * 2 * Math.PI) / count;
    return [cx + w * Math.cos(a), cy + h * Math.sin(a)];
  });
}

export const recipe: Recipe = (g) => {
  const b = plane(0.249, 0.577, 0.1);
  const edge = oval(0, 0, 0.119, 0.119, 32);
  g.plate(b.origin, edge, 0.035, 0.009, "#abc4b7", "lens", b.rotation);
  for (const z of [0, -0.059]) {
    const rr = z === 0 ? 0.139 : 0.151;
    g.ring(point(b, 0, 0, z), rr, 0.019, z === 0 ? brass : tea, z === 0 ? "metal" : "rubber", b.rotation);
  }
  for (let i = 0; i < 14; i++) {
    const th = (2 * Math.PI * i) / 14,
      ca = Math.cos(th),
      sa = Math.sin(th);
    g.rod(point(b, ca * 0.14, sa * 0.14, 0), point(b, ca * 0.151, sa * 0.151, -0.059), 0.012, 0.015, "#79654d", "wood");
  }
  const joint = point(b, 0.15, 0.014, -0.03);
  g.ell(joint, [0.03, 0.032, 0.024], gold, "metal");
  g.tube([joint, [0.471, 0.601, 0.53], [0.563, 0.606, 0.426], [0.631, 0.585, 0.264], [0.669, 0.539, 0.082]], 0.019, tea, "rubber");
};
