import type { Recipe } from "../../recipe-builder";
import { type Euler, held, rect } from "../shapes";

type Point = number[];

const LEAN = 0.26;

export const recipe: Recipe = (g) => {
  const rot: Euler = [-0.06, -0.24, 0.05];
  const at = held([-0.035, 0.085, 0.19], rot);
  const top = 0.15;
  const page = (x: number, y: number, z: number) =>
    at(x, top + (y - top) * Math.cos(LEAN) + z * Math.sin(LEAN), (top - y) * Math.sin(LEAN) + z * Math.cos(LEAN));
  const face: Euler = [rot[0] - LEAN, rot[1], rot[2]];
  const back: Euler = [rot[0] + LEAN, rot[1], rot[2]];
  g.plate(at(0, top - 0.15 * Math.cos(LEAN), -0.15 * Math.sin(LEAN) - 0.012), rect(0.2, 0.15), 0.014, 0.004, "#6f7c8a", "matte", back);
  g.plate(page(0, 0, 0), rect(0.2, 0.15), 0.014, 0.004, "#fbfaf5", "matte", face);
  g.box(page(0, 0.105, 0.009), [0.192, 0.036, 0.004], 0, "#e15a4f", "matte", face);
  for (let row = 0; row < 3; row++)
    for (let col = 0; col < 5; col++) {
      const today = row === 1 && col === 3;
      g.box(page(-0.136 + col * 0.068, 0.025 - row * 0.05, 0.009), [0.019, 0.015, 0.003], 0, today ? "#e15a4f" : "#a7aeb6", "matte", face);
    }
  for (let i = 0; i < 6; i++) {
    const x = -0.15 + i * 0.06,
      loop: Point[] = [];
    for (let k = 0; k <= 10; k++) {
      const a = (k / 10) * Math.PI * 2;
      loop.push(at(x, top + 0.008 + 0.018 * Math.cos(a), -0.006 + 0.018 * Math.sin(a)));
    }
    g.tube(loop, 0.005, "#8d959e", "metal");
  }
};
