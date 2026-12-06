import * as T from "three";
import type { ModelKit } from "./model";

export function santaRelief(k: ModelKit, parent: T.Group, x: number, y: number, z: number) {
  const g = k.group(parent, x, y, z);
  g.name = "office-christmas-santa";
  const red = "#b63844";
  const cream = "#fbead1";
  k.oval(g, "#e7a87b", 0.32, 0.31, 0.105, 0, 0, 0.07);
  for (const side of [-1, 1]) {
    k.oval(g, cream, 0.16, 0.23, 0.082, side * 0.20, -0.125, 0.125).rotation.z = side * 0.40;
    k.oval(g, "#48322d", 0.047, 0.059, 0.027, side * 0.114, 0.045, 0.169);
    k.oval(g, "#c97672", 0.063, 0.043, 0.018, side * 0.21, -0.04, 0.152);
  }
  k.oval(g, cream, 0.23, 0.19, 0.091, 0, -0.208, 0.128);
  k.oval(g, "#cb775f", 0.073, 0.054, 0.047, 0, -0.025, 0.182);
  k.oval(g, red, 0.31, 0.22, 0.12, -0.04, 0.28, 0.052).rotation.z = 0.35;
  k.oval(g, cream, 0.34, 0.068, 0.101, 0, 0.208, 0.107);
  k.oval(g, cream, 0.092, 0.084, 0.075, -0.32, 0.411, 0.105);
}

export function reindeerRelief(k: ModelKit, parent: T.Group, x: number, y: number, z: number) {
  const g = k.group(parent, x, y, z);
  g.name = "office-christmas-reindeer";
  k.oval(g, "#946142", 0.26, 0.32, 0.122, 0, 0, 0.086);
  for (const side of [-1, 1]) {
    k.oval(g, "#a97450", 0.19, 0.085, 0.075, side * 0.244, 0.15, 0.077).rotation.z = side * 0.42;
    k.oval(g, "#d59a73", 0.115, 0.044, 0.035, side * 0.26, 0.165, 0.136).rotation.z = side * 0.42;
    k.oval(g, "#3b2826", 0.04, 0.057, 0.024, side * 0.10, 0.035, 0.189);
    k.oval(g, "#795037", 0.049, 0.183, 0.058, side * 0.15, 0.365, 0.072).rotation.z = -side * 0.25;
    k.oval(g, "#795037", 0.039, 0.105, 0.05, side * 0.236, 0.385, 0.07).rotation.z = -side * 0.68;
    k.oval(g, "#795037", 0.035, 0.09, 0.049, side * 0.122, 0.485, 0.073).rotation.z = side * 0.63;
  }
  k.oval(g, "#d79a6e", 0.18, 0.13, 0.082, 0, -0.135, 0.17);
  const nose = k.oval(g, "#ae3943", 0.093, 0.069, 0.055, 0, -0.095, 0.242);
  nose.material = k.surface("office-rudolph-nose", () => new T.MeshStandardMaterial({
    color: "#ce4350",
    emissive: "#b72937",
    emissiveIntensity: 0.38,
    roughness: 0.43,
  }));
}

function batShape() {
  const s = new T.Shape();
  s.moveTo(-0.65, 0.10);
  s.quadraticCurveTo(-0.45, 0.54, -0.12, 0.18);
  s.lineTo(-0.082, 0.29);
  s.lineTo(0, 0.20);
  s.lineTo(0.082, 0.29);
  s.lineTo(0.12, 0.18);
  s.quadraticCurveTo(0.45, 0.54, 0.65, 0.10);
  s.quadraticCurveTo(0.43, 0.18, 0.31, -0.035);
  s.quadraticCurveTo(0.16, 0.045, 0, -0.17);
  s.quadraticCurveTo(-0.16, 0.045, -0.31, -0.035);
  s.quadraticCurveTo(-0.43, 0.18, -0.65, 0.10);
  s.closePath();
  return new T.ExtrudeGeometry(s, { depth: 0.059, bevelEnabled: false });
}

export function wallBats(k: ModelKit, wall: T.Group, x: number, y: number, z: number) {
  const bats = k.group(wall, x, y, z);
  bats.name = "office-halloween-bats";
  for (const [dx, dy, size, tilt, color] of [
    [-0.71, -0.17, 0.54, 0.26, "#674b67"],
    [0.02, 0.10, 0.95, -0.14, "#493343"],
    [0.82, 0.29, 0.55, 0.28, "#75465a"],
  ] as const) {
    const bat = k.group(bats, dx, dy, 0);
    bat.scale.setScalar(size);
    bat.rotation.z = tilt;
    k.shape(bat, "office-wall-bat", batShape, color, 0, 0, 0);
    for (const side of [-1, 1])
      k.oval(bat, "#f3c784", 0.021, 0.023, 0.013, side * 0.044, 0.112, 0.061);
  }
}
