import type { Recipe } from "../../recipe-builder";

export const studio = "hand/fountain-pen";

const k = 0.8;
const anchor = [0.045, 0.016, 0.254];
const fit = (p: number[]) => p.map((v, i) => anchor[i] + (v - anchor[i]) * k);

export const recipe: Recipe = (g) => {
  const point = (h: number) => fit([0.045 - h * 0.34, 0.016 + h, 0.254 + h * 0.06]);
  const shaft = (a: number, b: number, rA: number, rB: number, hex: string, finish: string) => g.rod(point(a), point(b), rA * k, rB * k, hex, finish);
  const enamel = "#344f65",
    gold = "#e7ba74";
  shaft(-0.245, -0.179, 0.03, 0.047, enamel, "ceramic");
  shaft(-0.184, 0.236, 0.047, 0.044, enamel, "ceramic");
  shaft(-0.191, -0.169, 0.049, 0.05, gold, "metal");
  shaft(0.219, 0.246, 0.047, 0.046, gold, "metal");
  shaft(0.244, 0.347, 0.044, 0.03, "#394b4d", "rubber");
  shaft(0.344, 0.377, 0.031, 0.044, gold, "metal");
  const nib = point(0.424);
  const outline = [[-0.031, -0.073], [0.031, -0.073], [0.051, -0.014], [0.04, 0.03], [0.001, 0.136], [-0.042, 0.028], [-0.051, -0.015]];
  g.plate([nib[0], nib[1], nib[2] + 0.003 * k], outline.map(([x, y]) => [x * k, y * k]), 0.041 * k, 0.007 * k, gold, "metal", [0, 0, 0.328]);
  const slit = (h: number) => {
    const q = point(h);
    return [q[0], q[1], nib[2] + 0.026 * k];
  };
  g.tube([slit(0.42), slit(0.478), slit(0.546)], 0.0048 * k, "#6e5843", "matte");
  g.ell(slit(0.421), [0.009 * k, 0.01 * k, 0.005 * k], "#59514c", "matte");
};
