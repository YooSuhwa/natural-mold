import type { Recipe } from "../../recipe-builder";

export const studio = "hand/sealed-letter";

export const recipe: Recipe = (g) => {
  const rotation = [-0.07, -0.16, 0.14],
    center = [-0.122, 0.107, 0.222];
  function at(x: number, y: number, z: number) {
    const a = y * Math.cos(rotation[0]) - z * Math.sin(rotation[0]);
    const b = y * Math.sin(rotation[0]) + z * Math.cos(rotation[0]);
    const c = x * Math.cos(rotation[1]) + b * Math.sin(rotation[1]);
    return [center[0] + c * Math.cos(rotation[2]) - a * Math.sin(rotation[2]), center[1] + c * Math.sin(rotation[2]) + a * Math.cos(rotation[2]), center[2] - x * Math.sin(rotation[1]) + b * Math.cos(rotation[1])];
  }
  function paper(x: number, y: number, z: number, shape: number[][], d: number, bev: number, c: string, finish?: string) {
    g.plate(at(x, y, z), shape, d, bev, c, finish || "matte", rotation);
  }
  const shell = [[-0.218, -0.119], [-0.202, -0.131], [0.201, -0.131], [0.217, -0.121], [0.22, 0.12], [0.208, 0.13], [-0.207, 0.133], [-0.219, 0.121]];
  paper(0, 0, 0, shell, 0.037, 0.009, "#ddc69d");
  paper(0, 0, 0.018, [[-0.214, 0.118], [-0.025, -0.013], [0, -0.014], [-0.197, -0.122], [-0.211, -0.119]], 0.009, 0.003, "#ecdbb8");
  paper(0, 0, 0.018, [[0.215, 0.116], [0.211, -0.119], [0.194, -0.122], [-0.007, -0.014], [0.023, -0.011]], 0.009, 0.003, "#e6d0a9");
  paper(0, 0, 0.024, [[-0.204, -0.122], [-0.021, 0.001], [0.008, 0.006], [0.202, -0.12], [0.19, -0.126], [-0.193, -0.128]], 0.01, 0.004, "#efdfbf");
  const flap = [[-0.215, 0.119], [-0.2, 0.127], [0.2, 0.124], [0.213, 0.116], [0.032, -0.017], [0.007, -0.031], [-0.008, -0.032], [-0.032, -0.019]];
  paper(0, -0.004, 0.026, flap, 0.009, 0.003, "#c8af86");
  paper(0, 0, 0.034, flap, 0.011, 0.005, "#f6e6c9");
  const wax = [[-0.05, -0.029], [-0.06, -0.01], [-0.054, 0.012], [-0.046, 0.03], [-0.026, 0.041], [-0.007, 0.044], [0.009, 0.04], [0.032, 0.045], [0.046, 0.035], [0.049, 0.019], [0.061, 0.004], [0.06, -0.012], [0.044, -0.031], [0.03, -0.045], [0.007, -0.046], [-0.01, -0.055], [-0.029, -0.051]];
  paper(0.001, -0.021, 0.046, wax, 0.02, 0.007, "#934c4e", "ceramic");
  g.ring(at(0.001, -0.023, 0.064), 0.036, 0.0047, "#a95d5b", "ceramic", rotation, [1, 0.95, 1]);
  paper(0.001, -0.021, 0.064, [[-0.015, -0.015], [-0.021, 0.0], [-0.01, 0.014], [0.019, 0.018], [0.015, 0.004], [0.006, -0.008]], 0.005, 0.002, "#b66c62", "ceramic");
  g.rod(at(-0.018, -0.045, 0.07), at(0.013, -0.013, 0.07), 0.0028, 0.002, "#8d4948", "matte");
};
