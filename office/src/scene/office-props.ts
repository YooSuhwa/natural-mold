import type { Group } from "three";
import type { ModelKit } from "./model";

const walnut = "#815631";
const brass = "#b89453";
const paper = "#f4dfb3";
const bindings = ["#3b7064", "#ab6947", "#c19b4d", "#526b78"];

export function drawers(
  k: ModelKit,
  g: Group,
  w: number,
  d: number,
  h: number,
  count: number,
) {
  k.box(g, walnut, w, h, d, 0, h / 2, 0);
  for (let i = 0; i < count; i++) {
    const y = ((i + 0.5) * h) / count;
    k.box(g, "#ad7041", w - 0.055, h / count - 0.037, 0.075, 0, y, d / 2);
    k.box(g, brass, w * 0.28, 0.05, 0.085, 0, y + 0.04, d / 2 + 0.055);
  }
  k.box(g, "#b97842", w + 0.08, 0.1, d + 0.08, 0, h, 0);
}

export function deskLamp(k: ModelKit, g: Group) {
  k.cylinder(g, "#355c50", 0.22, 0.27, 0.09, 0, 0.045, 0);
  k.cylinder(g, brass, 0.038, 0.045, 0.54, 0, 0.34, 0);
  k.box(g, brass, 0.28, 0.047, 0.055, 0.11, 0.59, 0);
  k.cylinder(g, "#326559", 0.12, 0.23, 0.19, 0.23, 0.56, 0);
  k.oval(g, "#ffdf99", 0.206, 0.033, 0.206, 0.23, 0.463, 0);
}

export function letterTray(k: ModelKit, g: Group) {
  for (const y of [0.035, 0.245]) {
    k.box(g, walnut, 0.72, 0.055, 0.5, 0, y, 0);
    k.box(g, paper, 0.58, 0.055, 0.39, 0.02, y + 0.055, 0.06).rotation.y =
      -0.09;
  }
  for (const x of [-0.35, 0.35])
    k.box(g, "#b97842", 0.055, 0.35, 0.53, x, 0.18, 0);
}

export function books(k: ModelKit, g: Group, count: number) {
  for (let i = 0; i < count; i++) {
    const x = i * 0.125,
      h = 0.32 + (i % 3) * 0.065;
    k.box(g, bindings[i % bindings.length], 0.12, h, 0.3, x, h / 2, 0);
    k.box(g, paper, 0.082, 0.028, 0.012, x, h * 0.75, 0.151, 0);
  }
}

// Broad, folded leaves rise on separate stems so the canopy reads at room scale.
export function foliage(
  k: ModelKit,
  g: Group,
  hanging = false,
  upright = false,
) {
  const pot = hanging ? "#d49a60" : "#be7248";
  k.cylinder(g, pot, 0.31, 0.235, 0.43, 0, 0.215, 0);
  k.cylinder(g, pot, 0.335, 0.335, 0.085, 0, 0.419, 0);
  k.cylinder(g, "#543824", 0.296, 0.296, 0.025, 0, 0.457, 0);
  const greens = ["#4a7836", "#69923c", "#345e37", "#82a346"];
  for (let i = 0; i < 10; i++) {
    const shoot = k.group(g, 0, 0.45, 0);
    shoot.rotation.y = i * 2.4;
    const reach = upright ? 0.18 + (i % 3) * 0.07 : 0.34 + (i % 3) * 0.13;
    const height = upright ? 0.32 + (i % 4) * 0.19 : 0.25 + (i % 4) * 0.11;
    const stem = k.box(
      shoot,
      "#557337",
      0.019,
      Math.hypot(reach, height),
      0.019,
      reach / 2,
      height / 2,
      0,
      0,
    );
    stem.rotation.z = -Math.atan2(reach, height);
    const leaf = k.leaf(shoot, greens[i % 4], reach, height);
    leaf.rotation.z = i % 3 === 0 ? 0.91 : 0.28;
    if (upright) {
      leaf.scale.set(1.12, 1, 0.58);
      leaf.rotation.z += 0.48;
    }
    leaf.rotation.x = i % 2 ? -0.4 : 0.4;
  }
  if (hanging) {
    for (const [x, length] of [
      [-0.23, 7],
      [0.19, 5],
    ]) {
      for (let i = 0; i < length; i++) {
        const y = 0.4 - i * 0.15;
        k.oval(
          g,
          greens[i % 4],
          0.117,
          0.146,
          0.068,
          x + Math.sin(i * 1.4) * 0.09,
          y,
          0.31 + i * 0.014,
        ).rotation.z = i % 2 ? 0.62 : -0.62;
      }
    }
  }
}

export function archive(k: ModelKit, g: Group) {
  for (const x of [-0.51, 0.51])
    drawers(k, k.group(g, x, 0.08, 0), 1, 0.92, 2.08, 4);
  const pot = k.group(g, -0.47, 2.22, 0);
  pot.scale.setScalar(0.8);
  foliage(k, pot, true);
  const files = k.group(g, 0.18, 2.22, 0);
  files.scale.setScalar(1.2);
  books(k, files, 4);
}

// The record cabinet's concentric grille and curved rails distinguish it from the arcade.
export function jukebox(k: ModelKit, g: Group) {
  k.box(g, walnut, 1.28, 1.31, 0.8, 0, 0.69, 0, 0.14);
  k.oval(g, walnut, 0.64, 0.63, 0.4, 0, 1.27, 0);
  for (const [radius, color, depth] of [
    [0.535, "#d39758", 0.24],
    [0.455, "#387a72", 0.29],
    [0.36, brass, 0.32],
    [0.29, "#51473c", 0.35],
  ] as const)
    k.oval(g, color, radius, radius, 0.105, 0, 1.29, depth);
  for (const x of [-0.53, 0.53])
    k.box(g, "#ddb15f", 0.11, 1.04, 0.12, x, 0.77, 0.37);
  k.box(g, "#59473c", 0.76, 0.55, 0.07, 0, 0.53, 0.415);
  for (let i = 0; i < 6; i++)
    k.box(g, brass, 0.69, 0.026, 0.04, 0, 0.31 + i * 0.078, 0.46, 0);
  k.box(g, "#f0d39a", 0.77, 0.13, 0.16, 0, 0.97, 0.43);
}
