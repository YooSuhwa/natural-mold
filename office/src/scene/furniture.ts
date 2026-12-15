import { type Group, TorusGeometry } from "three";
import { mergeGeometries } from "three/addons/utils/BufferGeometryUtils.js";
import { RoundedBoxGeometry } from "three/addons/geometries/RoundedBoxGeometry.js";
import { foliage } from "./houseplants";
import { deskPedestal, workKeyboard } from "./fixtures";
import { books, deskLamp, drawers, letterTray } from "./office-props";
import { readingVolume } from "./reading-volume";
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

function chairBack() {
  const shell = new RoundedBoxGeometry(1, 0.76, 0.35, 4, 0.16);
  const vertices = shell.getAttribute("position");
  for (let i = 0; i < vertices.count; i++) {
    const x = vertices.getX(i),
      y = vertices.getY(i),
      z = vertices.getZ(i);
    vertices.setXYZ(
      i,
      x * (0.94 + y * 0.17),
      y,
      z * 0.45 + x * x * 0.10 - y * 0.13,
    );
  }
  shell.computeVertexNormals();
  return shell;
}

export function chair(
  k: ModelKit,
  g: Group,
  color = "#825277",
  highBack = false,
) {
  for (const x of [-0.35, 0.35]) {
    for (const z of [-0.29, 0.29]) {
      const leg = k.cylinder(g, oak, 0.065, 0.045, 0.56, x, 0.29, z);
      leg.rotation.set(z * 0.24, 0, -x * 0.26);
    }
    k.box(g, oak, 0.072, 0.62, 0.09, x, 0.73, -0.81).rotation.x = -0.11;
  }
  k.box(g, "#90613e", 0.96, 0.1, 1.24, 0, 0.49, -0.2);
  k.box(g, color, 1.02, 0.18, 1.30, 0, 0.585, -0.2, 0.088);
  const back = k.shape(
    g,
    "curved-chair-back",
    chairBack,
    color,
    0,
    1.105,
    -0.90,
  );
  if (highBack) {
    back.name = "desk-chair-back";
    back.scale.y = 1.43;
    back.position.y += 0.16;
  }
}

export const plant = foliage;

