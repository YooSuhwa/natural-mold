import type { Recipe } from "../../recipe-builder";
import type { Euler } from "../shapes";

type Point = number[];

const AXIS = [0.803, 0.422, 0.422];
const TURN: Euler = [Math.asin(AXIS[2]), 0, -Math.atan2(AXIS[0], AXIS[1])];

export const recipe: Recipe = (g) => {
  const base = [-0.03, 0.03, 0.16];
  const along = (t: number): Point => base.map((v, i) => v + t * AXIS[i]);
  g.lathe(along(0), [[0.03, -0.012], [0.044, 0], [0.072, 0.1], [0.15, 0.33], [0.164, 0.346], [0.16, 0.362], [0.144, 0.356], [0.06, 0.11], [0.03, 0.03], [0.03, -0.012]], "#f4f1ea", "matte", TURN);
  g.lathe(along(0.3), [[0.13, 0], [0.153, 0], [0.168, 0.05], [0.166, 0.064], [0.146, 0.058], [0.13, 0]], "#e5484d", "matte", TURN);
  g.lathe(along(0.33), [[0, 0], [0.138, 0], [0.138, 0.006], [0, 0.006]], "#4a4f57", "matte", TURN);
  g.lathe(along(-0.035), [[0, 0], [0.036, 0], [0.04, 0.03], [0.034, 0.045], [0, 0.045]], "#3a3f47", "rubber", TURN);
  const grip = along(0.08);
  g.rod(grip, [grip[0] + 0.01, grip[1] - 0.15, grip[2] - 0.02], 0.026, 0.023, "#3a3f47", "rubber");
  g.box([grip[0] + 0.03, grip[1] - 0.05, grip[2] + 0.01], [0.012, 0.024, 0.012], 0.006, "#e5484d", "matte", TURN);
};
