import type { RecipeTools, Vec3 } from "../recipe-builder";

export function cap(g: RecipeTools, at: Vec3, profile: readonly Vec3[], color: string, tilt?: number, finish?: string) {
  g.lathe(at, profile, color, finish || "fabric", [0, 0, tilt || 0]);
}

export function pipe(g: RecipeTools, points: readonly Vec3[], radius: number, color: string, finish?: string) {
  g.tube(points, radius, color, finish || "fabric");
}

export function travelSeam(g: RecipeTools, origin: Vec3, profile: readonly Vec3[], angle: number, color: string, width: number) {
  const points = profile.map((level) => {
    const radius = level[0] + 0.004;
    return [origin[0] + Math.sin(angle) * radius, origin[1] + level[1], origin[2] + Math.cos(angle) * radius];
  });
  pipe(g, points, width, color);
}