export function workstation(k: ModelKit, g: Group, station: number) {
  k.box(g, honey, 2.5, 0.2, 1.18, 0, 1.1, 0, 0.074);
  k.box(g, "#90613e", 2.44, 0.068, 1.12, 0, 0.999, 0, 0.028);
  for (const x of [-1.065, 1.065]) {
    for (const z of [-0.41, 0.41]) {
      const leg = k.box(g, oak, 0.145, 1.0, 0.145, x, 0.5, z, 0.026);
      leg.rotation.z = -x * 0.019;
    }
  }
  k.box(g, oak, 2.1, 0.56, 0.105, 0, 0.7, 0.425, 0.028);
  k.box(g, "#ad7041", 1.99, 0.044, 0.12, 0, 0.419, 0.425, 0.014);
  const pedestal = k.group(g, deskPedestal.x, deskPedestal.y, deskPedestal.z);
  pedestal.rotation.y = Math.PI;
  drawers(
    k,
    pedestal,
    deskPedestal.width,
    deskPedestal.depth,
    deskPedestal.height,
    2,
  );
  const monitor = k.group(g, -0.52, 1.202, 0.24);
  monitor.rotation.y = ((station % 3) - 1) * 0.1;
  k.box(monitor, ink, 0.58, 0.055, 0.32, 0, 0.029, 0);
  k.box(monitor, "#6a7774", 0.14, 0.39, 0.105, 0, 0.2, 0.04, 0.025);
  const display = k.group(monitor, 0, 0.55, 0);
  display.rotation.x = -0.065;
  k.box(display, "#404c4b", 1.05, 0.72, 0.105, 0, 0, 0, 0.043);
  k.box(display, "#577677", 0.975, 0.618, 0.016, 0, 0.012, -0.061, 0.008);
  k.box(display, "#5d6664", 0.88, 0.48, 0.058, 0, -0.023, 0.052, 0.029);
  for (const y of [0.117, 0.157])
    k.box(display, "#414d4c", 0.36, 0.015, 0.009, 0, y, 0.082, 0);
  for (const side of [-1, 1])
    k.oval(display, "#ecd99d", 0.067, 0.035, 0.009, side * 0.052, -0.023, 0.083).rotation.z = side * 0.48;
  k.box(display, "#a6dbb0", 0.042, 0.014, 0.009, 0.394, -0.289, 0.054);
  const panel = k.group(display, 0, 0.02, -0.075);
  k.box(panel, "#93cec0", 0.7, 0.033, 0.007, 0.058, 0.206, 0);
  for (let i = 0; i < 4; i++) {
    const w = [0.42, 0.55, 0.33, 0.48][i];
    const y = 0.09 - 0.085 * i;
    k.box(panel, i === station % 4 ? "#ffd095" : "#a5d5c8", 0.04, 0.04, 0.006, 0.38, y, 0);
    k.box(panel, "#bbdbd3", w, 0.021, 0.006, 0.30 - w / 2, y, 0);
  }
  const { x, z } = workKeyboard;
  k.box(g, "#506b62", 0.8, 0.022, 0.33, x + 0.02, 1.215, z + 0.01, 0.011);
  k.box(g, "#ddd9bf", 0.56, 0.037, 0.21, x, 1.241, z, 0.015);
  k.shape(g, "office-keycaps", () => {
    const caps = Array.from({ length: 30 }, (_, n) =>
      new RoundedBoxGeometry(0.036, 0.008, 0.038, 1, 0.003)
        .translate((n % 10 - 4.5) * 0.05, 0, (Math.floor(n / 10) - 1) * 0.055));
    const keys = mergeGeometries(caps);
    caps.forEach(cap => cap.dispose());
    return keys;
  }, "#899b8d", x, 1.262, z);
  k.box(g, cream, 0.43, 0.03, 0.32, 0.64, 1.23, -0.28).rotation.y = -0.08;
  k.cylinder(g, "#ae7853", 0.163, 0.168, 0.017, 0.96, 1.21, 0.02);
  const mug = k.group(g, 0.96, 1.219, 0.02);
  mug.name = "desk-mug";
  k.cylinder(mug, "#efd8ad", 0.13, 0.106, 0.215, 0, 0.11, 0);
  k.cylinder(mug, "#73513a", 0.1, 0.1, 0.006, 0, 0.218, 0);
  k.shape(
    mug,
    "ceramic-cup-handle",
    () => new TorusGeometry(0.072, 0.022, 8, 16),
    "#efd8ad",
    0.13,
    0.117,
    0,
  );
  k.shape(mug, "ceramic-cup-rim", () => new TorusGeometry(0.119, 0.011, 8, 32),
    "#fff0d7", 0, 0.216, 0).rotation.x = Math.PI / 2;
  for (const side of [-1, 1])
    k.oval(mug, "#5e9171", 0.033, 0.017, 0.008, side * 0.024, 0.114, 0.119).rotation.z = side * 0.48;
  const folder = k.group(g, 0.43, 1.258, -0.28);
  folder.name = "received-folder";
  folder.visible = false;
  k.box(folder, "#deba84", 0.42, 0.012, 0.32, 0.21, 0, 0);
  k.cylinder(folder, "#ac5446", 0.031, 0.031, 0.009, 0.31, 0.01, 0.08);
  const tab = k.group(g, 0.64, 1.247, -0.28);
  tab.rotation.y = -0.08;
  k.box(tab, ["#679387", "#c48462", "#ba9a5b"][station % 3], 0.105, 0.006, 0.056, 0.11, 0, 0.138);
  for (let line = 0; line < 3; line++)
    k.box(tab, "#b3a995", line === 2 ? 0.158 : 0.24, 0.005, 0.009, -0.028, 0, -0.06 + line * 0.045);
  // Leave the front corner and the space above it open for falling mail.
  const stationery = k.group(g, 0.31, 1.2, 0.16);
  stationery.rotation.y = station % 3 === 0 ? 1.1 : 0.12;
  if (station % 3 === 1) books(k, stationery, 3);
  else if (station % 3 === 2) {
    stationery.scale.setScalar(0.73);
    letterTray(k, stationery);
  } else {
    stationery.scale.setScalar(0.77);
    deskLamp(k, stationery);
  }
  const leaves = k.group(g, -1, 1.207, -0.31);
  leaves.scale.setScalar(0.4);
  foliage(k, leaves, false, station % 3 === 2);
  chair(
    k,
    k.group(g, 0, 0, -1.47),
    ["#87557e", "#a16677", "#71879a"][station % 3],
    true,
  );
}

export { dispenser } from "./water-dispenser";

export function shelves(k: ModelKit, g: Group) {
  k.box(g, oak, 3.2, 2.35, 0.17, 0, 1.2, -0.29);
  for (const x of [-1.55, 1.55]) k.box(g, honey, 0.12, 2.4, 0.74, x, 1.2, 0);
  k.box(g, honey, 3.34, 0.15, 0.88, 0, 2.4, 0);
  const covers = [
    "#477b74",
    "#c49e56",
    "#a45f45",
    "#72899a",
    "#777e52",
    "#965d58",
  ];
  for (let row = 0; row < 3; row++) {
    const y = 0.14 + row * 0.77;
    k.box(g, honey, 3.16, 0.12, 0.74, 0, y, 0);
    for (let n = 0; n < 14; n++) {
      const h = 0.49 + ((row + n * 3) % 5) * 0.027;
      const book = k.group(g, -1.32 + n * 0.203, y + 0.06, 0.045);
      if (row !== 1 || n >= 9) book.name = `bookcase-volume-${row}-${n}`;
      if (row === 1 && (n === 6 || n === 7)) {
        book.rotation.x = -Math.PI / 2;
        book.position.y += 0.215;
        book.position.z = 0.236;
        readingVolume(
          k,
          book,
          "read",
          h,
          0.43,
          covers[(row + n * 5) % covers.length],
          n - 6,
        );
        continue;
      }
      k.box(
        book,
        covers[(row + n * 5) % covers.length],
        0.18,
        h,
        0.43,
        0,
        h / 2,
        0,
        0.016,
      );
      k.box(book, "#d4ba8d", 0.125, 0.018, 0.011, 0, h * 0.7, 0.218, 0);
    }
  }
}
