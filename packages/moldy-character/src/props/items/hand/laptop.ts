import type { Recipe } from "../../recipe-builder";
import { type Euler, grown, held } from "../shapes";

type Point = number[];

const SPIN = 0.46;
const TILT = -0.09;
const LEAN = 0.24;

export const recipe: Recipe = (tools) => {
  const g = grown(tools, [0, -0.04, 0.2], 0.88);
  const turn: Euler = [0, SPIN, 0];
  const at = held([-0.2, -0.068, 0.33], turn);
  const lid = (x: number, y: number, z: number): Point => {
    const up = y * Math.cos(TILT) - z * Math.sin(TILT),
      out = y * Math.sin(TILT) + z * Math.cos(TILT);
    return at(x + LEAN * up, up, out);
  };
  const lidRot: Euler = [TILT, SPIN, 0];
  const corner = 0.019;
  const outline = [
    [-0.254, 0.0],
    [0.254, 0.0],
    [0.254, 0.378],
    [-0.254, 0.378],
  ].map(([x, y]) => [x + LEAN * Math.cos(TILT) * y, y]);
  g.plate(lid(0, 0, 0), outline.map(([x, y]) => [x, y - 0.006]), 0.046, corner, "#b9b2b0", "metal", lidRot);
  g.plate(lid(0, 0, -0.026), outline.map(([x, y]) => [x * 0.93, 0.02 + (y - 0.006) * 0.92]), 0.008, 0.002, "#2f3540", "matte", lidRot);
  g.ell(lid(-0.026, 0.171, 0.022), [0.04, 0.036, 0.004], "#e3dcd8", "metal", lidRot);
  g.box(at(-0.026, -0.005, -0.172), [0.258, 0.02, 0.176], 0.016, "#a39c9b", "metal", turn);
  g.box(at(-0.026, 0.017, -0.19), [0.22, 0.004, 0.1], 0, "#5f5a5c", "matte", turn);
  g.rod(at(-0.201, 0.014, -0.021), at(0.195, 0.014, -0.021), 0.015, 0.015, "#8f8a8c", "metal");
};
