import type { Recipe } from "../../recipe-builder";

export const studio = "hand/potted-succulent";

export const recipe: Recipe = (g) => {
  const x = -0.095,
    z = 0.258,
    green = ["#72aa91", "#9eb998", "#89bda8"];
  g.lathe([x, -0.014, z], [[0, -0.148], [0.1, -0.148], [0.116, -0.14], [0.139, 0.035], [0.156, 0.044], [0.157, 0.069], [0.148, 0.077], [0.13, 0.072], [0.122, 0.05], [0.122, 0.04]], "#ce876d", "ceramic");
  g.ell([x, 0.042, z], [0.131, 0.014, 0.131], "#775a45", "matte");
  function rosette(n: number, spread: number, start: number, tilt: number, rad: number, height: number) {
    for (let i = 0; i < n; i++) {
      const a = (i * 2 * Math.PI) / n + start,
        sin = Math.sin(a),
        cos = Math.cos(a);
      g.ell([x + sin * spread, 0.115 + height, z + cos * spread], [rad * 0.52, rad, rad * 0.35], green[i % 3], "leaf", [tilt * cos, 0, -tilt * sin]);
    }
  }
  rosette(8, 0.092, 0.38, 1, 0.104, 0.002);
  rosette(6, 0.06, 0.12, 0.78, 0.088, 0.057);
  rosette(4, 0.029, 0.65, 0.46, 0.068, 0.091);
};
