import type { Recipe } from "../../recipe-builder";

export const studio = "hand/wooden-stamp";

export const recipe: Recipe = (g) => {
  const center = [-0.054, 0.064, 0.281],
    pitch = 0.24,
    tilt = 0.26;
  const rot = [pitch, 0, tilt];
  const maple = "#cc9663",
    brass = "#c49f64",
    rubber = "#454139";
  g.lathe(center, [[0.062, -0.092], [0.061, -0.067], [0.052, -0.048], [0.046, -0.018], [0.044, 0.009], [0.047, 0.037], [0.059, 0.062], [0.081, 0.086], [0.103, 0.115], [0.114, 0.141], [0.116, 0.165], [0.113, 0.183], [0.102, 0.203], [0.085, 0.218], [0.063, 0.228], [0.032, 0.235], [0, 0.237]], maple, "wood", rot);
  g.lathe(center, [[0.053, -0.095], [0.075, -0.095], [0.081, -0.09], [0.081, -0.085], [0.076, -0.081], [0.075, -0.069], [0.08, -0.065], [0.08, -0.061], [0.075, -0.057], [0.059, -0.057]], brass, "brass", rot);
  g.lathe(center, [[0.157, -0.176], [0.181, -0.175], [0.191, -0.169], [0.195, -0.158], [0.195, -0.136], [0.192, -0.131], [0.187, -0.128], [0.189, -0.122], [0.187, -0.116], [0.177, -0.108], [0.152, -0.099], [0.11, -0.093], [0.069, -0.089]], maple, "wood", rot);
  g.lathe(center, [[0.188, -0.131], [0.19, -0.13], [0.188, -0.128], [0.188, -0.126]], "#9e724d", "wood", rot);
  g.lathe(center, [[0, -0.209], [0.166, -0.209], [0.179, -0.205], [0.183, -0.197], [0.183, -0.177], [0.179, -0.173], [0.163, -0.172]], rubber, "rubber", rot);
  const cos = Math.cos,
    sin = Math.sin;
  function diePoint(x: number, z: number) {
    const y = -0.21 * cos(pitch) - z * sin(pitch);
    return [center[0] + x * cos(tilt) - y * sin(tilt), center[1] + x * sin(tilt) + y * cos(tilt), center[2] - 0.21 * sin(pitch) + z * cos(pitch)];
  }
  const raised = "#36574b";
  const rim = Array.from({ length: 33 }, (_, i) => {
    const angle = ((i % 32) * Math.PI) / 16;
    return diePoint(0.144 * cos(angle), 0.144 * sin(angle));
  });
  g.tube(rim, 0.006, raised, "rubber");
  const relief = (points: number[][]) => g.tube(points.map(([x, z]) => diePoint(x, z)), 0.008, raised, "rubber");
  relief([[-0.012, -0.087], [0.004, -0.05], [0.007, -0.012], [-0.015, 0.024]]);
  relief([[0.005, -0.021], [0.028, 0.033], [0.081, 0.061], [0.088, 0.06], [0.065, 0.016], [0.005, -0.021]]);
  relief([[0.004, -0.011], [-0.02, 0.047], [-0.076, 0.068], [-0.079, 0.061], [-0.052, 0.015], [0.004, -0.011]]);
};
