import type { Group } from "three";
import type { roomFinishes } from "./finishes";
import { fixture } from "./fixtures";
import type { ModelKit } from "./model";
import { foliage } from "./houseplants";

const sage = "#538577";
const moulding = "#8eb49c";
const stone = "#d9c5a5";
const earthenware = "#b76644";
const soil = "#4c3b2e";
const benchX = -1.07;
const benchWidth = 0.81;
const benchLength = 3.11;
const doorwayHalf = 0.96;

function pottingBench(k: ModelKit, house: Group) {
  const bench = k.group(house, benchX, 0.14, 0);
  for (const x of [-0.31, 0.31]) {
    for (const z of [-1.41, 1.41])
      k.box(bench, sage, 0.09, 0.76, 0.09, x, 0.38, z);
    k.box(bench, sage, 0.08, 0.11, 2.9, x, 0.58, 0);
  }
  for (const y of [0.21, 0.76]) {
    for (const x of [-0.27, 0, 0.27])
      k.box(bench, "#ad845b", 0.25, 0.08, benchLength, x, y, 0);
  }
  // A tray of shoots, a leafy propagation pot and flowers at successive heights.
  const tray = k.group(bench, 0.01, 0.8, -0.92);
  k.box(tray, earthenware, 0.69, 0.2, 0.94, 0, 0.1, 0);
  k.box(tray, soil, 0.6, 0.035, 0.85, 0, 0.2, 0);
  for (const x of [-0.13, 0.13]) {
    for (const z of [-0.26, 0, 0.26]) {
      const bud = k.group(tray, x, 0.23, z);
      bud.rotation.y = z * 2.4 + x;
      for (const side of [-1, 1])
        k.oval(
          bud,
          side > 0 ? "#b1c55a" : "#698744",
          0.1,
          0.043,
          0.06,
          side * 0.06,
          0.046,
          0,
        ).rotation.z = side * 0.49;
    }
  }
  const mint = k.group(bench, -0.04, 0.8, 0.02);
  mint.scale.setScalar(0.85);
  foliage(k, mint, false, true);
  const flowers = k.group(bench, 0.02, 0.8, 1.12);
  k.cylinder(flowers, earthenware, 0.29, 0.21, 0.35, 0, 0.175, 0);
  k.cylinder(flowers, "#d48960", 0.31, 0.31, 0.08, 0, 0.33, 0);
  k.cylinder(flowers, soil, 0.27, 0.27, 0.02, 0, 0.371, 0);
  for (const [x, height, z, petal] of [
    [-0.15, 0.83, -0.09, "#db867d"],
    [0.13, 0.98, 0.025, "#dc946e"],
    [-0.035, 1.18, 0.12, "#e4a3a0"],
  ] as const) {
    k.cylinder(
      flowers,
      "#64824c",
      0.016,
      0.021,
      height - 0.37,
      x,
      (height + 0.37) / 2,
      z,
    );
    k.oval(
      flowers,
      "#769651",
      0.14,
      0.04,
      0.06,
      x + 0.1,
      height - 0.18,
      z,
    ).rotation.z = 0.3;
    const bloom = k.group(flowers, x, height, z);
    bloom.rotation.z = -0.38;
    for (let n = 0; n < 5; n++) {
      const a = (n * Math.PI * 2) / 5;
      k.oval(
        bloom,
        petal,
        0.1,
        0.055,
        0.076,
        0.088 * Math.cos(a),
        0,
        0.088 * Math.sin(a),
      ).rotation.y = -a;
    }
    k.oval(bloom, "#e2b848", 0.06, 0.046, 0.06, 0, 0.024, 0);
  }
  for (const z of [-0.79, -0.27, 0.25])
    k.cylinder(bench, earthenware, 0.205, 0.145, 0.31, 0.03, 0.41, z);
}

