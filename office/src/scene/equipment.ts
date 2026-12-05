import { Group, Mesh, PlaneGeometry, type MeshBasicMaterial } from "three";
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
  k.box(g, "#314e68", 0.69, 0.54, 0.12, 0, 1.65, 0.29);
  for (let i = 0; i < 11; i++) {
    const x = -0.27 + ((i * 7) % 11) * 0.053;
    const y = 1.48 + ((i * 3) % 7) * 0.051;
    k.box(
      g,
      i % 3 ? "#dfba71" : "#86b8a4",
      0.035,
      0.033,
      0.018,
      x,
      y,
      0.357,
      0,
    );
  }
  k.box(g, "#e9ac81", 0.83, 0.13, 0.17, 0, 2.05, 0.24);
  for (const x of [0.12, 0.29])
    k.cylinder(g, "#df755f", 0.056, 0.056, 0.038, x, 1.26, 0.44);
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
  k.box(g, "#364047", 1.12, 1.92, 0.8, 1.2, 2.05, 0, 0.065);
  k.box(g, "#273439", 0.96, 1.71, 0.04, 1.2, 2.05, 0.42);
  for (let i = 0; i < 6; i++) {
    const y = 1.36 + i * 0.265;
    k.box(g, "#536064", 0.87, 0.18, 0.048, 1.2, y, 0.46);
    for (let n = 0; n < 4; n++)
      k.box(
        g,
        "#2d3b3f",
        0.34,
        0.017,
        0.02,
        1.1,
        y - 0.045 + n * 0.03,
        0.488,
        0,
      );
    k.oval(
      g,
      i % 3 ? "#97cf93" : "#d4b566",
      0.028,
      0.028,
      0.014,
      1.5,
      y,
      0.496,
    );
  }
  const feed = k.group(g, -0.85, 1.53, -0.18);
  feed.rotation.x = -0.4;
  k.box(feed, "#dedac3", 0.68, 0.38, 0.045, 0, 0.15, 0);
  k.box(feed, "#f3e7cc", 0.51, 0.4, 0.016, 0, 0.25, 0.03);
}

export function boardNotes(k: ModelKit, g: Group) {
  for (const [x, y, color] of [
    [-1.22, 2.52, "#e9c376"],
    [-1.28, 2.03, "#dc9c86"],
    [-0.78, 2.23, "#98bcac"],
  ] as const) {
    k.box(g, color, 0.34, 0.29, 0.018, x, y, 0.183).rotation.z = x * 0.04;
  }
  for (const [x, y] of [
    [-0.32, 2.42],
    [0.27, 2.29],
    [0.88, 2.47],
  ]) {
    k.box(
      g,
      "#577873",
      0.39,
      0.032,
      0.016,
      x + 0.24,
      y - 0.062,
      0.185,
    ).rotation.z = -0.21;
    k.oval(g, "#58796f", 0.094, 0.094, 0.02, x, y, 0.19);
    k.oval(g, "#e6eee1", 0.06, 0.06, 0.02, x, y, 0.203);
  }
  k.box(g, "#7c9691", 0.89, 0.045, 0.018, 0.28, 1.94, 0.183);
  k.box(g, "#a4b2a8", 0.56, 0.036, 0.018, 0.12, 1.79, 0.183);
  k.box(g, oak, 1.5, 0.08, 0.21, 0, 1.43, 0.15);
}

export function airlock(k: ModelKit, g: Group) {
  for (const x of [-0.94, 0.94]) k.box(g, oak, 0.12, 2.55, 0.21, x, 1.28, 0);
  k.box(g, honey, 2, 0.14, 0.2, 0, 2.57, 0);
  k.box(g, "#cba078", 1.99, 0.06, 0.42, 0, 0.045, 0);
}

export function officeWindow(
  k: ModelKit,
  wall: Group,
  x: number,
  dayPane: MeshBasicMaterial,
) {
  const frame = k.group(wall, x, 2.23, 0.15);
  k.box(frame, oak, 3.75, 2, 0.18, 0, 0, 0);
  const glass = k.box(frame, "#9fd8ed", 3.48, 1.77, 0.08, 0, 0, 0.11);
  const landscape = new Mesh(new PlaneGeometry(3.46, 1.75), dayPane);
  landscape.position.z = 0.163;
  frame.add(landscape);
  const stars = k.group(frame, 0, 0, 0.17);
  for (let i = 0; i < 13; i++) {
    const x = -1.58 + ((i * 1.37) % 3.1),
      y = -0.69 + ((i * 0.83) % 1.43);
    k.oval(stars, "#fff0b3", 0.027, 0.031, 0.012, x, y, 0);
  }
  stars.visible = false;
  k.box(frame, honey, 0.105, 1.85, 0.12, 0, 0, 0.22);
  k.box(frame, honey, 3.55, 0.1, 0.12, 0, 0.03, 0.22);
  k.box(frame, oak, 3.92, 0.12, 0.4, 0, -1, 0.12);
  return {
    dispose: () => landscape.geometry.dispose(),
    night(night: boolean) {
      landscape.visible = !night;
      stars.visible = night;
      glass.material.color.set(night ? "#395370" : "#9fd8ed");
    },
  };
}
