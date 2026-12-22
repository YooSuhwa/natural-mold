import type { Recipe } from "../../recipe-builder";
import { onAxis } from "../shapes";

export const studio = "hand/wood-tambourine";

export const recipe: Recipe = (g) => {
  const c = [-0.078, 0.135, 0.274],
    angle = -0.35,
    tilt = 0.35,
    outer = 0.197,
    inner = 0.151;
  function p(x: number, y: number, z: number) {
    const h = y * Math.cos(tilt) - z * Math.sin(tilt),
      depth = y * Math.sin(tilt) + z * Math.cos(tilt);
    return onAxis(c, angle, x, h, depth);
  }
  const start = -0.52,
    end = Math.PI + 0.52;
  function rail(a: number, b: number, outside: number, inside: number, z: number, shade: string) {
    const shape = [],
      pieces = Math.max(3, Math.ceil((b - a) * 7));
    for (let i = 0; i <= pieces; i++) {
      const theta = a + ((b - a) * i) / pieces;
      shape.push([Math.cos(theta) * outside, Math.sin(theta) * outside]);
    }
    for (let i = pieces; i >= 0; i--) {
      const theta = a + ((b - a) * i) / pieces;
      shape.push([Math.cos(theta) * inside, Math.sin(theta) * inside]);
    }
    g.plate(p(0, 0, z), shape, 0.018, 0.003, shade, "wood", [tilt, 0, angle]);
  }
  rail(start, end, outer, inner, -0.035, "#985d3d");
  rail(start, end, outer, outer - 0.012, 0.035, "#cc8c54");
  for (const a of [start, 0.27, 1.03, 1.92, 2.75, end]) rail(Math.max(start, a - 0.095), Math.min(end, a + 0.095), outer, inner, 0.035, "#b67849");
  for (const a of [start, 0.27, 1.03, 1.92, 2.75, end]) {
    const x = 0.173 * Math.cos(a),
      y = 0.173 * Math.sin(a);
    g.rod(p(x, y, -0.039), p(x, y, 0.04), 0.012, 0.012, "#bc8456", "wood");
  }
  for (const a of [-0.11, 0.65, 1.49, 2.35, 3.12]) {
    const x = 0.161 * Math.cos(a),
      y = 0.161 * Math.sin(a);
    g.rod(p(x, y, -0.031), p(x, y, 0.047), 0.008, 0.008, "#827454", "metal");
    for (const z of [-0.017, 0.019]) {
      const rim = 0.056,
        rot = [Math.PI / 2 + tilt, 0, angle];
      g.lathe(p(x, y, z), [[0.006, -0.003], [0.013, -0.005], [0.026, 0.001], [rim, 0], [rim, 0.005], [0.022, 0.007], [0.012, 0.012], [0.006, 0.01]], z < 0 ? "#a48a54" : "#d2cbbb", "metal", rot);
    }
    g.ell(p(x, y, 0.049), [0.008, 0.008, 0.005], "#b08454", "metal");
  }
  const lx = inner * Math.cos(end),
    rx = inner * Math.cos(start),
    y = inner * Math.sin(start);
  g.rod(p(lx, y, -0.013), p(rx, y, -0.013), 0.027, 0.027, "#9d6649", "wood");
  g.rod(p(lx * 0.56, y, -0.013), p(rx * 0.6, y, -0.013), 0.033, 0.033, "#cb8662", "rubber");
};
