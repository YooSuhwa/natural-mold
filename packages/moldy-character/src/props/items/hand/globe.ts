import type { Recipe, RecipeTools } from "../../recipe-builder";
import { type Euler, held, grown } from "../shapes";

type Point = number[];

const TILT = 0.41;
const RADIUS = 0.15;

export const recipe: Recipe = (tools) => {
  const g = grown(tools, [0, -0.04, 0.2], 1.15);
  const rot: Euler = [0, -0.2, 0];
  const at = held([-0.035, -0.025, 0.25], rot);
  const center = [0, 0.215, 0];
  const axis = [-Math.sin(TILT), Math.cos(TILT), 0];
  const side = [Math.cos(TILT), Math.sin(TILT), 0];
  const local = (r: number, lat: number, lon: number) => {
    const c = Math.cos(lat);
    return at(
      center[0] + r * (c * Math.sin(lon) * side[0] + Math.sin(lat) * axis[0]),
      center[1] + r * (c * Math.sin(lon) * side[1] + Math.sin(lat) * axis[1]),
      center[2] + r * c * Math.cos(lon),
    );
  };
  g.lathe(at(0, -0.06, 0), [[0, -0.02], [0.112, -0.02], [0.118, -0.006], [0.094, 0.012], [0.04, 0.022], [0.024, 0.05]], "#7d5233", "wood", rot);
  const arc: Point[] = [];
  for (let i = 0; i <= 12; i++) {
    const phi = -Math.PI / 2 - 0.12 + ((Math.PI + 0.24) * i) / 12;
    arc.push(local(RADIUS + 0.022, phi, Math.PI / 2));
  }
  g.tube(arc, 0.009, "#c6a15a", "metal");
  g.rod(at(0, -0.012, 0), arc[0], 0.016, 0.013, "#c6a15a", "metal");
  const sphere: Point[] = [];
  for (let i = 0; i <= 14; i++) {
    const a = (Math.PI * i) / 14;
    sphere.push([RADIUS * Math.sin(a), -RADIUS * Math.cos(a)]);
  }
  g.lathe(at(center[0], center[1], center[2]), sphere, "#4f9fd8", "matte", [rot[0], rot[1], TILT]);
  g.ell(local(RADIUS + 0.012, Math.PI / 2, 0), [0.012, 0.012, 0.012], "#c6a15a", "metal");
  g.ell(local(RADIUS + 0.012, -Math.PI / 2, 0), [0.012, 0.012, 0.012], "#c6a15a", "metal");
  land(g, local, [0.05, 0.72], (t) => [-0.95 + 0.25 * t, -0.25 - 0.3 * Math.sin(Math.PI * t)]);
  land(g, local, [-0.62, 0.0], (t) => [-0.7 + 0.15 * t, -0.35 + 0.1 * t]);
  land(g, local, [-0.2, 0.62], (t) => [0.25 + 0.15 * Math.sin(Math.PI * t), 0.75 + 0.2 * t]);
  land(g, local, [-0.6, -0.28], (t) => [0.62, 0.95 - 0.1 * t]);
};

function land(g: RecipeTools, local: (r: number, lat: number, lon: number) => Point, lat: [number, number], span: (t: number) => [number, number]) {
  const rows: Point[][] = [];
  for (let i = 0; i <= 5; i++) {
    const t = i / 5,
      [from, to] = span(t),
      squeeze = 0.35 + 0.65 * Math.sin(Math.PI * (0.08 + 0.84 * t)),
      middle = (from + to) / 2,
      half = ((to - from) / 2) * squeeze,
      row: Point[] = [];
    for (let j = 0; j <= 5; j++) row.push(local(RADIUS + 0.004, lat[0] + (lat[1] - lat[0]) * t, middle - half + (2 * half * j) / 5));
    rows.push(row);
  }
  g.surface(rows, "#7cc36a", "matte", 0.004);
}
