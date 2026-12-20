import type { Recipe } from "../../recipe-builder";

export const studio = "hand/stage-mic";

function onAxis(origin: number[], angle: number, x: number, y: number, z: number) {
  const cs = Math.cos(angle),
    sn = Math.sin(angle);
  return [origin[0] + cs * x - sn * y, origin[1] + sn * x + cs * y, origin[2] + z];
}

export const recipe: Recipe = (g) => {
  const base = [0.1, -0.2, 0.237],
    angle = 0.25;
  const p = (x: number, y: number, z: number) => onAxis(base, angle, x, y, z);
  g.lathe(base, [[0.023, 0], [0.035, 0.01], [0.04, 0.17], [0.051, 0.365], [0.054, 0.397], [0.048, 0.409]], "#366064", "metal", [0, 0, angle]);
  g.rod(p(0, 0.009, 0), p(0, 0.033, 0), 0.036, 0.038, "#b3b8aa", "metal");
  g.rod(p(0, 0.387, 0), p(0, 0.421, 0), 0.058, 0.07, "#b98a51", "metal");
  g.ell(p(0, 0.503, 0), [0.1, 0.115, 0.096], "#7d8583", "metal", [0, 0, angle]);
  [-0.066, -0.035, 0, 0.035, 0.066].forEach((h) => {
    const radius = 0.099 * Math.sqrt(1 - (h * h) / 0.0132);
    g.ring(p(0, 0.503 + h, 0), radius, 0.0046, "#b6c1b9", "metal", [Math.PI / 2, 0, angle], [1, 0.94, 1]);
  });
  [-0.63, 0.06, 0.68].forEach((theta) => {
    const line = [];
    for (let j = 0; j <= 8; j++) {
      const q = -1.23 + j * 0.3075;
      line.push(p(0.098 * Math.cos(q) * Math.sin(theta), 0.503 + 0.111 * Math.sin(q), 0.096 * Math.cos(q) * Math.cos(theta)));
    }
    g.tube(line, 0.0038, "#c1c9c1", "metal");
  });
  g.box(p(0, 0.265, 0.044), [0.019, 0.029, 0.006], 0.005, "#273f43", "rubber", [0, 0, angle]);
  g.box(p(0, 0.279, 0.051), [0.013, 0.011, 0.005], 0.003, "#dcb375", "metal", [0, 0, angle]);
};
