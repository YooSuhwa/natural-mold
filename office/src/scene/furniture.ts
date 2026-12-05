import type { Group, MeshStandardMaterial } from "three";
import { ModelKit } from "./model";

export const oak = "#b97842";
export const honey = "#e2aa6d";
const ink = "#324547";
const cream = "#fff1d9";

export function table(
  k: ModelKit,
  g: Group,
  width: number,
  depth: number,
  height = 1.12,
) {
  k.box(g, honey, width, 0.16, depth, 0, height, 0, 0.08);
  for (const x of [-1, 1])
    for (const z of [-1, 1])
      k.box(
        g,
        oak,
        0.14,
        height,
        0.14,
        x * (width / 2 - 0.22),
        height / 2,
        z * (depth / 2 - 0.18),
      );
}

export function chair(k: ModelKit, g: Group, color = "#3c7a74") {
  k.box(g, oak, 0.72, 0.53, 0.64, 0, 0.27, 0);
  k.box(g, color, 1.02, 0.22, 0.9, 0, 0.57, 0, 0.1);
  k.box(g, color, 1, 0.8, 0.17, 0, 0.92, -0.4, 0.08);
}

export function plant(k: ModelKit, g: Group) {
  k.cylinder(g, "#d89665", 0.29, 0.2, 0.42, 0, 0.21, 0);
  for (let i = 0; i < 5; i++) {
    const a = i * 2.4;
    const leaf = k.oval(
      g,
      i % 2 ? "#6d984a" : "#97b55b",
      0.14,
      0.32,
      0.13,
      Math.sin(a) * 0.15,
      0.58 + i * 0.035,
      Math.cos(a) * 0.15,
    );
    leaf.rotation.y = a;
    leaf.rotation.z = -0.6 * Math.sin(a);
    leaf.rotation.x = 0.6 * Math.cos(a);
  }
}

export function workstation(k: ModelKit, g: Group) {
  table(k, g, 2.5, 1.18);
  k.box(g, ink, 0.55, 0.06, 0.32, -0.61, 1.24, 0.12);
  k.box(g, ink, 0.13, 0.3, 0.12, -0.61, 1.39, 0.16);
  k.box(g, "#364343", 1.02, 0.66, 0.13, -0.61, 1.62, 0.2);
  k.box(g, "#688884", 0.92, 0.54, 0.025, -0.61, 1.62, 0.12);
  k.box(g, cream, 0.65, 0.04, 0.23, 0.05, 1.23, -0.28);
  k.cylinder(g, "#f2e4be", 0.13, 0.11, 0.23, 0.93, 1.33, 0.06);
  chair(k, k.group(g, 0, 0, -1.47));
}

export function dispenser(k: ModelKit, g: Group, glass: MeshStandardMaterial) {
  k.box(g, cream, 0.9, 1.46, 0.85, 0, 0.73, 0);
  k.box(g, ink, 0.62, 0.61, 0.09, 0, 0.86, 0.435);
  k.box(g, "#99cdd0", 0.65, 0.09, 0.35, 0, 0.55, 0.53);
  const bottle = k.cylinder(g, "#93cbd4", 0.31, 0.33, 0.72, 0, 1.84, 0);
  bottle.material = glass;
  k.cylinder(g, "#79acbf", 0.28, 0.3, 0.44, 0, 1.73, 0);
  k.cylinder(g, "#6eabb7", 0.34, 0.34, 0.09, 0, 2.19, 0);
  const button = k.oval(g, "#d88961", 0.08, 0.07, 0.07, 0.15, 1.3, 0.44);
  k.cylinder(g, "#748684", 0.06, 0.055, 0.14, 0, 1.11, 0.51);
  return (pressed: boolean) => {
    button.position.z = pressed ? 0.415 : 0.44;
  };
}

export function shelves(k: ModelKit, g: Group) {
  k.box(g, oak, 3.2, 2.35, 0.17, 0, 1.2, -0.29);
  for (const x of [-1.55, 1.55]) k.box(g, honey, 0.12, 2.4, 0.74, x, 1.2, 0);
  const covers = ["#477b74", "#dfb35e", "#aa6248", "#698898"];
  for (let row = 0; row < 3; row++) {
    const y = 0.14 + row * 0.77;
    k.box(g, honey, 3.16, 0.12, 0.74, 0, y, 0);
    for (let n = 0; n < 12; n++) {
      const h = 0.42 + ((row + n * 3) % 5) * 0.046;
      k.box(
        g,
        covers[(row + n) % 4],
        0.18,
        h,
        0.41,
        -1.32 + n * 0.23,
        y + h / 2 + 0.06,
        0.06,
      );
    }
  }
}

export function pigeon(k: ModelKit, g: Group) {
  const grey = "#97a7af";
  k.oval(g, grey, 0.5, 0.48, 0.52, 0, 0.6, 0);
  k.oval(g, "#789895", 0.33, 0.37, 0.33, 0, 1.04, 0.16);
  k.oval(g, "#a6b4bd", 0.36, 0.34, 0.35, 0, 1.25, 0.22);
  for (const x of [-1, 1]) {
    k.oval(g, "#758393", 0.16, 0.29, 0.4, x * 0.41, 0.66, -0.06).rotation.x =
      0.5;
    k.oval(g, "#313438", 0.045, 0.054, 0.05, x * 0.25, 1.31, 0.46);
    k.oval(g, "#e2a16d", 0.09, 0.06, 0.16, x * 0.17, 0.14, 0.08);
  }
  const beak = k.cylinder(g, "#bd8255", 0, 0.105, 0.27, 0, 1.23, 0.61);
  beak.rotation.x = Math.PI / 2;
  k.oval(g, "#667788", 0.23, 0.13, 0.44, 0, 0.48, -0.53).rotation.x = 0.3;
  k.box(g, "#9c663e", 0.46, 0.32, 0.16, 0.21, 0.48, 0.42);
  k.box(g, "#725137", 0.08, 1, 0.09, -0.04, 0.75, 0.39).rotation.z = -0.48;
}
