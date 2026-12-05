import { Group } from "three";
import { ModelKit } from "./model";
import { honey, oak, table } from "./furniture";

export function pingPong(k: ModelKit, g: Group) {
  table(k, g, 3.3, 1.8, 0.9);
  k.box(g, "#387660", 3.34, 0.09, 1.84, 0, 0.99, 0);
  k.box(g, "#efeada", 0.045, 0.25, 1.85, 0, 1.15, 0);
  for (const z of [-0.84, 0.84])
    k.box(g, "#f8eacb", 3.22, 0.008, 0.024, 0, 1.039, z);
  k.oval(g, "#d97c51", 0.13, 0.03, 0.2, -1.14, 1.06, 0.46);
  k.oval(g, "#fff0cf", 0.047, 0.047, 0.047, -0.92, 1.08, 0.37);
}

export function arcade(k: ModelKit, g: Group) {
  k.box(g, "#756b91", 0.95, 1.18, 0.82, 0, 0.59, 0);
  k.box(g, "#8f789b", 1.03, 0.99, 0.67, 0, 1.64, -0.07);
  k.box(g, "#364153", 0.8, 0.65, 0.11, 0, 1.65, 0.285);
  k.box(g, "#8ab5b3", 0.69, 0.54, 0.12, 0, 1.65, 0.29);
  k.box(g, "#b39098", 1.08, 0.19, 0.91, 0, 1.15, 0.11);
  k.cylinder(g, "#55505a", 0.04, 0.04, 0.15, -0.31, 1.32, 0.43);
  k.oval(g, "#d57650", 0.078, 0.078, 0.078, -0.31, 1.43, 0.43);
}

export function equipmentWall(k: ModelKit, g: Group) {
  // Printed sheets, a desktop printer and drawers share the back-wall bench.
  k.box(g, honey, 4.1, 1.08, 0.91, 0, 0.54, 0);
  for (const x of [-1.3, 0, 1.3])
    for (const y of [0.28, 0.76]) {
      k.box(g, oak, 1.15, 0.39, 0.08, x, y, 0.46);
      k.box(g, "#ba945b", 0.22, 0.044, 0.055, x, y, 0.52);
    }
  k.box(g, "#7a8382", 0.86, 0.31, 0.57, -0.84, 1.24, 0);
  k.box(g, "#dedbc7", 0.74, 0.14, 0.52, -0.84, 1.47, -0.02);
  k.box(g, "#f6ebcd", 0.57, 0.03, 0.23, -0.84, 1.26, 0.36);
  k.box(g, "#313e41", 0.65, 1.42, 0.57, 1.27, 1.79, 0);
  for (let i = 0; i < 5; i++) {
    k.box(g, "#566265", 0.55, 0.16, 0.045, 1.27, 1.3 + i * 0.23, 0.3);
    k.oval(g, "#86bb95", 0.032, 0.032, 0.014, 1.46, 1.3 + i * 0.23, 0.33);
  }
}

export function boardNotes(k: ModelKit, g: Group) {
  const colors = ["#dfb66e", "#98bcac", "#dc9c86"];
  for (const [index, x] of [-1, 0, 1].entries()) {
    k.box(g, colors[index], 0.47, 0.31, 0.018, x, 2.32, 0.183);
    k.box(g, "#77969b", 0.65, 0.038, 0.018, x, 1.94, 0.183);
  }
  k.box(g, oak, 1.5, 0.08, 0.21, 0, 1.43, 0.15);
}

export function airlock(k: ModelKit, g: Group) {
  for (const x of [-0.94, 0.94]) k.box(g, oak, 0.12, 2.55, 0.21, x, 1.28, 0);
  k.box(g, honey, 2, 0.14, 0.2, 0, 2.57, 0);
  k.box(g, "#cba078", 1.99, 0.06, 0.42, 0, 0.045, 0);
}

export function officeWindow(k: ModelKit, wall: Group, x: number) {
  const frame = k.group(wall, x, 2.23, 0.15);
  k.box(frame, oak, 3.75, 2, 0.18, 0, 0, 0);
  const glass = k.box(frame, "#9fd8ed", 3.48, 1.77, 0.08, 0, 0, 0.11);
  const clouds = k.group(frame, 0, 0, 0.17);
  const stars = k.group(frame, 0, 0, 0.17);
  for (const [dx, y] of [
    [-0.94, 0.36],
    [0.35, 0.19],
    [1.17, 0.55],
  ]) {
    for (const j of [-1, 0, 1])
      k.oval(
        clouds,
        "#eef5ed",
        0.23,
        0.095,
        0.013,
        dx + j * 0.14,
        y + (j === 0 ? 0.05 : 0),
        0,
      );
  }
  for (let i = 0; i < 13; i++) {
    const x = -1.58 + ((i * 1.37) % 3.1),
      y = -0.69 + ((i * 0.83) % 1.43);
    k.oval(stars, "#fff0b3", 0.027, 0.031, 0.012, x, y, 0);
  }
  stars.visible = false;
  k.box(frame, honey, 0.105, 1.85, 0.12, 0, 0, 0.22);
  k.box(frame, honey, 3.55, 0.1, 0.12, 0, 0.03, 0.22);
  k.box(frame, oak, 3.92, 0.12, 0.4, 0, -1, 0.12);
  return (night: boolean) => {
    clouds.visible = !night;
    stars.visible = night;
    glass.material.color.set(night ? "#395370" : "#9fd8ed");
  };
}