export function greenhouse(
  k: ModelKit,
  house: Group,
  finishes: ReturnType<typeof roomFinishes>,
) {
  k.box(house, "#a68d6b", 3.65, 0.16, 4.5, 0, 0.055, 0);
  for (const x of [-0.89, 0, 0.89])
    for (const z of [-1.47, -0.49, 0.49, 1.47])
      k.box(house, "#d5c4a2", 0.87, 0.027, 0.96, x, 0.148, z);

  function glazing(
    w: number,
    h: number,
    d: number,
    x: number,
    y: number,
    z: number,
  ) {
    const pane = k.box(house, "#c2dfcd", w, h, d, x, y, z, 0);
    pane.material = finishes.glass;
    pane.castShadow = false;
    return pane;
  }

  // Each upright glazed bay sits on a low rendered plinth with a painted sill.
  function bay(x: number, z: number, length: number, alongZ: boolean) {
    const bar = (color: string, depth: number, height: number, y: number) =>
      k.box(
        house,
        color,
        alongZ ? depth : length,
        height,
        alongZ ? length : depth,
        x,
        y,
        z,
      );
    bar(stone, 0.15, 0.34, 0.32);
    bar(moulding, 0.18, 0.09, 0.52);
    bar(sage, 0.076, 0.045, 1.72);
    glazing(
      alongZ ? 0.022 : length,
      1.89,
      alongZ ? length : 0.022,
      x,
      1.505,
      z,
    );
  }
  for (const x of [-1.65, 1.65])
    k.box(house, sage, 0.14, 0.13, 4.22, x, 2.52, 0);
  for (const z of [-2, 2]) {
    bay(0, z, 3.3, false);
    k.box(house, sage, 3.42, 0.13, 0.14, 0, 2.52, z);
    for (const x of [-1.65, -0.55, 0.55, 1.65])
      k.box(house, sage, 0.085, 2.38, 0.09, x, 1.34, z);
  }
  bay(-1.65, 0, 4, true);
  for (const z of [-1, 0, 1])
    k.box(house, moulding, 0.09, 1.93, 0.068, -1.65, 1.51, z);

  // Both side bays stop at the jambs. Glass, rail and plinth all leave the door clear.
  const endBay = 2 - doorwayHalf;
  const endCenter = doorwayHalf + endBay / 2;
  for (const side of [-1, 1]) {
    bay(1.65, side * endCenter, endBay, true);
    k.box(house, sage, 0.13, 2.41, 0.12, 1.65, 1.34, side * doorwayHalf);
  }
  k.box(house, moulding, 0.17, 0.13, 2, 1.65, 2.38, 0);
  k.box(house, "#b89453", 0.35, 0.026, 1.78, 1.61, 0.157, 0);

  // Continuous eaves, narrow glazing bars and a ridge cap frame the pitched roof.
  for (const side of [-1, 1]) {
    const pitch = -side * Math.atan2(0.83, 1.65);
    const run = Math.hypot(0.83, 1.65);
    const roof = glazing(run, 0.03, 4.13, side * 0.825, 2.94, 0);
    roof.rotation.z = pitch;
    for (const z of [-2.05, -1, 0, 1, 2.05]) {
      const glazingBar = k.box(
        house,
        sage,
        run + 0.1,
        0.08,
        0.069,
        side * 0.825,
        2.97,
        z,
      );
      glazingBar.rotation.z = pitch;
    }
    k.box(house, moulding, 0.055, 0.06, 4.17, side * 0.82, 2.98, 0);
  }
  k.box(house, sage, 0.14, 0.13, 4.34, 0, 3.39, 0);
  for (const z of [-2, 2]) {
    k.box(house, moulding, 0.075, 0.8, 0.06, 0, 2.93, z);
    k.oval(house, "#b89453", 0.089, 0.14, 0.089, 0, 3.52, z);
  }
  pottingBench(k, house);
  return fixture(
    house,
    [
      [0, -2, 3.42, 0.18],
      [0, 2, 3.42, 0.18],
      [-1.65, 0, 0.18, 4],
      [1.65, -endCenter + 0.03, 0.18, endBay + 0.06],
      [1.65, endCenter - 0.03, 0.18, endBay + 0.06],
      [benchX, 0, benchWidth, benchLength],
    ],
    { entrance: [1.8, 0.16, 0], approach: [0.85, 0.16, 0], sprout: [-1.05, 1.15, 0] },
  );
}
